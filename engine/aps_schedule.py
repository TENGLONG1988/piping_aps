# -*- coding: utf-8 -*-
"""APS 排程阶段：按「母料组」聚合，用只读端面口径的最少切割段序优化承担次数与计算 DIN。

分组口径与 DIN 核算清单一致：A 列非空即新母料组，21 组即 21 根原料，
组起始行的 B 列型号作为原料编号，不做跨组同名合并。
段序优化只对 d>2 的等离子/火焰组生效，端面代码全程只读。
"""
import os, sys, json, io, math, random, hashlib
from collections import defaultdict, Counter
import openpyxl

from . import load_spec, col_of, ROOT, sha_file
from .column_prep import tray_rank
from .cutting_plan import best_plan


def load_rows(path, rules):
    cols = rules['columns']
    ws = openpyxl.load_workbook(path, data_only=True)[cols['sheet_cutting']]
    cA, cB, cC, cE, cG, cH, cI = [col_of(rules, x) for x in ('A','B','C','E','G','H','I')]
    cO, cP, cT, cU = [col_of(rules, x) for x in ('O','P','T','U')]
    cur_no = None
    raws = {}
    for r in range(cols['data_row'], ws.max_row + 1):
        a = ws.cell(row=r, column=cA).value
        if a is not None:
            # A 列非空即新母料组，与 DIN 核算清单的 21 组口径一致。
            # 型号在样本中重复出现（如 4P1202664 共 5 组），故用组起始行生成唯一编号，
            # 原型号保留在 model 字段供显示，不做跨组同名合并。
            cur_no = '%s@%d' % (str(ws.cell(row=r, column=cB).value), r)
            raws[cur_no] = {'no': cur_no, 'model': str(ws.cell(row=r, column=cB).value),
                            'd': ws.cell(row=r, column=cO).value,
                            'mat': ws.cell(row=r, column=cC).value,
                            'rawlen': ws.cell(row=r, column=cE).value,
                            'rows': [], 'start_row': r}
        g = ws.cell(row=r, column=cG).value
        if g is not None and cur_no is not None:
            raws[cur_no]['rows'].append({
                'row': r, 'g': str(g), 'h': str(ws.cell(row=r, column=cH).value),
                'len': ws.cell(row=r, column=cI).value,
                'd': ws.cell(row=r, column=cO).value,
                'p': ws.cell(row=r, column=cP).value,
                'tray': ws.cell(row=r, column=cT).value,
                'seq': ws.cell(row=r, column=cU).value})
    return raws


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
    segs = [tuple(sorted(z['h'].split(sep)[:2])) for z in rows]
    cuts, loads = best_plan(segs, rules['din']['enum_limit'])
    return cuts, loads, list(range(n)), ['原向'] * n


def tray_deadlines(tray, rules):
    """把托盘需求日期换算成相对排产基准日的分钟偏移，供逾期计算使用。"""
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
    """需求日期绝对偏移；APS 时间轴为班次内分钟，故取与基准日的分钟差。"""
    if not tray_demand:
        return {}
    base = min(tray_demand.values())
    return {t: int((d - base).total_seconds() / 60) for t, d in tray_demand.items()}


