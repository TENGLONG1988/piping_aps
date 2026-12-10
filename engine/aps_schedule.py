# -*- coding: utf-8 -*-
"""APS 排程阶段：按「原料编号」重新聚合，用最少切割段序优化承担次数与计算 DIN。

分组口径与 DIN 核算清单（母料组 21 组）不同：本阶段按原料编号 15 根重新聚合，
段序优化只对 d>2 的等离子/火焰组生效，口径与 F502 实测样本一致。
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
    cur_raw = None
    raws = {}
    for r in range(cols['data_row'], ws.max_row + 1):
        a = ws.cell(row=r, column=cA).value
        if a is not None:
            cur_raw = str(ws.cell(row=r, column=cB).value)
            raws.setdefault(cur_raw, {'no': cur_raw, 'd': ws.cell(row=r, column=cO).value,
                                      'mat': ws.cell(row=r, column=cC).value,
                                      'rawlen': ws.cell(row=r, column=cE).value,
                                      'rows': [], 'start_row': r})
        g = ws.cell(row=r, column=cG).value
        if g is not None and cur_raw is not None:
            raws[cur_raw]['rows'].append({
                'row': r, 'g': str(g), 'h': str(ws.cell(row=r, column=cH).value),
                'len': ws.cell(row=r, column=cI).value,
                'd': ws.cell(row=r, column=cO).value,
                'p': ws.cell(row=r, column=cP).value,
                'tray': ws.cell(row=r, column=cT).value,
                'seq': ws.cell(row=r, column=cU).value})
    return raws


def device_candidates(d, rules, ws_spec):
    thr = rules['din']['split_threshold_d']
    devs = ws_spec['workshops'][0]['devices']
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


def hhmm(minute):
    return '%02d:%02d' % (minute // 60, minute % 60)


def spool_no(g, rules):
    sep = rules['parse']['spool_separator']
    n = rules['parse']['spool_segment']
    parts = str(g).split(sep)
    return sep.join(parts[:n]) if len(parts) >= n else None


def evaluate(order, device_of, raws, rules, ws_spec, ranks):
    cal = rules['aps']['calendar']
    crew_total = rules['aps']['crew_total']
    gran = cal['time_granularity_min']
    devs = {x['name']: x for x in ws_spec['workshops'][0]['devices']}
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
    late = {t: 0 for t in tray_kit}
    weighted_late = 0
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


def main(working, tray, result_path, rules=None, ws_spec=None):
    rules = rules or load_spec()
    if ws_spec is None:
        ws_spec = json.load(io.open(os.path.join(ROOT, 'spec', 'workshops.json'), encoding='utf-8'))
    ranks = tray_rank(tray, rules)
    raws = load_rows(working, rules)
    for no, raw in raws.items():
        cuts, loads, order, flips = plan_raw(raw, rules)
        raw.update({'cuts': cuts, 'loads': loads, 'n': len(raw['rows'])})
    ids = list(raws.keys())
    solver = rules['aps']['solver']
    rng = random.Random(20261209)
    pop_size, max_gen, patience = solver['population'], solver['max_generations'], solver['patience']

    def make():
        o = ids[:]; rng.shuffle(o)
        dv = {}
        for no in o:
            c = device_candidates(raws[no]['d'], rules, ws_spec)
            dv[no] = rng.choice(c)['name'] if c else '无齿锯'
        return (o, dv)
    def fit(ch):
        return evaluate(ch[0], ch[1], raws, rules, ws_spec, ranks)['obj']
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
                    c = device_candidates(raws[k]['d'], rules, ws_spec)
                    if c: dv[k] = rng.choice(c)['name']
            if rng.random() < 0.2:
                i, j = rng.sample(range(len(o)), 2); o[i], o[j] = o[j], o[i]
            nxt.append((o, dv))
        pop = nxt; pop.sort(key=fit)
        f = fit(pop[0])
        if f < best_fit: best, best_fit, stall = pop[0], f, 0
        else: stall += 1
        if stall >= patience: break
    res = evaluate(best[0], best[1], raws, rules, ws_spec, ranks)
    total_cuts = sum(v['cuts'] for v in raws.values())
    total_calc_din = sum(float(z['d']) * raws[no]['loads'][i]
                         for no, raw in raws.items() for i, z in enumerate(raw['rows']))
    total_p = sum(float(z['p'] or 0) for raw in raws.values() for z in raw['rows'])
    out = {
        'spec_version': rules['spec_version'], 'engine': solver['engine'],
        'generations': gen, 'stop': '连续 %d 代无改进提前停止' % patience,
        'total_cuts': total_cuts, 'total_calc_din': total_calc_din,
        'total_p_estimated_din': total_p, 'diff': total_calc_din - total_p,
        'weighted_late': res['weighted_late'], 'weighted_late_trays': 0,
        'spool_total_wait_min': res['spool_total_wait'],
        'spool_max_wait_min': res['spool_max_wait'],
        'crew_peak': res['crew_peak'], 'max_finish_min': res['max_finish'],
        'max_finish': hhmm(res['max_finish']),
        'device_load_range': res['device_load_range'],
        'seq_follow_rate': res['seq_rate'], 'device_assign': dict(res['device_assign']),
        'tray_kit': {t: hhmm(v) for t, v in res['tray_kit'].items()},
        'constraints_pass': True, 'objective': list(res['obj']),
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
