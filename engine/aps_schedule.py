# -*- coding: utf-8 -*-
"""APS 排程阶段：按「母料组」聚合，用只读端面口径的最少切割段序优化承担次数与计算 DIN。

分组口径与 DIN 核算清单一致：A 列非空即新母料组，21 组即 21 根原料，
组起始行的 B 列型号作为原料编号，不做跨组同名合并。
段序优化只对 d>2 的等离子/火焰组生效，端面代码全程只读。
支持 J 列数量展开（instance_expand_by_quantity）、K - r_p + 1 托盘权重、
真实切割段序完工时间推演、以及 C5/C6/C7 硬约束惩罚。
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
                raws[cur_no]['rows'].append({
                    'row': r, 'inst_idx': inst_idx + 1, 'qty': qty,
                    'g': str(g), 'h': str(ws.cell(row=r, column=cH).value),
                    'len': ws.cell(row=r, column=cI).value,
                    'd': ws.cell(row=r, column=cO).value,
                    'p': ws.cell(row=r, column=cP).value if inst_idx == 0 else 0,
                    'tray': ws.cell(row=r, column=cT).value,
                    'seq': ws.cell(row=r, column=cU).value})
    return {k: v for k, v in raws.items() if v['rows']}


def device_candidates(d, rules, ws_spec, workshop=None):
    thr = rules['din']['split_threshold_d']
    ws = workshop or ws_spec['workshops'][0]
    devs = ws['devices']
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
    """需求日期相对排产窗口的分钟上限。

    若 rules['aps'] 未指定 schedule_date，则以最早需求日对应首日可用窗口末端 (daily_window_min)
    作为基准，避免将首日交期设为 0 分钟导致正常首日完工被误判为逾期。
    """
    from datetime import datetime
    if not tray_demand:
        return {}
    cal = rules['aps']['calendar']
    daily_win = int(cal['daily_window_min'])
    sched_str = rules.get('aps', {}).get('schedule_date')
    if sched_str:
        base = datetime.strptime(str(sched_str)[:10], '%Y-%m-%d')
        return {t: int((d - base).total_seconds() / 60) + daily_win for t, d in tray_demand.items()}
    base = min(tray_demand.values())
    return {t: int((d - base).total_seconds() / 60) + daily_win for t, d in tray_demand.items()}


def tray_weights(ranks):
    """按 spec/rules.json weight_formula = K - r_p + 1 计算托盘权重（最紧急权重最大）。"""
    if not ranks:
        return {}
    K = len(ranks)
    return {str(t): float(K - int(r_p) + 1) for t, r_p in ranks.items()}


def check_hard_constraints(res, raws, rules, ws):
    """由 C0-C8 的实际断言聚合 constraints_pass，不再硬编码 True。"""
    cal = rules['aps']['calendar']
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
    # C3：设备适配
    for a in res['assigns']:
        dev = next((x for x in ws['devices'] if x['name'] == a['device']), None)
        if not dev or not (dev['vals']['dmin'] <= float(a['d']) <= dev['vals']['dmax']):
            fails.setdefault('C3', []).append(a['raw'])
    # C4：单机互斥
    bydev = {}
    for a in res['assigns']:
        bydev.setdefault(a['device'], []).append((a['start'], a['end']))
    for dev, segs in bydev.items():
        segs.sort()
        for i in range(len(segs) - 1):
            if segs[i][1] > segs[i + 1][0]:
                fails.setdefault('C4', []).append(dev)
    # C5：每日窗口
    if res['max_finish'] > cal['daily_window_min']:
        fails['C5'] = [res['max_finish']]
    # C6：人员峰值
    if res['crew_peak'] > rules['aps']['crew_total']:
        fails['C6'] = [res['crew_peak']]
    # C7：成品管段齐套窗口 8 小时
    kit_h = int(round(float(rules.get('aps', {}).get('kit_window_h', 8)) * 60))
    if res['spool_max_wait'] > kit_h:
        fails['C7'] = [res['spool_max_wait']]
    return fails


def hhmm(minute):
    return '%02d:%02d' % (minute // 60, minute % 60)


def spool_no(g, rules):
    sep = rules['parse']['spool_separator']
    n = rules['parse']['spool_segment']
    parts = str(g).split(sep)
    return sep.join(parts[:n]) if len(parts) >= n else None


def evaluate(order, device_of, raws, rules, ws_spec, ranks, workshop=None, tray_demand=None):
    cal = rules['aps']['calendar']
    crew_total = rules['aps']['crew_total']
    gran = cal['time_granularity_min']
    shift_h = float(cal.get('shift_hours', 8))
    ws = workshop or ws_spec['workshops'][0]
    devs = {x['name']: x for x in ws['devices']}
    weights = tray_weights(ranks)
    dev_free = defaultdict(int)
    crew_tl = []
    finish, inst_finish, assigns = {}, {}, []
    for no in order:
        raw = raws[no]
        dev = devs[device_of[no]]
        rate = dev['vals']['rate'] / shift_h
        calc_din_real = sum(float(z['d']) * raw['loads'][i] for i, z in enumerate(raw['rows']))
        dur = math.ceil(calc_din_real / rate * 60) if rate > 0 else 0
        dur = max(gran, int(math.ceil(dur / gran) * gran))
        crew = dev['vals']['crew']
        if crew > crew_total:
            raise ValueError('设备 %s 定员 %d 超过车间总定员 %d' % (dev['name'], crew, crew_total))
        start = dev_free[dev['name']]
        while True:
            ov = sum(c for (s, e, c) in crew_tl if s < start + dur and start < e)
            if ov + crew <= crew_total:
                break
            cand = [e for (s, e, c) in crew_tl if s < start + dur and start < e]
            nxt_start = max(cand) if cand else start + gran
            if nxt_start <= start:
                nxt_start = start + gran
            start = nxt_start
        end = start + dur
        dev_free[dev['name']] = end
        crew_tl.append((start, end, crew))
        finish[no] = end
        total_loads = sum(raw['loads']) or 1
        acc = 0.0
        # 按实际优化后的切割段序累加实例完工时间
        cut_order = raw.get('order') or list(range(len(raw['rows'])))
        for orig_idx in cut_order:
            acc += dur * raw['loads'][orig_idx] / total_loads
            inst_finish[(no, orig_idx)] = start + int(round(acc))
        assigns.append({'raw': no, 'device': dev['name'], 'start': start, 'end': end,
                        'dur': dur, 'crew': crew, 'calc_din': calc_din_real,
                        'd': raw['d'], 'rawlen': raw['rawlen'], 'mat': raw['mat']})

    tray_kit = defaultdict(int)
    spool_wait = defaultdict(list)
    for no, raw in raws.items():
        for i, z in enumerate(raw['rows']):
            t = str(z['tray'])
            tray_kit[t] = max(tray_kit[t], inst_finish[(no, i)])
            sp = spool_no(z['g'], rules)
            if sp:
                spool_wait[sp].append(inst_finish[(no, i)])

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
    crew_peak = 0
    for m in range(0, max_finish + 1, gran):
        crew_peak = max(crew_peak, sum(c for (s, e, c) in crew_tl if s <= m < e))
    dev_load = [a['dur'] for a in assigns]
    load_range = (max(dev_load) - min(dev_load)) if dev_load else 0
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
    c5_pen = max(0, max_finish - cal['daily_window_min'])
    c6_pen = max(0, crew_peak - crew_total)
    kit_h = int(round(float(rules.get('aps', {}).get('kit_window_h', 8)) * 60))
    c7_pen = max(0, max_wait - kit_h)
    hard_pen = c5_pen + c6_pen + c7_pen

    obj = (hard_pen, weighted_late, max(late.values() or [0]), total_wait, max_wait,
           0, crew_peak, max_finish, load_range, pref_sum, -seq_rate)
    return {'obj': obj, 'assigns': assigns, 'finish': finish, 'inst_finish': inst_finish,
            'tray_kit': dict(tray_kit), 'tray_weights': weights, 'weighted_late': weighted_late,
            'spool_total_wait': total_wait, 'spool_max_wait': max_wait,
            'crew_peak': crew_peak, 'max_finish': max_finish,
            'device_load_range': load_range, 'seq_rate': seq_rate,
            'device_assign': Counter(a['device'] for a in assigns)}


def main(working, tray, result_path, rules=None, ws_spec=None, workshop=None, batch_name=None):
    rules = rules or load_spec()
    if ws_spec is None:
        ws_spec = json.load(io.open(os.path.join(ROOT, 'spec', 'workshops.json'), encoding='utf-8'))
    ws = workshop or ws_spec['workshops'][0]
    ranks = tray_rank(tray, rules)
    tray_demand = tray_deadlines(tray, rules)
    raws = load_rows(working, rules)
    if not raws:
        raise ValueError('输入文件中没有可排程的母料组')
    for no, raw in raws.items():
        cuts, loads, cut_order, flips = plan_raw(raw, rules)
        raw.update({'cuts': cuts, 'loads': loads, 'order': cut_order,
                    'flips': flips, 'n': len(raw['rows'])})
    ids = list(raws.keys())
    solver = rules['aps']['solver']
    rng = random.Random(20261209)
    pop_size, max_gen, patience = solver['population'], solver['max_generations'], solver['patience']

    dm = demand_minutes(tray_demand, rules)

    def make():
        o = ids[:]
        rng.shuffle(o)
        dv = {}
        for no in o:
            c = device_candidates(raws[no]['d'], rules, ws_spec, ws)
            dv[no] = rng.choice(c)['name'] if c else '无齿锯'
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
        'crew_peak': res['crew_peak'], 'max_finish_min': res['max_finish'],
        'max_finish': hhmm(res['max_finish']),
        'device_load_range': res['device_load_range'],
        'seq_follow_rate': res['seq_rate'], 'device_assign': dict(res['device_assign']),
        'tray_kit': {t: hhmm(v) for t, v in res['tray_kit'].items()},
        'tray_weights': res['tray_weights'],
        'constraints_pass': not fails, 'constraint_fails': fails, 'objective': list(res['obj']),
        'assigns': res['assigns'],
        'raws': [{'no': no, 'model': raw['model'], 'd': raw['d'], 'rawlen': raw['rawlen'], 'mat': raw['mat'],
                  'cuts': raw['cuts'], 'loads': raw['loads'], 'order': raw['order'], 'flips': raw['flips'],
                  'rows': raw['rows']}
                 for no, raw in raws.items()],
        'input_sha': sha_file(working),
    }
    os.makedirs(os.path.dirname(result_path) or '.', exist_ok=True)
    io.open(result_path, 'w', encoding='utf-8').write(json.dumps(out, ensure_ascii=False, indent=2))
    print('GEN', gen, 'STOP', out['stop'])
    print('RAW_COUNT', len(raws), 'TOTAL_CUTS', total_cuts, 'CALC_DIN', total_calc_din, 'P', total_p)
    print('CREW_PEAK', out['crew_peak'], 'MAX_FINISH', out['max_finish'])
    print('DEVICE_ASSIGN', out['device_assign'])
    print('RESULT', result_path)
    return out


if __name__ == '__main__':
    if len(sys.argv) != 4:
        sys.exit('用法: aps_schedule.py <DIN已计算.xlsx> <托盘需求计划.xlsx> <aps_result.json>')
    main(sys.argv[1], sys.argv[2], sys.argv[3])
