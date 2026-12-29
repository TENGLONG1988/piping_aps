# -*- coding: utf-8 -*-
"""余料库闭环 1D-CSP（一维下料）与托盘交期亲和度联合优化引擎（OR-Tools CP-SAT）。

第一性原理目标：
1. 物理守恒：每根母料/余料内所有下料段长度 + 切缝损耗（kerf） ≤ 原料长度；
2. 余料优先回流：优先消化车间余料库（remnants）中的同材质同管径余料，最小化新钢材消耗；
3. 托盘亲和度协同：在不增加新母料消耗的前提下，尽量减少不同交期托盘混套在同一根母料上，
   从源头削减下游 APS 排程中的 Spool/托盘齐套等待时间；
4. 余料集中化：尽量把剩余长度集中在更少、更长的可复用余料（≥ min_reusable_mm）中，避免碎料浪费。
"""
import time
from collections import defaultdict


def _cp_model():
    """延迟导入 OR-Tools：未安装时只在真正调用套料时抛出可执行的友好提示，
    避免 import 本模块（或主站启动）因缺少可选依赖而失败。"""
    try:
        from ortools.sat.python import cp_model
    except ImportError as e:
        raise RuntimeError(
            '余料套料需要 OR-Tools，请先安装: pip install ortools==9.15.6755'
        ) from e
    return cp_model


def _ffd_upper_bound(lengths, stock_len, kerf):
    """First-Fit Decreasing 快速估算所需新母料上限。"""
    bins = []
    for l in sorted(lengths, reverse=True):
        need = l + kerf
        placed = False
        for i in range(len(bins)):
            if bins[i] + need <= stock_len:
                bins[i] += need
                placed = True
                break
        if not placed:
            bins.append(need)
    return max(1, len(bins))


