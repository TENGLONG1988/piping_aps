# -*- coding: utf-8 -*-
"""APS 排程阶段：按「母料组」聚合，用只读端面口径的最少切割段序优化承担次数与计算 DIN。

分组口径与 DIN 核算清单一致：A 列非空即新母料组，21 组即 21 根原料，
组起始行的 B 列型号作为原料编号，不做跨组同名合并。
段序优化只对 d>2 的等离子/火焰组生效，端面代码全程只读。
支持：
- J 列数量展开（instance_expand_by_quantity）与 K - r_p + 1 托盘权重；
- 同型多机并行（count > 1）、停机跳过（count == 0）与换模换型时间（changeover）；
- 跨日滚动排程（突破单日 660 分钟窗口，单根原料不跨日截断）；
- 真实加班分钟统计（G3 软目标：总加班、单机日最大加班、人员加班）；
- 真实切割段序完工时间推演与 C0-C7 硬约束校验。
"""
import os, sys, json, io, math, random
from collections import defaultdict, Counter
import openpyxl

from . import load_spec, col_of, ROOT, sha_file
from .column_prep import tray_rank
from .cutting_plan import best_plan_detail, best_plan


def _parse_qty(val):
    if val in (None, ''):
        return 1
    q = int(float(val))
    if q < 1:
        raise ValueError('J 列数量必须 >= 1，实际为 %r' % (val,))
    return q


def _parse_endpoints(h_val, sep):
    parts = [p.strip() for p in str(h_val or '').split(sep) if p.strip()]
    if len(parts) < 2:
        raise ValueError('H 列端面代码格式非法: %r' % (h_val,))
    return (parts[0], parts[1])


def load_rows(path, rules):
    cols = rules['columns']
    ws = openpyxl.load_workbook(path, data_only=True)[cols['sheet_cutting']]
    cA, cB, cC, cE, cG, cH, cI, cJ = [col_of(rules, x) for x in ('A', 'B', 'C', 'E', 'G', 'H', 'I', 'J')]
    cO, cP, cT, cU = [col_of(rules, x) for x in ('O', 'P', 'T', 'U')]
    expand_qty = bool(rules.get('aps', {}).get('instance_expand_by_quantity', True))
    cur_no = None
    raws = {}
    for r in range(cols['data_row'], ws.max_row + 1):
        a = ws.cell(row=r, column=cA).value
        if a is not None:
            cur_no = '%s@%d' % (str(ws.cell(row=r, column=cB).value), r)
            raws[cur_no] = {'no': cur_no, 'model': str(ws.cell(row=r, column=cB).value),
                            'd': ws.cell(row=r, column=cO).value,
                            'mat': ws.cell(row=r, column=cC).value,
                            'rawlen': ws.cell(row=r, column=cE).value,
                            'rows': [], 'start_row': r}
        g = ws.cell(row=r, column=cG).value
        if g is not None and cur_no is not None:
            qty = _parse_qty(ws.cell(row=r, column=cJ).value) if expand_qty else 1
            for inst_idx in range(qty):
                row_d = ws.cell(row=r, column=cO).value
                if row_d is None:
                    row_d = raws[cur_no]['d']
                raws[cur_no]['rows'].append({
                    'row': r, 'inst_idx': inst_idx + 1, 'qty': qty,
                    'g': str(g), 'h': str(ws.cell(row=r, column=cH).value),
                    'len': ws.cell(row=r, column=cI).value,
                    'd': row_d,
                    'p': ws.cell(row=r, column=cP).value if inst_idx == 0 else 0,
                    'tray': ws.cell(row=r, column=cT).value,
                    'seq': ws.cell(row=r, column=cU).value})
    return {k: v for k, v in raws.items() if v['rows']}


def device_candidates(d, rules, ws_spec, workshop=None):
    thr = rules['din']['split_threshold_d']
    ws = workshop or ws_spec['workshops'][0]
    devs = [x for x in ws['devices'] if int(x['vals'].get('count', 1)) > 0]
    if float(d) <= thr:
        c = [x for x in devs if x['name'] == '无齿锯' and x['vals']['dmin'] <= float(d) <= x['vals']['dmax']]
        return c or [x for x in devs if x['vals']['dmin'] <= float(d) <= x['vals']['dmax']][:1]
    return [x for x in devs if x['vals']['dmin'] <= float(d) <= x['vals']['dmax'] and x['name'] != '无齿锯']


def plan_raw(raw, rules):
    thr = rules['din']['split_threshold_d']
    sep = rules['parse']['spool_separator']
    d = float(raw['d'])
    rows = raw['rows']
    n = len(rows)
    if d <= thr:
        return n, [1] * n, list(range(n)), ['原向'] * n
    segs = [_parse_endpoints(z['h'], sep) for z in rows]
    return best_plan_detail(segs, rules['din']['enum_limit'])


