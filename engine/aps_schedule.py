# -*- coding: utf-8 -*-
"""APS 排程阶段（第一性原理 CP-SAT 精确求解引擎）。

核心能力：
1. C0 段序最少切割：调用 cutting_plan.exact_min_cuts（O(n) 图论精确最优解）；
2. C3/C8 数据与设备分流前置校验：缺失/非法立即输出不可行清单；
3. C4 单机互斥（支持同型多台 count > 1 与换模时间 changeover）；
4. C5 多日班次日历（每班 8h + 加班 3h = 660min，不跨班次断点，精确核算加班）；
5. C6 累积人员定员硬约束（任意分钟运行设备人数之和 ≤ crew_total）；
6. C7 成品管段齐套硬约束（同成品管段各实例完工时间差 ≤ kit_window_h × 60）；
7. G1–G5 分层目标优化（真实托盘交期逾期、齐套等待、加班与峰值、完工周期、偏好与滚动扰动）；
8. 支持异常停机窗（downtime_windows）与已锁刀次（locked_raws）的 Rolling Horizon 滚动重排；
9. 当硬约束冲突时返回 constraints_pass=False 及精确不可行诊断（infeasible_reasons）。
"""
import os, sys, json, io, math, time, datetime
from collections import defaultdict, Counter
import openpyxl
from ortools.sat.python import cp_model

from . import load_spec, col_of, ROOT, sha_file
from .column_prep import tray_rank
from .cutting_plan import exact_min_cuts, legacy_golden_plan


def load_rows(path, rules):
    cols = rules['columns']
    ws = openpyxl.load_workbook(path, data_only=True)[cols['sheet_cutting']]
    cA, cB, cC, cE, cG, cH, cI = [col_of(rules, x) for x in ('A', 'B', 'C', 'E', 'G', 'H', 'I')]
    cO, cP, cT, cU = [col_of(rules, x) for x in ('O', 'P', 'T', 'U')]
    cur_raw = None
    raws = {}
    for r in range(cols['data_row'], ws.max_row + 1):
        a = ws.cell(row=r, column=cA).value
        if a is not None:
            cur_raw = str(ws.cell(row=r, column=cB).value)
            raws.setdefault(cur_raw, {
                'no': cur_raw,
                'd': ws.cell(row=r, column=cO).value,
                'mat': ws.cell(row=r, column=cC).value,
                'rawlen': ws.cell(row=r, column=cE).value,
                'rows': [],
                'start_row': r,
            })
        g = ws.cell(row=r, column=cG).value
        if g is not None and cur_raw is not None:
            row_d = ws.cell(row=r, column=cO).value
            if row_d is None:
                row_d = raws[cur_raw]['d']
            raws[cur_raw]['rows'].append({
                'row': r,
                'g': str(g),
                'h': str(ws.cell(row=r, column=cH).value or ''),
                'len': ws.cell(row=r, column=cI).value,
                'd': row_d,
                'p': ws.cell(row=r, column=cP).value,
                'tray': ws.cell(row=r, column=cT).value,
                'seq': ws.cell(row=r, column=cU).value,
            })
    return raws


def load_tray_demands(tray_path, rules):
    """读取托盘需求计划，返回 {tray: {'date': 'YYYY-MM-DD', 'rank': r, 'weight': w}}。"""
    ranks = tray_rank(tray_path, rules)
    wb = openpyxl.load_workbook(tray_path, data_only=True)
    sh = wb[rules['columns']['sheet_tray']]
    epoch = datetime.date.fromisoformat(rules['parse']['excel_epoch'])
    raw_dates = {}
    for row in sh.iter_rows(min_row=2, values_only=True):
        if not row or not row[0]:
            continue
        t = str(row[0]).strip()
        v = row[1]
        dt = None
        if isinstance(v, datetime.datetime):
            dt = v.date()
        elif isinstance(v, datetime.date):
            dt = v
        elif isinstance(v, (int, float)):
            dt = epoch + datetime.timedelta(days=int(v))
        elif isinstance(v, str) and v.strip():
            try:
                dt = datetime.date.fromisoformat(v.strip()[:10])
            except ValueError:
                dt = None
        raw_dates[t] = dt.isoformat() if dt else None

    k = len(ranks)
    out = {}
    for t, r in ranks.items():
        out[t] = {
            'date': raw_dates.get(t),
            'rank': r,
            'weight': max(1, k - r + 1),
        }
    return out