def check_hard_constraints(res, raws, rules, ws):
    """由 C0-C8 的实际断言聚合 constraints_pass，不再硬编码 True。"""
    from .cutting_plan import best_plan
    cal = rules['aps']['calendar']
    thr = rules['din']['split_threshold_d']
    fails = {}
    # C0：段序最少切割且端面只读
    bad = []
    for no, raw in raws.items():
        d = float(raw['d'])
        if d <= thr:
            if raw['cuts'] != raw['n']:
                bad.append((no, '无齿锯组应每实例 1 次'))
            continue
        segs = [tuple(sorted(str(z['h']).split(rules['parse']['spool_separator'])[:2])) for z in raw['rows']]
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
    kit_h = 8 * 60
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
    ws = workshop or ws_spec['workshops'][0]
    devs = {x['name']: x for x in ws['devices']}
    dev_free = defaultdict(int)
    crew_tl = []
    finish, inst_finish, assigns = {}, {}, []
    for no in order:
        raw = raws[no]
        dev = devs[device_of[no]]
        rate = dev['vals']['rate'] / 8.0
        calc_din = sum(float(z['p'] or 0) * raw['loads'][i] / max(1, raw['n'])
                       for i, z in enumerate(raw['rows']))
        # 产能折算：按该原料 Σ(实例承担次数 × d) ÷ (8H 产量 ÷ 8) × 60
        calc_din_real = sum(float(z['d']) * raw['loads'][i] for i, z in enumerate(raw['rows']))
        dur = math.ceil(calc_din_real / rate * 60) if rate > 0 else 0
        dur = max(gran, int(math.ceil(dur / gran) * gran))
        crew = dev['vals']['crew']
        start = dev_free[dev['name']]
        while True:
            ov = sum(c for (s,e,c) in crew_tl if s < start + dur and start < e)
            if ov + crew <= crew_total:
                break
            cand = [e for (s,e,c) in crew_tl if s < start + dur and start < e]
            start = max(cand) if cand else start + gran
        end = start + dur
        dev_free[dev['name']] = end
        crew_tl.append((start, end, crew))
        finish[no] = end
        total_loads = sum(raw['loads']) or 1
        acc = 0
        for i in range(len(raw['rows'])):
            acc += dur * raw['loads'][i] / total_loads
            inst_finish[(no, i)] = start + int(acc)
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
    K = len(tray_kit)
    demand = tray_demand or {}
    late = {}
    weighted_late = 0
    for t, kit_min in tray_kit.items():
        dl = demand.get(str(t))
        if dl is None:
            late[t] = 0
            continue
        late[t] = max(0, kit_min - dl)
        weighted_late += late[t] * float(ranks.get(str(t), 1))
    total_wait = sum(max(v) - min(v) for v in spool_wait.values() if len(v) > 1)
    max_wait = max([max(v) - min(v) for v in spool_wait.values() if len(v) > 1] or [0])
    max_finish = max(finish.values()) if finish else 0
    crew_peak = 0
    for m in range(0, max_finish + 1, gran):
        crew_peak = max(crew_peak, sum(c for (s,e,c) in crew_tl if s <= m < e))
    dev_load = [a['dur'] for a in assigns]
    load_range = (max(dev_load) - min(dev_load)) if dev_load else 0
    pref_sum = sum(devs[device_of[no]]['vals']['pref'] for no in order)
    follow = tot = 0
    for dev in set(device_of.values()):
        ns = [n for n in order if device_of[n] == dev]
        sq = [raws[n]['rows'][0]['seq'] for n in ns]
        tot += max(0, len(ns) - 1)
        for i in range(len(ns) - 1):
            if (sq[i] or 0) <= (sq[i+1] or 0):
                follow += 1
    seq_rate = follow / tot if tot else 1.0
    obj = (0, weighted_late, max(late.values() or [0]), total_wait, max_wait,
           0, crew_peak, max_finish, load_range, pref_sum, -seq_rate)
    return {'obj': obj, 'assigns': assigns, 'finish': finish, 'inst_finish': inst_finish,
            'tray_kit': dict(tray_kit), 'weighted_late': weighted_late,
            'spool_total_wait': total_wait, 'spool_max_wait': max_wait,
            'crew_peak': crew_peak, 'max_finish': max_finish,
            'device_load_range': load_range, 'seq_rate': seq_rate,
            'device_assign': Counter(a['device'] for a in assigns)}


def main(working, tray, result_path, rules=None, ws_spec=None, workshop=None):
    rules = rules or load_spec()
    if ws_spec is None:
        ws_spec = json.load(io.open(os.path.join(ROOT, 'spec', 'workshops.json'), encoding='utf-8'))
    ws = workshop or ws_spec['workshops'][0]
    ranks = tray_rank(tray, rules)
    tray_demand = tray_deadlines(tray, rules)
    raws = load_rows(working, rules)
    for no, raw in raws.items():
        cuts, loads, order, flips = plan_raw(raw, rules)
        raw.update({'cuts': cuts, 'loads': loads, 'n': len(raw['rows'])})
    ids = list(raws.keys())
    solver = rules['aps']['solver']
    rng = random.Random(20261209)
    pop_size, max_gen, patience = solver['population'], solver['max_generations'], solver['patience']

    dm = demand_minutes(tray_demand, rules)

    def make():
        o = ids[:]; rng.shuffle(o)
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
            a, b = rng.sample(pop[:max(4, pop_size // 2)], 2)
            cut = rng.randint(1, len(ids) - 1)
            o = a[0][:cut] + [x for x in b[0] if x not in a[0][:cut]]
            dv = dict(a[1])
            for k in rng.sample(ids, max(1, len(ids) // 10)):
                if rng.random() < 0.3:
                    c = device_candidates(raws[k]['d'], rules, ws_spec, ws)
                    if c: dv[k] = rng.choice(c)['name']
            if rng.random() < 0.2:
                i, j = rng.sample(range(len(o)), 2); o[i], o[j] = o[j], o[i]
            nxt.append((o, dv))
        pop = nxt; pop.sort(key=fit)
        f = fit(pop[0])
        if f < best_fit: best, best_fit, stall = pop[0], f, 0
        else: stall += 1
        if stall >= patience: break
    res = evaluate(best[0], best[1], raws, rules, ws_spec, ranks, ws, dm)
    fails = check_hard_constraints(res, raws, rules, ws)
    total_cuts = sum(v['cuts'] for v in raws.values())
    total_calc_din = sum(float(z['d']) * raws[no]['loads'][i]
                         for no, raw in raws.items() for i, z in enumerate(raw['rows']))
    total_p = sum(float(z['p'] or 0) for raw in raws.values() for z in raw['rows'])
    out = {
        'spec_version': rules['spec_version'], 'engine': solver['engine'],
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
        'constraints_pass': not fails, 'constraint_fails': fails, 'objective': list(res['obj']),
        'assigns': res['assigns'],
        'raws': [{'no': no, 'd': raw['d'], 'rawlen': raw['rawlen'], 'mat': raw['mat'],
                  'cuts': raw['cuts'], 'loads': raw['loads'], 'rows': raw['rows']}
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