def optimize_group(segments, remnants=None, stock_length_mm=6000, kerf_mm=3,
                   min_reusable_mm=500, tray_mix_penalty=500, time_limit_sec=3.0):
    """对同管径同材质的一组下料段执行余料优先 1D-CSP 联合套料。

    参数:
        segments: [{'id': str, 'len_mm': float, 'tray': str, 'h': str}, ...]
        remnants: [{'id': str, 'len_mm': float}, ...] 可用余料列表
        stock_length_mm: 标准新母料长度（mm），默认 6000
        kerf_mm: 每刀切缝损耗（mm），默认 3
        min_reusable_mm: 可入库复用余料的最小长度阈值（mm），默认 500
        tray_mix_penalty: 同根原料混套多个托盘的惩罚权重（等效 mm 级别，远小于一根新母料长度）
        time_limit_sec: CP-SAT 求解时间上限
    """
    t0 = time.time()
    remnants = list(remnants or [])
    if not segments:
        return {
            'status': 'EMPTY', 'bins': [], 'used_remnants': 0, 'new_stock_used': 0,
            'total_demand_mm': 0, 'reused_remnant_mm': 0, 'new_stock_mm': 0,
            'utilization_pct': 0.0, 'mixed_tray_bins': 0, 'new_reusable_remnants': [],
            'solve_time_ms': 0,
        }

    cp_model = _cp_model()
    kerf = int(round(kerf_mm))
    stock_len = int(round(stock_length_mm))
    segs = []
    for idx, s in enumerate(segments):
        l_mm = int(round(float(s['len_mm'])))
        if l_mm + kerf > max([stock_len] + [int(round(float(r['len_mm']))) for r in remnants]):
            return {'status': 'INFEASIBLE', 'error': '下料段 %s 长度 %d mm 超出最大原料长度' % (s.get('id', idx), l_mm)}
        segs.append({
            'idx': idx,
            'id': str(s.get('id', 'SEG-%d' % (idx + 1))),
            'len_mm': l_mm,
            'tray': str(s.get('tray') or 'DEFAULT'),
            'h': str(s.get('h') or 'BE-BE'),
        })

    # 构造候选母料池：先放所有可用余料，再补足够数量的标准新母料
    bins_meta = []
    for r in sorted(remnants, key=lambda x: -float(x['len_mm'])):
        rl = int(round(float(r['len_mm'])))
        if rl >= min(s['len_mm'] for s in segs) + kerf:
            bins_meta.append({'id': str(r['id']), 'type': 'remnant', 'len_mm': rl})

    ub_new = _ffd_upper_bound([s['len_mm'] for s in segs], stock_len, kerf)
    for k in range(1, ub_new + 1):
        bins_meta.append({'id': 'NEW-%02d' % k, 'type': 'new_stock', 'len_mm': stock_len})

    n_seg = len(segs)
    n_bin = len(bins_meta)
    trays = sorted({s['tray'] for s in segs})

    model = cp_model.CpModel()
    y = [model.NewBoolVar('y_%d' % b) for b in range(n_bin)]
    x = {}
    for i in range(n_seg):
        for b in range(n_bin):
            if segs[i]['len_mm'] + kerf <= bins_meta[b]['len_mm']:
                x[(i, b)] = model.NewBoolVar('x_%d_%d' % (i, b))

    # 1. 每段必须恰好切入 1 根母料
    for i in range(n_seg):
        vars_i = [x[(i, b)] for b in range(n_bin) if (i, b) in x]
        if not vars_i:
            return {'status': 'INFEASIBLE', 'error': '下料段 %s 无可用母料' % segs[i]['id']}
        model.AddExactlyOne(vars_i)

    # 2. 长度守恒（含切缝 kerf）
    for b in range(n_bin):
        terms = [(segs[i]['len_mm'] + kerf) * x[(i, b)] for i in range(n_seg) if (i, b) in x]
        if terms:
            model.Add(sum(terms) <= bins_meta[b]['len_mm'] * y[b])
        else:
            model.Add(y[b] == 0)

    # 对称性破缺：同长度新母料按序号依次启用，大幅加速 CP-SAT
    new_indices = [b for b in range(n_bin) if bins_meta[b]['type'] == 'new_stock']
    for k in range(len(new_indices) - 1):
        model.Add(y[new_indices[k]] >= y[new_indices[k + 1]])

    # 3. 托盘混套惩罚变量（每根母料内超出 1 个托盘的数量）
    mix_vars = []
    if len(trays) > 1:
        for b in range(n_bin):
            t_present = []
            for t in trays:
                t_segs = [x[(i, b)] for i in range(n_seg) if segs[i]['tray'] == t and (i, b) in x]
                if t_segs:
                    tb = model.NewBoolVar('tb_%d_%s' % (b, t))
                    for xv in t_segs:
                        model.Add(xv <= tb)
                    t_present.append(tb)
            if len(t_present) > 1:
                mv = model.NewIntVar(0, len(t_present) - 1, 'mix_%d' % b)
                model.Add(mv >= sum(t_present) - 1)
                mix_vars.append(mv)

    # 4. 多目标：新钢材消耗（最高权） + 托盘混套惩罚 + 启用母料总根数（集中余料）
    new_steel_cost = sum(bins_meta[b]['len_mm'] * y[b] for b in new_indices)
    remnant_open_cost = sum(100 * y[b] for b in range(n_bin) if bins_meta[b]['type'] == 'remnant')
    total_bins_cost = sum(50 * y[b] for b in range(n_bin))
    mix_cost = sum(int(tray_mix_penalty) * mv for mv in mix_vars)

    model.Minimize(new_steel_cost * 10 + mix_cost + remnant_open_cost + total_bins_cost)

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = float(time_limit_sec)
    solver.parameters.random_seed = 20261209
    solver.parameters.num_search_workers = 4
    status = solver.Solve(model)
    elapsed_ms = int((time.time() - t0) * 1000)

    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return {'status': 'INFEASIBLE', 'error': 'CP-SAT 1D-CSP 无解'}

    used_bins = []
    used_remnants = 0
    new_stock_used = 0
    reused_remnant_mm = 0
    new_stock_mm = 0
    mixed_tray_bins = 0
    new_reusable_remnants = []

    for b in range(n_bin):
        if solver.Value(y[b]) == 0:
            continue
        meta = bins_meta[b]
        assigned = [segs[i] for i in range(n_seg) if (i, b) in x and solver.Value(x[(i, b)]) == 1]
        if not assigned:
            continue
        used_len = sum(s['len_mm'] for s in assigned)
        kerf_loss = kerf * len(assigned)
        offcut = meta['len_mm'] - used_len - kerf_loss
        bin_trays = sorted({s['tray'] for s in assigned})
        if len(bin_trays) > 1:
            mixed_tray_bins += 1
        if meta['type'] == 'remnant':
            used_remnants += 1
            reused_remnant_mm += meta['len_mm']
        else:
            new_stock_used += 1
            new_stock_mm += meta['len_mm']
        reusable = offcut >= min_reusable_mm
        if reusable:
            new_reusable_remnants.append({
                'source_bin': meta['id'],
                'offcut_mm': offcut,
            })
        used_bins.append({
            'bin_id': meta['id'],
            'type': meta['type'],
            'stock_len_mm': meta['len_mm'],
            'used_len_mm': used_len,
            'kerf_loss_mm': kerf_loss,
            'offcut_mm': offcut,
            'reusable': reusable,
            'trays': bin_trays,
            'segments': assigned,
        })

    total_demand_mm = sum(s['len_mm'] for s in segs)
    total_consumed_mm = sum(b['stock_len_mm'] for b in used_bins)
    util = round(100.0 * total_demand_mm / total_consumed_mm, 2) if total_consumed_mm else 0.0

    return {
        'status': solver.StatusName(status),
        'solve_time_ms': elapsed_ms,
        'bins': used_bins,
        'used_remnants': used_remnants,
        'new_stock_used': new_stock_used,
        'total_demand_mm': total_demand_mm,
        'reused_remnant_mm': reused_remnant_mm,
        'new_stock_mm': new_stock_mm,
        'utilization_pct': util,
        'mixed_tray_bins': mixed_tray_bins,
        'new_reusable_remnants': new_reusable_remnants,
    }


