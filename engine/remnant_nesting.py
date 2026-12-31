# -*- coding: utf-8 -*-
"""余料库闭环 1D-CSP（一维下料）与不定尺母料/设备工艺参数联合优化引擎（OR-Tools CP-SAT + BFD 兜底）。

第一性原理目标：
1. 物理守恒：每根母料/余料内所有下料段长度 + 切缝损耗（kerf） + 端头修口/夹持余量（trim） ≤ 原料物理长度；
2. 供给优先级：车间余料库（remnant）优先消化 → 在库不定尺母料（stock_pool）次之 → 补领标准新料（new_stock）兜底；
3. 托盘亲和度协同：在不增加新钢材消耗的前提下，尽量减少不同交期托盘混套在同一根母料上，
   从源头削减下游 APS 排程中的 Spool/托盘齐套等待时间；
4. 余料集中化：尽量把剩余长度集中在更少、更长的可复用余料（≥ min_reusable_mm）中，避免碎料浪费。
"""
import time
from collections import defaultdict


def _cp_model():
    """延迟导入 OR-Tools：未安装时返回 None，由调用方自动降级到确定性 BFD 求解器。"""
    try:
        from ortools.sat.python import cp_model
        return cp_model
    except ImportError:
        return None


def _ffd_upper_bound(lengths, usable_len, kerf):
    """First-Fit Decreasing 快速估算所需母料上限。"""
    if usable_len <= 0:
        return max(1, len(lengths))
    bins = []
    for l in sorted(lengths, reverse=True):
        need = l + kerf
        placed = False
        for i in range(len(bins)):
            if bins[i] + need <= usable_len:
                bins[i] += need
                placed = True
                break
        if not placed:
            bins.append(need)
    return max(1, len(bins))


