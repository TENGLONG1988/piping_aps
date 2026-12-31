# -*- coding: utf-8 -*-
"""海工项目（如 F502HULL）看板聚合视图扩展与自动挂载模块。"""
import json
import re
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlparse

from . import project as pj
from . import project_offshore_io as pio
from .project import (
    CATEGORY_LABELS,
    STAGE_LABEL,
    STATUS_LABELS,
    _build_anomaly_where,
    _days_between,
    _is_surface_treated,
    _short_block,
    _to_float,
    today_str,
)
from .project_offshore_io import _extract_contractor, get_project_config

ANOMALY_DEFS = pj.ANOMALY_DEFS


def list_projects(c):
    rows = c.execute("""
SELECT s.project_no,
       COUNT(*) AS total_rows,
       SUM(CASE WHEN s.is_excluded=0 THEN 1 ELSE 0 END) AS effective_rows,
       SUM(CASE WHEN s.is_excluded=0 THEN s.weight_kg ELSE 0 END) AS weight_kg,
       SUM(CASE WHEN s.is_excluded=0 AND s.handover_date!='' THEN 1 ELSE 0 END) AS handover_cnt,
       SUM(CASE WHEN s.is_excluded=0 AND s.handover_date!='' THEN s.weight_kg ELSE 0 END) AS handover_wt,
       SUM(CASE WHEN s.is_excluded=0 THEN COALESCE(s.inch_dia, 0) ELSE 0 END) AS total_inch,
       SUM(CASE WHEN s.is_excluded=0 AND s.handover_date!='' THEN COALESCE(s.inch_dia, 0) ELSE 0 END) AS handover_inch
FROM project_spools s
WHERE s.is_active=1
GROUP BY s.project_no
ORDER BY s.project_no ASC
""").fetchall()
    out = []
    for proj, tot, eff, wt, hc, hwt, tinch, hinch in rows:
        b = c.execute(
            'SELECT id, filename, imported_by, imported_at, ref_date FROM project_import_batches WHERE project_no=? ORDER BY id DESC LIMIT 1',
            (proj,),
        ).fetchone()
        db = None
        try:
            db = c.execute(
                'SELECT id, filename, imported_by, imported_at, import_mode, total_rows, matched_pallets '
                'FROM project_demand_batches WHERE project_no=? ORDER BY id DESC LIMIT 1',
                (proj,),
            ).fetchone()
        except sqlite3.OperationalError:
            db = None
        cfg = get_project_config(c, proj)
        out.append({
            'project_no': proj, 'project_type': cfg['project_type'], 'team_rule': cfg['team_rule'],
            'wip_warn_days': cfg['wip_warn_days'], 'wip_overdue_days': cfg['wip_overdue_days'],
            'total_rows': tot, 'effective_rows': eff, 'weight_ton': round((wt or 0) / 1000.0, 2),
            'total_inch': round(tinch or 0.0, 1),
            'handover_cnt': hc, 'handover_pct': round(hc * 100.0 / eff, 1) if eff else 0.0,
            'handover_wt_pct': round((hwt or 0) * 100.0 / wt, 1) if wt else 0.0,
            'handover_inch_pct': round((hinch or 0) * 100.0 / tinch, 1) if tinch else 0.0,
            'last_batch': {'id': b[0], 'filename': b[1], 'imported_by': b[2], 'imported_at': b[3], 'ref_date': b[4]} if b else None,
            'last_demand_batch': {
                'id': db[0], 'filename': db[1], 'imported_by': db[2], 'imported_at': db[3],
                'import_mode': db[4], 'total_rows': db[5], 'matched_pallets': db[6],
            } if db else None,
        })
    users = []
    try:
        urows = c.execute("SELECT name, email, role FROM auth_users WHERE role IN ('admin','editor','viewer') ORDER BY name").fetchall()
        users = [{'name': r[0] or r[1], 'email': r[1], 'role': r[2]} for r in urows if r[0] or r[1]]
    except sqlite3.OperationalError:
        pass
    return {'projects': out, 'users': users}


def _pressure_band_label(val_str):
    v = _to_float(val_str, 0.0)
    if v <= 0:
        return ''
    if v <= 15:
        return '≤15 bar'
    if v <= 22:
        return '15~22 bar'
    if v <= 30:
        return '22~30 bar'
    if v <= 50:
        return '30~50 bar'
    return '>50 bar'


def _project_filter_options(c, project_no):
    teams = [r[0] for r in c.execute(
        "SELECT DISTINCT assigned_team FROM project_spools WHERE project_no=? AND is_active=1 AND is_excluded=0 AND assigned_team!='' ORDER BY assigned_team",
        (project_no,),
    ).fetchall()]
    materials = [r[0] for r in c.execute(
        "SELECT material, COUNT(*) AS cnt FROM project_spools WHERE project_no=? AND is_active=1 AND is_excluded=0 AND material!='' GROUP BY material ORDER BY cnt DESC",
        (project_no,),
    ).fetchall()]
    stages = [r[0] for r in c.execute(
        "SELECT working_stage, COUNT(*) AS cnt FROM project_spools WHERE project_no=? AND is_active=1 AND is_excluded=0 AND working_stage!='' GROUP BY working_stage ORDER BY cnt DESC",
        (project_no,),
    ).fetchall()]
    areas = [r[0] for r in c.execute(
        "SELECT area1, COUNT(*) AS cnt FROM project_spools WHERE project_no=? AND is_active=1 AND is_excluded=0 AND area1!='' GROUP BY area1 ORDER BY cnt DESC",
        (project_no,),
    ).fetchall()]
    return {'teams': teams, 'materials': materials, 'working_stages': stages, 'areas': areas}


