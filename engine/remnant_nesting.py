# -*- coding: utf-8 -*-
"""1D-CSP 管道余料与不定尺母料联合套料优化引擎（支持 OR-Tools CP-SAT 与确定性 BFD 兜底）。

核心物理与工程约束：
1. 物理守恒：每根母料/余料内所有下料段长度 + 切缝/坡口损耗（kerf） + 端头修口/夹持余量（trim） ≤ 原料物理长度；
2. 唯一规格隔离：优先按材料编码（material_code）严格分组，无编码时按 (管径, 规范材质, 规范壁厚) 分组，绝不跨壁厚/跨材质混切；
3. 三级内表面处理硬隔离（allow_cross_tier_mix=False）与跨交期硬护栏（max_mix_date_gap_days）；
4. 多目标优化：补领新钢材（最高权） > 在库不定尺母料（按 priority 优先消耗） > 车间余料（小余料优先，保护长余料）
   + 集中余料（最小化不可回库废料，促成 >= min_reusable_mm 整段可回库余料） + 托盘聚集惩罚；
5. 大批量（>90 段）自动按交期/优先级分窗执行 CP-SAT，避免退化为单趟贪心；
6. 超长段隔离预警（isolate_oversize=True），单根超长段不炸毁整组排程。
"""
import math
import re
import time
from collections import defaultdict
from datetime import datetime


_WT_RE = re.compile(
    r'\b(SCH\s*\d+S?|STD|XS|XXS|SGP|\d+(?:\.\d+)?\s*MM)\b',
    re.I,
)


def _cp_model():
    try:
        from ortools.sat.python import cp_model
        return cp_model
    except Exception:
        return None


def _norm_text(v):
    return re.sub(r'\s+', ' ', str(v or '').strip().upper())


_NPS_SUFFIX_RE = re.compile(r'\bNPS\s+\d+(?:[\s\-]+\d+/\d+|/\d+|\.\d+)?\b', re.I)


def _strip_nps_suffix(v):
    s = _NPS_SUFFIX_RE.sub('', str(v or ''))
    return _norm_text(s)


def _extract_wall_thk(wall_thk, mat_desc=''):
    wt = _norm_text(wall_thk)
    if wt:
        return wt.replace(' ', '')
    m = _WT_RE.search(str(mat_desc or ''))
    if m:
        return m.group(1).upper().replace(' ', '')
    return ''


def _parse_date_ord(dt_str):
    s = str(dt_str or '').strip()[:10]
    if len(s) < 10 or s.startswith('2099') or s.startswith('9999'):
        return None
    try:
        return datetime.strptime(s, '%Y-%m-%d').toordinal()
    except Exception:
        return None


def _seg_eff_kerf(seg, base_kerf, d_val, bevel_extra_kerf=True):
    """计算单段有效切缝损耗（DN>50/2\" 的 BE-BE 双坡口需 2 刀切缝，与 din_calc 物理口径一致）。"""
    k = max(0, int(base_kerf))
    if not bevel_extra_kerf or k == 0 or float(d_val or 0) <= 2.0:
        return k
    h = str(seg.get('h') or 'PE-PE').upper()
    if h == 'BE-BE':
        return k * 2
    return k


def _ffd_upper_bound(needs, usable_len):
    """按单段总占用（长度+有效切缝）的 First-Fit Decreasing 上界。"""
    bins = []
    for need in sorted(needs, reverse=True):
        placed = False
        for i in range(len(bins)):
            if bins[i] >= need:
                bins[i] -= need
                placed = True
                break
        if not placed:
            bins.append(usable_len - need)
    return max(1, len(bins)) if needs else 0


def _date_compatible(ord_a, ord_b, max_gap_days):
    if max_gap_days <= 0 or ord_a is None or ord_b is None:
        return True
    return abs(ord_a - ord_b) <= max_gap_days


def _bin_date_compatible(seg_ord, ob_ords, max_gap_days):
    if max_gap_days <= 0 or seg_ord is None or not ob_ords:
        return True
    return all(abs(seg_ord - o) <= max_gap_days for o in ob_ords)


def _prio_rank(p):
    try:
        v = int(p or 0)
    except Exception:
        v = 0
    return v if v > 0 else 9999