def _bfd_solve_group(segs, bins_meta, kerf, trim_total, min_reusable_mm, t0, allow_cross_tier_mix=True):
    """纯 Python 确定性 Best-Fit Decreasing 兜底求解器（无 OR-Tools 或超大组时使用）。"""
    # 优先级：remnant -> stock_pool -> new_stock；同类内优先长度最紧凑
    type_rank = {'remnant': 0, 'stock_pool': 1, 'new_stock': 2}
    ordered_bins = sorted(
        bins_meta,
        key=lambda b: (type_rank.get(b['type'], 9), -b['usable_mm'], b['id']),
    )
    # 按托盘聚集 + 长度降序排列下料段
    ordered_segs = sorted(segs, key=lambda s: (s.get('install_req_date') or '9999-12-31', int(s.get('surface_tier') or 3), -s['len_mm'], s['tray'], s['id']))

    opened = []  # [{'meta': ..., 'rem': int, 'segs': [...], 'trays': set()}]
    unused = list(ordered_bins)

    for seg in ordered_segs:
        need = seg['len_mm'] + kerf
        # 1) 在已打开的母料里找最佳匹配（优先同托盘，其次剩余空间最小）
        best_idx = -1
        best_key = None
        seg_tier = int(seg.get('surface_tier') or 3)
        for idx, ob in enumerate(opened):
            if ob['rem'] >= need:
                if (not allow_cross_tier_mix) and (seg_tier not in ob['tiers']):
                    continue
                same_tier = 0 if seg_tier in ob['tiers'] else 1
                same_tray = 0 if seg['tray'] in ob['trays'] else 1
                key = (same_tier, same_tray, ob['rem'] - need)
                if best_key is None or key < best_key:
                    best_key = key
                    best_idx = idx
        if best_idx >= 0:
            opened[best_idx]['rem'] -= need
            opened[best_idx]['segs'].append(seg)
            opened[best_idx]['trays'].add(seg['tray'])
            opened[best_idx]['tiers'].add(seg_tier)
            continue

        # 2) 打开一根新候选母料：优先 remnant -> stock_pool -> new_stock，同类找能装下且最接近的
        pick_idx = -1
        pick_key = None
        for idx, bm in enumerate(unused):
            if bm['usable_mm'] >= need:
                rk = type_rank.get(bm['type'], 9)
                # 余料与在库不定尺优先选最紧贴的；补领新料按长度优先最小能装下的
                key = (rk, bm['usable_mm'] - need)
                if pick_key is None or key < pick_key:
                    pick_key = key
                    pick_idx = idx
        if pick_idx < 0:
            return {'status': 'INFEASIBLE', 'error': '下料段 %s 长度 %d mm 超出可用母料有效长度' % (seg['id'], seg['len_mm'])}
        bm = unused.pop(pick_idx)
        opened.append({
            'meta': bm,
            'rem': bm['usable_mm'] - need,
            'segs': [seg],
            'trays': {seg['tray']},
            'tiers': {seg_tier},
        })

    used_bins = []
    used_remnants = 0
    stock_pool_used = 0
    new_stock_used = 0
    reused_remnant_mm = 0
    stock_pool_mm = 0
    new_stock_mm = 0
    mixed_tray_bins = 0
    new_reusable_remnants = []

    for ob in opened:
        meta = ob['meta']
        assigned = ob['segs']
        used_len = sum(s['len_mm'] for s in assigned)
        kerf_loss = kerf * len(assigned)
        offcut = meta['len_mm'] - trim_total - used_len - kerf_loss
        bin_trays = sorted({s['tray'] for s in assigned})
        if len(bin_trays) > 1:
            mixed_tray_bins += 1
        if meta['type'] == 'remnant':
            used_remnants += 1
            reused_remnant_mm += meta['len_mm']
        elif meta['type'] == 'stock_pool':
            stock_pool_used += 1
            stock_pool_mm += meta['len_mm']
        else:
            new_stock_used += 1
            new_stock_mm += meta['len_mm']
        reusable = offcut >= min_reusable_mm
        if reusable:
            new_reusable_remnants.append({
                'source_bin': meta['id'],
                'offcut_mm': offcut,
            })
        util_b = round(100.0 * used_len / meta['len_mm'], 2) if meta['len_mm'] else 0.0
        used_bins.append({
            'bin_id': meta['id'],
            'type': meta['type'],
            'heat_no': meta.get('heat_no', ''),
            'stock_len_mm': meta['len_mm'],
            'trim_loss_mm': trim_total,
            'usable_len_mm': meta['usable_mm'],
            'used_len_mm': used_len,
            'kerf_loss_mm': kerf_loss,
            'offcut_mm': offcut,
            'reusable': reusable,
            'utilization_pct': util_b,
            'trays': bin_trays,
            'surface_tier': min((int(x.get('surface_tier') or 3) for x in assigned), default=3),
            'install_req_date': min([x.get('install_req_date') for x in assigned if x.get('install_req_date')], default=''),
            'segments': assigned,
        })

    total_demand_mm = sum(s['len_mm'] for s in segs)
    total_consumed_mm = sum(b['stock_len_mm'] for b in used_bins)
    util = round(100.0 * total_demand_mm / total_consumed_mm, 2) if total_consumed_mm else 0.0
    elapsed_ms = int((time.time() - t0) * 1000)
    return {
        'status': 'FEASIBLE',
        'solver': 'BFD',
        'solve_time_ms': elapsed_ms,
        'bins': used_bins,
        'used_remnants': used_remnants,
        'stock_pool_used': stock_pool_used,
        'new_stock_used': new_stock_used,
        'total_demand_mm': total_demand_mm,
        'reused_remnant_mm': reused_remnant_mm,
        'stock_pool_mm': stock_pool_mm,
        'new_stock_mm': new_stock_mm,
        'utilization_pct': util,
        'mixed_tray_bins': mixed_tray_bins,
        'new_reusable_remnants': new_reusable_remnants,
    }