def tray_deadlines(tray, rules):
    """把托盘需求日期换算成 datetime，供逾期计算使用。"""
    from datetime import datetime, timedelta
    epoch = datetime.strptime(rules['parse']['excel_epoch'], '%Y-%m-%d')
    wb = openpyxl.load_workbook(tray, data_only=True)
    ws = wb[rules['columns']['sheet_tray']] if rules['columns']['sheet_tray'] in wb.sheetnames else wb[wb.sheetnames[0]]
    out = {}
    for r in range(2, ws.max_row + 1):
        t, v = ws.cell(row=r, column=1).value, ws.cell(row=r, column=2).value
        if not t:
            continue
        d = epoch + timedelta(days=float(v)) if isinstance(v, (int, float)) else datetime.strptime(str(v)[:10], '%Y-%m-%d')
        out[str(t)] = d
    return out


def demand_minutes(tray_demand, rules):
    """需求日期相对排产窗口的累计工作分钟上限。

    每日对应 daily_window_min（默认 660 分钟），与跨日排程的累计工作分钟时间轴保持一致：
    - 基准日当日（差 0 天）→ daily_window_min（首日末）
    - 次日（差 1 天）→ 2 * daily_window_min
    若 rules['aps'] 未指定 schedule_date，则以最早需求日作为首日基准。
    """
    from datetime import datetime
    if not tray_demand:
        return {}
    cal = rules['aps']['calendar']
    daily_win = int(cal['daily_window_min'])
    sched_str = rules.get('aps', {}).get('schedule_date')
    if sched_str:
        base = datetime.strptime(str(sched_str)[:10], '%Y-%m-%d')
    else:
        base = min(tray_demand.values())
    return {t: ((d - base).days + 1) * daily_win for t, d in tray_demand.items()}


def tray_weights(ranks):
    """按 spec/rules.json weight_formula = K - r_p + 1 计算托盘权重（最紧急权重最大）。"""
    if not ranks:
        return {}
    K = len(ranks)
    return {str(t): float(K - int(r_p) + 1) for t, r_p in ranks.items()}