def build_overview(c, project_no, team='all', material='all', working_stage='all'):
    cfg = get_project_config(c, project_no)
    batches = c.execute(
        'SELECT id, filename, imported_by, imported_at, ref_date, added_cnt, progressed_cnt, removed_cnt, anomaly_cnt '
        'FROM project_import_batches WHERE project_no=? ORDER BY id DESC LIMIT 2',
        (project_no,),
    ).fetchall()
    last_batch = None
    ref_date = today_str()
    if batches:
        b = batches[0]
        ref_date = b[4] or today_str()
        last_batch = {
            'id': b[0], 'filename': b[1], 'imported_by': b[2], 'imported_at': b[3],
            'ref_date': ref_date, 'added_cnt': b[5], 'progressed_cnt': b[6],
            'removed_cnt': b[7], 'anomaly_cnt': b[8],
        }

    filter_options = _project_filter_options(c, project_no)

    where = ['project_no=?', 'is_active=1']
    params = [project_no]
    if team and team != 'all':
        where.append('assigned_team=?'); params.append(team)
    if material and material != 'all':
        if material == 'SS_ALL':
            where.append("(material IN ('SS','DSS','SDSS') OR material LIKE '%316%' OR material LIKE '%SS%')")
        else:
            where.append('material=?'); params.append(material)
    if working_stage and working_stage != 'all':
        where.append('working_stage=?'); params.append(working_stage)

    sql = f"""
SELECT spool_no, area1, area2, grand_block, block_no, fab_pallet, material, dn_mm, weight_kg,
       working_stage, assigned_team, current_stage, is_excluded,
       mat_ready_date, open_date,
       cut_date, fit_date, fit_qc_date, weld_date, weld_qc_date, ndt_date,
       test_date, test_pressure_actual, test_qc_date, test_report,
       release_date, release_sup_date, release_qc_date, release_report, handover_date,
       paint_in_date, paint_out_date, paint_handover_date,
       COALESCE(inch_dia, 0), COALESCE(revision, ''), COALESCE(dcr_no, ''),
       COALESCE(hoist_date, ''), COALESCE(hoist_team, ''),
       COALESCE(install_fit_date, ''), COALESCE(install_weld_date, ''), COALESCE(install_ndt_date, ''),
       COALESCE(install_done_date, ''), COALESCE(install_team, ''), COALESCE(install_team_detail, ''),
       COALESCE(length_mm, 0), COALESCE(in_surface, ''), COALESCE(out_surface, '')
FROM project_spools WHERE {' AND '.join(where)}
"""
    rows = c.execute(sql, params).fetchall()

    total_all = len(rows)
    excluded_cnt = eff_cnt = 0
    total_wt = total_inch = 0.0
    funnel_keys = (
        'mat_ready', 'open', 'cut', 'fit', 'weld', 'ndt', 'test',
        'release', 'handover', 'paint_in', 'paint_out', 'hoist', 'install_done',
    )
    funnel = {k: {'cnt': 0, 'wt': 0.0, 'inch': 0.0} for k in funnel_keys}
    wip_ages = defaultdict(list)
    wip_counts = Counter()
    wip_weights = defaultdict(float)
    wip_inches = defaultdict(float)
    rel_sup_cnt = rel_qc_cnt = 0
    fit_qc_cnt = weld_qc_cnt = test_qc_cnt = test_rep_cnt = rel_rep_cnt = 0
    inst_fit_cnt = inst_weld_cnt = inst_ndt_cnt = 0
    wait_hoist_cnt = wait_install_cnt = 0
    wait_hoist_wt = wait_install_wt = 0.0

    teams = defaultdict(lambda: {
        'total': 0, 'wt': 0.0, 'inch': 0.0,
        'cut': 0, 'fit': 0, 'weld': 0, 'release': 0, 'handover': 0, 'hand_wt': 0.0, 'hand_inch': 0.0,
        'wip_cnt': 0, 'wip_wt': 0.0, 'wip_overdue_7d': 0, 'wip_overdue_14d': 0,
        'st_not_started': 0, 'st_cut': 0, 'st_fit': 0, 'st_weld': 0, 'st_release': 0, 'st_handover': 0,
    })
    areas = defaultdict(lambda: {
        'total': 0, 'wt': 0.0, 'inch': 0.0,
        'not_started': 0, 'cut': 0, 'fit': 0, 'weld': 0, 'release': 0, 'handover': 0, 'hand_wt': 0.0, 'hand_inch': 0.0,
        'hoist': 0, 'install_done': 0, 'wip_overdue_7d': 0,
        'children': defaultdict(lambda: {
            'total': 0, 'wt': 0.0, 'inch': 0.0,
            'not_started': 0, 'cut': 0, 'fit': 0, 'weld': 0, 'release': 0, 'handover': 0, 'hand_wt': 0.0, 'hand_inch': 0.0,
            'hoist': 0, 'install_done': 0,
        }),
    })
    pallets = defaultdict(lambda: {
        'area1': '', 'block': '', 'total': 0, 'wt': 0.0, 'inch': 0.0,
        'not_started': 0, 'cut': 0, 'fit': 0, 'weld': 0, 'release': 0, 'handover': 0, 'hand_wt': 0.0,
        'hoist': 0, 'install_done': 0,
    })
    blocks = defaultdict(lambda: {
        'area1': '', 'block': '', 'total': 0, 'wt': 0.0, 'inch': 0.0,
        'not_started': 0, 'cut': 0, 'fit': 0, 'weld': 0, 'release': 0, 'handover': 0, 'hand_wt': 0.0,
        'hoist': 0, 'install_done': 0,
    })
    daily = defaultdict(lambda: {'cut': 0, 'fit': 0, 'weld': 0, 'release': 0, 'handover': 0, 'handover_wt': 0.0, 'hoist': 0, 'install_done': 0})

    inst_teams = defaultdict(lambda: {'total': 0, 'wt': 0.0, 'inch': 0.0, 'handover': 0, 'hoist': 0, 'install_done': 0, 'install_inch': 0.0})
    ws_field = defaultdict(lambda: {'total': 0, 'wt': 0.0, 'inch': 0.0, 'handover': 0, 'hoist': 0, 'install_done': 0})
    dcr_map = defaultdict(lambda: {'cnt': 0, 'wt': 0.0, 'inch': 0.0, 'handover': 0, 'install_done': 0})
    rev_counter = Counter()
    press_bands = Counter()

    w_warn, w_over = cfg['wip_warn_days'], cfg['wip_overdue_days']
    wip_over_7 = wip_over_14 = 0
    has_paint_data = has_field_data = has_report_data = has_dcr_data = has_surface_data = has_length_data = False
    dcr_spools = revised_spools = 0

    for (
        sp, a1, a2, gb, blk, pal, mat, dn, wt, ws_stage, asg_team, cur_st, is_ex,
        d_mat, d_open,
        d_cut, d_fit, d_fqc, d_weld, d_wqc, d_ndt,
        d_test, p_act, d_tqc, t_rep,
        d_rel, d_rsup, d_rqc, r_rep, d_hand,
        d_pin, d_pout, d_phand,
        inch_v, rev_s, dcr_s,
        d_hoist, h_team,
        d_ifit, d_iweld, d_indt,
        d_idone, i_team, i_team_det,
        len_mm, in_sf, out_sf
    ) in rows:
        if is_ex:
            excluded_cnt += 1
            continue
        eff_cnt += 1
        wt = float(wt or 0)
        inch_v = float(inch_v or 0)
        total_wt += wt
        total_inch += inch_v
        if float(len_mm or 0) > 0:
            has_length_data = True
        if _is_surface_treated(in_sf) or _is_surface_treated(out_sf):
            has_surface_data = True
        if t_rep or r_rep or d_tqc or d_fqc or d_wqc:
            has_report_data = True
        if d_hoist or d_idone or i_team or d_ifit or d_iweld:
            has_field_data = True

        if d_mat: funnel['mat_ready']['cnt'] += 1; funnel['mat_ready']['wt'] += wt; funnel['mat_ready']['inch'] += inch_v
        if d_open: funnel['open']['cnt'] += 1; funnel['open']['wt'] += wt; funnel['open']['inch'] += inch_v
        if d_cut: funnel['cut']['cnt'] += 1; funnel['cut']['wt'] += wt; funnel['cut']['inch'] += inch_v; daily[d_cut]['cut'] += 1
        if d_fit:
            funnel['fit']['cnt'] += 1; funnel['fit']['wt'] += wt; funnel['fit']['inch'] += inch_v; daily[d_fit]['fit'] += 1
            if d_fqc: fit_qc_cnt += 1
        if d_weld:
            funnel['weld']['cnt'] += 1; funnel['weld']['wt'] += wt; funnel['weld']['inch'] += inch_v; daily[d_weld]['weld'] += 1
            if d_wqc: weld_qc_cnt += 1
        if d_ndt:
            funnel['ndt']['cnt'] += 1; funnel['ndt']['wt'] += wt; funnel['ndt']['inch'] += inch_v
        if d_test:
            funnel['test']['cnt'] += 1; funnel['test']['wt'] += wt; funnel['test']['inch'] += inch_v
            if d_tqc: test_qc_cnt += 1
            if t_rep: test_rep_cnt += 1
            pb = _pressure_band_label(p_act)
            if pb: press_bands[pb] += 1
        if d_rel:
            funnel['release']['cnt'] += 1; funnel['release']['wt'] += wt; funnel['release']['inch'] += inch_v; daily[d_rel]['release'] += 1
            if d_rsup: rel_sup_cnt += 1
            if d_rqc: rel_qc_cnt += 1
            if r_rep: rel_rep_cnt += 1
        if d_hand:
            funnel['handover']['cnt'] += 1; funnel['handover']['wt'] += wt; funnel['handover']['inch'] += inch_v
            daily[d_hand]['handover'] += 1; daily[d_hand]['handover_wt'] += wt
            if not d_hoist: wait_hoist_cnt += 1; wait_hoist_wt += wt
        if d_pin: has_paint_data = True; funnel['paint_in']['cnt'] += 1; funnel['paint_in']['wt'] += wt; funnel['paint_in']['inch'] += inch_v
        if d_pout: has_paint_data = True; funnel['paint_out']['cnt'] += 1; funnel['paint_out']['wt'] += wt; funnel['paint_out']['inch'] += inch_v
        if d_hoist:
            funnel['hoist']['cnt'] += 1; funnel['hoist']['wt'] += wt; funnel['hoist']['inch'] += inch_v; daily[d_hoist]['hoist'] += 1
            if not d_idone: wait_install_cnt += 1; wait_install_wt += wt
        if d_ifit: inst_fit_cnt += 1
        if d_iweld: inst_weld_cnt += 1
        if d_indt: inst_ndt_cnt += 1
        if d_idone:
            funnel['install_done']['cnt'] += 1; funnel['install_done']['wt'] += wt; funnel['install_done']['inch'] += inch_v; daily[d_idone]['install_done'] += 1

        if dcr_s:
            has_dcr_data = True
            dcr_spools += 1
            dm = dcr_map[dcr_s]
            dm['cnt'] += 1; dm['wt'] += wt; dm['inch'] += inch_v
            if d_hand: dm['handover'] += 1
            if d_idone: dm['install_done'] += 1
        rev_norm = (rev_s or '00').strip()
        rev_counter[rev_norm] += 1
        if rev_norm not in ('', '0', '00', '000'):
            revised_spools += 1
            has_dcr_data = True

        wip_counts[cur_st] += 1; wip_weights[cur_st] += wt; wip_inches[cur_st] += inch_v
        age = None
        if cur_st in ('cut', 'fit', 'weld', 'release'):
            st_dt = {'cut': d_cut, 'fit': d_fit, 'weld': d_weld, 'release': d_rel}[cur_st]
            age = _days_between(st_dt, ref_date)
            if age is not None:
                wip_ages[cur_st].append(age)
                if age > w_warn: wip_over_7 += 1
                if age > w_over: wip_over_14 += 1

        tm = teams[asg_team or '未分配']
        tm['total'] += 1; tm['wt'] += wt; tm['inch'] += inch_v
        st_key = 'st_' + cur_st
        if st_key in tm: tm[st_key] += 1
        if cur_st in ('cut', 'fit', 'weld', 'release'):
            tm['wip_cnt'] += 1; tm['wip_wt'] += wt
            if age is not None:
                if age > w_warn: tm['wip_overdue_7d'] += 1
                if age > w_over: tm['wip_overdue_14d'] += 1
        if d_cut: tm['cut'] += 1
        if d_fit: tm['fit'] += 1
        if d_weld: tm['weld'] += 1
        if d_rel: tm['release'] += 1
        if d_hand: tm['handover'] += 1; tm['hand_wt'] += wt; tm['hand_inch'] += inch_v

        ar = areas[a1 or '未分区']
        ar['total'] += 1; ar['wt'] += wt; ar['inch'] += inch_v; ar[cur_st] += 1
        if age is not None and age > w_warn: ar['wip_overdue_7d'] += 1
        if d_hand: ar['hand_wt'] += wt; ar['hand_inch'] += inch_v
        if d_hoist: ar['hoist'] += 1
        if d_idone: ar['install_done'] += 1
        sub = ar['children'][a2 or _short_block(blk) or '未分子区']
        sub['total'] += 1; sub['wt'] += wt; sub['inch'] += inch_v; sub[cur_st] += 1
        if d_hand: sub['hand_wt'] += wt; sub['hand_inch'] += inch_v
        if d_hoist: sub['hoist'] += 1
        if d_idone: sub['install_done'] += 1

        if pal:
            pl = pallets[pal]
            pl['area1'] = a1; pl['block'] = _short_block(blk); pl['total'] += 1; pl['wt'] += wt; pl['inch'] += inch_v
            if cur_st == 'not_started': pl['not_started'] += 1
            if d_cut: pl['cut'] += 1
            if d_fit: pl['fit'] += 1
            if d_weld: pl['weld'] += 1
            if d_rel: pl['release'] += 1
            if d_hand: pl['handover'] += 1; pl['hand_wt'] += wt
            if d_hoist: pl['hoist'] += 1
            if d_idone: pl['install_done'] += 1

        sb = _short_block(blk)
        if sb:
            bl = blocks[sb]
            bl['area1'] = a1; bl['block'] = sb; bl['total'] += 1; bl['wt'] += wt; bl['inch'] += inch_v
            if cur_st == 'not_started': bl['not_started'] += 1
            if d_cut: bl['cut'] += 1
            if d_fit: bl['fit'] += 1
            if d_weld: bl['weld'] += 1
            if d_rel: bl['release'] += 1
            if d_hand: bl['handover'] += 1; bl['hand_wt'] += wt
            if d_hoist: bl['hoist'] += 1
            if d_idone: bl['install_done'] += 1

        it_name = _extract_contractor(i_team or i_team_det or h_team) or '未分配外场班组'
        if i_team or i_team_det or h_team or d_hoist or d_idone:
            itm = inst_teams[it_name]
            itm['total'] += 1; itm['wt'] += wt; itm['inch'] += inch_v
            if d_hand: itm['handover'] += 1
            if d_hoist: itm['hoist'] += 1
            if d_idone: itm['install_done'] += 1; itm['install_inch'] += inch_v

        ws_k = ws_stage or '未标注'
        wsf = ws_field[ws_k]
        wsf['total'] += 1; wsf['wt'] += wt; wsf['inch'] += inch_v
        if d_hand: wsf['handover'] += 1
        if d_hoist: wsf['hoist'] += 1
        if d_idone: wsf['install_done'] += 1

    has_inch_dia = total_inch > 0
    has_pallet = len(pallets) > 0

    def _median(arr):
        if not arr: return 0
        s = sorted(arr); n = len(s)
        return s[n // 2] if n % 2 else round((s[n // 2 - 1] + s[n // 2]) / 2.0, 1)

    funnel_steps = []
    stage_defs = [('cut', '下料'), ('fit', '组对'), ('weld', '焊接'), ('release', '放行'), ('handover', '交接集配')]
    if has_paint_data: stage_defs += [('paint_in', '进涂'), ('paint_out', '出涂')]
    max_wip_key = ''
    max_wip_cnt = 0
    for wk in ('cut', 'fit', 'weld', 'release'):
        if wip_counts[wk] > max_wip_cnt:
            max_wip_cnt = wip_counts[wk]
            max_wip_key = wk

    prev_cnt = eff_cnt
    for key, label in stage_defs:
        cnt = funnel[key]['cnt']; wt_t = round(funnel[key]['wt'] / 1000.0, 2); inch_s = round(funnel[key]['inch'], 1)
        ages = wip_ages.get(key, [])
        conv_pct = round(cnt * 100.0 / prev_cnt, 1) if prev_cnt else 0.0
        prev_cnt = cnt if key in ('cut', 'fit', 'weld', 'release', 'handover') else prev_cnt
        funnel_steps.append({
            'key': key, 'label': label, 'cum_cnt': cnt,
            'cum_pct': round(cnt * 100.0 / eff_cnt, 1) if eff_cnt else 0.0,
            'cum_wt_t': wt_t, 'cum_wt_pct': round(funnel[key]['wt'] * 100.0 / total_wt, 1) if total_wt else 0.0,
            'cum_inch': inch_s, 'cum_inch_pct': round(funnel[key]['inch'] * 100.0 / total_inch, 1) if total_inch else 0.0,
            'wip_cnt': wip_counts[key] if key != 'handover' else 0,
            'wip_wt_t': round(wip_weights[key] / 1000.0, 2) if key != 'handover' else 0.0,
            'median_dwell': _median(ages),
            'overdue_7d': sum(1 for a in ages if a > w_warn),
            'overdue_14d': sum(1 for a in ages if a > w_over),
            'conv_pct': conv_pct,
            'is_bottleneck': bool(max_wip_cnt > 0 and key == max_wip_key),
        })

    def _bar_item(key, label, grp, cnt, wt, inch_v, filled=True, f_extra=None):
        fe = f_extra or {}
        return {
            'key': key, 'label': label, 'group': grp,
            'cnt': cnt, 'cnt_pct': round(cnt * 100.0 / eff_cnt, 1) if eff_cnt else 0.0,
            'wt_t': round(wt / 1000.0, 2), 'wt_pct': round(wt * 100.0 / total_wt, 1) if total_wt else 0.0,
            'inch': round(inch_v, 1), 'inch_pct': round(inch_v * 100.0 / total_inch, 1) if total_inch else 0.0,
            'filled': filled,
            'wip_cnt': fe.get('wip_cnt', 0), 'wip_wt_t': fe.get('wip_wt_t', 0.0), 'median_dwell': fe.get('median_dwell', 0),
            'overdue_7d': fe.get('overdue_7d', 0), 'overdue_14d': fe.get('overdue_14d', 0),
            'is_bottleneck': fe.get('is_bottleneck', False),
        }

    process_bars = [_bar_item('issued', '发图', 'prep', eff_cnt, total_wt, total_inch, bool(eff_cnt > 0))]
    show_prep = (not has_field_data) or funnel['mat_ready']['cnt'] > 0 or funnel['open']['cnt'] > 0
    if show_prep:
        process_bars.append(_bar_item('mat_ready', '材料配齐', 'prep', funnel['mat_ready']['cnt'], funnel['mat_ready']['wt'], funnel['mat_ready']['inch'], funnel['mat_ready']['cnt'] > 0))
        process_bars.append(_bar_item('open', '开料', 'prep', funnel['open']['cnt'], funnel['open']['wt'], funnel['open']['inch'], funnel['open']['cnt'] > 0))
    for f in funnel_steps:
        if f['key'] == 'release' and has_report_data:
            if funnel['ndt']['cnt'] > 0:
                process_bars.append(_bar_item('ndt', 'NDT检验', 'qa', funnel['ndt']['cnt'], funnel['ndt']['wt'], funnel['ndt']['inch'], True))
            if funnel['test']['cnt'] > 0:
                process_bars.append(_bar_item('test', '车间试压', 'qa', funnel['test']['cnt'], funnel['test']['wt'], funnel['test']['inch'], True))
        grp = 'deliver' if f['key'] in ('handover', 'paint_in', 'paint_out') else 'fab'
        process_bars.append(_bar_item(f['key'], f['label'], grp, f['cum_cnt'], funnel[f['key']]['wt'], funnel[f['key']]['inch'], True, f))
    if has_field_data:
        process_bars.append(_bar_item('hoist', '外场吊装', 'field', funnel['hoist']['cnt'], funnel['hoist']['wt'], funnel['hoist']['inch'], True, {
            'wip_cnt': wait_hoist_cnt, 'wip_wt_t': round(wait_hoist_wt / 1000.0, 2),
        }))
        process_bars.append(_bar_item('install_done', '安装完成', 'field', funnel['install_done']['cnt'], funnel['install_done']['wt'], funnel['install_done']['inch'], True, {
            'wip_cnt': wait_install_cnt, 'wip_wt_t': round(wait_install_wt / 1000.0, 2),
        }))

    stage_dist = []
    for sk, slbl in (
        ('handover', '已交接集配'),
        ('release', '已放行待交接'),
        ('weld', '已焊接待放行'),
        ('fit', '已组对待焊接'),
        ('cut', '已下料待组对'),
        ('not_started', '未开始'),
    ):
        sc = wip_counts[sk]; sw = wip_weights[sk]; si = wip_inches[sk]
        stage_dist.append({
            'key': sk, 'label': slbl, 'cnt': sc,
            'cnt_pct': round(sc * 100.0 / eff_cnt, 1) if eff_cnt else 0.0,
            'wt_t': round(sw / 1000.0, 2),
            'wt_pct': round(sw * 100.0 / total_wt, 1) if total_wt else 0.0,
            'inch': round(si, 1),
            'inch_pct': round(si * 100.0 / total_inch, 1) if total_inch else 0.0,
        })

    team_rows = [{
        'team': tname, 'total': td['total'],
        'cnt_share': round(td['total'] * 100.0 / eff_cnt, 1) if eff_cnt else 0.0,
        'wt_t': round(td['wt'] / 1000.0, 2),
        'wt_share': round(td['wt'] * 100.0 / total_wt, 1) if total_wt else 0.0,
        'inch': round(td['inch'], 1),
        'inch_share': round(td['inch'] * 100.0 / total_inch, 1) if total_inch else 0.0,
        'cut': td['cut'], 'fit': td['fit'], 'weld': td['weld'], 'release': td['release'], 'handover': td['handover'],
        'handover_pct': round(td['handover'] * 100.0 / td['total'], 1) if td['total'] else 0.0,
        'hand_wt_t': round(td['hand_wt'] / 1000.0, 2),
        'hand_wt_pct': round(td['hand_wt'] * 100.0 / td['wt'], 1) if td['wt'] else 0.0,
        'hand_inch': round(td['hand_inch'], 1),
        'hand_inch_pct': round(td['hand_inch'] * 100.0 / td['inch'], 1) if td['inch'] else 0.0,
        'wip_cnt': td['wip_cnt'], 'wip_wt_t': round(td['wip_wt'] / 1000.0, 2),
        'wip_overdue_7d': td['wip_overdue_7d'], 'wip_overdue_14d': td['wip_overdue_14d'],
        'st_not_started': td['st_not_started'], 'st_cut': td['st_cut'], 'st_fit': td['st_fit'],
        'st_weld': td['st_weld'], 'st_release': td['st_release'], 'st_handover': td['st_handover'],
    } for tname, td in sorted(teams.items(), key=lambda kv: -kv[1]['wt'])]

    area_rows = []
    for a1, ad in sorted(areas.items(), key=lambda kv: -kv[1]['total']):
        children = [{
            'area2': a2, 'total': sd['total'], 'wt_t': round(sd['wt'] / 1000.0, 2), 'inch': round(sd['inch'], 1),
            'not_started': sd['not_started'], 'cut': sd['cut'], 'fit': sd['fit'],
            'weld': sd['weld'], 'release': sd['release'], 'handover': sd['handover'],
            'hoist': sd['hoist'], 'install_done': sd['install_done'],
            'handover_pct': round(sd['handover'] * 100.0 / sd['total'], 1) if sd['total'] else 0.0,
            'hand_wt_pct': round(sd['hand_wt'] * 100.0 / sd['wt'], 1) if sd['wt'] else 0.0,
            'hand_inch_pct': round(sd['hand_inch'] * 100.0 / sd['inch'], 1) if sd['inch'] else 0.0,
        } for a2, sd in sorted(ad['children'].items(), key=lambda kv: -kv[1]['total'])]
        area_rows.append({
            'area1': a1, 'total': ad['total'], 'wt_t': round(ad['wt'] / 1000.0, 2), 'inch': round(ad['inch'], 1),
            'not_started': ad['not_started'], 'cut': ad['cut'], 'fit': ad['fit'],
            'weld': ad['weld'], 'release': ad['release'], 'handover': ad['handover'],
            'hoist': ad['hoist'], 'install_done': ad['install_done'],
            'wip_overdue_7d': ad['wip_overdue_7d'],
            'handover_pct': round(ad['handover'] * 100.0 / ad['total'], 1) if ad['total'] else 0.0,
            'hand_wt_pct': round(ad['hand_wt'] * 100.0 / ad['wt'], 1) if ad['wt'] else 0.0,
            'hand_inch_pct': round(ad['hand_inch'] * 100.0 / ad['inch'], 1) if ad['inch'] else 0.0,
            'children': children,
        })

    # 托盘齐套统计；若台账无托盘号（如海工 F502HULL），自动按分段短号(block_no)统计分段齐套与尾项
    unit_map = pallets if has_pallet else blocks
    total_pallets = len(unit_map)
    complete_pallets = in_progress_pallets = not_started_pallets = near_complete_pallets = 0
    tail_pallets = []
    for unit_no, pd_info in unit_map.items():
        tot = pd_info['total']; hand = pd_info['handover']; rem = tot - hand
        pct = round(hand * 100.0 / tot, 1) if tot else 0.0
        if hand == tot and tot > 0:
            complete_pallets += 1
        elif pd_info['cut'] == 0 and pd_info['fit'] == 0:
            not_started_pallets += 1
        else:
            in_progress_pallets += 1
            if rem <= 5:
                near_complete_pallets += 1
            if hand > 0 or rem <= 5:
                tail_pallets.append({
                    'fab_pallet': unit_no, 'area1': pd_info['area1'], 'block': pd_info['block'],
                    'is_block_fallback': not has_pallet,
                    'total': tot, 'handover': hand, 'remaining': rem, 'handover_pct': pct,
                    'wt_t': round(pd_info['wt'] / 1000.0, 2), 'inch': round(pd_info['inch'], 1),
                    'not_started': pd_info['not_started'],
                    'cut': pd_info['cut'], 'fit': pd_info['fit'], 'weld': pd_info['weld'], 'release': pd_info['release'],
                    'hoist': pd_info['hoist'], 'install_done': pd_info['install_done'],
                })
    tail_pallets.sort(key=lambda x: (0 if x['remaining'] <= 5 else 1, -x['handover_pct'], x['remaining']))

    all_daily_dates = sorted(daily.keys())
    daily_dates = all_daily_dates[-14:]
    daily_trend = [{
        'date': d, 'cut': daily[d]['cut'], 'fit': daily[d]['fit'],
        'weld': daily[d]['weld'], 'release': daily[d]['release'],
        'handover': daily[d]['handover'], 'handover_wt_t': round(daily[d]['handover_wt'] / 1000.0, 2),
        'hoist': daily[d]['hoist'], 'install_done': daily[d]['install_done'],
    } for d in daily_dates]

    recent_7 = all_daily_dates[-7:]
    n7 = len(recent_7)
    rem_cnt = max(0, eff_cnt - funnel['handover']['cnt'])
    rem_wt_t = round(max(0.0, total_wt - funnel['handover']['wt']) / 1000.0, 2)
    avg_hand_7 = round(sum(daily[d]['handover'] for d in recent_7) / n7, 1) if n7 else 0.0
    avg_hand_wt_7 = round(sum(daily[d]['handover_wt'] for d in recent_7) / (1000.0 * n7), 2) if n7 else 0.0
    avg_cut_7 = round(sum(daily[d]['cut'] for d in recent_7) / n7, 1) if n7 else 0.0
    pace = {
        'active_days': n7, 'avg_cut': avg_cut_7, 'avg_handover': avg_hand_7,
        'avg_handover_wt_t': avg_hand_wt_7, 'remaining_cnt': rem_cnt, 'remaining_wt_t': rem_wt_t,
        'est_days_cnt': round(rem_cnt / avg_hand_7, 1) if avg_hand_7 > 0 else None,
        'bottleneck_stage': STAGE_LABEL.get(max_wip_key, '') if max_wip_cnt > 0 else '',
        'bottleneck_cnt': max_wip_cnt,
    }

    snaps = c.execute("""
SELECT snapshot_date, effective_spools, total_weight_kg, cut_cnt, fit_cnt, weld_cnt, release_cnt, handover_cnt, handover_wt
FROM project_import_snapshots WHERE project_no=? ORDER BY snapshot_date ASC
""", (project_no,)).fetchall()
    s_curve = [{
        'date': s[0], 'effective': s[1], 'total_wt_t': round((s[2] or 0) / 1000.0, 2),
        'cut': s[3], 'fit': s[4], 'weld': s[5], 'release': s[6], 'handover': s[7],
        'handover_wt_t': round((s[8] or 0) / 1000.0, 2),
    } for s in snaps]

    delta = None
    if len(snaps) >= 2:
        cur_s, prev_s = snaps[-1], snaps[-2]
        delta = {
            'prev_date': prev_s[0], 'handover_cnt': cur_s[7] - prev_s[7],
            'handover_wt_t': round(((cur_s[8] or 0) - (prev_s[8] or 0)) / 1000.0, 2),
            'cut_cnt': cur_s[3] - prev_s[3], 'fit_cnt': cur_s[4] - prev_s[4], 'weld_cnt': cur_s[5] - prev_s[5],
        }

    # 海工/外场专项汇总
    field_summary = None
    if has_field_data:
        by_inst_team = [{
            'team': tname, 'total': td['total'], 'wt_t': round(td['wt'] / 1000.0, 2), 'inch': round(td['inch'], 1),
            'handover': td['handover'], 'hoist': td['hoist'], 'install_done': td['install_done'],
            'hoist_pct': round(td['hoist'] * 100.0 / td['total'], 1) if td['total'] else 0.0,
            'install_pct': round(td['install_done'] * 100.0 / td['total'], 1) if td['total'] else 0.0,
            'install_inch': round(td['install_inch'], 1),
        } for tname, td in sorted(inst_teams.items(), key=lambda kv: -kv[1]['total'])[:12]]
        by_ws_stage = [{
            'stage': st, 'total': vd['total'], 'wt_t': round(vd['wt'] / 1000.0, 2), 'inch': round(vd['inch'], 1),
            'handover': vd['handover'], 'hoist': vd['hoist'], 'install_done': vd['install_done'],
            'handover_pct': round(vd['handover'] * 100.0 / vd['total'], 1) if vd['total'] else 0.0,
            'hoist_pct': round(vd['hoist'] * 100.0 / vd['total'], 1) if vd['total'] else 0.0,
            'install_pct': round(vd['install_done'] * 100.0 / vd['total'], 1) if vd['total'] else 0.0,
        } for st, vd in sorted(ws_field.items(), key=lambda kv: -kv[1]['total'])]
        field_summary = {
            'hoist_cnt': funnel['hoist']['cnt'],
            'hoist_pct': round(funnel['hoist']['cnt'] * 100.0 / eff_cnt, 1) if eff_cnt else 0.0,
            'hoist_wt_t': round(funnel['hoist']['wt'] / 1000.0, 2),
            'hoist_inch': round(funnel['hoist']['inch'], 1),
            'hoist_inch_pct': round(funnel['hoist']['inch'] * 100.0 / total_inch, 1) if total_inch else 0.0,
            'install_fit_cnt': inst_fit_cnt, 'install_weld_cnt': inst_weld_cnt, 'install_ndt_cnt': inst_ndt_cnt,
            'install_done_cnt': funnel['install_done']['cnt'],
            'install_done_pct': round(funnel['install_done']['cnt'] * 100.0 / eff_cnt, 1) if eff_cnt else 0.0,
            'install_done_wt_t': round(funnel['install_done']['wt'] / 1000.0, 2),
            'install_done_inch': round(funnel['install_done']['inch'], 1),
            'install_done_inch_pct': round(funnel['install_done']['inch'] * 100.0 / total_inch, 1) if total_inch else 0.0,
            'wait_hoist_cnt': wait_hoist_cnt,
            'wait_install_cnt': wait_install_cnt,
            'by_install_team': by_inst_team,
            'by_working_stage': by_ws_stage,
        }

    qa_summary = None
    if has_report_data:
        band_order = ('≤15 bar', '15~22 bar', '22~30 bar', '30~50 bar', '>50 bar')
        qa_summary = {
            'fit_total': funnel['fit']['cnt'], 'fit_qc_cnt': fit_qc_cnt,
            'fit_qc_pct': round(fit_qc_cnt * 100.0 / funnel['fit']['cnt'], 1) if funnel['fit']['cnt'] else 0.0,
            'weld_total': funnel['weld']['cnt'], 'weld_qc_cnt': weld_qc_cnt,
            'weld_qc_pct': round(weld_qc_cnt * 100.0 / funnel['weld']['cnt'], 1) if funnel['weld']['cnt'] else 0.0,
            'ndt_cnt': funnel['ndt']['cnt'],
            'ndt_pct': round(funnel['ndt']['cnt'] * 100.0 / eff_cnt, 1) if eff_cnt else 0.0,
            'test_cnt': funnel['test']['cnt'],
            'test_pct': round(funnel['test']['cnt'] * 100.0 / eff_cnt, 1) if eff_cnt else 0.0,
            'test_qc_cnt': test_qc_cnt, 'test_report_cnt': test_rep_cnt,
            'test_report_pct': round(test_rep_cnt * 100.0 / funnel['test']['cnt'], 1) if funnel['test']['cnt'] else 0.0,
            'release_cnt': funnel['release']['cnt'], 'release_qc_cnt': rel_qc_cnt, 'release_report_cnt': rel_rep_cnt,
            'release_report_pct': round(rel_rep_cnt * 100.0 / funnel['release']['cnt'], 1) if funnel['release']['cnt'] else 0.0,
            'pressure_bands': [{'band': b, 'cnt': press_bands[b]} for b in band_order if press_bands[b] > 0],
        }

    dcr_summary = None
    if has_dcr_data:
        top_dcrs = [{
            'dcr_no': dno, 'cnt': dm['cnt'], 'wt_t': round(dm['wt'] / 1000.0, 2), 'inch': round(dm['inch'], 1),
            'handover_pct': round(dm['handover'] * 100.0 / dm['cnt'], 1) if dm['cnt'] else 0.0,
            'install_pct': round(dm['install_done'] * 100.0 / dm['cnt'], 1) if dm['cnt'] else 0.0,
        } for dno, dm in sorted(dcr_map.items(), key=lambda kv: -kv[1]['cnt'])[:10]]
        by_rev = [{'rev': rv, 'cnt': cnt, 'pct': round(cnt * 100.0 / eff_cnt, 1) if eff_cnt else 0.0}
                  for rv, cnt in rev_counter.most_common(8)]
        dcr_summary = {
            'dcr_spools': dcr_spools,
            'dcr_pct': round(dcr_spools * 100.0 / eff_cnt, 1) if eff_cnt else 0.0,
            'unique_dcrs': len(dcr_map),
            'revised_spools': revised_spools,
            'revised_pct': round(revised_spools * 100.0 / eff_cnt, 1) if eff_cnt else 0.0,
            'excluded_cnt': excluded_cnt,
            'top_dcrs': top_dcrs,
            'by_revision': by_rev,
        }

    anom_cnt = c.execute('SELECT COUNT(*) FROM project_anomalies WHERE project_no=? AND is_active=1', (project_no,)).fetchone()[0]
    anom_p0 = c.execute("SELECT COUNT(*) FROM project_anomalies WHERE project_no=? AND is_active=1 AND severity='P0'", (project_no,)).fetchone()[0]
    wip_total = wip_counts['cut'] + wip_counts['fit'] + wip_counts['weld'] + wip_counts['release']
    wip_inch_tot = wip_inches['cut'] + wip_inches['fit'] + wip_inches['weld'] + wip_inches['release']
    return {
        'project_no': project_no, 'config': cfg, 'last_batch': last_batch, 'delta': delta,
        'capabilities': {
            'has_inch_dia': has_inch_dia, 'has_pallet': has_pallet, 'has_field_data': has_field_data,
            'has_report_data': has_report_data, 'has_dcr_data': has_dcr_data,
            'has_surface_data': has_surface_data, 'has_length_data': has_length_data,
        },
        'filter_options': filter_options,
        'pace': pace, 'stage_dist': stage_dist, 'process_bars': process_bars,
        'kpi': {
            'total_all': total_all, 'effective_cnt': eff_cnt, 'excluded_cnt': excluded_cnt,
            'total_wt_t': round(total_wt / 1000.0, 2),
            'total_inch': round(total_inch, 1),
            'handover_cnt': funnel['handover']['cnt'],
            'handover_pct': round(funnel['handover']['cnt'] * 100.0 / eff_cnt, 1) if eff_cnt else 0.0,
            'handover_wt_t': round(funnel['handover']['wt'] / 1000.0, 2),
            'handover_wt_pct': round(funnel['handover']['wt'] * 100.0 / total_wt, 1) if total_wt else 0.0,
            'handover_inch': round(funnel['handover']['inch'], 1),
            'handover_inch_pct': round(funnel['handover']['inch'] * 100.0 / total_inch, 1) if total_inch else 0.0,
            'not_started_cnt': wip_counts['not_started'], 'wip_total': wip_total,
            'wip_wt_t': round((wip_weights['cut'] + wip_weights['fit'] + wip_weights['weld'] + wip_weights['release']) / 1000.0, 2),
            'wip_inch': round(wip_inch_tot, 1),
            'wip_overdue_7d': wip_over_7, 'wip_overdue_14d': wip_over_14,
            'total_pallets': total_pallets, 'complete_pallets': complete_pallets,
            'in_progress_pallets': in_progress_pallets, 'not_started_pallets': not_started_pallets,
            'near_complete_pallets': near_complete_pallets,
            'pallet_complete_pct': round(complete_pallets * 100.0 / total_pallets, 1) if total_pallets else 0.0,
            'pallet_unit_label': '制作托盘' if has_pallet else '分段',
            'rel_sup_rate': round(rel_sup_cnt * 100.0 / funnel['release']['cnt'], 1) if funnel['release']['cnt'] else 0.0,
            'rel_qc_rate': round(rel_qc_cnt * 100.0 / funnel['release']['cnt'], 1) if funnel['release']['cnt'] else 0.0,
            'active_anomalies': anom_cnt, 'active_anomalies_p0': anom_p0,
        },
        'funnel': funnel_steps, 'teams': team_rows, 'areas': area_rows,
        'tail_pallets': tail_pallets[:30], 'daily_trend': daily_trend, 's_curve': s_curve,
        'field_summary': field_summary, 'qa_summary': qa_summary, 'dcr_summary': dcr_summary,
    }


def build_profile(c, project_no):
    cfg = get_project_config(c, project_no)
    rows = c.execute("""
SELECT area1, area2, grand_block, block_no, iso_alias, fab_pallet,
       material, dn_mm, length_mm, weight_kg, in_area_m2, out_area_m2,
       spool_type, pipe_grade, working_stage, process_system,
       in_surface, out_surface, surface_route, insulation_thick,
       rt_pct, ut_pct, mt_pct, pt_pct, shop_test_pressure,
       assigned_team, handover_date,
       COALESCE(inch_dia, 0), COALESCE(revision, ''), COALESCE(dcr_no, ''),
       COALESCE(test_date, ''), COALESCE(test_pressure_actual, ''), COALESCE(ndt_date, ''),
       COALESCE(hoist_date, ''), COALESCE(install_done_date, ''),
       COALESCE(install_team, ''), COALESCE(install_team_detail, '')
FROM project_spools
WHERE project_no=? AND is_active=1 AND is_excluded=0
""", (project_no,)).fetchall()

    eff_cnt = len(rows)
    if eff_cnt == 0:
        return {'project_no': project_no, 'config': cfg, 'empty': True}

    def _is_treated(val):
        s = (val or '').strip()
        return bool(s) and s not in ('无', '无要求', '不处理', '未标注', '-', '/', 'N/A', 'NA', 'NONE', 'none')

    def _new_bucket():
        return {'cnt': 0, 'wt': 0.0, 'inch': 0.0, 'hand': 0, 'area': 0.0}

    def _pack_buckets(bmap, limit=None, include_area=False):
        items = []
        for k, v in bmap.items():
            item = {
                'name': k,
                'cnt': v['cnt'],
                'cnt_pct': round(v['cnt'] * 100.0 / eff_cnt, 1),
                'wt_t': round(v['wt'] / 1000.0, 2),
                'wt_pct': round(v['wt'] * 100.0 / tot_wt, 1) if tot_wt else 0.0,
                'inch': round(v['inch'], 1),
                'inch_pct': round(v['inch'] * 100.0 / tot_inch, 1) if tot_inch else 0.0,
                'hand_pct': round(v['hand'] * 100.0 / v['cnt'], 1) if v['cnt'] else 0.0,
            }
            if include_area:
                item['area_m2'] = round(v['area'], 1)
            items.append(item)
        items.sort(key=lambda x: (-x['cnt'], -x['wt_t'], x['name']))
        return items[:limit] if limit else items

    a1s, a2s, gbs, blks, isos, pals = set(), set(), set(), set(), set(), set()
    weights, lengths = [], []
    tot_wt = tot_len = tot_in_area = tot_out_area = tot_inch = 0.0
    dn_map = defaultdict(lambda: {'cnt': 0, 'wt': 0.0, 'inch': 0.0, 'hand': 0, 'hand_wt': 0.0})
    dn_bands = [
        ('小管(≤DN50)', 0, 50, 'small'),
        ('中管(DN65-150)', 50.001, 150, 'medium'),
        ('大管(DN200-300)', 150.001, 300, 'large'),
        ('超大管(>DN300)', 300.001, 99999, 'xlarge'),
    ]
    band_stats = {lbl: {'label': lbl, 'key': bk, 'cnt': 0, 'wt': 0.0, 'inch': 0.0, 'hand': 0, 'hand_wt': 0.0} for lbl, _, _, bk in dn_bands}
    sys_map = defaultdict(lambda: {'cnt': 0, 'wt': 0.0, 'inch': 0.0, 'hand': 0})
    mat_map = defaultdict(lambda: {'cnt': 0, 'wt': 0.0, 'inch': 0.0, 'hand': 0})
    grade_map = defaultdict(_new_bucket)
    stage_map = defaultdict(_new_bucket)
    type_map = defaultdict(_new_bucket)
    in_surf_map = defaultdict(_new_bucket)
    out_surf_map = defaultdict(_new_bucket)
    route_map = defaultdict(_new_bucket)
    press_map = defaultdict(_new_bucket)
    inst_team_map = defaultdict(_new_bucket)
    dcr_map = defaultdict(_new_bucket)
    rev_map = defaultdict(_new_bucket)

    insul_cnt = ndt_cnt = shop_test_cnt = actual_test_cnt = actual_ndt_cnt = 0
    hoist_cnt = install_done_cnt = dcr_spools = revised_spools = 0
    rt_cnt = ut_cnt = mt_cnt = pt_cnt = 0
    rt_wt = ut_wt = mt_wt = pt_wt = shop_test_wt = insul_wt = 0.0
    in_req_cnt = out_req_cnt = dual_surf_cnt = route_miss_cnt = 0
    in_req_area = out_req_area = 0.0

    for (a1, a2, gb, blk, iso, pal, mat, dn, ln, wt, in_a, out_a,
         stype, pgrade, wstage, psys, insf, outsf, sroute, insul,
         rt, ut, mt, pt, sp_str, team, d_hand,
         inch_v, rev_s, dcr_s, d_test, p_act, d_ndt, d_hoist, d_idone, i_team, i_team_det) in rows:
        if a1: a1s.add(a1)
        if a2: a2s.add(a2)
        if gb: gbs.add(gb)
        if blk: blks.add(blk)
        if iso: isos.add(iso)
        if pal: pals.add(pal)
        wt = float(wt or 0); ln = float(ln or 0); dn = float(dn or 0); inch_v = float(inch_v or 0)
        in_a = float(in_a or 0); out_a = float(out_a or 0)
        tot_wt += wt; tot_len += ln; tot_in_area += in_a; tot_out_area += out_a; tot_inch += inch_v
        weights.append(wt); lengths.append(ln)
        dn_key = int(dn) if dn.is_integer() else dn
        dm = dn_map[dn_key]; dm['cnt'] += 1; dm['wt'] += wt; dm['inch'] += inch_v
        if d_hand: dm['hand'] += 1; dm['hand_wt'] += wt
        for lbl, lo, hi, _ in dn_bands:
            if lo <= dn <= hi:
                bs = band_stats[lbl]; bs['cnt'] += 1; bs['wt'] += wt; bs['inch'] += inch_v
                if d_hand: bs['hand'] += 1; bs['hand_wt'] += wt
                break
        sm = sys_map[psys or '未标注']; sm['cnt'] += 1; sm['wt'] += wt; sm['inch'] += inch_v
        if d_hand: sm['hand'] += 1
        mm = mat_map[mat or '未知']; mm['cnt'] += 1; mm['wt'] += wt; mm['inch'] += inch_v
        if d_hand: mm['hand'] += 1

        for bmap, key, area_v in (
            (grade_map, pgrade or '未标注', 0.0),
            (stage_map, wstage or '未标注', 0.0),
            (type_map, stype or '未标注', 0.0),
            (in_surf_map, insf or '未标注', in_a),
            (out_surf_map, outsf or '未标注', out_a),
            (route_map, sroute or '缺失', out_a),
        ):
            bk = bmap[key]
            bk['cnt'] += 1; bk['wt'] += wt; bk['inch'] += inch_v; bk['area'] += area_v
            if d_hand: bk['hand'] += 1

        has_in = _is_treated(insf)
        has_out = _is_treated(outsf)
        if has_in: in_req_cnt += 1; in_req_area += in_a
        if has_out: out_req_cnt += 1; out_req_area += out_a
        if has_in and has_out: dual_surf_cnt += 1
        if not (sroute or '').strip(): route_miss_cnt += 1

        if float(insul or 0) > 0: insul_cnt += 1; insul_wt += wt
        rt_v = float(rt or 0); ut_v = float(ut or 0); mt_v = float(mt or 0); pt_v = float(pt or 0)
        if rt_v > 0: rt_cnt += 1; rt_wt += wt
        if ut_v > 0: ut_cnt += 1; ut_wt += wt
        if mt_v > 0: mt_cnt += 1; mt_wt += wt
        if pt_v > 0: pt_cnt += 1; pt_wt += wt
        if (rt_v + ut_v + mt_v + pt_v) > 0: ndt_cnt += 1
        if _to_float(sp_str, 0.0) > 0: shop_test_cnt += 1; shop_test_wt += wt
        if d_test:
            actual_test_cnt += 1
            pb = _pressure_band_label(p_act) or '未填压力'
            pbk = press_map[pb]; pbk['cnt'] += 1; pbk['wt'] += wt; pbk['inch'] += inch_v
            if d_hand: pbk['hand'] += 1
        if d_ndt: actual_ndt_cnt += 1
        if d_hoist: hoist_cnt += 1
        if d_idone: install_done_cnt += 1
        if i_team or i_team_det:
            itn = _extract_contractor(i_team or i_team_det)
            itb = inst_team_map[itn]; itb['cnt'] += 1; itb['wt'] += wt; itb['inch'] += inch_v
            if d_idone: itb['hand'] += 1
        if dcr_s:
            dcr_spools += 1
            db = dcr_map[dcr_s]; db['cnt'] += 1; db['wt'] += wt; db['inch'] += inch_v
            if d_hand: db['hand'] += 1
        rev_n = (rev_s or '00').strip()
        rb = rev_map[rev_n]; rb['cnt'] += 1; rb['wt'] += wt; rb['inch'] += inch_v
        if d_hand: rb['hand'] += 1
        if rev_n not in ('', '0', '00', '000'):
            revised_spools += 1

    weights.sort(); lengths.sort()
    dn_series = []
    cum_wt = 0.0
    dn_thr = float((cfg.get('team_rule') or {}).get('dn_threshold', 100.0))
    for dn_val in sorted(dn_map.keys()):
        d = dn_map[dn_val]; cum_wt += d['wt']
        dn_series.append({
            'dn': dn_val, 'cnt': d['cnt'], 'wt_t': round(d['wt'] / 1000.0, 2),
            'inch': round(d['inch'], 1),
            'wt_pct': round(d['wt'] * 100.0 / tot_wt, 1) if tot_wt else 0.0,
            'cum_wt_pct': round(cum_wt * 100.0 / tot_wt, 1) if tot_wt else 0.0,
            'hand_pct': round(d['hand'] * 100.0 / d['cnt'], 1) if d['cnt'] else 0.0,
            'above_team_thr': dn_val >= dn_thr,
        })

    dn_band_list = [{
        'label': lbl, 'key': bk, 'cnt': band_stats[lbl]['cnt'],
        'cnt_pct': round(band_stats[lbl]['cnt'] * 100.0 / eff_cnt, 1),
        'wt_t': round(band_stats[lbl]['wt'] / 1000.0, 2),
        'wt_pct': round(band_stats[lbl]['wt'] * 100.0 / tot_wt, 1) if tot_wt else 0.0,
        'inch': round(band_stats[lbl]['inch'], 1),
        'inch_pct': round(band_stats[lbl]['inch'] * 100.0 / tot_inch, 1) if tot_inch else 0.0,
        'hand_cnt': band_stats[lbl]['hand'],
        'hand_cnt_pct': round(band_stats[lbl]['hand'] * 100.0 / band_stats[lbl]['cnt'], 1) if band_stats[lbl]['cnt'] else 0.0,
        'hand_wt_pct': round(band_stats[lbl]['hand_wt'] * 100.0 / band_stats[lbl]['wt'], 1) if band_stats[lbl]['wt'] else 0.0,
    } for lbl, _, _, bk in dn_bands]

    sys_by_wt = sorted([
        {'system': k, 'cnt': v['cnt'], 'wt_t': round(v['wt'] / 1000.0, 2), 'inch': round(v['inch'], 1),
         'wt_pct': round(v['wt'] * 100.0 / tot_wt, 1) if tot_wt else 0.0,
         'inch_pct': round(v['inch'] * 100.0 / tot_inch, 1) if tot_inch else 0.0,
         'hand_pct': round(v['hand'] * 100.0 / v['cnt'], 1) if v['cnt'] else 0.0}
        for k, v in sys_map.items()
    ], key=lambda x: -x['wt_t'])[:15]
    sys_by_cnt = sorted([
        {'system': k, 'cnt': v['cnt'], 'wt_t': round(v['wt'] / 1000.0, 2), 'inch': round(v['inch'], 1),
         'cnt_pct': round(v['cnt'] * 100.0 / eff_cnt, 1),
         'hand_pct': round(v['hand'] * 100.0 / v['cnt'], 1) if v['cnt'] else 0.0}
        for k, v in sys_map.items()
    ], key=lambda x: -x['cnt'])[:15]
    mat_list = sorted([
        {'material': k, 'cnt': v['cnt'], 'cnt_pct': round(v['cnt'] * 100.0 / eff_cnt, 1),
         'wt_t': round(v['wt'] / 1000.0, 2), 'wt_pct': round(v['wt'] * 100.0 / tot_wt, 1) if tot_wt else 0.0,
         'inch': round(v['inch'], 1), 'inch_pct': round(v['inch'] * 100.0 / tot_inch, 1) if tot_inch else 0.0,
         'hand_pct': round(v['hand'] * 100.0 / v['cnt'], 1) if v['cnt'] else 0.0}
        for k, v in mat_map.items()
    ], key=lambda x: -x['cnt'])

    has_surface_data = (in_req_cnt > 0 or out_req_cnt > 0 or tot_in_area > 0 or tot_out_area > 0)
    has_length_data = tot_len > 0
    has_inch_dia = tot_inch > 0
    has_field_data = (hoist_cnt > 0 or install_done_cnt > 0 or len(inst_team_map) > 0)
    has_dcr_data = (dcr_spools > 0 or revised_spools > 0)
    has_pipe_grade = any(k != '未标注' for k in grade_map.keys())

    ndt_breakdown = [
        {'name': '车间试压', 'key': 'shop_test', 'cnt': shop_test_cnt or actual_test_cnt,
         'cnt_pct': round((shop_test_cnt or actual_test_cnt) * 100.0 / eff_cnt, 1),
         'wt_t': round(shop_test_wt / 1000.0, 2), 'wt_pct': round(shop_test_wt * 100.0 / tot_wt, 1) if tot_wt else 0.0},
        {'name': 'NDT 实检' if (actual_ndt_cnt > 0 and ndt_cnt == 0) else 'RT 射线', 'key': 'rt',
         'cnt': actual_ndt_cnt if (actual_ndt_cnt > 0 and ndt_cnt == 0) else rt_cnt,
         'cnt_pct': round((actual_ndt_cnt if (actual_ndt_cnt > 0 and ndt_cnt == 0) else rt_cnt) * 100.0 / eff_cnt, 1),
         'wt_t': round(rt_wt / 1000.0, 2), 'wt_pct': round(rt_wt * 100.0 / tot_wt, 1) if tot_wt else 0.0},
        {'name': 'UT 超声', 'key': 'ut', 'cnt': ut_cnt, 'cnt_pct': round(ut_cnt * 100.0 / eff_cnt, 1),
         'wt_t': round(ut_wt / 1000.0, 2), 'wt_pct': round(ut_wt * 100.0 / tot_wt, 1) if tot_wt else 0.0},
        {'name': 'MT 磁粉', 'key': 'mt', 'cnt': mt_cnt, 'cnt_pct': round(mt_cnt * 100.0 / eff_cnt, 1),
         'wt_t': round(mt_wt / 1000.0, 2), 'wt_pct': round(mt_wt * 100.0 / tot_wt, 1) if tot_wt else 0.0},
        {'name': 'PT 渗透', 'key': 'pt', 'cnt': pt_cnt, 'cnt_pct': round(pt_cnt * 100.0 / eff_cnt, 1),
         'wt_t': round(pt_wt / 1000.0, 2), 'wt_pct': round(pt_wt * 100.0 / tot_wt, 1) if tot_wt else 0.0},
        {'name': '含保温管段', 'key': 'insulation', 'cnt': insul_cnt, 'cnt_pct': round(insul_cnt * 100.0 / eff_cnt, 1),
         'wt_t': round(insul_wt / 1000.0, 2), 'wt_pct': round(insul_wt * 100.0 / tot_wt, 1) if tot_wt else 0.0},
    ]

    return {
        'project_no': project_no, 'config': cfg, 'empty': False,
        'capabilities': {
            'has_inch_dia': has_inch_dia, 'has_pallet': len(pals) > 0,
            'has_surface_data': has_surface_data, 'has_length_data': has_length_data,
            'has_field_data': has_field_data, 'has_dcr_data': has_dcr_data,
            'has_pipe_grade': has_pipe_grade,
        },
        'summary': {
            'effective_spools': eff_cnt, 'total_wt_t': round(tot_wt / 1000.0, 2),
            'total_inch': round(tot_inch, 1),
            'avg_inch': round(tot_inch / eff_cnt, 2) if eff_cnt else 0.0,
            'total_len_m': round(tot_len / 1000.0, 1),
            'in_area_m2': round(tot_in_area, 1), 'out_area_m2': round(tot_out_area, 1),
            'avg_wt_kg': round(tot_wt / eff_cnt, 1), 'median_wt_kg': round(weights[eff_cnt // 2], 1),
            'max_wt_kg': round(weights[-1], 1),
            'avg_len_m': round((tot_len / eff_cnt) / 1000.0, 2), 'median_len_m': round(lengths[eff_cnt // 2] / 1000.0, 2),
            'area1_cnt': len(a1s), 'area2_cnt': len(a2s), 'grand_block_cnt': len(gbs),
            'block_cnt': len(blks), 'iso_cnt': len(isos), 'pallet_cnt': len(pals),
            'system_cnt': len(sys_map), 'insulation_cnt': insul_cnt,
            'penetration_cnt': type_map.get('成品管（穿舱件）', {}).get('cnt', 0) + type_map.get('穿舱件', {}).get('cnt', 0),
            'field_fit_cnt': type_map.get('现校管', {}).get('cnt', 0),
            'ndt_cnt': ndt_cnt or actual_ndt_cnt, 'shop_test_cnt': shop_test_cnt or actual_test_cnt,
            'in_req_cnt': in_req_cnt, 'out_req_cnt': out_req_cnt,
            'dual_surface_cnt': dual_surf_cnt, 'route_missing_cnt': route_miss_cnt,
            'hoist_cnt': hoist_cnt, 'install_done_cnt': install_done_cnt,
            'dcr_spools': dcr_spools, 'unique_dcrs': len(dcr_map), 'revised_spools': revised_spools,
        },
        'surface_summary': {
            'in_req_cnt': in_req_cnt, 'in_req_pct': round(in_req_cnt * 100.0 / eff_cnt, 1),
            'in_area_m2': round(tot_in_area, 1), 'in_req_area_m2': round(in_req_area, 1),
            'out_req_cnt': out_req_cnt, 'out_req_pct': round(out_req_cnt * 100.0 / eff_cnt, 1),
            'out_area_m2': round(tot_out_area, 1), 'out_req_area_m2': round(out_req_area, 1),
            'dual_cnt': dual_surf_cnt, 'dual_pct': round(dual_surf_cnt * 100.0 / eff_cnt, 1),
            'route_missing_cnt': route_miss_cnt, 'route_missing_pct': round(route_miss_cnt * 100.0 / eff_cnt, 1),
        },
        'ndt_breakdown': ndt_breakdown,
        'dn_threshold': dn_thr, 'dn_series': dn_series, 'dn_bands': dn_band_list,
        'systems_by_wt': sys_by_wt, 'systems_by_cnt': sys_by_cnt, 'materials': mat_list,
        'pipe_grades': _pack_buckets(grade_map),
        'working_stages': _pack_buckets(stage_map),
        'spool_types': _pack_buckets(type_map),
        'in_surfaces': _pack_buckets(in_surf_map, limit=10, include_area=True),
        'out_surfaces': _pack_buckets(out_surf_map, limit=10, include_area=True),
        'surface_routes': _pack_buckets(route_map, include_area=True),
        'pressure_bands': _pack_buckets(press_map),
        'install_teams': _pack_buckets(inst_team_map, limit=10),
        'top_dcrs': _pack_buckets(dcr_map, limit=10),
        'revisions': _pack_buckets(rev_map, limit=8),
    }


def build_anomalies_board(c, project_no, category='all', code='all', severity='all',
                          status='active', team='all', q='', page=1, page_size=50):
    cur = c.execute("""
SELECT anomaly_code, category, status, COUNT(*), COUNT(DISTINCT spool_no)
FROM project_anomalies
WHERE project_no=? AND is_active=1
GROUP BY anomaly_code, category, status
""", (project_no,))
    code_counts = defaultdict(lambda: {'total': 0, 'open': 0, 'forwarded': 0, 'ignored': 0})
    cat_totals = Counter()
    for acode, acat, ast, cnt, _ in cur.fetchall():
        code_counts[acode]['total'] += cnt
        if ast in ('open', 'forwarded', 'ignored'):
            code_counts[acode][ast] += cnt
        cat_totals[acat] += cnt

    total_active_spools = c.execute(
        'SELECT COUNT(DISTINCT spool_no) FROM project_anomalies WHERE project_no=? AND is_active=1', (project_no,)
    ).fetchone()[0]
    forwarded_cnt = c.execute(
        "SELECT COUNT(*) FROM project_anomalies WHERE project_no=? AND is_active=1 AND status='forwarded'", (project_no,)
    ).fetchone()[0]
    auto_closed_cnt = c.execute(
        "SELECT COUNT(*) FROM project_anomalies WHERE project_no=? AND status='auto_closed'", (project_no,)
    ).fetchone()[0]

    dictionary = [{
        'code': acode, 'category': acat, 'category_label': CATEGORY_LABELS[acat],
        'name': aname, 'severity': asev, 'dept': adept,
        'total': code_counts[acode]['total'], 'open': code_counts[acode]['open'],
        'forwarded': code_counts[acode]['forwarded'], 'ignored': code_counts[acode]['ignored'],
    } for acode, acat, aname, asev, adept in ANOMALY_DEFS]

    snaps = c.execute("""
SELECT snapshot_date, total_items, total_spools, tech_items, prod_items, qual_items, by_code_json
FROM project_anomaly_snapshots WHERE project_no=? ORDER BY snapshot_date ASC
""", (project_no,)).fetchall()
    trend = []
    for s in snaps:
        try: bc = json.loads(s[6] or '{}')
        except ValueError: bc = {}
        trend.append({'date': s[0], 'total_items': s[1], 'total_spools': s[2], 'tech': s[3], 'prod': s[4], 'qual': s[5], 'by_code': bc})
    delta = None
    if len(trend) >= 2:
        delta = {
            'total': trend[-1]['total_items'] - trend[-2]['total_items'],
            'tech': trend[-1]['tech'] - trend[-2]['tech'],
            'prod': trend[-1]['prod'] - trend[-2]['prod'],
            'qual': trend[-1]['qual'] - trend[-2]['qual'],
        }

    obs = c.execute("""
SELECT
  SUM(CASE WHEN fit_date!='' THEN 1 ELSE 0 END),
  SUM(CASE WHEN fit_date!='' AND fit_qc_date!='' THEN 1 ELSE 0 END),
  SUM(CASE WHEN weld_date!='' THEN 1 ELSE 0 END),
  SUM(CASE WHEN weld_date!='' AND weld_qc_date!='' THEN 1 ELSE 0 END),
  SUM(CASE WHEN release_date!='' THEN 1 ELSE 0 END),
  SUM(CASE WHEN release_date!='' AND release_qc_date!='' THEN 1 ELSE 0 END)
FROM project_spools WHERE project_no=? AND is_active=1 AND is_excluded=0
""", (project_no,)).fetchone()
    qc_obs = {
        'fit_total': obs[0] or 0, 'fit_qc': obs[1] or 0,
        'weld_total': obs[2] or 0, 'weld_qc': obs[3] or 0,
        'release_total': obs[4] or 0, 'release_qc': obs[5] or 0,
    }

    where, params = _build_anomaly_where(project_no, category, code, severity, status, team, q)
    total_filtered = c.execute(f'SELECT COUNT(*) FROM project_anomalies WHERE {where}', params).fetchone()[0]
    page = max(1, int(page or 1))
    page_size = min(200, max(10, int(page_size or 50)))
    offset = (page - 1) * page_size
    cur_r = c.execute(f"""
SELECT id, spool_no, anomaly_code, category, anomaly_name, severity, dept, detail,
       area1, block_no, fab_pallet, assigned_team, status, assignee, due_date,
       forward_note, forwarded_by, forwarded_at, closed_at, closed_by, is_active, updated_at
FROM project_anomalies
WHERE {where}
ORDER BY CASE severity WHEN 'P0' THEN 0 WHEN 'P1' THEN 1 ELSE 2 END,
         CASE status WHEN 'open' THEN 0 WHEN 'forwarded' THEN 1 ELSE 2 END,
         id ASC
LIMIT ? OFFSET ?
""", params + [page_size, offset])
    cols = [d[0] for d in cur_r.description]
    items = []
    for r in cur_r.fetchall():
        d = dict(zip(cols, r))
        d['category_label'] = CATEGORY_LABELS.get(d['category'], d['category'])
        d['status_label'] = STATUS_LABELS.get(d['status'], d['status'])
        items.append(d)

    anom_teams = [r[0] for r in c.execute(
        "SELECT DISTINCT assigned_team FROM project_anomalies WHERE project_no=? AND assigned_team!='' ORDER BY assigned_team",
        (project_no,),
    ).fetchall()]
    return {
        'project_no': project_no,
        'teams': anom_teams,
        'kpi': {
            'total_items': sum(cat_totals.values()), 'total_spools': total_active_spools,
            'tech': cat_totals['tech'], 'prod': cat_totals['prod'], 'qual': cat_totals['qual'],
            'forwarded_cnt': forwarded_cnt, 'auto_closed_cnt': auto_closed_cnt,
        },
        'delta': delta, 'qc_obs': qc_obs, 'dictionary': dictionary, 'trend': trend,
        'total_filtered': total_filtered, 'page': page, 'page_size': page_size, 'items': items,
    }


_OFFSHORE_CLOUD_LOADER_SNIPPET = """
/* 项目看板海工差异化增强模块按需挂载（project_offshore.js） */
(function () {
  if (typeof document === 'undefined' || document.getElementById('apsProjectOffshoreJs')) return;
  var sc = document.createElement('script');
  sc.id = 'apsProjectOffshoreJs';
  sc.defer = true;
  sc.src = 'project_offshore.js';
  document.head.appendChild(sc);
})();
"""


def install_hooks():
    """将海工兼容与差异化看板能力无侵入挂载至 server.project 模块。"""
    if getattr(pj, '_offshore_hooks_installed', False):
        return
    pj._offshore_hooks_installed = True

    # 1. 扩展字典与别名
    existing_codes = {d[0] for d in pj.ANOMALY_DEFS}
    added_defs = tuple(d for d in pio.EXTRA_ANOMALY_DEFS if d[0] not in existing_codes)
    if added_defs:
        pj.ANOMALY_DEFS = tuple(pj.ANOMALY_DEFS) + added_defs
        for code, cat, name, sev, dept in added_defs:
            pj.ANOMALY_META[code] = {'code': code, 'category': cat, 'name': name, 'severity': sev, 'dept': dept}
    global ANOMALY_DEFS
    ANOMALY_DEFS = pj.ANOMALY_DEFS

    pj.HEADER_ALIASES.update(pio.EXTRA_HEADER_ALIASES)
    pj.DATE_FIELDS.update(pio.EXTRA_DATE_FIELDS)
    pj.FLOAT_FIELDS.update(pio.EXTRA_FLOAT_FIELDS)

    # 2. 包装 init_project_db 以自动补齐 22 个海工列
    orig_init = pj.init_project_db

    def _wrapped_init(c):
        orig_init(c)
        pio.init_offshore_columns(c)

    pj.init_project_db = _wrapped_init

    # 3. 挂载解析/入库/聚合函数
    pj._norm_header = pio._norm_header
    pj._inch_to_dn_mm = pio._inch_to_dn_mm
    pj._parse_iso_alias = pio._parse_iso_alias
    pj._derive_area1_from_block = pio._derive_area1_from_block
    pj._is_offshore_project_name = pio._is_offshore_project_name
    pj._default_offshore_rule = pio._default_offshore_rule
    pj.get_project_config = pio.get_project_config
    pj._extract_contractor = pio._extract_contractor
    pj.parse_spools_xlsx = pio.parse_spools_xlsx
    pj.detect_spool_anomalies = pio.detect_spool_anomalies
    pj.preview_full_import = pio.preview_full_import
    pj.execute_full_import = pio.execute_full_import
    pj._build_spool_where = pio._build_spool_where
    pj.list_projects = list_projects
    pj._pressure_band_label = _pressure_band_label
    pj._project_filter_options = _project_filter_options
    pj.build_overview = build_overview
    pj.build_profile = build_profile
    pj.build_anomalies_board = build_anomalies_board


def install_routes(app_mod):
    install_hooks()
    if getattr(app_mod, '_project_offshore_routes_installed', False):
        return
    app_mod._project_offshore_routes_installed = True

    Handler = app_mod.Handler
    orig_do_get = Handler.do_GET
    cloud_js_path = Path(__file__).resolve().parent.parent / 'aps_web' / 'cloud.js'

    def _offshore_do_get(self):
        u = urlparse(self.path)
        if u.path == '/cloud.js' and cloud_js_path.is_file():
            # 先让原有链路输出或直接拼接 loader
            pass
        return orig_do_get(self)

    # 通过拦截 send_header/wfile 过于侵入；更简洁：直接包裹 _CLOUD_LOADER_SNIPPET 供 project_demand/project 注入
    if 'apsProjectOffshoreJs' not in getattr(pj, '_CLOUD_LOADER_SNIPPET', ''):
        pj._CLOUD_LOADER_SNIPPET = getattr(pj, '_CLOUD_LOADER_SNIPPET', '') + '\n' + _OFFSHORE_CLOUD_LOADER_SNIPPET


install_hooks()