def optimize_group(segments, remnants=None, stock_length_mm=6000, kerf_mm=3,
                   min_reusable_mm=500, tray_mix_penalty=500, time_limit_sec=3.0,
                   trim_head_mm=0, trim_tail_mm=0, stock_items=None,
                   fallback_lengths_mm=None, allow_cross_tier_mix=True):
    """对同管径同材质的一组下料段执行余料+不定尺母料优先的 1D-CSP 联合套料。

    参数:
        segments: [{'id': str, 'len_mm': float, 'tray': str, 'h': str}, ...]
        remnants: [{'id': str, 'len_mm': float}, ...] 车间可用余料列表
        stock_length_mm: 默认新母料长度（mm），默认 6000（当 fallback_lengths_mm 未指定时生效）
        kerf_mm: 每刀切缝损耗（mm），默认 3
        min_reusable_mm: 可入库复用余料的最小长度阈值（mm），默认 500
        tray_mix_penalty: 同根原料混套多个托盘的惩罚权重（等效 mm 级别）
        time_limit_sec: CP-SAT 求解时间上限
        trim_head_mm: 每根母料前端修口余量（mm），默认 0
        trim_tail_mm: 每根母料后端夹持/修口余量（mm），默认 0
        stock_items: [{'id': str, 'len_mm': float, 'heat_no': str, 'qty': int}, ...] 在库不定尺母料池
        fallback_lengths_mm: [int, ...] 补领候选母料长度列表（如 [6000, 12000]）
    """
    t0 = time.time()
    remnants = list(remnants or [])
    stock_items = list(stock_items or [])
    if not segments:
        return {
            'status': 'EMPTY', 'solver': 'NONE', 'bins': [],
            'used_remnants': 0, 'stock_pool_used': 0, 'new_stock_used': 0,
            'total_demand_mm': 0, 'reused_remnant_mm': 0, 'stock_pool_mm': 0,
            'new_stock_mm': 0, 'utilization_pct': 0.0, 'mixed_tray_bins': 0,
            'new_reusable_remnants': [], 'solve_time_ms': 0,
        }

    kerf = max(0, int(round(float(kerf_mm))))
    trim_h = max(0, int(round(float(trim_head_mm or 0))))
    trim_t = max(0, int(round(float(trim_tail_mm or 0))))
    trim_total = trim_h + trim_t
    min_reus = max(0, int(round(float(min_reusable_mm))))

    cand_lens = []
    if fallback_lengths_mm:
        for fl in fallback_lengths_mm:
            v = int(round(float(fl)))
            if v > trim_total + kerf and v not in cand_lens:
                cand_lens.append(v)
    if not cand_lens:
        v = int(round(float(stock_length_mm)))
        if v > trim_total + kerf:
            cand_lens.append(v)
    cand_lens.sort()

    # 收集所有物理候选长度，先校验单段可行性
    all_phys_lens = list(cand_lens)
    for r in remnants:
        all_phys_lens.append(int(round(float(r['len_mm']))))
    for st in stock_items:
        if int(st.get('qty', 1) or 1) > 0:
            all_phys_lens.append(int(round(float(st['len_mm']))))
    max_usable = max((l - trim_total for l in all_phys_lens), default=0)

    segs = []
    for idx, s in enumerate(segments):
        l_mm = int(round(float(s['len_mm'])))
        if l_mm <= 0:
            return {'status': 'INFEASIBLE', 'error': '下料段 %s 长度无效 (%d mm)' % (s.get('id', idx), l_mm)}
        if l_mm + kerf > max_usable:
            return {
                'status': 'INFEASIBLE',
                'error': '下料段 %s 长度 %d mm（含切缝 %d mm）超出最大母料有效长度 %d mm（已扣修口/夹持 %d mm）'
                         % (s.get('id', idx), l_mm, kerf, max_usable, trim_total),
            }
        stier = int(s.get('surface_tier') or 3)
        raw_tray = str(s.get('raw_tray') or s.get('tray') or 'DEFAULT')
        eff_tray = str(s.get('sched_tray') or s.get('tray') or 'DEFAULT')
        segs.append({
            'idx': idx,
            'id': str(s.get('id', 'SEG-%d' % (idx + 1))),
            'len_mm': l_mm,
            'tray': eff_tray if not allow_cross_tier_mix else raw_tray,
            'raw_tray': raw_tray,
            'sched_tray': eff_tray,
            'h': str(s.get('h') or 'BE-BE'),
            'wall_thk': str(s.get('wall_thk') or ''),
            'spool_no': str(s.get('spool_no') or ''),
            'in_surface': str(s.get('in_surface') or ''),
            'surface_tier': stier,
            'install_req_date': str(s.get('install_req_date') or ''),
            'note': str(s.get('note') or ''),
        })

    min_seg_need = min(s['len_mm'] for s in segs) + kerf

    # 构造候选母料池：1) 车间余料 2) 在库不定尺母料 3) 补领候选新母料
    bins_meta = []
    for r in sorted(remnants, key=lambda x: -float(x['len_mm'])):
        rl = int(round(float(r['len_mm'])))
        usable = rl - trim_total
        if usable >= min_seg_need:
            bins_meta.append({
                'id': str(r['id']), 'type': 'remnant', 'len_mm': rl,
                'usable_mm': usable, 'heat_no': str(r.get('heat_no') or ''),
            })

    # 展开在库不定尺母料（按 qty 展开，单条最多展开 120 根防内存爆炸）
    stock_seq = 0
    for st in sorted(stock_items, key=lambda x: -float(x['len_mm'])):
        sl = int(round(float(st['len_mm'])))
        usable = sl - trim_total
        qty = max(0, min(120, int(st.get('qty', 1) or 1)))
        if usable < min_seg_need or qty <= 0:
            continue
        base_id = str(st.get('id') or st.get('stock_no') or ('STK-%d' % (stock_seq + 1)))
        heat_no = str(st.get('heat_no') or '')
        for q_i in range(1, qty + 1):
            stock_seq += 1
            bid = base_id if qty == 1 else ('%s#%d' % (base_id, q_i))
            bins_meta.append({
                'id': bid, 'type': 'stock_pool', 'len_mm': sl,
                'usable_mm': usable, 'heat_no': heat_no,
            })

    # 为每种候选补领长度提供足够上界（按该长度的 FFD 上界，且限制总补领候选数量可控）
    seg_lens = [s['len_mm'] for s in segs]
    for fl in cand_lens:
        usable = fl - trim_total
        fit_lens = [l for l in seg_lens if l + kerf <= usable]
        if not fit_lens:
            continue
        if not allow_cross_tier_mix:
            by_tier = defaultdict(list)
            for s in segs:
                if s['len_mm'] + kerf <= usable:
                    by_tier[int(s.get('surface_tier') or 3)].append(s['len_mm'])
            ub_fl = sum(_ffd_upper_bound(tl, usable, kerf) for tl in by_tier.values())
        else:
            ub_fl = _ffd_upper_bound(fit_lens, usable, kerf)
        for k in range(1, ub_fl + 1):
            tag = ('NEW-%02d' % k) if len(cand_lens) == 1 else ('NEW%d-%02d' % (fl, k))
            bins_meta.append({
                'id': tag, 'type': 'new_stock', 'len_mm': fl,
                'usable_mm': usable, 'heat_no': '',
            })

    cp_model = _cp_model()
    n_seg = len(segs)
    n_bin = len(bins_meta)
    # 无 OR-Tools 或超大规模组时自动切入确定性 BFD 求解器
    if cp_model is None or n_seg > 90 or n_bin > 160:
        return _bfd_solve_group(segs, bins_meta, kerf, trim_total, min_reus, t0, allow_cross_tier_mix=allow_cross_tier_mix)

    trays = sorted({s['tray'] for s in segs})

    model = cp_model.CpModel()
    y = [model.NewBoolVar('y_%d' % b) for b in range(n_bin)]
    x = {}
    for i in range(n_seg):
        for b in range(n_bin):
            if segs[i]['len_mm'] + kerf <= bins_meta[b]['usable_mm']:
                x[(i, b)] = model.NewBoolVar('x_%d_%d' % (i, b))

    # 1. 每段必须恰好切入 1 根母料
    for i in range(n_seg):
        vars_i = [x[(i, b)] for b in range(n_bin) if (i, b) in x]
        if not vars_i:
            return {'status': 'INFEASIBLE', 'error': '下料段 %s 无可用母料' % segs[i]['id']}
        model.AddExactlyOne(vars_i)

    # 2. 长度守恒（含切缝 kerf 与端头修口/夹持 trim_total）
    for b in range(n_bin):
        terms = [(segs[i]['len_mm'] + kerf) * x[(i, b)] for i in range(n_seg) if (i, b) in x]
        if terms:
            model.Add(sum(terms) <= bins_meta[b]['usable_mm'] * y[b])
        else:
            model.Add(y[b] == 0)

    # 2b. 3级内表面处理硬隔离（默认禁止不同 surface_tier 混套于同一根母管）
    if not allow_cross_tier_mix:
        tiers_present = sorted({int(s.get('surface_tier') or 3) for s in segs})
        if len(tiers_present) > 1:
            for b in range(n_bin):
                tier_vars = []
                for tr in tiers_present:
                    t_segs = [x[(i, b)] for i in range(n_seg) if int(segs[i].get('surface_tier') or 3) == tr and (i, b) in x]
                    if t_segs:
                        tv = model.NewBoolVar('stier_%d_%d' % (b, tr))
                        for xv in t_segs:
                            model.Add(xv <= tv)
                        tier_vars.append(tv)
                if len(tier_vars) > 1:
                    model.Add(sum(tier_vars) <= 1)

    # 对称性破缺：同类型且同长度的母料按序号依次启用
    sym_groups = defaultdict(list)
    for b in range(n_bin):
        if bins_meta[b]['type'] in ('new_stock', 'stock_pool'):
            sym_groups[(bins_meta[b]['type'], bins_meta[b]['len_mm'], bins_meta[b].get('heat_no', ''))].append(b)
    for idxs in sym_groups.values():
        for k in range(len(idxs) - 1):
            model.Add(y[idxs[k]] >= y[idxs[k + 1]])

    # 3. 托盘混套惩罚变量（每根母料内超出 1 个托盘的数量）
    mix_vars = []
    if len(trays) > 1 and int(tray_mix_penalty) > 0:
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

    # 4. 多目标：补领新钢材（最高权 10x） > 在库不定尺母料（5x） > 余料（仅开料固定成本） + 托盘混套 + 集中余料
    new_steel_cost = sum(bins_meta[b]['len_mm'] * y[b] for b in range(n_bin) if bins_meta[b]['type'] == 'new_stock')
    stock_pool_cost = sum(bins_meta[b]['len_mm'] * y[b] for b in range(n_bin) if bins_meta[b]['type'] == 'stock_pool')
    remnant_open_cost = sum(100 * y[b] for b in range(n_bin) if bins_meta[b]['type'] == 'remnant')
    total_bins_cost = sum(50 * y[b] for b in range(n_bin))
    mix_cost = sum(int(tray_mix_penalty) * mv for mv in mix_vars)

    model.Minimize(new_steel_cost * 10 + stock_pool_cost * 5 + mix_cost + remnant_open_cost + total_bins_cost)

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = float(time_limit_sec)
    solver.parameters.random_seed = 20261209
    solver.parameters.num_search_workers = 4
    status = solver.Solve(model)
    elapsed_ms = int((time.time() - t0) * 1000)

    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        # CP-SAT 超时未出可行解时，自动降级 BFD 保底
        return _bfd_solve_group(segs, bins_meta, kerf, trim_total, min_reus, t0, allow_cross_tier_mix=allow_cross_tier_mix)

    used_bins = []
    used_remnants = 0
    stock_pool_used = 0
    new_stock_used = 0
    reused_remnant_mm = 0
    stock_pool_mm = 0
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
        offcut = meta['len_mm'] - trim_total - used_len - kerf_loss
        bin_trays = sorted({s['tray'] for s in assigned})
        if len(bin_trays) > 1:
            mixed_tray_bins += 1
        if meta['type'] == 'remnant':
            used_remnants += 1
            reused_remnant_mm += meta['len_mm']
        elif meta['type'] == 'stock_pool':
            stock_pool_used += 1
            stock_pool_mm += meta['len_mm']
        else:
            new_stock_used += 1
            new_stock_mm += meta['len_mm']
        reusable = offcut >= min_reus
        if reusable:
            new_reusable_remnants.append({
                'source_bin': meta['id'],
                'offcut_mm': offcut,
            })
        util_b = round(100.0 * used_len / meta['len_mm'], 2) if meta['len_mm'] else 0.0
        used_bins.append({
            'bin_id': meta['id'],
            'type': meta['type'],
            'heat_no': meta.get('heat_no', ''),
            'stock_len_mm': meta['len_mm'],
            'trim_loss_mm': trim_total,
            'usable_len_mm': meta['usable_mm'],
            'used_len_mm': used_len,
            'kerf_loss_mm': kerf_loss,
            'offcut_mm': offcut,
            'reusable': reusable,
            'utilization_pct': util_b,
            'trays': bin_trays,
            'surface_tier': min((int(x.get('surface_tier') or 3) for x in assigned), default=3),
            'install_req_date': min([x.get('install_req_date') for x in assigned if x.get('install_req_date')], default=''),
            'segments': assigned,
        })

    used_bins.sort(key=lambda bn: (bn.get('install_req_date') or '9999-12-31', int(bn.get('surface_tier') or 3), bn.get('bin_id', '')))
    total_demand_mm = sum(s['len_mm'] for s in segs)
    total_consumed_mm = sum(b['stock_len_mm'] for b in used_bins)
    util = round(100.0 * total_demand_mm / total_consumed_mm, 2) if total_consumed_mm else 0.0

    return {
        'status': solver.StatusName(status),
        'solver': 'CP-SAT',
        'solve_time_ms': elapsed_ms,
        'bins': used_bins,
        'used_remnants': used_remnants,
        'stock_pool_used': stock_pool_used,
        'new_stock_used': new_stock_used,
        'total_demand_mm': total_demand_mm,
        'reused_remnant_mm': reused_remnant_mm,
        'stock_pool_mm': stock_pool_mm,
        'new_stock_mm': new_stock_mm,
        'utilization_pct': util,
        'mixed_tray_bins': mixed_tray_bins,
        'new_reusable_remnants': new_reusable_remnants,
    }