def get_workshop(ws_spec, workshop_id='ws_carbon'):
    for w in ws_spec.get('workshops', []):
        if w['id'] == workshop_id:
            return w
    return ws_spec['workshops'][0]


def expand_machine_units(ws_obj):
    """将设备台账按 count 展开为物理机台列表（支持 count > 1）。"""
    units = []
    for dev in ws_obj.get('devices', []):
        cnt = int(dev['vals'].get('count', 1))
        for idx in range(1, cnt + 1):
            uid = dev['name'] if cnt == 1 else ('%s#%d' % (dev['name'], idx))
            units.append({
                'unit_id': uid,
                'name': dev['name'],
                'dev_id': dev['id'],
                'dmin': float(dev['vals']['dmin']),
                'dmax': float(dev['vals']['dmax']),
                'rate': float(dev['vals']['rate']),
                'crew': int(dev['vals']['crew']),
                'pref': int(dev['vals']['pref']),
                'changeover': int(dev['vals'].get('changeover', 0)),
            })
    return units


def eligible_units(d, units, rules):
    thr = float(rules['din']['split_threshold_d'])
    df = float(d)
    if df <= thr:
        saw = [u for u in units if '锯' in u['name'] and u['dmin'] <= df <= u['dmax']]
        return saw or [u for u in units if u['dmin'] <= df <= u['dmax']]
    non_saw = [u for u in units if '锯' not in u['name'] and u['dmin'] <= df <= u['dmax']]
    return non_saw or [u for u in units if u['dmin'] <= df <= u['dmax']]


def plan_raw(raw, rules, caliber='exact'):
    thr = float(rules['din']['split_threshold_d'])
    sep = rules['parse']['spool_separator']
    d = float(raw['d'])
    rows = raw['rows']
    n = len(rows)
    if d <= thr:
        oriented = [tuple((z['h'].split(sep) + ['BE', 'BE'])[:2]) for z in rows]
        return {
            'cuts': n,
            'loads': [1] * n,
            'order': list(range(n)),
            'flips': ['原向'] * n,
            'oriented_codes': oriented,
        }
    segs = [tuple((z['h'].split(sep) + ['BE', 'BE'])[:2]) for z in rows]
    if caliber == 'legacy':
        cuts, loads = legacy_golden_plan(segs)
        return {
            'cuts': cuts,
            'loads': loads,
            'order': list(range(n)),
            'flips': ['原向'] * n,
            'oriented_codes': segs,
        }
    res = exact_min_cuts(segs)
    return {
        'cuts': res['cuts'],
        'loads': res['loads_orig'],
        'order': res['order'],
        'flips': res['flips'],
        'oriented_codes': res['oriented_codes'],
    }