def _bfd_solve_group(segs, bins_meta, trim_total, min_reusable_mm, t0,
                     allow_cross_tier_mix=True, max_mix_date_gap_days=7):
    """纯 Python 确定性 Best-Fit Decreasing 兜底求解器（遵循优先级/余料小料优先/跨交期护栏）。"""
    type_rank = {'remnant': 0, 'stock_pool': 1, 'new_stock': 2}
    ordered_bins = sorted(
        bins_meta,
        key=lambda b: (
            type_rank.get(b['type'], 9),
            _prio_rank(b.get('priority', 0)) if b['type'] == 'stock_pool' else 0,
            b['usable_mm'] if b['type'] == 'remnant' else -b['usable_mm'],
            b['id'],
        ),
    )
    # 先按交期、表面档位聚集，同档内长段优先
    ordered_segs = sorted(
        segs,
        key=lambda s: (
            s.get('install_req_date') or '9999-12-31',
            int(s.get('surface_tier') or 3),
            -s['len_mm'],
            s['tray'],
            s['id'],
        ),
    )

    opened = []
    unused = list(ordered_bins)

    for seg in ordered_segs:
        need = seg['len_mm'] + seg['eff_kerf']
        seg_len = seg['len_mm']
        seg_tier = int(seg.get('surface_tier') or 3)
        seg_ord = seg.get('_date_ord')
        best_idx = -1
        best_key = None
        for idx, ob in enumerate(opened):
            if ob['rem'] >= need:
                if (not allow_cross_tier_mix) and (seg_tier not in ob['tiers']):
                    continue
                if not _bin_date_compatible(seg_ord, ob['date_ords'], max_mix_date_gap_days):
                    continue
                same_tier = 0 if seg_tier in ob['tiers'] else 1
                same_tray = 0 if seg['tray'] in ob['trays'] else 1
                rem_after = ob['rem'] - need
                # 优先装满或留出 >= min_reusable_mm 整段可回库余料
                is_scrap = 1 if (0 < rem_after < min_reusable_mm) else 0
                key = (same_tier, same_tray, is_scrap, rem_after)
                if best_key is None or key < best_key:
                    best_key = key
                    best_idx = idx
        if best_idx >= 0:
            opened[best_idx]['rem'] -= need
            opened[best_idx]['segs'].append(seg)
            opened[best_idx]['trays'].add(seg['tray'])
            opened[best_idx]['tiers'].add(seg_tier)
            if seg_ord is not None:
                opened[best_idx]['date_ords'].append(seg_ord)
            continue

        pick_idx = -1
        pick_key = None
        for idx, bm in enumerate(unused):
            # 整尺直用：单段独占母料且 seg_len <= usable_mm 时，无需锯口切缝（0 刀）
            eff_need = need if bm['usable_mm'] >= need else (bm['usable_mm'] if bm['usable_mm'] >= seg_len else None)
            if eff_need is not None:
                rk = type_rank.get(bm['type'], 9)
                pr = _prio_rank(bm.get('priority', 0)) if bm['type'] == 'stock_pool' else 0
                key = (rk, pr, bm['usable_mm'] - eff_need)
                if pick_key is None or key < pick_key:
                    pick_key = key
                    pick_idx = idx
        if pick_idx < 0:
            return {'status': 'INFEASIBLE', 'error': '下料段 %s 长度 %d mm 超出可用母料有效长度' % (seg['id'], seg['len_mm'])}
        bm = unused.pop(pick_idx)
        rem_init = (bm['usable_mm'] - need) if bm['usable_mm'] >= need else 0
        opened.append({
            'meta': bm,
            'rem': rem_init,
            'segs': [seg],
            'trays': {seg['tray']},
            'tiers': {seg_tier},
            'date_ords': [seg_ord] if seg_ord is not None else [],
        })

    return _build_group_output(
        opened_pairs=[(ob['meta'], ob['segs']) for ob in opened],
        trim_total=trim_total,
        min_reus=min_reusable_mm,
        solver_name='BFD',
        status_name='FEASIBLE',
        t0=t0,
    )


def _build_group_output(opened_pairs, trim_total, min_reus, solver_name, status_name, t0):
    used_bins = []
    used_remnants = 0
    stock_pool_used = 0
    new_stock_used = 0
    reused_remnant_mm = 0
    stock_pool_mm = 0
    new_stock_mm = 0
    mixed_tray_bins = 0
    new_reusable_remnants = []

    for meta, assigned in opened_pairs:
        if not assigned:
            continue
        used_len = sum(s['len_mm'] for s in assigned)
        kerf_loss = sum(s['eff_kerf'] for s in assigned)
        usable_meta = meta['len_mm'] - trim_total
        # 整尺直用（单段独占母料且无需锯切）免收切缝损耗，避免负余料
        if len(assigned) == 1 and used_len <= usable_meta and (used_len + kerf_loss) > usable_meta:
            kerf_loss = 0
        offcut = max(0, usable_meta - used_len - kerf_loss)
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
                'len_mm': offcut,
                'heat_no': meta.get('heat_no', ''),
                'material_code': meta.get('material_code', ''),
                'wall_thk': meta.get('wall_thk', ''),
            })
        dated = [s.get('install_req_date') for s in assigned if s.get('install_req_date')]
        used_bins.append({
            'bin_id': meta['id'],
            'source_stock_id': meta.get('source_stock_id', ''),
            'source_remnant_id': meta.get('source_remnant_id', ''),
            'type': meta['type'],
            'heat_no': meta.get('heat_no', ''),
            'priority': int(meta.get('priority', 0) or 0),
            'stock_len_mm': meta['len_mm'],
            'used_len_mm': used_len,
            'kerf_loss_mm': kerf_loss,
            'trim_loss_mm': trim_total,
            'offcut_mm': offcut,
            'reusable': reusable,
            'utilization_pct': round(used_len * 100.0 / meta['len_mm'], 2) if meta['len_mm'] > 0 else 0.0,
            'trays': bin_trays,
            'surface_tier': min((int(x.get('surface_tier') or 3) for x in assigned), default=3),
            'install_req_date': min(dated) if dated else '',
            'segments': [
                {
                    'id': s['id'],
                    'len_mm': s['len_mm'],
                    'eff_kerf_mm': s['eff_kerf'],
                    'tray': s['tray'],
                    'raw_tray': s['raw_tray'],
                    'sched_tray': s['sched_tray'],
                    'h': s['h'],
                    'spool_no': s.get('spool_no', ''),
                    'in_surface': s.get('in_surface', ''),
                    'surface_tier': int(s.get('surface_tier') or 3),
                    'install_req_date': s.get('install_req_date', ''),
                }
                for s in assigned
            ],
        })

    used_bins.sort(key=lambda bn: (
        bn.get('install_req_date') or '9999-12-31',
        int(bn.get('surface_tier') or 3),
        bn.get('bin_id', ''),
    ))
    tot_demand = sum(bn['used_len_mm'] for bn in used_bins)
    tot_consumed = sum(bn['stock_len_mm'] for bn in used_bins)
    return {
        'status': status_name,
        'solver': solver_name,
        'elapsed_ms': int((time.time() - t0) * 1000),
        'bins': used_bins,
        'total_demand_mm': tot_demand,
        'total_consumed_mm': tot_consumed,
        'used_remnants': used_remnants,
        'stock_pool_used': stock_pool_used,
        'new_stock_used': new_stock_used,
        'reused_remnant_mm': reused_remnant_mm,
        'stock_pool_mm': stock_pool_mm,
        'new_stock_mm': new_stock_mm,
        'utilization_pct': round(tot_demand * 100.0 / tot_consumed, 2) if tot_consumed > 0 else 0.0,
        'mixed_tray_bins': mixed_tray_bins,
        'new_reusable_remnants': new_reusable_remnants,
    }