def optimize_batch(segments_all, remnants_all=None, stock_length_mm=6000, kerf_mm=3,
                   min_reusable_mm=500, tray_mix_penalty=500, time_limit_sec=3.0,
                   trim_head_mm=0, trim_tail_mm=0, stock_items_all=None,
                   fallback_lengths_mm=None, device_resolver=None, allow_cross_tier_mix=True):
    """按 (d, mat) 分组对整批下料段执行余料+不定尺联合套料，并与零余料基线对比降本效果。"""
    by_key = defaultdict(list)
    for s in segments_all:
        key = (float(s['d']), str(s.get('mat') or ''))
        by_key[key].append(s)

    rem_by_key = defaultdict(list)
    for r in (remnants_all or []):
        key = (float(r['d']), str(r.get('mat') or ''))
        rem_by_key[key].append(r)

    stk_by_key = defaultdict(list)
    for st in (stock_items_all or []):
        key = (float(st['d']), str(st.get('mat') or ''))
        stk_by_key[key].append(st)

    groups = []
    tot_demand = tot_new_mm = tot_stock_mm = tot_base_new_mm = 0
    tot_reused_rem = tot_rem_cnt = tot_stock_cnt = tot_new_cnt = tot_mixed = 0
    tot_reusable_cnt = tot_reusable_mm = tot_consumed_mm = 0

    for (d, mat), segs in sorted(by_key.items()):
        rems = rem_by_key.get((d, mat), [])
        stks = stk_by_key.get((d, mat), [])
        dev_cfg = device_resolver(d, mat) if callable(device_resolver) else {}
        g_kerf = dev_cfg.get('kerf_mm', kerf_mm)
        g_trim_h = dev_cfg.get('trim_head_mm', trim_head_mm)
        g_trim_t = dev_cfg.get('trim_tail_mm', trim_tail_mm)
        g_min_r = dev_cfg.get('min_reusable_mm', min_reusable_mm)
        g_mix_p = dev_cfg.get('tray_mix_penalty', tray_mix_penalty)
        g_fallbacks = dev_cfg.get('fallback_lengths_mm', fallback_lengths_mm)
        base_len = int(round(float(g_fallbacks[0] if g_fallbacks else stock_length_mm)))

        g_cross_tier = dev_cfg.get('allow_cross_tier_mix', allow_cross_tier_mix)
        res = optimize_group(
            segs, remnants=rems, stock_length_mm=base_len,
            kerf_mm=g_kerf, min_reusable_mm=g_min_r,
            tray_mix_penalty=g_mix_p, time_limit_sec=time_limit_sec,
            trim_head_mm=g_trim_h, trim_tail_mm=g_trim_t,
            stock_items=stks, fallback_lengths_mm=g_fallbacks,
            allow_cross_tier_mix=bool(g_cross_tier),
        )
        is_ok = res.get('status') in ('OPTIMAL', 'FEASIBLE')
        base_usable = max(1, base_len - int(round(float(g_trim_h or 0))) - int(round(float(g_trim_t or 0))))
        base_bins = _ffd_upper_bound([int(round(float(s['len_mm']))) for s in segs],
                                     base_usable, int(round(float(g_kerf))))
        base_new_mm = base_bins * base_len

        tot_demand += res.get('total_demand_mm', 0)
        tot_new_mm += res.get('new_stock_mm', 0)
        tot_stock_mm += res.get('stock_pool_mm', 0)
        if is_ok:
            tot_base_new_mm += base_new_mm
        tot_reused_rem += res.get('reused_remnant_mm', 0)
        tot_rem_cnt += res.get('used_remnants', 0)
        tot_stock_cnt += res.get('stock_pool_used', 0)
        tot_new_cnt += res.get('new_stock_used', 0)
        tot_mixed += res.get('mixed_tray_bins', 0)
        g_reus = res.get('new_reusable_remnants') or []
        tot_reusable_cnt += len(g_reus)
        tot_reusable_mm += sum(int(x.get('offcut_mm', 0)) for x in g_reus)
        tot_consumed_mm += sum(int(b.get('stock_len_mm', 0)) for b in (res.get('bins') or []))

        groups.append({
            'd': d,
            'mat': mat,
            'device_code': dev_cfg.get('device_code', ''),
            'device_name': dev_cfg.get('device_name', ''),
            'params_used': {
                'kerf_mm': float(g_kerf),
                'trim_head_mm': float(g_trim_h or 0),
                'trim_tail_mm': float(g_trim_t or 0),
                'min_reusable_mm': float(g_min_r),
            },
            'baseline_new_mm': base_new_mm,
            **res,
        })

    all_ok = all(g.get('status') in ('OPTIMAL', 'FEASIBLE') for g in groups)
    actual_fresh_mm = tot_new_mm + tot_stock_mm
    saved_mm = max(0, tot_base_new_mm - actual_fresh_mm) if all_ok else 0
    saving_pct = round(100.0 * saved_mm / tot_base_new_mm, 2) if (all_ok and tot_base_new_mm) else 0.0
    overall_util = round(100.0 * tot_demand / tot_consumed_mm, 2) if tot_consumed_mm else 0.0
    return {
        'ok': all_ok,
        'group_count': len(groups),
        'total_demand_mm': tot_demand,
        'total_consumed_mm': tot_consumed_mm,
        'overall_utilization_pct': overall_util,
        'baseline_new_stock_mm': tot_base_new_mm,
        'optimized_new_stock_mm': tot_new_mm,
        'stock_pool_mm': tot_stock_mm,
        'new_steel_saved_mm': saved_mm,
        'new_steel_saving_pct': saving_pct,
        'used_remnants': tot_rem_cnt,
        'stock_pool_used': tot_stock_cnt,
        'reused_remnant_mm': tot_reused_rem,
        'new_stock_used': tot_new_cnt,
        'mixed_tray_bins': tot_mixed,
        'new_reusable_count': tot_reusable_cnt,
        'new_reusable_mm': tot_reusable_mm,
        'groups': groups,
    }