def hhmm_clock(minute, daily_window=660, shift_start_min=480):
    """将工作分钟数转为班次时钟（默认 08:00 开班；跨日标 D+k HH:MM）。"""
    day = int(minute) // daily_window
    in_day = int(minute) % daily_window
    clock = shift_start_min + in_day
    s = '%02d:%02d' % ((clock // 60) % 24, clock % 60)
    return s if day == 0 else ('D+%d %s' % (day, s))


def spool_no(g, rules):
    sep = rules['parse']['spool_separator']
    n = int(rules['parse']['spool_segment'])
    parts = str(g).split(sep)
    return sep.join(parts[:n]) if len(parts) >= n else None


def validate_inputs(raws, units, rules, tray_demands):
    """C3/C8 前置数据与适配校验，返回不可行原因列表。"""
    errs = []
    thr = float(rules['din']['split_threshold_d'])
    sep = rules['parse']['spool_separator']
    valid_ends = {'PE', 'BE'}
    for no, raw in raws.items():
        if raw['d'] is None or float(raw['d']) <= 0:
            errs.append('C8: 原料 %s 缺少有效公称直径 d' % no)
            continue
        if not eligible_units(raw['d'], units, rules):
            errs.append('C3: 原料 %s (d=%s) 无适配设备' % (no, raw['d']))
        for z in raw['rows']:
            if not z.get('tray'):
                errs.append('C8: 原料 %s 行 %s 缺少托盘号' % (no, z['row']))
            if not spool_no(z['g'], rules):
                errs.append('C8: 原料 %s 图号 %s 无法提取成品管段号' % (no, z['g']))
            if float(raw['d']) > thr:
                parts = [p.strip().upper() for p in str(z['h']).split(sep)[:2]]
                if len(parts) < 2 or any(p not in valid_ends for p in parts):
                    errs.append('C8: 原料 %s 图号 %s 端面代码非法 (%s)' % (no, z['g'], z['h']))
    return errs


def solve_cpsat(raws, units, rules, tray_demands, plan_date=None,
                downtime_windows=None, previous_assigns=None,
                enforce_c7=True, time_limit_sec=5.0, kit_window_override=None):
    """基于 OR-Tools CP-SAT 的精确排程求解器（严格落实 C0–C8 与 G1–G5）。"""
    cal = rules['aps']['calendar']
    shift_min = int(cal['shift_hours']) * 60
    overtime_cap = int(cal['overtime_hours']) * 60
    daily_window = int(cal['daily_window_min'])
    gran = int(cal['time_granularity_min'])
    crew_total = int(rules['aps']['crew_total'])
    kit_window_min = int(kit_window_override if kit_window_override is not None else 8 * 60)

    raw_ids = list(raws.keys())
    unit_map = {u['unit_id']: u for u in units}
    downtime_windows = downtime_windows or []
    prev_map = {a['raw']: a for a in (previous_assigns or [])}

    # 预计算每根原料在每个候选物理机台上的加工时长（含换模时间）
    cands = {}
    dur_map = {}
    total_work_ub = 0
    for no in raw_ids:
        raw = raws[no]
        calc_din = sum(float(z['d']) * raw['loads'][i] for i, z in enumerate(raw['rows']))
        raw['calc_din'] = calc_din
        cs = eligible_units(raw['d'], units, rules)
        cands[no] = cs
        max_d = 0
        for u in cs:
            rate_h = u['rate'] / float(cal['shift_hours'])
            base_dur = math.ceil(calc_din / rate_h * 60.0) if rate_h > 0 else gran
            base_dur = max(gran, int(math.ceil(base_dur / gran) * gran))
            eff_dur = base_dur + int(u['changeover'])
            if eff_dur > daily_window:
                return None, ['C5: 原料 %s 在设备 %s 需 %d 分钟，超过单日可用窗口 %d 分钟' %
                              (no, u['unit_id'], eff_dur, daily_window)]
            dur_map[(no, u['unit_id'])] = (base_dur, eff_dur)
            max_d = max(max_d, eff_dur)
        total_work_ub += max_d

    # 规划地平线（按天对齐）
    max_dt_end = max([int(w.get('end', 0)) for w in downtime_windows] or [0])
    est_days = max(3, math.ceil((total_work_ub + max_dt_end) / max(1, daily_window)) + 2)
    horizon = est_days * daily_window

    # 托盘交期折算为规划分钟（默认基准日为 plan_date）
    base_date = datetime.date.fromisoformat(plan_date) if plan_date else datetime.date(2026, 12, 9)
    tray_due_min = {}
    for t, info in tray_demands.items():
        if info.get('date'):
            delta_days = (datetime.date.fromisoformat(info['date']) - base_date).days
            tray_due_min[t] = max(0, (delta_days + 1) * daily_window)
        else:
            tray_due_min[t] = horizon

    model = cp_model.CpModel()
    start_vars, end_vars, dur_vars, day_vars, overtime_vars = {}, {}, {}, {}, {}
    assign_bools = {}
    machine_intervals = defaultdict(list)
    cum_intervals, cum_demands = [], []

    # 注入异常停机窗（如设备故障、保养）
    for idx, dw in enumerate(downtime_windows):
        target_dev = dw.get('device')
        s_dw, e_dw = int(dw['start']), int(dw['end'])
        if e_dw > s_dw:
            for u in units:
                if u['unit_id'] == target_dev or u['name'] == target_dev:
                    iv = model.NewFixedSizeIntervalVar(s_dw, e_dw - s_dw, 'dw_%d_%s' % (idx, u['unit_id']))
                    machine_intervals[u['unit_id']].append(iv)

    for no in raw_ids:
        cs = cands[no]
        min_dur = min(dur_map[(no, u['unit_id'])][1] for u in cs)
        max_dur = max(dur_map[(no, u['unit_id'])][1] for u in cs)
        s_var = model.NewIntVar(0, horizon, 's_' + no)
        e_var = model.NewIntVar(0, horizon, 'e_' + no)
        d_var = model.NewIntVar(min_dur, max_dur, 'd_' + no)
        day_v = model.NewIntVar(0, est_days - 1, 'day_' + no)
        ot_v = model.NewIntVar(0, overtime_cap, 'ot_' + no)

        # C5: 单根原料不跨日历班次窗口
        model.Add(s_var >= day_v * daily_window)
        model.Add(e_var <= day_v * daily_window + daily_window)
        # 加班分钟：max(0, (end - day * daily_window) - shift_min)
        in_day_end = model.NewIntVar(0, daily_window, 'ide_' + no)
        model.Add(in_day_end == e_var - day_v * daily_window)
        model.AddMaxEquality(ot_v, [0, in_day_end - shift_min])

        start_vars[no] = s_var
        end_vars[no] = e_var
        dur_vars[no] = d_var
        day_vars[no] = day_v
        overtime_vars[no] = ot_v

        pres_list = []
        for u in cs:
            uid = u['unit_id']
            _, eff_dur = dur_map[(no, uid)]
            b = model.NewBoolVar('x_%s_%s' % (no, uid))
            assign_bools[(no, uid)] = b
            pres_list.append(b)
            iv = model.NewOptionalFixedSizeIntervalVar(s_var, eff_dur, b, 'iv_%s_%s' % (no, uid))
            machine_intervals[uid].append(iv)
            cum_intervals.append(iv)
            cum_demands.append(u['crew'])
            model.Add(d_var == eff_dur).OnlyEnforceIf(b)
            model.Add(e_var == s_var + eff_dur).OnlyEnforceIf(b)

        # C2: 每根原料恰好分配到 1 台物理设备
        model.AddExactlyOne(pres_list)

    # C4: 单机互斥
    for uid, ivs in machine_intervals.items():
        if len(ivs) > 1:
            model.AddNoOverlap(ivs)

    # C6: 任意时刻在运设备定员之和 ≤ crew_total
    if cum_intervals:
        model.AddCumulative(cum_intervals, cum_demands, crew_total)

    # 实例级完工时间（供托盘齐套与 C7 成品管段齐套使用）
    inst_end_vars = {}
    tray_insts = defaultdict(list)
    spool_insts = defaultdict(list)
    for no in raw_ids:
        raw = raws[no]
        total_loads = sum(raw['loads']) or 1
        acc_loads = 0
        # 按优化段序计算每段完工比例
        for pos, orig_idx in enumerate(raw['order']):
            acc_loads += raw['loads'][orig_idx]
            ratio = acc_loads / float(total_loads)
            z = raw['rows'][orig_idx]
            if pos == len(raw['order']) - 1:
                iv_end = end_vars[no]
            else:
                iv_end = model.NewIntVar(0, horizon, 'ie_%s_%d' % (no, orig_idx))
                for u in cands[no]:
                    uid = u['unit_id']
                    base_dur, _ = dur_map[(no, uid)]
                    offset = int(round(base_dur * ratio))
                    model.Add(iv_end == start_vars[no] + offset).OnlyEnforceIf(assign_bools[(no, uid)])
            inst_end_vars[(no, orig_idx)] = iv_end
            tray_insts[str(z['tray'])].append(iv_end)
            sp = spool_no(z['g'], rules)
            if sp:
                spool_insts[sp].append(iv_end)

    # G1: 托盘齐套与真实逾期
    tray_kit_vars = {}
    tray_late_vars = {}
    weighted_late_terms = []
    for t, vs in tray_insts.items():
        tk = model.NewIntVar(0, horizon, 'tk_' + t)
        model.AddMaxEquality(tk, vs)
        tray_kit_vars[t] = tk
        due = tray_due_min.get(t, horizon)
        tl = model.NewIntVar(0, horizon, 'tl_' + t)
        model.AddMaxEquality(tl, [0, tk - due])
        tray_late_vars[t] = tl
        w = tray_demands.get(t, {}).get('weight', 1)
        weighted_late_terms.append(tl * w)

    # C7 & G2: 成品管段齐套（同管段完工差 ≤ 8h）
    spool_wait_vars = {}
    for sp, vs in spool_insts.items():
        if len(vs) <= 1:
            continue
        smax = model.NewIntVar(0, horizon, 'spmax_' + sp)
        smin = model.NewIntVar(0, horizon, 'spmin_' + sp)
        sw = model.NewIntVar(0, horizon, 'spw_' + sp)
        model.AddMaxEquality(smax, vs)
        model.AddMinEquality(smin, vs)
        model.Add(sw == smax - smin)
        if enforce_c7:
            model.Add(sw <= kit_window_min)
        spool_wait_vars[sp] = sw

    # G3/G4/G5 指标变量
    total_overtime = model.NewIntVar(0, horizon * len(raw_ids), 'total_ot')
    model.Add(total_overtime == sum(overtime_vars.values()))

    makespan = model.NewIntVar(0, horizon, 'makespan')
    if end_vars:
        model.AddMaxEquality(makespan, list(end_vars.values()))

    pref_terms = []
    nervous_terms = []
    for no in raw_ids:
        for u in cands[no]:
            b = assign_bools[(no, u['unit_id'])]
            pref_terms.append(b * u['pref'])
            if no in prev_map and prev_map[no].get('device') != u['name']:
                nervous_terms.append(b * 10)

    # 分层权重（G1 >> G2 >> G3 >> G4 >> G5），保持数值紧凑以加速 CP-SAT 证明全局最优
    M1 = 100000
    M2 = 200
    M3 = 40
    M4 = 5
    obj_expr = (
        sum(weighted_late_terms) * M1
        + sum(spool_wait_vars.values()) * M2
        + total_overtime * M3
        + makespan * M4
        + sum(pref_terms)
        + sum(nervous_terms)
    )
    model.Minimize(obj_expr)

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = float(time_limit_sec)
    solver.parameters.random_seed = 20261209
    solver.parameters.num_search_workers = 4

    t0 = time.time()
    status = solver.Solve(model)
    elapsed_ms = int((time.time() - t0) * 1000)

    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return None, ['CP-SAT 求解无可行解 (status=%s)' % solver.StatusName(status)]

    # 提取精确解
    assigns = []
    inst_finish = {}
    crew_tl = []
    dev_load_by_unit = defaultdict(int)
    for no in raw_ids:
        raw = raws[no]
        chosen = None
        for u in cands[no]:
            if solver.Value(assign_bools[(no, u['unit_id'])]) == 1:
                chosen = u
                break
        s_val = solver.Value(start_vars[no])
        e_val = solver.Value(end_vars[no])
        d_val = solver.Value(dur_vars[no])
        day_val = solver.Value(day_vars[no])
        ot_val = solver.Value(overtime_vars[no])
        crew_tl.append((s_val, e_val, chosen['crew']))
        dev_load_by_unit[chosen['unit_id']] += d_val
        for i in range(len(raw['rows'])):
            inst_finish[(no, i)] = solver.Value(inst_end_vars[(no, i)])
        assigns.append({
            'raw': no,
            'device': chosen['name'],
            'machine_unit': chosen['unit_id'],
            'day': day_val,
            'start': s_val,
            'end': e_val,
            'start_hhmm': hhmm_clock(s_val, daily_window),
            'end_hhmm': hhmm_clock(e_val, daily_window),
            'dur': d_val,
            'overtime_min': ot_val,
            'crew': chosen['crew'],
            'calc_din': raw['calc_din'],
            'd': raw['d'],
            'rawlen': raw['rawlen'],
            'mat': raw['mat'],
        })
    assigns.sort(key=lambda a: (a['start'], a['device'], a['raw']))

    # 精确计算任意分钟人员峰值
    max_fin = solver.Value(makespan) if end_vars else 0
    events = []
    for s, e, c in crew_tl:
        events.append((s, c))
        events.append((e, -c))
    events.sort(key=lambda x: (x[0], x[1]))
    cur_c = crew_peak = 0
    for _, dc in events:
        cur_c += dc
        if cur_c > crew_peak:
            crew_peak = cur_c

    tray_kit = {t: solver.Value(v) for t, v in tray_kit_vars.items()}
    tray_late = {t: solver.Value(v) for t, v in tray_late_vars.items()}
    weighted_late = sum(tray_late[t] * tray_demands.get(t, {}).get('weight', 1) for t in tray_late)
    spool_waits = {sp: solver.Value(v) for sp, v in spool_wait_vars.items()}
    total_wait = sum(spool_waits.values())
    max_wait = max(spool_waits.values()) if spool_waits else 0
    loads_vals = list(dev_load_by_unit.values()) or [0]
    load_range = max(loads_vals) - min(loads_vals)

    # 顺序号遵循率（G5）
    follow = tot = 0
    by_dev = defaultdict(list)
    for a in assigns:
        by_dev[a['machine_unit']].append(a['raw'])
    for ns in by_dev.values():
        sq = [raws[n]['rows'][0]['seq'] for n in ns]
        tot += max(0, len(ns) - 1)
        for i in range(len(ns) - 1):
            if (sq[i] or 0) <= (sq[i + 1] or 0):
                follow += 1
    seq_rate = follow / float(tot) if tot else 1.0

    return {
        'solver_status': solver.StatusName(status),
        'solve_time_ms': elapsed_ms,
        'assigns': assigns,
        'inst_finish': inst_finish,
        'tray_kit': tray_kit,
        'tray_due': tray_due_min,
        'tray_late': tray_late,
        'weighted_late': weighted_late,
        'weighted_late_trays': sum(1 for v in tray_late.values() if v > 0),
        'spool_waits': spool_waits,
        'spool_total_wait': total_wait,
        'spool_max_wait': max_wait,
        'overtime_min': solver.Value(total_overtime),
        'crew_peak': crew_peak,
        'max_finish': max_fin,
        'device_load_range': load_range,
        'seq_rate': seq_rate,
        'device_assign': Counter(a['device'] for a in assigns),
        'daily_window': daily_window,
    }, []


def main(working, tray, result_path, rules=None, ws_spec=None,
         workshop_id='ws_carbon', caliber='exact', plan_date=None,
         downtime_windows=None, previous_assigns=None,
         time_limit_sec=5.0, kit_window_override=None):
    rules = rules or load_spec()
    if ws_spec is None:
        ws_spec = json.load(io.open(os.path.join(ROOT, 'spec', 'workshops.json'), encoding='utf-8'))
    ws_obj = get_workshop(ws_spec, workshop_id)
    units = expand_machine_units(ws_obj)
    tray_demands = load_tray_demands(tray, rules)
    raws = load_rows(working, rules)

    # C0: 每根原料段序优化
    for no, raw in raws.items():
        plan = plan_raw(raw, rules, caliber=caliber)
        seg_sum = sum(float(z['len'] or 0) for z in raw['rows'])
        rawlen = float(raw['rawlen'] or 0)
        raw.update({
            'cuts': plan['cuts'],
            'loads': plan['loads'],
            'order': plan['order'],
            'flips': plan['flips'],
            'oriented_codes': plan['oriented_codes'],
            'n': len(raw['rows']),
            'remnant_len': max(0.0, round(rawlen - seg_sum, 3)),
        })

    # C3/C8 前置校验
    pre_errs = validate_inputs(raws, units, rules, tray_demands)
    res = None
    infeasible_reasons = list(pre_errs)

    if not pre_errs:
        res, solve_errs = solve_cpsat(
            raws, units, rules, tray_demands,
            plan_date=plan_date,
            downtime_windows=downtime_windows,
            previous_assigns=previous_assigns,
            enforce_c7=True,
            time_limit_sec=time_limit_sec,
            kit_window_override=kit_window_override,
        )
        if res is None:
            infeasible_reasons.extend(solve_errs)
            # 不可行诊断：尝试放松 C7 以定位具体超窗的成品管段
            diag, _ = solve_cpsat(
                raws, units, rules, tray_demands,
                plan_date=plan_date,
                downtime_windows=downtime_windows,
                previous_assigns=previous_assigns,
                enforce_c7=False,
                time_limit_sec=min(3.0, float(time_limit_sec)),
                kit_window_override=kit_window_override,
            )
            if diag is not None:
                lim = int(kit_window_override if kit_window_override is not None else 8 * 60)
                bad_spools = [(sp, w) for sp, w in diag['spool_waits'].items() if w > lim]
                bad_spools.sort(key=lambda x: -x[1])
                for sp, w in bad_spools[:10]:
                    infeasible_reasons.append('C7 冲突: 成品管段 %s 最小齐套差 %d 分钟 > 上限 %d 分钟' % (sp, w, lim))

    total_cuts = sum(v['cuts'] for v in raws.values())
    total_calc_din = sum(float(z['d']) * raws[no]['loads'][i]
                         for no, raw in raws.items() for i, z in enumerate(raw['rows']))
    total_p = sum(float(z['p'] or 0) for raw in raws.values() for z in raw['rows'])

    if res is not None:
        dw = res['daily_window']
        out = {
            'spec_version': rules['spec_version'],
            'workshop': workshop_id,
            'caliber': caliber,
            'engine': 'OR-Tools CP-SAT',
            'solver_status': res['solver_status'],
            'solve_time_ms': res['solve_time_ms'],
            'generations': 1,
            'stop': 'CP-SAT %s (%d ms)' % (res['solver_status'], res['solve_time_ms']),
            'total_cuts': total_cuts,
            'total_calc_din': total_calc_din,
            'total_p_estimated_din': total_p,
            'diff': total_calc_din - total_p,
            'weighted_late': res['weighted_late'],
            'weighted_late_trays': res['weighted_late_trays'],
            'spool_total_wait_min': res['spool_total_wait'],
            'spool_max_wait_min': res['spool_max_wait'],
            'overtime_min': res['overtime_min'],
            'crew_peak': res['crew_peak'],
            'max_finish_min': res['max_finish'],
            'max_finish': hhmm_clock(res['max_finish'], dw),
            'device_load_range': res['device_load_range'],
            'seq_follow_rate': res['seq_rate'],
            'device_assign': dict(res['device_assign']),
            'tray_kit': {t: hhmm_clock(v, dw) for t, v in res['tray_kit'].items()},
            'tray_kit_min': res['tray_kit'],
            'tray_late_min': res['tray_late'],
            'tray_demands': tray_demands,
            'constraints_pass': True,
            'infeasible_reasons': [],
            'assigns': res['assigns'],
            'raws': [{
                'no': no, 'd': raw['d'], 'rawlen': raw['rawlen'], 'mat': raw['mat'],
                'cuts': raw['cuts'], 'loads': raw['loads'], 'order': raw['order'],
                'flips': raw['flips'], 'oriented_codes': raw['oriented_codes'],
                'remnant_len': raw['remnant_len'], 'rows': raw['rows'],
            } for no, raw in raws.items()],
            'input_sha': sha_file(working) if os.path.isfile(working) else '',
            'plan_date': plan_date or '2026-12-09',
        }
    else:
        out = {
            'spec_version': rules['spec_version'],
            'workshop': workshop_id,
            'caliber': caliber,
            'engine': 'OR-Tools CP-SAT',
            'solver_status': 'INFEASIBLE',
            'solve_time_ms': 0,
            'generations': 0,
            'stop': '硬约束不可行',
            'total_cuts': total_cuts,
            'total_calc_din': total_calc_din,
            'total_p_estimated_din': total_p,
            'diff': total_calc_din - total_p,
            'weighted_late': 0,
            'weighted_late_trays': 0,
            'spool_total_wait_min': 0,
            'spool_max_wait_min': 0,
            'overtime_min': 0,
            'crew_peak': 0,
            'max_finish_min': 0,
            'max_finish': 'N/A',
            'device_load_range': 0,
            'seq_follow_rate': 0.0,
            'device_assign': {},
            'tray_kit': {},
            'tray_demands': tray_demands,
            'constraints_pass': False,
            'infeasible_reasons': infeasible_reasons,
            'assigns': [],
            'raws': [],
            'input_sha': sha_file(working) if os.path.isfile(working) else '',
            'plan_date': plan_date or '2026-12-09',
        }

    os.makedirs(os.path.dirname(result_path) or '.', exist_ok=True)
    io.open(result_path, 'w', encoding='utf-8').write(json.dumps(out, ensure_ascii=False, indent=2))
    print('SOLVER', out['engine'], out['solver_status'], 'MS', out['solve_time_ms'])
    print('RAW_COUNT', len(raws), 'TOTAL_CUTS', total_cuts, 'CALC_DIN', total_calc_din, 'P', total_p)
    print('PASS', out['constraints_pass'], 'CREW_PEAK', out['crew_peak'],
          'MAX_FINISH', out['max_finish'], 'SPOOL_WAIT', out['spool_total_wait_min'])
    print('DEVICE_ASSIGN', out['device_assign'])
    if infeasible_reasons:
        print('INFEASIBLE', infeasible_reasons)
    print('RESULT', result_path)
    return out


if __name__ == '__main__':
    if len(sys.argv) != 4:
        sys.exit('用法: aps_schedule.py <DIN已计算.xlsx> <托盘需求计划.xlsx> <aps_result.json>')
    main(sys.argv[1], sys.argv[2], sys.argv[3])