def optimize_batch(segments_all, remnants_all=None, stock_length_mm=6000, kerf_mm=3,
                   min_reusable_mm=500, tray_mix_penalty=500, time_limit_sec=3.0):
    """按 (d, mat) 分组对整批下料段执行余料闭环联合套料，并与零余料基线对比降本效果。"""
    by_key = defaultdict(list)
    for s in segments_all:
        key = (float(s['d']), str(s.get('mat') or ''))
        by_key[key].append(s)

    rem_by_key = defaultdict(list)
    for r in (remnants_all or []):
        key = (float(r['d']), str(r.get('mat') or ''))
        rem_by_key[key].append(r)

    groups = []
    tot_demand = tot_new_mm = tot_base_new_mm = tot_reused_rem = tot_rem_cnt = tot_new_cnt = tot_mixed = 0
    for (d, mat), segs in sorted(by_key.items()):
        rems = rem_by_key.get((d, mat), [])
        res = optimize_group(
            segs, remnants=rems, stock_length_mm=stock_length_mm,
            kerf_mm=kerf_mm, min_reusable_mm=min_reusable_mm,
            tray_mix_penalty=tray_mix_penalty, time_limit_sec=time_limit_sec,
        )
        is_ok = res.get('status') in ('OPTIMAL', 'FEASIBLE')
        # 零余料基线（用于量化余料回流节省的新钢材比例；无解组不计入节省口径）
        base_bins = _ffd_upper_bound([int(round(float(s['len_mm']))) for s in segs],
                                     int(round(stock_length_mm)), int(round(kerf_mm)))
        base_new_mm = base_bins * int(round(stock_length_mm))
        tot_demand += res.get('total_demand_mm', 0)
        tot_new_mm += res.get('new_stock_mm', 0)
        if is_ok:
            tot_base_new_mm += base_new_mm
        tot_reused_rem += res.get('reused_remnant_mm', 0)
        tot_rem_cnt += res.get('used_remnants', 0)
        tot_new_cnt += res.get('new_stock_used', 0)
        tot_mixed += res.get('mixed_tray_bins', 0)
        groups.append({'d': d, 'mat': mat, 'baseline_new_mm': base_new_mm, **res})

    all_ok = all(g.get('status') in ('OPTIMAL', 'FEASIBLE') for g in groups)
    saved_mm = max(0, tot_base_new_mm - tot_new_mm) if all_ok else 0
    saving_pct = round(100.0 * saved_mm / tot_base_new_mm, 2) if (all_ok and tot_base_new_mm) else 0.0
    return {
        'ok': all_ok,
        'group_count': len(groups),
        'total_demand_mm': tot_demand,
        'baseline_new_stock_mm': tot_base_new_mm,
        'optimized_new_stock_mm': tot_new_mm,
        'new_steel_saved_mm': saved_mm,
        'new_steel_saving_pct': saving_pct,
        'used_remnants': tot_rem_cnt,
        'reused_remnant_mm': tot_reused_rem,
        'new_stock_used': tot_new_cnt,
        'mixed_tray_bins': tot_mixed,
        'groups': groups,
    }