def _solve_window_cpsat(segs, bins_meta, trim_total, min_reus, tray_mix_penalty,
                        time_limit_sec, t0, allow_cross_tier_mix=True,
                        max_mix_date_gap_days=7):
    cp_model = _cp_model()
    n_seg = len(segs)
    n_bin = len(bins_meta)
    if cp_model is None or n_seg > 90 or n_bin > 180:
        return _bfd_solve_group(
            segs, bins_meta, trim_total, min_reus, t0,
            allow_cross_tier_mix=allow_cross_tier_mix,
            max_mix_date_gap_days=max_mix_date_gap_days,
        )

    trays = sorted({s['tray'] for s in segs})
    model = cp_model.CpModel()
    y = [model.NewBoolVar('y_%d' % b) for b in range(n_bin)]
    x = {}
    need_ib = {}
    for i in range(n_seg):
        len_i = segs[i]['len_mm']
        need_i = len_i + segs[i]['eff_kerf']
        for b in range(n_bin):
            ub_b = bins_meta[b]['usable_mm']
            if need_i <= ub_b:
                x[(i, b)] = model.NewBoolVar('x_%d_%d' % (i, b))
                need_ib[(i, b)] = need_i
            elif len_i <= ub_b:
                # 整尺直用：占满整根母料，独占 0 刀切缝
                x[(i, b)] = model.NewBoolVar('x_%d_%d' % (i, b))
                need_ib[(i, b)] = ub_b

    # 1. 每段必须恰好切入 1 根母料
    for i in range(n_seg):
        vars_i = [x[(i, b)] for b in range(n_bin) if (i, b) in x]
        if not vars_i:
            return {'status': 'INFEASIBLE', 'error': '下料段 %s 无可用母料' % segs[i]['id']}
        model.AddExactlyOne(vars_i)

    # 2. 长度守恒 + 废料最小化（集中余料至 >= min_reusable_mm）
    scrap_vars = []
    for b in range(n_bin):
        terms = [need_ib[(i, b)] * x[(i, b)] for i in range(n_seg) if (i, b) in x]
        if terms:
            usable_b = bins_meta[b]['usable_mm']
            model.Add(sum(terms) <= usable_b * y[b])
            offcut_b = model.NewIntVar(0, usable_b, 'off_%d' % b)
            model.Add(offcut_b == usable_b * y[b] - sum(terms))
            if min_reus > 0 and usable_b >= min_reus:
                reus_b = model.NewBoolVar('reus_%d' % b)
                model.Add(reus_b <= y[b])
                model.Add(offcut_b >= min_reus - usable_b * (1 - reus_b))
                scrap_b = model.NewIntVar(0, usable_b, 'scrap_%d' % b)
                model.Add(scrap_b >= offcut_b - usable_b * reus_b)
                scrap_vars.append(scrap_b)
            else:
                scrap_vars.append(offcut_b)
        else:
            model.Add(y[b] == 0)

    # 2b. 3级内表面处理硬隔离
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

    # 2c. 跨交期硬护栏（默认同母管禁止混套交期相差 > max_mix_date_gap_days 的托盘）
    if max_mix_date_gap_days > 0:
        unique_ords = sorted({s['_date_ord'] for s in segs if s.get('_date_ord') is not None})
        incompat_pairs = [
            (d1, d2)
            for idx1, d1 in enumerate(unique_ords)
            for d2 in unique_ords[idx1 + 1:]
            if abs(d2 - d1) > max_mix_date_gap_days
        ]
        if incompat_pairs:
            needed_ords = {d for pair in incompat_pairs for d in pair}
            segs_by_ord = {d: [i for i in range(n_seg) if segs[i].get('_date_ord') == d] for d in needed_ords}
            for b in range(n_bin):
                dv_map = {}
                for d in needed_ords:
                    d_segs = [x[(i, b)] for i in segs_by_ord[d] if (i, b) in x]
                    if d_segs:
                        dv = model.NewBoolVar('dt_%d_%d' % (b, d))
                        for xv in d_segs:
                            model.Add(xv <= dv)
                        dv_map[d] = dv
                for d1, d2 in incompat_pairs:
                    if d1 in dv_map and d2 in dv_map:
                        model.Add(dv_map[d1] + dv_map[d2] <= 1)

    # 对称性破缺：同类型+同长度+同炉批+同优先级按序启用
    sym_groups = defaultdict(list)
    for b in range(n_bin):
        if bins_meta[b]['type'] in ('new_stock', 'stock_pool'):
            sym_groups[(
                bins_meta[b]['type'],
                bins_meta[b]['len_mm'],
                bins_meta[b].get('heat_no', ''),
                _prio_rank(bins_meta[b].get('priority', 0)),
            )].append(b)
    for idxs in sym_groups.values():
        for k in range(len(idxs) - 1):
            model.Add(y[idxs[k]] >= y[idxs[k + 1]])

    # 3. 托盘混套惩罚变量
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

    # 4. 多目标：
    #    - 补领新钢材（10x/mm） > 在库不定尺母料（5x/mm + priority 优先级附加项） > 车间余料（小余料优先：100 + len//10）
    #    - 集中余料：对不可回库废料施加 2x/mm 惩罚（促使余料集中为 >= min_reusable_mm 整段）
    #    - 托盘混套惩罚 + 总开料根数微惩罚
    new_steel_cost = sum(bins_meta[b]['len_mm'] * y[b] for b in range(n_bin) if bins_meta[b]['type'] == 'new_stock')
    stock_pool_cost = sum(
        (bins_meta[b]['len_mm'] * 5 + min(_prio_rank(bins_meta[b].get('priority', 0)), 100) * 80) * y[b]
        for b in range(n_bin) if bins_meta[b]['type'] == 'stock_pool'
    )
    remnant_open_cost = sum(
        (100 + bins_meta[b]['len_mm'] // 2) * y[b]
        for b in range(n_bin) if bins_meta[b]['type'] == 'remnant'
    )
    total_bins_cost = sum(50 * y[b] for b in range(n_bin))
    mix_cost = sum(int(tray_mix_penalty) * mv for mv in mix_vars)
    scrap_cost = sum(2 * sv for sv in scrap_vars)

    model.Minimize(new_steel_cost * 10 + stock_pool_cost + scrap_cost + mix_cost + remnant_open_cost + total_bins_cost)

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = float(time_limit_sec)
    solver.parameters.random_seed = 20261209
    solver.parameters.num_search_workers = 4
    status = solver.Solve(model)

    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return _bfd_solve_group(
            segs, bins_meta, trim_total, min_reus, t0,
            allow_cross_tier_mix=allow_cross_tier_mix,
            max_mix_date_gap_days=max_mix_date_gap_days,
        )

    opened_pairs = []
    for b in range(n_bin):
        if solver.Value(y[b]) == 0:
            continue
        assigned = [segs[i] for i in range(n_seg) if (i, b) in x and solver.Value(x[(i, b)]) == 1]
        if assigned:
            opened_pairs.append((bins_meta[b], assigned))

    return _build_group_output(
        opened_pairs=opened_pairs,
        trim_total=trim_total,
        min_reus=min_reus,
        solver_name='CP-SAT',
        status_name='OPTIMAL' if status == cp_model.OPTIMAL else 'FEASIBLE',
        t0=t0,
    )


def optimize_group(segments, remnants=None, stock_length_mm=6000, kerf_mm=3,
                   min_reusable_mm=500, tray_mix_penalty=500, time_limit_sec=3.0,
                   trim_head_mm=0, trim_tail_mm=0, stock_items=None,
                   fallback_lengths_mm=None, allow_cross_tier_mix=True,
                   max_mix_date_gap_days=7, bevel_extra_kerf=True,
                   isolate_oversize=False, d_val=0.0):
    """对同一规格组 (material_code 或 d+mat+wall_thk) 执行余料 + 在库不定尺 + 新母料联合套料优化。"""
    t0 = time.time()
    remnants = list(remnants or [])
    stock_items = list(stock_items or [])
    if not segments:
        return {
            'status': 'EMPTY', 'solver': 'NONE', 'elapsed_ms': 0, 'bins': [],
            'total_demand_mm': 0, 'total_consumed_mm': 0, 'used_remnants': 0,
            'stock_pool_used': 0, 'new_stock_used': 0, 'reused_remnant_mm': 0,
            'stock_pool_mm': 0, 'new_stock_mm': 0, 'utilization_pct': 0.0,
            'mixed_tray_bins': 0, 'new_reusable_remnants': [], 'oversize_segments': [],
        }

    kerf = max(0, int(round(float(kerf_mm))))
    trim_h = max(0, int(round(float(trim_head_mm))))
    trim_t = max(0, int(round(float(trim_tail_mm))))
    trim_total = trim_h + trim_t
    min_reus = max(0, int(round(float(min_reusable_mm))))
    gap_days = max(0, int(max_mix_date_gap_days or 0))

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

    max_avail_len = max(
        cand_lens
        + [int(round(float(r['len_mm']))) for r in remnants]
        + [int(round(float(st['len_mm']))) for st in stock_items],
        default=0,
    )
    max_usable = max_avail_len - trim_total

    segs = []
    oversize_segments = []
    for idx, s in enumerate(segments):
        l_mm = int(round(float(s['len_mm'])))
        if l_mm <= 0:
            return {'status': 'INFEASIBLE', 'error': '存在非正长度下料段: %r' % (s,)}
        seg_d = float(s.get('d') if s.get('d') is not None else d_val)
        eff_k = _seg_eff_kerf(s, kerf, seg_d, bevel_extra_kerf=bevel_extra_kerf)
        if l_mm > max_usable:
            advice = (
                '建议在补料定尺中增加 12000mm 母料'
                if l_mm + trim_total <= 12000
                else '超 12m 定尺，建议拆分为两段并增加对接焊口（接长管）'
            )
            if isolate_oversize:
                oversize_segments.append({
                    'id': str(s.get('id', 'S%d' % (idx + 1))),
                    'len_mm': l_mm,
                    'eff_kerf_mm': eff_k,
                    'max_usable_mm': max_usable,
                    'advice': advice,
                })
                continue
            return {
                'status': 'INFEASIBLE',
                'error': '下料段 %s 长度 %d mm（含切缝 %d mm）超过最大可用母料有效长度 %d mm（含端头余量 %d mm）；%s'
                         % (s.get('id', idx), l_mm, eff_k, max_usable, trim_total, advice),
            }
        stier = int(s.get('surface_tier') or 3)
        raw_tray = str(s.get('raw_tray') or s.get('tray') or 'DEFAULT')
        eff_tray = str(s.get('sched_tray') or s.get('tray') or 'DEFAULT')
        due_str = str(s.get('install_req_date') or '')
        segs.append({
            'id': str(s.get('id', 'S%d' % (idx + 1))),
            'len_mm': l_mm,
            'eff_kerf': eff_k,
            'tray': eff_tray if not allow_cross_tier_mix else raw_tray,
            'raw_tray': raw_tray,
            'sched_tray': eff_tray,
            'h': str(s.get('h') or 'PE-PE'),
            'wall_thk': str(s.get('wall_thk') or ''),
            'material_code': str(s.get('material_code') or ''),
            'spool_no': str(s.get('spool_no') or ''),
            'in_surface': str(s.get('in_surface') or ''),
            'surface_tier': stier,
            'install_req_date': due_str,
            '_date_ord': _parse_date_ord(due_str),
            'note': str(s.get('note') or ''),
        })

    if not segs:
        return {
            'status': 'INFEASIBLE',
            'error': '该组全部下料段均超出最大可用母料有效长度 %d mm' % max_usable,
            'oversize_segments': oversize_segments,
        }

    def _build_bins_for_segs(sub_segs, avail_rems, avail_stks, new_seq_offsets=None, stock_seq_offsets=None):
        min_need = min(s['len_mm'] for s in sub_segs)
        max_bins_possible = max(1, len(sub_segs))
        new_seq_offsets = new_seq_offsets if new_seq_offsets is not None else {}
        stock_seq_offsets = stock_seq_offsets if stock_seq_offsets is not None else {}
        b_meta = []
        for r in sorted(avail_rems, key=lambda x: float(x['len_mm'])):
            rl = int(round(float(r['len_mm'])))
            usable = rl - trim_total
            if usable >= min_need:
                b_meta.append({
                    'id': str(r['id']), 'type': 'remnant', 'len_mm': rl,
                    'usable_mm': usable, 'heat_no': str(r.get('heat_no') or ''),
                    'material_code': str(r.get('material_code') or ''),
                    'wall_thk': str(r.get('wall_thk') or ''),
                    'source_remnant_id': str(r.get('source_remnant_id') or r.get('id') or ''),
                    'priority': 0,
                })

        stock_seq = 0
        for st in sorted(avail_stks, key=lambda x: (_prio_rank(x.get('priority', 0)), -float(x['len_mm']))):
            sl = int(round(float(st['len_mm'])))
            usable = sl - trim_total
            raw_qty = max(0, int(st.get('qty', 1) or 1))
            # 按本窗最大可能开料根数动态封顶，既不静默截断 >120 根的大库存，也不因超大 qty 造成内存膨胀
            qty = min(raw_qty, max_bins_possible)
            if usable < min_need or qty <= 0:
                continue
            base_id = str(st.get('id') or st.get('stock_no') or ('STK-%d' % (stock_seq + 1)))
            heat_no = str(st.get('heat_no') or '')
            prio = int(st.get('priority', 0) or 0)
            src_sid = str(st.get('source_stock_id') or base_id)
            s_off = int(stock_seq_offsets.get(src_sid, 0))
            for q_i in range(1, qty + 1):
                stock_seq += 1
                seq_num = s_off + q_i
                bid = base_id if (raw_qty == 1 and s_off == 0) else ('%s#%d' % (base_id, seq_num))
                b_meta.append({
                    'id': bid, 'type': 'stock_pool', 'len_mm': sl,
                    'usable_mm': usable, 'heat_no': heat_no,
                    'material_code': str(st.get('material_code') or ''),
                    'wall_thk': str(st.get('wall_thk') or ''),
                    'source_stock_id': src_sid,
                    'priority': prio,
                })

        for fl in cand_lens:
            usable = fl - trim_total
            fit_segs = [s for s in sub_segs if s['len_mm'] <= usable]
            if not fit_segs:
                continue
            # 按 (surface_tier, 交期窗口桶) 计算充足的新料上界，确保档位隔离+跨交期硬护栏均有足够候选母料
            by_bucket = defaultdict(list)
            for s in fit_segs:
                nd = s['len_mm'] + s['eff_kerf']
                if nd > usable:
                    nd = usable
                t_key = int(s.get('surface_tier') or 3) if not allow_cross_tier_mix else 0
                d_ord = s.get('_date_ord')
                d_key = (d_ord // max(1, gap_days)) if (gap_days > 0 and d_ord is not None) else -1
                by_bucket[(t_key, d_key)].append(nd)
            ub_fl = sum(_ffd_upper_bound(tl, usable) for tl in by_bucket.values())
            fl_off = int(new_seq_offsets.get(fl, 0))
            for k in range(1, ub_fl + 1):
                seq_k = fl_off + k
                tag = ('NEW-%02d' % seq_k) if len(cand_lens) == 1 else ('NEW%d-%02d' % (fl, seq_k))
                b_meta.append({
                    'id': tag, 'type': 'new_stock', 'len_mm': fl,
                    'usable_mm': usable, 'heat_no': '',
                    'material_code': sub_segs[0].get('material_code', ''),
                    'wall_thk': sub_segs[0].get('wall_thk', ''),
                    'priority': 0,
                })
        return b_meta

    # 大批量（>90 段）按交期+表面档位分窗执行 CP-SAT，避免退化为单趟贪心
    cp_avail = _cp_model() is not None
    if cp_avail and len(segs) > 90:
        ordered = sorted(
            segs,
            key=lambda s: (
                s.get('install_req_date') or '9999-12-31',
                int(s.get('surface_tier') or 3),
                -s['len_mm'],
                s['id'],
            ),
        )
        win_size = 70
        rem_pool = list(remnants)
        stk_pool = [dict(st) for st in stock_items]
        all_bins = []
        all_reus = []
        used_rem_cnt = stk_cnt = new_cnt = 0
        rem_mm = stk_mm = new_mm = mixed_cnt = 0
        new_seq_offsets = defaultdict(int)
        stock_seq_offsets = defaultdict(int)
        for w_idx in range(0, len(ordered), win_size):
            chunk = ordered[w_idx:w_idx + win_size]
            b_meta = _build_bins_for_segs(
                chunk, rem_pool, stk_pool,
                new_seq_offsets=new_seq_offsets,
                stock_seq_offsets=stock_seq_offsets,
            )
            w_res = _solve_window_cpsat(
                chunk, b_meta, trim_total, min_reus, tray_mix_penalty,
                max(0.8, float(time_limit_sec) / max(1, math.ceil(len(ordered) / win_size))),
                t0, allow_cross_tier_mix=allow_cross_tier_mix,
                max_mix_date_gap_days=gap_days,
            )
            if w_res.get('status') not in ('OPTIMAL', 'FEASIBLE'):
                return w_res
            # 从剩余池中扣减本窗已消耗的余料与不定尺母料，并递增全局母管序号避免跨窗重号
            used_rem_ids = {bn['bin_id'] for bn in w_res['bins'] if bn['type'] == 'remnant'}
            rem_pool = [r for r in rem_pool if str(r['id']) not in used_rem_ids]
            stk_used_by_src = defaultdict(int)
            for bn in w_res['bins']:
                if bn['type'] == 'stock_pool':
                    sid_k = str(bn.get('source_stock_id') or bn['bin_id'].split('#')[0])
                    stk_used_by_src[sid_k] += 1
                    stock_seq_offsets[sid_k] += 1
                elif bn['type'] == 'new_stock':
                    new_seq_offsets[int(round(float(bn.get('stock_len_mm') or 0)))] += 1
            next_stk = []
            for st in stk_pool:
                sid = str(st.get('source_stock_id') or st.get('id') or '')
                left = int(st.get('qty', 1) or 1) - stk_used_by_src.get(sid, 0)
                if left > 0:
                    st['qty'] = left
                    next_stk.append(st)
            stk_pool = next_stk

            all_bins.extend(w_res['bins'])
            all_reus.extend(w_res['new_reusable_remnants'])
            used_rem_cnt += w_res['used_remnants']
            stk_cnt += w_res['stock_pool_used']
            new_cnt += w_res['new_stock_used']
            rem_mm += w_res['reused_remnant_mm']
            stk_mm += w_res['stock_pool_mm']
            new_mm += w_res['new_stock_mm']
            mixed_cnt += w_res['mixed_tray_bins']

        all_bins.sort(key=lambda bn: (
            bn.get('install_req_date') or '9999-12-31',
            int(bn.get('surface_tier') or 3),
            bn.get('bin_id', ''),
        ))
        # 全局连续重编 new_stock 与 stock_pool 母管编号，彻底消除跨窗/非连续解导致的重号
        _new_cnt_by_len = defaultdict(int)
        _stk_cnt_by_src = defaultdict(int)
        _reus_list = []
        for bn in all_bins:
            if bn.get('type') == 'new_stock':
                fl = int(round(float(bn.get('stock_len_mm') or 0)))
                _new_cnt_by_len[fl] += 1
                seq_k = _new_cnt_by_len[fl]
                bn['bin_id'] = ('NEW-%02d' % seq_k) if len(cand_lens) == 1 else ('NEW%d-%02d' % (fl, seq_k))
            elif bn.get('type') == 'stock_pool':
                base_id = str(bn.get('bin_id') or '').split('#')[0] or str(bn.get('source_stock_id') or 'STK')
                sid_k = str(bn.get('source_stock_id') or base_id)
                _stk_cnt_by_src[sid_k] += 1
                bn['bin_id'] = '%s#%d' % (base_id, _stk_cnt_by_src[sid_k])
            if bn.get('reusable') and float(bn.get('offcut_mm') or 0) > 0:
                _reus_list.append({
                    'source_bin': bn['bin_id'],
                    'len_mm': bn['offcut_mm'],
                    'heat_no': bn.get('heat_no', ''),
                    'material_code': segs[0].get('material_code', '') if segs else '',
                    'wall_thk': segs[0].get('wall_thk', '') if segs else '',
                })
        all_reus = _reus_list
        tot_demand = sum(bn['used_len_mm'] for bn in all_bins)
        tot_consumed = sum(bn['stock_len_mm'] for bn in all_bins)
        return {
            'status': 'FEASIBLE',
            'solver': 'CP-SAT-WINDOWED',
            'elapsed_ms': int((time.time() - t0) * 1000),
            'bins': all_bins,
            'total_demand_mm': tot_demand,
            'total_consumed_mm': tot_consumed,
            'used_remnants': used_rem_cnt,
            'stock_pool_used': stk_cnt,
            'new_stock_used': new_cnt,
            'reused_remnant_mm': rem_mm,
            'stock_pool_mm': stk_mm,
            'new_stock_mm': new_mm,
            'utilization_pct': round(tot_demand * 100.0 / tot_consumed, 2) if tot_consumed > 0 else 0.0,
            'mixed_tray_bins': mixed_cnt,
            'new_reusable_remnants': all_reus,
            'oversize_segments': oversize_segments,
        }

    bins_meta = _build_bins_for_segs(segs, remnants, stock_items)
    res = _solve_window_cpsat(
        segs, bins_meta, trim_total, min_reus, tray_mix_penalty,
        time_limit_sec, t0, allow_cross_tier_mix=allow_cross_tier_mix,
        max_mix_date_gap_days=gap_days,
    )
    res['oversize_segments'] = oversize_segments
    return res


def _group_key_of(item):
    """唯一规格分组键：有材料编码优先按 (MC, material_code, d) 严格匹配，否则按 (MAT, d, 净材质, norm_wt)。"""
    d_val = round(float(item.get('d') or 0.0), 4)
    mc = _norm_text(item.get('material_code'))
    if mc:
        return ('MC', mc, d_val)
    mat_raw = str(item.get('mat') or '')
    mat = _strip_nps_suffix(mat_raw)
    wt = _extract_wall_thk(item.get('wall_thk'), mat_raw)
    return ('MAT', d_val, mat, wt)


def optimize_batch(segments_all, remnants_all=None, stock_length_mm=6000, kerf_mm=3,
                   min_reusable_mm=500, tray_mix_penalty=500, time_limit_sec=3.0,
                   trim_head_mm=0, trim_tail_mm=0, stock_items_all=None,
                   fallback_lengths_mm=None, device_resolver=None, allow_cross_tier_mix=True,
                   max_mix_date_gap_days=7, bevel_extra_kerf=True, isolate_oversize=False):
    """按材料编码优先（无编码则按 d+材质+壁厚）分组执行余料+不定尺联合套料，并与零余料基线对比降本效果。"""
    by_key = defaultdict(list)
    key_meta = {}
    for s in (segments_all or []):
        key = _group_key_of(s)
        by_key[key].append(s)
        if key not in key_meta:
            key_meta[key] = {
                'd': float(s['d']),
                'mat': str(s.get('mat') or ''),
                'material_code': _norm_text(s.get('material_code')),
                'wall_thk': _extract_wall_thk(s.get('wall_thk'), s.get('mat') or ''),
            }

    rem_by_key = defaultdict(list)
    legacy_rems = []  # 无材料编码的车间报工/历史余料，支持按 (d, 净材质, 壁厚) 回退匹配
    for r in (remnants_all or []):
        rk = _group_key_of(r)
        rem_by_key[rk].append(r)
        if not _norm_text(r.get('material_code')):
            r_d = round(float(r.get('d') or 0.0), 4)
            r_mat = _strip_nps_suffix(r.get('mat'))
            r_wt = _extract_wall_thk(r.get('wall_thk'), r.get('mat') or '')
            legacy_rems.append((r, r_d, r_mat, r_wt))
    claimed_legacy_ids = set()

    stk_by_key = defaultdict(list)
    for st in (stock_items_all or []):
        stk_by_key[_group_key_of(st)].append(st)

    groups_out = []
    tot_demand = tot_consumed = tot_rem = tot_stk = tot_new = 0
    tot_rem_mm = tot_stk_mm = tot_new_mm = tot_mixed = 0
    baseline_new_mm = 0
    all_reusable = []
    all_oversize = []

    for key, segs in sorted(by_key.items(), key=lambda kv: (kv[0][0], str(kv[0]))):
        km = key_meta[key]
        d, mat = km['d'], km['mat']
        rems = list(rem_by_key.get(key, []))
        # 车间报工余料（无 material_code）按 (管径d + 净材质 + 壁厚兼容) 回退匹配，且全局互斥不重复分配
        g_d_r = round(float(d or 0.0), 4)
        g_mat_clean = _strip_nps_suffix(mat)
        g_wt_clean = km['wall_thk']
        existing_rids = {str(x.get('id') or '') for x in rems}
        for lr, lr_d, lr_mat, lr_wt in legacy_rems:
            lrid = str(lr.get('id') or '')
            if lrid in existing_rids or lrid in claimed_legacy_ids:
                continue
            if lr_d == g_d_r and lr_mat and g_mat_clean and lr_mat == g_mat_clean:
                if (not lr_wt) or (not g_wt_clean) or (lr_wt == g_wt_clean):
                    rems.append(lr)
                    existing_rids.add(lrid)
                    claimed_legacy_ids.add(lrid)
        stks = stk_by_key.get(key, [])
        dev_cfg = device_resolver(d, mat) if callable(device_resolver) else {}
        g_kerf = dev_cfg.get('kerf_mm', kerf_mm)
        g_trim_h = dev_cfg.get('trim_head_mm', trim_head_mm)
        g_trim_t = dev_cfg.get('trim_tail_mm', trim_tail_mm)
        g_min_r = dev_cfg.get('min_reusable_mm', min_reusable_mm)
        g_mix_p = dev_cfg.get('tray_mix_penalty', tray_mix_penalty)
        g_fallbacks = dev_cfg.get('fallback_lengths_mm', fallback_lengths_mm)
        g_stock_len = (g_fallbacks[0] if g_fallbacks else stock_length_mm)
        g_cross_tier = dev_cfg.get('allow_cross_tier_mix', allow_cross_tier_mix)
        g_gap_days = dev_cfg.get('max_mix_date_gap_days', max_mix_date_gap_days)

        res = optimize_group(
            segs, remnants=rems, stock_length_mm=g_stock_len,
            kerf_mm=g_kerf, min_reusable_mm=g_min_r,
            tray_mix_penalty=g_mix_p, time_limit_sec=time_limit_sec,
            trim_head_mm=g_trim_h, trim_tail_mm=g_trim_t,
            stock_items=stks, fallback_lengths_mm=g_fallbacks,
            allow_cross_tier_mix=bool(g_cross_tier),
            max_mix_date_gap_days=int(g_gap_days or 0),
            bevel_extra_kerf=bevel_extra_kerf,
            isolate_oversize=isolate_oversize,
            d_val=d,
        )
        base_usable = max(1, int(round(float(g_stock_len))) - int(round(float(g_trim_h) + float(g_trim_t))))
        base_needs = [
            int(round(float(s['len_mm']))) + _seg_eff_kerf(s, int(round(float(g_kerf))), d, bevel_extra_kerf)
            for s in segs
            if int(round(float(s['len_mm']))) + _seg_eff_kerf(s, int(round(float(g_kerf))), d, bevel_extra_kerf) <= base_usable
        ]
        base_bins = _ffd_upper_bound(base_needs, base_usable)
        baseline_new_mm += base_bins * int(round(float(g_stock_len)))

        if res.get('status') in ('OPTIMAL', 'FEASIBLE'):
            tot_demand += res['total_demand_mm']
            tot_consumed += res['total_consumed_mm']
            tot_rem += res['used_remnants']
            tot_stk += res.get('stock_pool_used', 0)
            tot_new += res['new_stock_used']
            tot_rem_mm += res['reused_remnant_mm']
            tot_stk_mm += res.get('stock_pool_mm', 0)
            tot_new_mm += res['new_stock_mm']
            tot_mixed += res.get('mixed_tray_bins', 0)
            for rr in res.get('new_reusable_remnants', []):
                all_reusable.append({
                    'd': d, 'mat': mat,
                    'material_code': km['material_code'],
                    'wall_thk': km['wall_thk'],
                    **rr,
                })
        for ov in res.get('oversize_segments', []):
            all_oversize.append({'d': d, 'mat': mat, 'material_code': km['material_code'], **ov})

        groups_out.append({
            'd': d,
            'mat': mat,
            'material_code': km['material_code'],
            'wall_thk': km['wall_thk'],
            'device_code': dev_cfg.get('device_code', ''),
            'device_name': dev_cfg.get('device_name', ''),
            'device_params': {
                'kerf_mm': float(g_kerf),
                'trim_head_mm': float(g_trim_h),
                'trim_tail_mm': float(g_trim_t),
                'min_reusable_mm': float(g_min_r),
            },
            'segment_count': len(segs),
            'available_remnants': len(rems),
            'available_stock_pool': sum(int(x.get('qty', 1) or 1) for x in stks),
            **res,
        })

    saving_pct = round((baseline_new_mm - tot_new_mm) * 100.0 / baseline_new_mm, 2) if baseline_new_mm > 0 else 0.0
    return {
        'ok': all(g.get('status') in ('OPTIMAL', 'FEASIBLE', 'EMPTY') for g in groups_out),
        'group_count': len(groups_out),
        'total_demand_mm': tot_demand,
        'total_consumed_mm': tot_consumed,
        'overall_utilization_pct': round(tot_demand * 100.0 / tot_consumed, 2) if tot_consumed > 0 else 0.0,
        'used_remnants': tot_rem,
        'stock_pool_used': tot_stk,
        'new_stock_used': tot_new,
        'reused_remnant_mm': tot_rem_mm,
        'stock_pool_mm': tot_stk_mm,
        'new_stock_mm': tot_new_mm,
        # 兼容旧契约：aps_web/app.js 与既有回归仍读取 optimized_new_stock_mm
        'optimized_new_stock_mm': tot_new_mm,
        'baseline_new_stock_mm': baseline_new_mm,
        'new_steel_saved_mm': max(0, baseline_new_mm - tot_new_mm),
        'new_steel_saving_pct': saving_pct,
        'mixed_tray_bins': tot_mixed,
        'new_reusable_count': len(all_reusable),
        'new_reusable_mm': sum(x['len_mm'] for x in all_reusable),
        'new_reusable_remnants': all_reusable,
        'oversize_segments': all_oversize,
        'groups': groups_out,
    }