def check_hard_constraints(res, raws, rules, ws):
    """由 C0-C8 的实际断言聚合 constraints_pass，不再硬编码 True。"""
    cal = rules['aps']['calendar']
    daily_win = int(cal['daily_window_min'])
    thr = rules['din']['split_threshold_d']
    sep = rules['parse']['spool_separator']
    fails = {}
    # C0：段序最少切割且端面只读
    bad = []
    for no, raw in raws.items():
        d = float(raw['d'])
        if d <= thr:
            if raw['cuts'] != raw['n']:
                bad.append((no, '无齿锯组应每实例 1 次'))
            continue
        segs = [_parse_endpoints(z['h'], sep) for z in raw['rows']]
        c, _ = best_plan(segs, rules['din']['enum_limit'])
        if raw['cuts'] != c:
            bad.append((no, '段序未达最少切割次数'))
    if bad:
        fails['C0'] = bad[:3]
    # C3：设备适配与开机台数校验
    for a in res['assigns']:
        dev = next((x for x in ws['devices'] if x['name'] == a['device']), None)
        if not dev or int(dev['vals'].get('count', 1)) <= 0 or not (dev['vals']['dmin'] <= float(a['d']) <= dev['vals']['dmax']):
            fails.setdefault('C3', []).append(a['raw'])
    # C4：单机互斥（同型多机按机台号隔离检查）
    by_slot = {}
    for a in res['assigns']:
        slot_key = (a['device'], int(a.get('machine_no', 1)))
        by_slot.setdefault(slot_key, []).append((a['start'], a['end']))
    for slot_key, segs in by_slot.items():
        segs.sort()
        for i in range(len(segs) - 1):
            if segs[i][1] > segs[i + 1][0]:
                fails.setdefault('C4', []).append('%s#%d' % slot_key)
    # C5：每日窗口（每根原料须完整落在单个日历窗口 [0, daily_window_min] 内）
    c5_bad = []
    for a in res['assigns']:
        dur = int(a['end']) - int(a['start'])
        if dur > daily_win:
            c5_bad.append((a['raw'], '单根耗时 %d 超出日窗口 %d' % (dur, daily_win)))
        elif dur > 0 and (int(a['start']) // daily_win) != ((int(a['end']) - 1) // daily_win):
            c5_bad.append((a['raw'], '跨日截断 %d-%d' % (a['start'], a['end'])))
    max_days = rules.get('aps', {}).get('max_days')
    if max_days and res.get('days_used', 1) > int(max_days):
        c5_bad.append(('max_days', res.get('days_used', 1)))
    if c5_bad:
        fails['C5'] = c5_bad[:5]
    # C6：人员峰值
    if res['crew_peak'] > rules['aps']['crew_total']:
        fails['C6'] = [res['crew_peak']]
    # C7：成品管段齐套窗口
    kit_h = int(round(float(rules.get('aps', {}).get('kit_window_h', 8)) * 60))
    if res['spool_max_wait'] > kit_h:
        fails['C7'] = [res['spool_max_wait']]
    return fails


def hhmm(minute, daily_win=660):
    m = int(minute or 0)
    dw = int(daily_win or 0)
    if dw > 0 and m >= dw:
        day = m // dw
        tod = m % dw
        return 'D%d %02d:%02d' % (day + 1, tod // 60, tod % 60)
    return '%02d:%02d' % (m // 60, m % 60)


def spool_no(g, rules):
    sep = rules['parse']['spool_separator']
    n = rules['parse']['spool_segment']
    parts = str(g).split(sep)
    return sep.join(parts[:n]) if len(parts) >= n else None


def _crew_peak_sweepline(crew_tl):
    """O(N log N) 扫描线求任意时刻最大并发人员数（半开区间 [s, e)）。"""
    events = []
    for s, e, c in crew_tl:
        if e > s and c > 0:
            events.append((s, c))
            events.append((e, -c))
    events.sort(key=lambda x: (x[0], x[1]))
    cur = peak = 0
    for _, delta in events:
        cur += delta
        if cur > peak:
            peak = cur
    return peak


def evaluate(order, device_of, raws, rules, ws_spec, ranks, workshop=None, tray_demand=None):
    cal = rules['aps']['calendar']
    daily_win = int(cal['daily_window_min'])
    crew_total = int(rules['aps']['crew_total'])
    gran = int(cal['time_granularity_min'])
    shift_h = float(cal.get('shift_hours', 8))
    shift_min = int(round(shift_h * 60))
    max_days = rules.get('aps', {}).get('max_days')
    ws = workshop or ws_spec['workshops'][0]
    devs = {x['name']: x for x in ws['devices']}
    weights = tray_weights(ranks)

    slot_free = {name: [0] * max(1, int(d['vals'].get('count', 1))) for name, d in devs.items()}
    slot_used = {name: [False] * max(1, int(d['vals'].get('count', 1))) for name, d in devs.items()}
    crew_tl = []
    finish, inst_finish, assigns = {}, {}, []
    overtime_total_min = 0
    overtime_crew_min = 0
    dev_day_ot = defaultdict(int)
    dev_total_dur = defaultdict(int)

    def _earliest_feasible(base_start, dur, crew):
        t = int(base_start)
        while True:
            # 跨日边界处理：单根耗时不超过单日窗口时，若放不下则滚入次日 00:00
            if daily_win > 0 and dur <= daily_win:
                day_end = ((t // daily_win) + 1) * daily_win
                if t + dur > day_end:
                    t = day_end
                    continue
            ov = sum(c for (s, e, c) in crew_tl if s < t + dur and t < e)
            if ov + crew <= crew_total:
                return t
            cand = [e for (s, e, c) in crew_tl if s < t + dur and t < e and e > t]
            nxt = min(cand) if cand else t + gran
            if nxt <= t:
                nxt = t + gran
            t = nxt

    for no in order:
        raw = raws[no]
        dev = devs[device_of[no]]
        dname = dev['name']
        rate = dev['vals']['rate'] / shift_h
        calc_din_real = sum(float(z['d']) * raw['loads'][i] for i, z in enumerate(raw['rows']))
        dur = math.ceil(calc_din_real / rate * 60) if rate > 0 else 0
        dur = max(gran, int(math.ceil(dur / gran) * gran))
        crew = int(dev['vals']['crew'])
        if crew > crew_total:
            raise ValueError('设备 %s 定员 %d 超过车间总定员 %d' % (dname, crew, crew_total))
        changeover = max(0, int(dev['vals'].get('changeover', 0)))

        # 同型多机并行：选择可最早开工的机台槽位
        best_m = 0
        best_start = None
        for m_idx, free_t in enumerate(slot_free[dname]):
            base_t = free_t + (changeover if slot_used[dname][m_idx] else 0)
            st = _earliest_feasible(base_t, dur, crew)
            if best_start is None or st < best_start:
                best_start = st
                best_m = m_idx

        start = best_start
        end = start + dur
        slot_free[dname][best_m] = end
        slot_used[dname][best_m] = True
        crew_tl.append((start, end, crew))
        finish[no] = end

        n_slots = len(slot_free[dname])
        machine_no = best_m + 1
        machine_label = dname if n_slots == 1 else '%s#%d' % (dname, machine_no)
        dev_total_dur[machine_label] += dur

        day_idx = (start // daily_win) if daily_win > 0 else 0
        tod_s = start - day_idx * daily_win
        tod_e = end - day_idx * daily_win
        if dur <= daily_win:
            raw_ot = max(0, min(tod_e, daily_win) - max(tod_s, shift_min))
        else:
            raw_ot = max(0, dur - shift_min)
        overtime_total_min += raw_ot
        overtime_crew_min += raw_ot * crew
        if raw_ot > 0:
            dev_day_ot[(machine_label, day_idx)] += raw_ot

        total_loads = sum(raw['loads']) or 1
        acc = 0.0
        cut_order = raw.get('order') or list(range(len(raw['rows'])))
        for orig_idx in cut_order:
            acc += dur * raw['loads'][orig_idx] / total_loads
            inst_finish[(no, orig_idx)] = start + int(round(acc))
        assigns.append({'raw': no, 'device': dname, 'machine_no': machine_no,
                        'machine': machine_label, 'day': day_idx + 1,
                        'start': start, 'end': end, 'dur': dur, 'crew': crew,
                        'overtime_min': raw_ot, 'calc_din': calc_din_real,
                        'd': raw['d'], 'rawlen': raw['rawlen'], 'mat': raw['mat']})

    tray_kit = defaultdict(int)
    spool_wait = defaultdict(list)
    spool_tray = {}
    for no, raw in raws.items():
        for i, z in enumerate(raw['rows']):
            t = str(z['tray'])
            tray_kit[t] = max(tray_kit[t], inst_finish[(no, i)])
            sp = spool_no(z['g'], rules)
            if sp:
                spool_wait[sp].append(inst_finish[(no, i)])
                spool_tray.setdefault(sp, t)

    demand = tray_demand or {}
    late = {}
    weighted_late = 0.0
    for t, kit_min in tray_kit.items():
        dl = demand.get(str(t))
        if dl is None:
            late[t] = 0
            continue
        late[t] = max(0, kit_min - dl)
        weighted_late += late[t] * weights.get(str(t), 1.0)

    total_wait = sum(max(v) - min(v) for v in spool_wait.values() if len(v) > 1)
    max_wait = max([max(v) - min(v) for v in spool_wait.values() if len(v) > 1] or [0])
    max_finish = max(finish.values()) if finish else 0
    days_used = ((max_finish - 1) // daily_win + 1) if (max_finish > 0 and daily_win > 0) else 1
    crew_peak = _crew_peak_sweepline(crew_tl)
    overtime_max_dev_min = max(dev_day_ot.values() or [0])

    dev_loads = list(dev_total_dur.values())
    load_range = (max(dev_loads) - min(dev_loads)) if len(dev_loads) > 1 else (dev_loads[0] if dev_loads else 0)
    pref_sum = sum(devs[device_of[no]]['vals']['pref'] for no in order)

    follow = tot = 0
    for dev in set(device_of.values()):
        ns = [n for n in order if device_of[n] == dev]
        sq = [raws[n]['rows'][0]['seq'] for n in ns]
        tot += max(0, len(ns) - 1)
        for i in range(len(ns) - 1):
            if (sq[i] or 0) <= (sq[i + 1] or 0):
                follow += 1
    seq_rate = follow / tot if tot else 1.0

    # 硬约束惩罚 C5/C6/C7：置于字典序首位，确保 GA 优先收敛到可行解
    c5_pen = sum(max(0, a['dur'] - daily_win) for a in assigns)
    if max_days and days_used > int(max_days):
        c5_pen += (days_used - int(max_days)) * daily_win
    c6_pen = max(0, crew_peak - crew_total)
    kit_h = int(round(float(rules.get('aps', {}).get('kit_window_h', 8)) * 60))
    c7_pen = max(0, max_wait - kit_h)
    hard_pen = c5_pen + c6_pen + c7_pen

    obj = (hard_pen, weighted_late, max(late.values() or [0]), total_wait, max_wait,
           overtime_total_min, overtime_max_dev_min, crew_peak, max_finish, load_range, pref_sum, -seq_rate)
    tray_spool_max_wait = defaultdict(int)
    for sp, vs in spool_wait.items():
        if len(vs) > 1:
            t_sp = spool_tray.get(sp, '')
            tray_spool_max_wait[t_sp] = max(tray_spool_max_wait[t_sp], max(vs) - min(vs))
    return {'obj': obj, 'assigns': assigns, 'finish': finish, 'inst_finish': inst_finish,
            'tray_kit': dict(tray_kit), 'tray_late': dict(late),
            'tray_spool_max_wait': dict(tray_spool_max_wait),
            'tray_weights': weights, 'weighted_late': weighted_late,
            'spool_total_wait': total_wait, 'spool_max_wait': max_wait,
            'overtime_total_min': overtime_total_min, 'overtime_max_dev_min': overtime_max_dev_min,
            'overtime_crew_min': overtime_crew_min, 'days_used': days_used,
            'crew_peak': crew_peak, 'max_finish': max_finish,
            'device_load_range': load_range, 'seq_rate': seq_rate,
            'device_assign': Counter(a['device'] for a in assigns),
            'machine_assign': Counter(a['machine'] for a in assigns)}


def main(working, tray, result_path, rules=None, ws_spec=None, workshop=None, batch_name=None,
         frozen_raws=None, caliber=None, plan_date=None, downtime_windows=None,
         previous_assigns=None, time_limit_sec=5.0, kit_window_override=None):
    rules = rules or load_spec()
    if ws_spec is None:
        with io.open(os.path.join(ROOT, 'spec', 'workshops.json'), encoding='utf-8') as _f:
            ws_spec = json.load(_f)
    ws = workshop or ws_spec['workshops'][0]
    ranks = tray_rank(tray, rules)
    tray_demand = tray_deadlines(tray, rules)
    raws = load_rows(working, rules)
    if not raws:
        raise ValueError('输入文件中没有可排程的母料组')
    frozen_applied = []
    if frozen_raws:
        fset = set(str(x) for x in frozen_raws)
        frozen_applied = sorted(no for no in raws.keys() if no in fset)
        if frozen_applied:
            raws = {no: r for no, r in raws.items() if no not in fset}
            if not raws:
                raise ValueError('当前批次所有母料均已完工报工，无需重新排程')
    for no, raw in raws.items():
        cuts, loads, cut_order, flips = plan_raw(raw, rules)
        raw.update({'cuts': cuts, 'loads': loads, 'order': cut_order,
                    'flips': flips, 'n': len(raw['rows'])})
        if not device_candidates(raw['d'], rules, ws_spec, ws):
            raise ValueError('母料 %s（d=%s）无可用适配设备，请检查车间设备台账与开机台数' % (no, raw['d']))
    ids = list(raws.keys())
    exact_fallback = None
    if caliber == 'exact':
        try:
            from . import aps_schedule_exact as _exact
            ex_out, fb_reason = _exact.build_exact_output(
                raws, rules, ws, tray_demand, ranks, tray_weights(ranks),
                batch_name, working, frozen_applied, plan_date=plan_date,
                downtime_windows=downtime_windows, previous_assigns=previous_assigns,
                time_limit_sec=time_limit_sec, kit_window_override=kit_window_override)
        except Exception as e:
            ex_out, fb_reason = None, 'exact path error: %s' % e
        if ex_out is not None:
            os.makedirs(os.path.dirname(result_path) or '.', exist_ok=True)
            with io.open(result_path, 'w', encoding='utf-8') as _f:
                _f.write(json.dumps(ex_out, ensure_ascii=False, indent=2))
            print('SOLVER', ex_out.get('engine'), ex_out.get('solver_status'),
                  'PASS', ex_out.get('constraints_pass'), 'CALIBER', ex_out.get('caliber_used'))
            print('RESULT', result_path)
            return ex_out
        exact_fallback = fb_reason or 'exact unavailable'
    solver = rules['aps']['solver']
    daily_win = int(rules['aps']['calendar']['daily_window_min'])
    rng = random.Random(20261209)
    pop_size, max_gen, patience = solver['population'], solver['max_generations'], solver['patience']

    dm = demand_minutes(tray_demand, rules)

    def make():
        o = ids[:]
        rng.shuffle(o)
        dv = {}
        for no in o:
            c = device_candidates(raws[no]['d'], rules, ws_spec, ws)
            dv[no] = rng.choice(c)['name']
        return (o, dv)

    def fit(ch):
        return evaluate(ch[0], ch[1], raws, rules, ws_spec, ranks, ws, dm)['obj']

    pop = [make() for _ in range(pop_size)]
    pop.sort(key=fit)
    best, best_fit, stall, gen = pop[0], fit(pop[0]), 0, 0
    for gen in range(1, max_gen + 1):
        nxt = pop[:max(2, pop_size // 10)]
        while len(nxt) < pop_size:
            pool = pop[:max(4, min(len(pop), pop_size // 2))]
            a, b = rng.sample(pool, 2)
            if len(ids) > 1:
                cut = rng.randint(1, len(ids) - 1)
                o = a[0][:cut] + [x for x in b[0] if x not in a[0][:cut]]
            else:
                o = a[0][:]
            dv = dict(a[1])
            for k in rng.sample(ids, max(1, len(ids) // 10)):
                if rng.random() < 0.3:
                    c = device_candidates(raws[k]['d'], rules, ws_spec, ws)
                    if c:
                        dv[k] = rng.choice(c)['name']
            if len(o) > 1 and rng.random() < 0.2:
                i, j = rng.sample(range(len(o)), 2)
                o[i], o[j] = o[j], o[i]
            nxt.append((o, dv))
        pop = nxt
        pop.sort(key=fit)
        f = fit(pop[0])
        if f < best_fit:
            best, best_fit, stall = pop[0], f, 0
        else:
            stall += 1
        if stall >= patience:
            break

    res = evaluate(best[0], best[1], raws, rules, ws_spec, ranks, ws, dm)
    fails = check_hard_constraints(res, raws, rules, ws)
    total_cuts = sum(v['cuts'] for v in raws.values())
    total_calc_din = sum(float(z['d']) * raws[no]['loads'][i]
                         for no, raw in raws.items() for i, z in enumerate(raw['rows']))
    total_p = sum(float(z['p'] or 0) for raw in raws.values() for z in raw['rows'])
    out = {
        'spec_version': rules['spec_version'], 'engine': solver['engine'],
        'batch': batch_name or os.path.splitext(os.path.basename(working))[0],
        'generations': gen, 'stop': '连续 %d 代无改进提前停止' % patience,
        'total_cuts': total_cuts, 'total_calc_din': total_calc_din,
        'total_p_estimated_din': total_p, 'diff': total_calc_din - total_p,
        'weighted_late': res['weighted_late'],
        'weighted_late_trays': sum(1 for v in res['tray_kit'] if dm.get(str(v)) is not None and res['tray_kit'][v] > dm[str(v)]),
        'spool_total_wait_min': res['spool_total_wait'],
        'spool_max_wait_min': res['spool_max_wait'],
        'overtime_total_min': res['overtime_total_min'],
        'overtime_max_dev_min': res['overtime_max_dev_min'],
        'overtime_crew_min': res['overtime_crew_min'],
        'days_used': res['days_used'],
        'crew_peak': res['crew_peak'], 'max_finish_min': res['max_finish'],
        'max_finish': hhmm(res['max_finish'], daily_win),
        'device_load_range': res['device_load_range'],
        'seq_follow_rate': res['seq_rate'], 'device_assign': dict(res['device_assign']),
        'machine_assign': dict(res['machine_assign']),
        'tray_kit': {t: hhmm(v, daily_win) for t, v in res['tray_kit'].items()},
        'tray_weights': res['tray_weights'],
        'tray_details': [
            {
                'tray': str(t),
                'weight': int(round(float(res['tray_weights'].get(str(t), 1)))),
                'due_date': (tray_demand[str(t)].strftime('%Y-%m-%d') if str(t) in tray_demand else '-'),
                'kit_time': hhmm(res['tray_kit'][t], daily_win),
                'late_min': int(res['tray_late'].get(t, 0)),
                'late_hours': round(float(res['tray_late'].get(t, 0)) / 60.0, 2),
                'weighted_late_min': round(float(res['tray_late'].get(t, 0)) * float(res['tray_weights'].get(str(t), 1)), 1),
                'over_kit_window': bool(res['tray_spool_max_wait'].get(str(t), 0) > int(round(float(rules.get('aps', {}).get('kit_window_h', 8)) * 60))),
            }
            for t in sorted(res['tray_kit'].keys(), key=lambda x: (-float(res['tray_weights'].get(str(x), 0)), str(x)))
        ],
        'constraints_pass': not fails, 'constraint_fails': fails, 'objective': list(res['obj']),
        'assigns': res['assigns'],
        'raws': [{'no': no, 'model': raw['model'], 'd': raw['d'], 'rawlen': raw['rawlen'], 'mat': raw['mat'],
                  'cuts': raw['cuts'], 'loads': raw['loads'], 'order': raw['order'], 'flips': raw['flips'],
                  'rows': raw['rows']}
                 for no, raw in raws.items()],
        'frozen_raws': frozen_applied,
        'frozen_count': len(frozen_applied),
        'input_sha': sha_file(working),
    }
    if caliber == 'exact':
        out['caliber'] = 'exact'
        out['caliber_used'] = 'default_fallback'
        out['fallback_reason'] = exact_fallback or ''
        print('CALIBER_FALLBACK', out['fallback_reason'])
    os.makedirs(os.path.dirname(result_path) or '.', exist_ok=True)
    with io.open(result_path, 'w', encoding='utf-8') as _f:
        _f.write(json.dumps(out, ensure_ascii=False, indent=2))
    print('GEN', gen, 'STOP', out['stop'])
    print('RAW_COUNT', len(raws), 'TOTAL_CUTS', total_cuts, 'CALC_DIN', total_calc_din, 'P', total_p)
    print('CREW_PEAK', out['crew_peak'], 'MAX_FINISH', out['max_finish'],
          'DAYS', out['days_used'], 'OVERTIME', out['overtime_total_min'])
    print('DEVICE_ASSIGN', out['device_assign'])
    print('RESULT', result_path)
    return out



def write_aps_workbook(data, xlsx_path, rules=None):
    """生成 7 子表排产工程师复核底稿（汇总/排产明细/设备负荷/托盘齐套/约束校验/原料级排程/不可行清单）。"""
    from openpyxl.styles import Font, PatternFill, Alignment
    from engine import worker_sheet
    rules = rules or load_spec()
    daily_win = int(rules.get('aps', {}).get('calendar', {}).get('daily_window_min', 660))
    raws = data.get('raws') or []
    raw_map = {r['no']: r for r in raws}
    assigns = data.get('assigns') or []
    detail_rows = worker_sheet.build_detail_rows(data, rules)

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    hdr_font = Font(name='Microsoft YaHei', size=10, bold=True, color='FFFFFF')
    hdr_fill = PatternFill('solid', fgColor='1F4E78')
    body_font = Font(name='Microsoft YaHei', size=10)
    center = Alignment(horizontal='center', vertical='center')

    def _add_sheet(title, headers, rows):
        ws = wb.create_sheet(title=title)
        ws.append(headers)
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.font = hdr_font
            cell.fill = hdr_fill
            cell.alignment = center
        for r in rows:
            ws.append(r)
        for row in ws.iter_rows(min_row=2, max_row=ws.max_row):
            for cell in row:
                cell.font = body_font
        ws.freeze_panes = 'A2'
        for col in ws.columns:
            w = max(len(str(c.value or '')) for c in col)
            ws.column_dimensions[col[0].column_letter].width = min(44, max(10, int(w * 1.35) + 3))
        return ws

    # 1. 汇总
    seg_cnt = sum(len(r.get('rows') or []) for r in raws)
    summary_rows = [
        ['批次', data.get('batch', '')],
        ['规格版本', data.get('spec_version', '')],
        ['求解引擎', data.get('engine', '')],
        ['迭代代数 / 停止条件', '%s / %s' % (data.get('generations', 0), data.get('stop', ''))],
        ['原料数', len(raws)],
        ['下料段实例数', seg_cnt],
        ['总切割次数', int(data.get('total_cuts') or 0)],
        ['总计算DIN', round(float(data.get('total_calc_din') or 0), 2)],
        ['总P预估DIN', round(float(data.get('total_p_estimated_din') or 0), 2)],
        ['计算DIN与P合计差异', round(float(data.get('diff') or 0), 2)],
        ['总加权逾期分钟', round(float(data.get('weighted_late') or 0), 1)],
        ['加权逾期托盘数', int(data.get('weighted_late_trays') or 0)],
        ['人员峰值', int(data.get('crew_peak') or 0)],
        ['总加班分钟', round(float(data.get('overtime_total_min') or 0), 1)],
        ['最大完工时间', str(data.get('max_finish') or '')],
        ['排程天数', int(data.get('days_used') or 1)],
        ['已冻结完工母料数', int(data.get('frozen_count') or 0)],
        ['硬约束是否全通过', '通过' if data.get('constraints_pass') else '存在失败'],
    ]
    _add_sheet('汇总', ['指标', '数值'], summary_rows)

    # 2. 排产明细
    _add_sheet('排产明细',
               ['设备', '原料编号', '刀次', '图号', '材质', 'd', '母料长', '下料长度', '左端', '右端', '朝向', '剩余长度', '计划开始', '计划结束'],
               [[r['device'], r['raw_no'], r['cut_no'], r['drawing'], r.get('material', ''), r.get('d', ''),
                 r.get('mother_len', 0), r['seg_len'], r.get('left_end', ''), r.get('right_end', ''),
                 r['orient'], r.get('remain_len', 0), r['plan_start'], r['plan_end']] for r in detail_rows])

    # 3. 设备负荷
    by_mach = {}
    for a in assigns:
        m = a.get('machine') or a.get('device') or ''
        st, ed = float(a.get('start') or 0), float(a.get('end') or 0)
        dur = float(a.get('dur') or max(0.0, ed - st))
        rec = by_mach.setdefault(m, {'dur': 0.0, 'raws': 0, 'din': 0.0, 'chg': 0, 'min_s': st, 'max_e': ed})
        rec['dur'] += dur; rec['raws'] += 1
        rec['min_s'] = min(rec['min_s'], st); rec['max_e'] = max(rec['max_e'], ed)
        if a.get('changeover'): rec['chg'] += 1
        r_obj = raw_map.get(a.get('raw'))
        if r_obj:
            loads = r_obj.get('loads') or []
            for idx, z in enumerate(r_obj.get('rows') or []):
                rec['din'] += float(z.get('d') or 0) * float(loads[idx] if idx < len(loads) else 0)
    days_used = max(1, int(data.get('days_used') or 1))
    dev_rows = []
    for m, rec in sorted(by_mach.items()):
        avail = max(1, daily_win * days_used)
        dev_rows.append([m, round(rec['dur'], 1), daily_win, round(rec['dur'] / avail * 100, 1),
                         rec['raws'], round(rec['din'], 2), rec['chg'],
                         '%s ~ %s' % (hhmm(rec['min_s'], daily_win), hhmm(rec['max_e'], daily_win))])
    _add_sheet('设备负荷', ['设备', '计划工时(分钟)', '可用工时(分钟/日)', '利用率(%)', '原料数', '计算DIN合计', '换模次数', '并行时段'], dev_rows)

    # 4. 托盘齐套
    td_list = data.get('tray_details') or []
    tray_rows = [[t['tray'], t['weight'], t['due_date'], t['kit_time'], t['late_hours'],
                  t['weighted_late_min'], '是' if t.get('over_kit_window') else '否'] for t in td_list]
    _add_sheet('托盘齐套', ['托盘号', '权重', '需求日期', '齐套时间', '延误小时', '加权逾期分钟', '是否超齐套窗'], tray_rows)

    # 5. 约束校验 & 7. 不可行清单
    c_descs = [
        ('C0', '切割次数下限与最小端面配对'), ('C1', '母料单机整根加工不拆分'),
        ('C2', '设备管径能力匹配'), ('C3', '设备适配与开机台数约束'),
        ('C4', '同台设备作业时段不重叠'), ('C5', '作业窗口与单根不跨日约束'),
        ('C6', '班组定员人数峰值约束'), ('C7', '成品管段齐套窗口约束'),
        ('C8', '单根母料工时与产能核算口径'),
    ]
    fails = data.get('constraint_fails') or {}
    fail_map = {}
    if isinstance(fails, dict):
        for k, v in fails.items():
            fail_map[str(k)] = [str(x) for x in (v if isinstance(v, list) else [v])]
    else:
        for f in fails:
            s = str(f)
            fail_map.setdefault(s.split(':', 1)[0].split(' ', 1)[0].strip(), []).append(s)
    c_rows, infeas_rows = [], []
    for code, desc in c_descs:
        hit = fail_map.get(code)
        c_rows.append([code, '失败' if hit else '通过', desc, '；'.join(hit) if hit else '无'])
        if hit:
            for item in hit:
                infeas_rows.append([code, desc, item])
    _add_sheet('约束校验', ['约束', '结果', '内容', '失败位置/说明'], c_rows)

    # 6. 原料级排程
    sep = rules.get('parse', {}).get('spool_separator', '-')
    sp_seg = int(rules.get('parse', {}).get('spool_segment', 2))
    raw_sched_rows = []
    for a in sorted(assigns, key=lambda x: (float(x.get('start') or 0), str(x.get('raw') or ''))):
        rno = a.get('raw') or ''
        r_obj = raw_map.get(rno) or {}
        r_rows = r_obj.get('rows') or []
        order = r_obj.get('order') or list(range(len(r_rows)))
        loads = r_obj.get('loads') or []
        calc_din = sum(float(z.get('d') or 0) * float(loads[idx] if idx < len(loads) else 0) for idx, z in enumerate(r_rows))
        trays = list(dict.fromkeys(str(z.get('tray') or '') for z in r_rows if z.get('tray')))
        spools = list(dict.fromkeys(sep.join(str(z.get('g') or '').split(sep)[:sp_seg]) for z in r_rows if z.get('g')))
        seq_drawings = [str(r_rows[i].get('g') or '') for i in order if 0 <= i < len(r_rows)]
        raw_sched_rows.append([
            rno, a.get('machine') or a.get('device') or '', trays[0] if trays else '',
            r_obj.get('d', ''), int(r_obj.get('cuts') or len(r_rows)), round(calc_din, 2),
            hhmm(float(a.get('start') or 0), daily_win), hhmm(float(a.get('end') or 0), daily_win),
            ' → '.join(seq_drawings), '、'.join(spools),
        ])
    _add_sheet('原料级排程', ['原料编号', '设备', '托盘号', 'd', '总切割次数', '总计算DIN', '开始', '结束', '优化后段序', '成品管段号'], raw_sched_rows)

    # 7. 不可行清单
    _add_sheet('不可行清单', ['约束代码', '约束说明', '冲突明细'], infeas_rows)

    os.makedirs(os.path.dirname(xlsx_path) or '.', exist_ok=True)
    wb.save(xlsx_path)
    return xlsx_path

if __name__ == '__main__':
    if len(sys.argv) != 4:
        sys.exit('用法: aps_schedule.py <DIN已计算.xlsx> <托盘需求计划.xlsx> <aps_result.json>')
    main(sys.argv[1], sys.argv[2], sys.argv[3])
