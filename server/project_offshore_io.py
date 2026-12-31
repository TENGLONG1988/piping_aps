# -*- coding: utf-8 -*-
"""海工项目（如 F502HULL）管段台账导入、表头解析、去重清洗与异常检测扩展模块。"""
import hashlib
import io
import json
import os
import re
import sqlite3
from collections import Counter

import openpyxl

from . import project as pj
from .material_class import build_pipe_class_baselines, check_material_class_conflict
from .project import (
    DEFAULT_TEAM_RULES,
    MILESTONE_FIELDS,
    STAGE_LABEL,
    STAGE_RANK,
    _days_between,
    _is_high_pipe_grade,
    _is_surface_treated,
    _short_block,
    _to_date_str,
    _to_float,
    _to_milestone_str,
    _to_str,
    compute_assigned_team,
    compute_current_stage,
    compute_exclusion,
    now_ts,
    today_str,
    _write_anomaly_snapshot,
    _write_progress_snapshot,
)

EXTRA_ANOMALY_DEFS = (
    ('FIELD_HOIST_NO_HANDOVER', 'prod', '已吊装但未交接集配', 'P1', '生产调度'),
    ('FIELD_INSTALL_NO_HOIST', 'prod', '已安装完成但无吊装记录', 'P1', '生产调度'),
    ('FIELD_DATE_INVERSION', 'prod', '外场吊装/安装日期倒挂', 'P0', '生产调度'),
    ('QUAL_TEST_NO_REPORT', 'qual', '已试压但缺少试压报告', 'P1', '质量部(QC)'),
    ('QUAL_REL_NO_REPORT', 'qual', '已预制放行但缺少放行报告', 'P1', '质量部(QC)'),
)

EXTRA_SPOOL_COLUMNS = (
    ('inch_dia', 'REAL DEFAULT 0'),
    ('qty', 'INTEGER DEFAULT 1'),
    ('dcr_no', "TEXT DEFAULT ''"),
    ('test_pressure_actual', "TEXT DEFAULT ''"),
    ('test_qc_date', "TEXT DEFAULT ''"),
    ('test_report', "TEXT DEFAULT ''"),
    ('release_report', "TEXT DEFAULT ''"),
    ('hoist_stage', "TEXT DEFAULT ''"),
    ('hoist_team', "TEXT DEFAULT ''"),
    ('hoist_date', "TEXT DEFAULT ''"),
    ('install_fit_date', "TEXT DEFAULT ''"),
    ('install_fit_qc_date', "TEXT DEFAULT ''"),
    ('install_weld_date', "TEXT DEFAULT ''"),
    ('install_weld_qc_date', "TEXT DEFAULT ''"),
    ('install_ndt_req_date', "TEXT DEFAULT ''"),
    ('install_ndt_date', "TEXT DEFAULT ''"),
    ('install_stage', "TEXT DEFAULT ''"),
    ('install_team_detail', "TEXT DEFAULT ''"),
    ('install_done_date', "TEXT DEFAULT ''"),
    ('install_report_date', "TEXT DEFAULT ''"),
    ('install_team', "TEXT DEFAULT ''"),
    ('spool_status', "TEXT DEFAULT ''"),
)

EXTRA_HEADER_ALIASES = {
    '分段短号': 'block_no', '分段名称': 'block_no', '分段号': 'block_no',
    'iso属性号': 'iso_alias', 'ISO属性号': 'iso_alias',
    '管段版本': 'revision', '管段版本号': 'revision', '变更单号': 'dcr_no', 'DCR单号': 'dcr_no',
    '寸径': 'inch_dia', '管径(寸)': 'inch_dia', '根数': 'qty', '数量': 'qty',
    '管段重量': 'weight_kg', '重量': 'weight_kg', '材质': 'material', '材质名称': 'material',
    '作业阶段': 'working_stage', '管段状态': 'spool_status', '管段类型': 'spool_type',
    '下料日期': 'cut_date', '组对日期': 'fit_date', '组对报验日期': 'fit_qc_date',
    '焊接日期': 'weld_date', '焊接报验日期': 'weld_qc_date', '内场焊接班组': 'weld_team',
    'NDT检验日期': 'ndt_date', 'ndt检验日期': 'ndt_date', '无损检测日期': 'ndt_date',
    '试压日期': 'test_date', '实际实验压力': 'test_pressure_actual', '实际试验压力': 'test_pressure_actual',
    '试压检验日期': 'test_qc_date', '试压报告': 'test_report', '试压报告号': 'test_report',
    '预制放行日期': 'release_date', '预制放行检验日期': 'release_qc_date',
    '预制放行报告': 'release_report', '预制放行班组': 'release_team',
    '交接集配日期': 'handover_date', '交接集配': 'handover_date',
    '吊装实际作业阶段': 'hoist_stage', '吊装施工班组信息': 'hoist_team', '吊装日期': 'hoist_date',
    '安装组对日期': 'install_fit_date', '安装组对检验日期': 'install_fit_qc_date',
    '安装焊接日期': 'install_weld_date', '安装焊接检验日期': 'install_weld_qc_date',
    '安装NDT申请日期': 'install_ndt_req_date', '安装ndt申请日期': 'install_ndt_req_date',
    '安装NDT检验日期': 'install_ndt_date', '安装ndt检验日期': 'install_ndt_date',
    '安装实际作业阶段': 'install_stage', '安装施工班组信息': 'install_team_detail',
    '安装完成日期': 'install_done_date', '安装报验日期': 'install_report_date',
    '安装班组': 'install_team',
}

EXTRA_DATE_FIELDS = {
    'test_qc_date', 'hoist_date', 'install_fit_date', 'install_fit_qc_date',
    'install_weld_date', 'install_weld_qc_date', 'install_ndt_req_date',
    'install_ndt_date', 'install_done_date', 'install_report_date',
}
EXTRA_FLOAT_FIELDS = {'inch_dia', 'qty'}

INCH_TO_DN_MM = {
    0.5: 15.0, 0.75: 20.0, 1.0: 25.0, 1.25: 32.0, 1.5: 40.0, 2.0: 50.0,
    2.5: 65.0, 3.0: 80.0, 4.0: 100.0, 5.0: 125.0, 6.0: 150.0, 8.0: 200.0,
    10.0: 250.0, 12.0: 300.0, 14.0: 350.0, 16.0: 400.0, 18.0: 450.0,
    20.0: 500.0, 24.0: 600.0, 28.0: 700.0, 32.0: 800.0, 40.0: 1000.0,
    48.0: 1200.0, 56.0: 1400.0,
}

# Re-export updated references used inside extracted functions
HEADER_ALIASES = pj.HEADER_ALIASES
DATE_FIELDS = pj.DATE_FIELDS
FLOAT_FIELDS = pj.FLOAT_FIELDS
ANOMALY_META = pj.ANOMALY_META


def init_offshore_columns(c):
    cols = {r[1] for r in c.execute('PRAGMA table_info(project_spools)').fetchall()}
    if cols:
        for col_name, col_def in EXTRA_SPOOL_COLUMNS:
            if col_name not in cols:
                c.execute(f'ALTER TABLE project_spools ADD COLUMN {col_name} {col_def}')
        c.commit()


def _norm_header(h):
    if h is None:
        return ''
    s = str(h).replace('\r\n', '\n').replace('\r', '\n')
    lines = [ln.strip() for ln in s.split('\n') if ln.strip()]
    if not lines:
        return ''
    cjk_lines = [ln for ln in lines if re.search(r'[\u4e00-\u9fff]', ln)]
    joined = ''.join(cjk_lines) if cjk_lines else lines[0]
    joined = joined.lstrip('*').strip()
    joined = re.sub(r'[\s\r\n]+', '', joined)
    joined = joined.replace('（', '(').replace('）', ')')
    return joined


def _inch_to_dn_mm(inch_val):
    v = float(inch_val or 0.0)
    if v <= 0:
        return 0.0
    if v in INCH_TO_DN_MM:
        return INCH_TO_DN_MM[v]
    return float(round(v * 25.0))


def _parse_iso_alias(iso_alias):
    s = (iso_alias or '').strip()
    if not s or '-' not in s:
        return '', ''
    parts = [p.strip() for p in s.split('-')]
    for idx, tok in enumerate(parts):
        if '"' in tok and idx + 1 < len(parts):
            sys_code = parts[idx + 1]
            pipe_cls = parts[idx + 2] if idx + 2 < len(parts) else ''
            return sys_code, pipe_cls
    return '', ''


def _derive_area1_from_block(block_no):
    s = _short_block(block_no)
    if not s:
        return ''
    m = re.match(r'^([A-Za-z]+)', s)
    if m:
        return m.group(1).upper() + '区'
    return s[:1] + '区'


def _is_offshore_project_name(project_no):
    up = (project_no or '').strip().upper()
    return any(k in up for k in ('F502', 'HULL', 'FPSO', 'OFFSHORE', '海工'))


def _default_offshore_rule():
    return {
        'mode': 'actual_only',
        'dn_threshold': 100.0,
        'team_above': '集萃班组',
        'team_other': '惠森班组',
        'description': '按台账实际制作/预制放行班组归属（海工多班组模式）',
    }


def get_project_config(c, project_no):
    row = c.execute('SELECT * FROM project_configs WHERE project_no=?', (project_no,)).fetchone()
    if row:
        cols = [d[0] for d in c.execute('SELECT * FROM project_configs LIMIT 0').description]
        cfg = dict(zip(cols, row))
        try:
            cfg['team_rule'] = json.loads(cfg.get('team_rule_json') or '{}')
        except ValueError:
            cfg['team_rule'] = {}
        cfg['_saved'] = True
        return cfg
    if _is_offshore_project_name(project_no):
        return {
            'project_no': project_no,
            'project_name': project_no,
            'project_type': '海工',
            'team_rule': _default_offshore_rule(),
            'wip_warn_days': 7,
            'wip_overdue_days': 14,
            '_saved': False,
        }
    rule = DEFAULT_TEAM_RULES.get(project_no) or DEFAULT_TEAM_RULES['S416-1']
    return {
        'project_no': project_no,
        'project_name': project_no,
        'project_type': '商船',
        'team_rule': dict(rule),
        'wip_warn_days': 7,
        'wip_overdue_days': 14,
        '_saved': False,
    }


def _extract_contractor(team_str):
    s = (team_str or '').strip()
    if not s:
        return ''
    if '集萃' in s:
        return '集萃班组'
    if '惠森' in s:
        return '惠森班组'
    if '本工' in s:
        return '本工班组'
    if '冠威' in s:
        return '冠威班组'
    if '运兴' in s or '运行' in s:
        return '运兴施工队'
    if '云羽' in s:
        return '云羽施工队'
    if '新核' in s:
        return '南京新核'
    return s


def parse_spools_xlsx(data, team_rule=None):
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    ws = wb.active
    rows_iter = ws.iter_rows(values_only=True)
    header_row = None
    header_idx = 0
    for idx, row in enumerate(rows_iter, start=1):
        norms = [_norm_header(v) for v in row]
        if any('管段号' == n or '管段号' in n for n in norms):
            header_row = norms
            header_idx = idx
            break
        if idx >= 10:
            break

    if not header_row:
        wb.close()
        raise ValueError('未在前 10 行找到「管段号」表头列，请确认上传的是标准管段状态表')

    alias_lower = {k.lower(): v for k, v in HEADER_ALIASES.items()}
    col_map = {}
    for ci, h in enumerate(header_row):
        if not h:
            continue
        field = HEADER_ALIASES.get(h) or alias_lower.get(h.lower())
        if field and field not in col_map:
            col_map[field] = ci

    if 'spool_no' not in col_map:
        wb.close()
        raise ValueError('缺少必填列「管段号」')

    present_cols = set(col_map.keys())
    has_qty_col = 'qty' in present_cols
    is_offshore_format = bool(
        'inch_dia' in present_cols or 'hoist_date' in present_cols or 'install_done_date' in present_cols
    )
    all_fields = set(HEADER_ALIASES.values())

    raw_by_spool = {}
    spool_order = []
    dup_rows = []
    superseded_rows = 0
    cur_today = today_str()

    for r_idx, row in enumerate(rows_iter, start=header_idx + 1):
        if not row:
            continue
        ci_sp = col_map['spool_no']
        spool_no = _to_str(row[ci_sp]) if ci_sp < len(row) else ''
        if not spool_no:
            continue

        rec = {}
        for field, ci in col_map.items():
            raw = row[ci] if ci < len(row) else None
            if field in MILESTONE_FIELDS:
                val = _to_milestone_str(raw)
            elif field in DATE_FIELDS:
                val = _to_date_str(raw)
            elif field in FLOAT_FIELDS:
                val = _to_float(raw, 0.0)
            else:
                val = _to_str(raw)
            rec[field] = val

        for field in all_fields:
            if field not in rec:
                rec[field] = (1.0 if field == 'qty' else 0.0) if field in FLOAT_FIELDS else ''

        if not has_qty_col:
            rec['qty'] = 1.0

        if spool_no in raw_by_spool:
            prev_idx, prev_rec = raw_by_spool[spool_no]
            if not has_qty_col:
                dup_rows.append(f'第{r_idx}行「{spool_no}」(与第{prev_idx}行重复)')
                continue
            prev_q = float(prev_rec.get('qty') or 0)
            cur_q = float(rec.get('qty') or 0)
            if prev_q > 0 and cur_q > 0:
                dup_rows.append(f'第{r_idx}行「{spool_no}」(与第{prev_idx}行均为根数>0重复)')
                continue
            superseded_rows += 1
            if cur_q > 0 and prev_q <= 0:
                raw_by_spool[spool_no] = (r_idx, rec)
            elif cur_q <= 0 and prev_q <= 0:
                if (rec.get('revision') or '') >= (prev_rec.get('revision') or ''):
                    raw_by_spool[spool_no] = (r_idx, rec)
        else:
            raw_by_spool[spool_no] = (r_idx, rec)
            spool_order.append(spool_no)

    wb.close()
    if dup_rows:
        sample = '、'.join(dup_rows[:5])
        raise ValueError(f'文件内存在 {len(dup_rows)} 行重复管段号（{sample}），请先去重后再导入')
    if not spool_order:
        raise ValueError('未解析到有效管段行')

    recs = []
    max_prod_date = ''
    for sp in spool_order:
        _, rec = raw_by_spool[sp]
        if rec['dn_mm'] <= 0 and rec['inch_dia'] > 0:
            rec['dn_mm'] = _inch_to_dn_mm(rec['inch_dia'])
        if (not rec['process_system'] or not rec['pipe_class']) and rec['iso_alias']:
            sys_c, cls_c = _parse_iso_alias(rec['iso_alias'])
            if not rec['process_system'] and sys_c:
                rec['process_system'] = sys_c
            if not rec['pipe_class'] and cls_c:
                rec['pipe_class'] = cls_c
        if not rec['area1'] and rec['block_no']:
            rec['area1'] = _derive_area1_from_block(rec['block_no'])
            if not rec['area2']:
                rec['area2'] = _short_block(rec['block_no'])
        if not rec['is_valid']:
            rec['is_valid'] = 'Y'
        rec['current_stage'] = compute_current_stage(rec)
        if has_qty_col and float(rec.get('qty') or 0) <= 0:
            rec['is_excluded'] = 1
            rec['exclude_reason'] = '根数=0(变更/作废)'
        else:
            excl, reason = compute_exclusion(rec['remark'], rec['is_valid'])
            rec['is_excluded'] = excl
            rec['exclude_reason'] = reason
        rec['assigned_team'] = compute_assigned_team(
            rec['material'], rec['dn_mm'], team_rule,
            rec['fit_team'], rec['weld_team'], rec['release_team'],
        )
        for dcol in ('cut_date', 'fit_date', 'weld_date', 'release_date', 'handover_date', 'hoist_date', 'install_done_date'):
            if rec[dcol] and rec[dcol] <= cur_today and rec[dcol] > max_prod_date:
                max_prod_date = rec[dcol]
        recs.append(rec)

    return recs, {
        'header_row': header_idx,
        'matched_cols': len(col_map),
        'present_cols': present_cols,
        'superseded_rows': superseded_rows,
        'is_offshore_format': is_offshore_format,
        'max_prod_date': max_prod_date or today_str(),
    }


def detect_spool_anomalies(rec, ref_date=None, team_rule=None, wip_warn_days=7, wip_overdue_days=14, import_today=None, present_cols=None, mat_class_baselines=None, pipe_class_map=None, severity_out=None):
    if rec.get('is_excluded'):
        return []
    hits = []
    ref = ref_date or today_str()
    imp_today = import_today or today_str()

    mat = (rec.get('material') or '').strip().upper()
    dn = float(rec.get('dn_mm') or 0)
    wt = float(rec.get('weight_kg') or 0)
    length = float(rec.get('length_mm') or 0)
    pgrade = (rec.get('pipe_grade') or '').strip().upper()
    pclass = (rec.get('pipe_class') or '').strip().upper()
    wstage = (rec.get('working_stage') or '').strip()
    sroute = (rec.get('surface_route') or '').strip()
    dp = (rec.get('design_pressure') or '').strip()
    dt = (rec.get('design_temp') or '').strip()
    ot = (rec.get('operate_temp') or '').strip()
    sp_raw = (rec.get('shop_test_pressure') or '').strip()
    sp_val = _to_float(sp_raw, 0.0)
    rt = float(rec.get('rt_pct') or 0)
    ut = float(rec.get('ut_pct') or 0)
    mt = float(rec.get('mt_pct') or 0)
    pt = float(rec.get('pt_pct') or 0)

    high_grade = _is_high_pipe_grade(pgrade)
    if wt <= 0:
        hits.append(('TECH_WEIGHT_ZERO', f'DN{int(dn)} 长度{length:.0f}mm 但重量={wt}kg'))
    mc_map = pipe_class_map if isinstance(pipe_class_map, dict) else (team_rule.get('pipe_class_map') if isinstance(team_rule, dict) else None)
    mc_hit = check_material_class_conflict(rec, baselines=mat_class_baselines, project_pipe_class_map=mc_map)
    if mc_hit:
        mc_sev, mc_detail = mc_hit
        hits.append(('TECH_MAT_CLASS_CONFLICT', mc_detail))
        if isinstance(severity_out, dict):
            severity_out['TECH_MAT_CLASS_CONFLICT'] = mc_sev
    if high_grade and (rt + ut + mt + pt) <= 0:
        hits.append(('TECH_NDT_RULE_CONFLICT', f'{pgrade} 级管道 RT/UT/MT/PT 全为 0%'))
    if (not wstage) or ('填入' in wstage):
        hits.append(('TECH_STAGE_PLACEHOLDER', f'作业阶段={wstage or "空"}'))
    need_surface = _is_surface_treated(rec.get('in_surface')) or _is_surface_treated(rec.get('out_surface'))
    if need_surface and not sroute:
        hits.append(('TECH_SURFACE_ROUTE_MISSING', f'内表面={rec.get("in_surface") or "-"} / 外表面={rec.get("out_surface") or "-"}，工艺路线为空'))
    if high_grade and (sp_raw in ('', '-') or sp_val <= 0):
        hits.append(('TECH_LR2_TEST_PRESS_ZERO', f'{pgrade} 级管道车间试压压力={sp_raw or "空"}'))
    if (present_cols is None or 'length_mm' in present_cols) and (length <= 0 or length > 12000):
        hits.append(('TECH_LENGTH_EXTREME', f'管段总长={length:.1f}mm({"超12m定尺" if length > 12000 else "缺失或为零"})'))
    if ot in ('-100000', '-99999') or (_to_float(ot, 0.0) < -500):
        hits.append(('TECH_OPER_TEMP_INVALID', f'工作温度={ot}'))
    if high_grade and ((dp in ('', '-')) or (dt in ('', '-'))):
        miss = []
        if dp in ('', '-'): miss.append('设计压力')
        if dt in ('', '-'): miss.append('设计温度')
        hits.append(('TECH_DESIGN_PARAM_MISSING', f'{pgrade} 缺失: ' + '/'.join(miss)))

    d_cut = rec.get('cut_date') or ''
    d_fit = rec.get('fit_date') or ''
    d_weld = rec.get('weld_date') or ''
    d_rel = rec.get('release_date') or ''
    d_hand = rec.get('handover_date') or ''
    d_rsup = rec.get('release_sup_date') or ''
    d_rqc = rec.get('release_qc_date') or ''
    d_ndt = rec.get('ndt_date') or ''
    d_test = rec.get('test_date') or ''

    stype = (rec.get('spool_type') or '').strip()
    skip_fab_exempt = ('穿舱' in stype) or ('直管' in stype) or ('纯弯管' in stype)
    skips = []
    if not skip_fab_exempt:
        if d_fit and not d_cut: skips.append('无下料直接组对')
        if d_weld and not d_fit: skips.append('无组对直接焊接')
        if d_rel and not d_weld: skips.append('无焊接直接放行')
    if d_hand and not d_rel: skips.append('无放行直接交接')
    if skips:
        hits.append(('PROD_STEP_SKIP', '；'.join(skips)))

    invs = []
    if d_cut and d_fit and d_fit < d_cut: invs.append(f'组对({d_fit})<下料({d_cut})')
    if d_fit and d_weld and d_weld < d_fit: invs.append(f'焊接({d_weld})<组对({d_fit})')
    if d_weld and d_rel and d_rel < d_weld: invs.append(f'放行({d_rel})<焊接({d_weld})')
    if d_rel and d_hand and d_hand < d_rel: invs.append(f'交接({d_hand})<放行({d_rel})')
    if invs:
        hits.append(('PROD_DATE_INVERSION', '；'.join(invs)))

    expected_team = rec.get('assigned_team') or ''
    configured_teams = set()
    if isinstance(team_rule, dict) and (team_rule.get('mode') or 'cs_dn_threshold') == 'cs_dn_threshold':
        configured_teams.add(team_rule.get('team_above') or '集萃班组')
        configured_teams.add(team_rule.get('team_other') or '惠森班组')
    else:
        configured_teams.update(('集萃班组', '惠森班组'))
    actual_teams = []
    for lbl, tval in (('组对', rec.get('fit_team')), ('焊接', rec.get('weld_team')), ('放行', rec.get('release_team'))):
        c_name = _extract_contractor(tval)
        if c_name:
            actual_teams.append((lbl, c_name))
    team_issues = []
    if expected_team in configured_teams:
        for lbl, c_name in actual_teams:
            if c_name != expected_team:
                team_issues.append(f'{lbl}实际={c_name}(应属{expected_team})')
    distinct_actual = {c_name for _, c_name in actual_teams}
    if len(distinct_actual) > 1:
        team_issues.append('跨承包商流转:' + '/'.join(sorted(distinct_actual)))
    if team_issues:
        hits.append(('PROD_TEAM_MISMATCH', '；'.join(team_issues)))

    stage = rec.get('current_stage') or compute_current_stage(rec)
    wip_date_map = {
        'cut': ('下料待组对', d_cut), 'fit': ('组对待焊接', d_fit),
        'weld': ('焊接待放行', d_weld), 'release': ('放行待交接', d_rel),
    }
    if stage in wip_date_map:
        st_name, st_dt = wip_date_map[stage]
        age = _days_between(st_dt, ref)
        if age is not None:
            if age > wip_overdue_days:
                hits.append(('PROD_WIP_OVERDUE_14D', f'{st_name}滞留{age}天(上道日期{st_dt})'))
            elif age > wip_warn_days:
                hits.append(('PROD_WIP_OVERDUE_7D', f'{st_name}滞留{age}天(上道日期{st_dt})'))

    futs = []
    for lbl, dv in (
        ('下料', d_cut), ('组对', d_fit), ('焊接', d_weld), ('放行', d_rel), ('交接', d_hand),
        ('主管确认', d_rsup), ('质检确认', d_rqc), ('NDT', d_ndt), ('试压', d_test),
    ):
        if dv and dv > imp_today:
            futs.append(f'{lbl}={dv}')
    if futs:
        hits.append(('PROD_FUTURE_DATE', f'晚于基准日({imp_today}): ' + ','.join(futs)))

    unpaired = []
    for lbl, dv, tv, col_key in (
        ('组对', d_fit, rec.get('fit_team'), 'fit_team'),
        ('焊接', d_weld, rec.get('weld_team'), 'weld_team'),
        ('放行', d_rel, rec.get('release_team'), 'release_team'),
    ):
        if (present_cols is None or col_key in present_cols) and dv and not tv:
            unpaired.append(f'{lbl}已报工({dv})但缺少班组')
    if unpaired:
        hits.append(('PROD_DATE_TEAM_UNPAIRED', '；'.join(unpaired)))

    if sp_val > 0 and d_rel and not d_test:
        hits.append(('PROD_SHOP_TEST_MISSING', f'需试压{sp_val:g}BAR，已放行({d_rel})但无试压日期'))
    if (present_cols is None or 'release_sup_date' in present_cols) and d_hand and not d_rsup:
        hits.append(('PROD_RELEASE_NO_SUP', f'已交接集配({d_hand})但主管确认缺失(放行{d_rel or "-"})'))
    if d_rel and d_rsup and d_rsup < d_rel:
        hits.append(('PROD_SUP_DATE_INVERSION', f'主管确认({d_rsup})<放行({d_rel})'))

    if (rt >= 100 or ut >= 100 or mt >= 100 or pt >= 100) and d_rel and not (rec.get('ndt_result') or d_ndt):
        hits.append(('QUAL_NDT_MISSING', f'100%必检(RT={rt:g}%/UT={ut:g}%/MT={mt:g}%/PT={pt:g}%)，已放行({d_rel})但无NDT记录'))
    if d_hand and not d_rqc:
        hits.append(('QUAL_RELEASE_NO_QC', f'已交接集配({d_hand})但质检确认缺失(放行{d_rel or "-"})'))

    q_invs = []
    if d_rel and d_rqc and d_rqc < d_rel: q_invs.append(f'质检确认({d_rqc})<放行({d_rel})')
    if d_rsup and d_rqc and d_rqc < d_rsup: q_invs.append(f'质检确认({d_rqc})<主管确认({d_rsup})')
    if q_invs:
        hits.append(('QUAL_SIGN_DATE_INVERSION', '；'.join(q_invs)))

    d_hoist = rec.get('hoist_date') or ''
    d_inst = rec.get('install_done_date') or ''
    if d_hoist and not d_hand:
        hits.append(('FIELD_HOIST_NO_HANDOVER', f'已吊装({d_hoist})但交接集配日期为空'))
    if d_inst and not d_hoist:
        hits.append(('FIELD_INSTALL_NO_HOIST', f'已安装完成({d_inst})但缺少吊装日期'))
    f_invs = []
    if d_hoist and d_inst and d_inst < d_hoist:
        f_invs.append(f'安装完成({d_inst})<吊装({d_hoist})')
    if d_hand and d_hoist and d_hoist < d_hand:
        f_invs.append(f'吊装({d_hoist})<交接集配({d_hand})')
    elif d_hand and d_inst and not d_hoist and d_inst < d_hand:
        f_invs.append(f'安装完成({d_inst})<交接集配({d_hand})')
    if f_invs:
        hits.append(('FIELD_DATE_INVERSION', '；'.join(f_invs)))
    if present_cols is not None and 'test_report' in present_cols and d_test and not (rec.get('test_report') or '').strip():
        hits.append(('QUAL_TEST_NO_REPORT', f'已试压({d_test})但缺少试压报告编号'))
    if present_cols is not None and 'release_report' in present_cols and d_rel and not (rec.get('release_report') or '').strip():
        hits.append(('QUAL_REL_NO_REPORT', f'已预制放行({d_rel})但缺少预制放行报告编号'))

    return hits


def preview_full_import(c, project_no, filename, data):
    project_no = _to_str(project_no)
    if not project_no:
        raise ValueError('请指定项目号（如 S416-1）')
    cfg = get_project_config(c, project_no)
    team_rule = cfg['team_rule']
    recs, meta = parse_spools_xlsx(data, team_rule=team_rule)
    if not cfg.get('_saved') and meta.get('is_offshore_format') and cfg.get('project_type') != '海工':
        cfg['project_type'] = '海工'
        team_rule = _default_offshore_rule()
        cfg['team_rule'] = team_rule
        for r in recs:
            r['assigned_team'] = compute_assigned_team(
                r['material'], r['dn_mm'], team_rule,
                r['fit_team'], r['weld_team'], r['release_team'],
            )
    present_cols = meta.get('present_cols')
    ref_date = meta['max_prod_date']
    imp_today = today_str()

    existing = {}
    cur = c.execute(
        'SELECT spool_no, current_stage, is_active, is_excluded, revision, weight_kg, cut_date, fit_date, weld_date, release_date, handover_date '
        'FROM project_spools WHERE project_no=?',
        (project_no,),
    )
    for row in cur.fetchall():
        existing[row[0]] = {
            'current_stage': row[1], 'is_active': row[2], 'is_excluded': row[3],
            'revision': row[4], 'weight_kg': row[5],
            'cut_date': row[6], 'fit_date': row[7], 'weld_date': row[8],
            'release_date': row[9], 'handover_date': row[10],
        }

    active_existing = {k for k, v in existing.items() if v['is_active'] == 1}
    incoming_keys = set()
    added_cnt = restored_cnt = progressed_cnt = rollback_cnt = updated_cnt = 0
    effective_cnt = excluded_cnt = 0
    anom_by_cat = Counter()
    anom_spools = set()

    for r in recs:
        sp = r['spool_no']
        incoming_keys.add(sp)
        if r['is_excluded']:
            excluded_cnt += 1
        else:
            effective_cnt += 1
            hits = detect_spool_anomalies(
                r, ref_date=ref_date, team_rule=team_rule,
                wip_warn_days=cfg['wip_warn_days'], wip_overdue_days=cfg['wip_overdue_days'],
                import_today=imp_today, present_cols=present_cols,
            )
            if hits:
                anom_spools.add(sp)
                for code, _ in hits:
                    anom_by_cat[pj.ANOMALY_META[code]['category']] += 1

        old = existing.get(sp)
        if not old:
            added_cnt += 1
        elif old['is_active'] == 0:
            restored_cnt += 1
        else:
            o_rank = STAGE_RANK.get(old['current_stage'], 0)
            n_rank = STAGE_RANK.get(r['current_stage'], 0)
            if n_rank > o_rank: progressed_cnt += 1
            elif n_rank < o_rank: rollback_cnt += 1
            elif (
                old['revision'] != r['revision'] or abs((old['weight_kg'] or 0) - r['weight_kg']) > 0.01
                or old['cut_date'] != r['cut_date'] or old['fit_date'] != r['fit_date']
                or old['weld_date'] != r['weld_date'] or old['release_date'] != r['release_date']
                or old['handover_date'] != r['handover_date']
            ):
                updated_cnt += 1

    removed_keys = active_existing - incoming_keys
    removed_cnt = len(removed_keys)
    removed_ratio = round(removed_cnt * 100.0 / len(active_existing), 1) if active_existing else 0.0
    circuit_breaker = bool(active_existing and removed_ratio >= 30.0)
    team_counts = Counter(r['assigned_team'] for r in recs if not r['is_excluded'])

    return {
        'project_no': project_no, 'filename': os.path.basename(filename or ''),
        'file_sha256': hashlib.sha256(data).hexdigest()[:16], 'ref_date': ref_date,
        'total_rows': len(recs), 'effective_rows': effective_cnt, 'excluded_rows': excluded_cnt,
        'superseded_rows': meta.get('superseded_rows', 0),
        'is_offshore_format': bool(meta.get('is_offshore_format')),
        'project_type': cfg.get('project_type', '商船'),
        'existing_active': len(active_existing), 'added_cnt': added_cnt, 'restored_cnt': restored_cnt,
        'progressed_cnt': progressed_cnt, 'rollback_cnt': rollback_cnt, 'updated_cnt': updated_cnt,
        'removed_cnt': removed_cnt, 'removed_ratio': removed_ratio, 'circuit_breaker': circuit_breaker,
        'team_rule_desc': (team_rule or {}).get('description') or '',
        'team_preview': dict(team_counts),
        'anomaly_preview': {
            'total_items': sum(anom_by_cat.values()), 'total_spools': len(anom_spools),
            'tech': anom_by_cat['tech'], 'prod': anom_by_cat['prod'], 'qual': anom_by_cat['qual'],
        },
        'removed_samples': sorted(removed_keys)[:10],
    }


def execute_full_import(c, project_no, filename, data, who='', force=False):
    project_no = _to_str(project_no)
    if not project_no:
        raise ValueError('请指定项目号（如 S416-1）')
    cfg = get_project_config(c, project_no)
    team_rule = cfg['team_rule']
    ts = now_ts()
    recs, meta = parse_spools_xlsx(data, team_rule=team_rule)
    if not cfg.get('_saved') and meta.get('is_offshore_format') and cfg.get('project_type') != '海工':
        cfg['project_type'] = '海工'
        team_rule = _default_offshore_rule()
        cfg['team_rule'] = team_rule
        for r in recs:
            r['assigned_team'] = compute_assigned_team(
                r['material'], r['dn_mm'], team_rule,
                r['fit_team'], r['weld_team'], r['release_team'],
            )
    present_cols = meta.get('present_cols')
    c.execute("""
INSERT OR IGNORE INTO project_configs(project_no, project_name, project_type, team_rule_json, wip_warn_days, wip_overdue_days, updated_by, updated_at)
VALUES(?,?,?,?,?,?,?,?)
""", (
        project_no, cfg['project_name'], cfg['project_type'],
        json.dumps(team_rule, ensure_ascii=False),
        cfg['wip_warn_days'], cfg['wip_overdue_days'], who, ts,
    ))
    ref_date = meta['max_prod_date']
    imp_today = today_str()
    file_sha = hashlib.sha256(data).hexdigest()

    cur = c.execute(
        'SELECT spool_no, current_stage, is_active, revision, weight_kg, cut_date, fit_date, weld_date, release_date, handover_date '
        'FROM project_spools WHERE project_no=?',
        (project_no,),
    )
    existing = {}
    for row in cur.fetchall():
        existing[row[0]] = {
            'current_stage': row[1], 'is_active': row[2], 'revision': row[3],
            'weight_kg': row[4], 'cut_date': row[5], 'fit_date': row[6],
            'weld_date': row[7], 'release_date': row[8], 'handover_date': row[9],
        }
    active_existing = {k for k, v in existing.items() if v['is_active'] == 1}
    incoming_keys = {r['spool_no'] for r in recs}
    removed_keys = active_existing - incoming_keys
    if active_existing and (len(removed_keys) * 100.0 / len(active_existing) >= 30.0) and not force:
        raise ValueError(
            f'安全熔断：本次全量导入将移出 {len(removed_keys)} 根存量管段（占比 '
            f'{len(removed_keys)*100.0/len(active_existing):.1f}%），请确认是否选错项目号或勾选强制覆盖'
        )

    cur_b = c.execute("""
INSERT INTO project_import_batches(project_no, filename, file_sha256, imported_by, imported_at, ref_date)
VALUES(?,?,?,?,?,?)
""", (project_no, os.path.basename(filename or ''), file_sha[:16], who, ts, ref_date))
    batch_id = cur_b.lastrowid

    added_cnt = restored_cnt = progressed_cnt = rollback_cnt = updated_cnt = 0
    effective_cnt = excluded_cnt = 0
    changes = []

    spool_cols = (
        'project_no', 'spool_no', 'revision', 'area1', 'area2', 'grand_block', 'block_no',
        'iso_id', 'iso_alias', 'spool_type', 'pipe_grade', 'working_stage',
        'fab_pallet', 'install_pallet', 'material', 'length_mm', 'weight_kg',
        'in_surface', 'out_surface', 'paint_code', 'surface_route',
        'in_area_m2', 'out_area_m2', 'dn_mm', 'process_system', 'pipe_class',
        'insulation_thick', 'design_pressure', 'design_temp', 'operate_pressure', 'operate_temp',
        'rt_pct', 'ut_pct', 'mt_pct', 'pt_pct', 'shop_test_pressure',
        'update_date', 'issue_person', 'remark', 'is_valid',
        'mat_ready_date', 'open_date',
        'cut_date', 'fit_date', 'fit_team', 'fit_sup_date', 'fit_qc_date',
        'weld_date', 'weld_team', 'weld_sup_date', 'weld_qc_date',
        'ndt_date', 'ndt_result', 'test_date',
        'release_date', 'release_team', 'release_sup_date', 'release_sup_user',
        'release_qc_date', 'release_qc_user', 'handover_date',
        'collect_recv_date', 'paint_in_date', 'paint_out_date', 'paint_handover_date',
        'inch_dia', 'qty', 'dcr_no', 'test_pressure_actual', 'test_qc_date', 'test_report', 'release_report',
        'hoist_stage', 'hoist_team', 'hoist_date',
        'install_fit_date', 'install_fit_qc_date', 'install_weld_date', 'install_weld_qc_date',
        'install_ndt_req_date', 'install_ndt_date', 'install_stage', 'install_team_detail',
        'install_done_date', 'install_report_date', 'install_team', 'spool_status',
        'assigned_team', 'current_stage', 'is_excluded', 'exclude_reason',
        'is_active', 'last_batch_id', 'removed_batch_id', 'updated_at',
    )
    placeholders = ','.join('?' for _ in spool_cols)
    update_clause = ','.join(f'{col}=excluded.{col}' for col in spool_cols if col not in ('project_no', 'spool_no'))
    upsert_sql = f"""
INSERT INTO project_spools({','.join(spool_cols)}) VALUES({placeholders})
ON CONFLICT(project_no, spool_no) DO UPDATE SET {update_clause}
"""

    upsert_params = []
    detected_anomalies = {}
    detected_severities = {}
    mat_class_baselines = build_pipe_class_baselines(recs)
    pipe_class_map = cfg.get('pipe_class_map') or (team_rule.get('pipe_class_map') if isinstance(team_rule, dict) else None)

    for r in recs:
        sp = r['spool_no']
        if r['is_excluded']:
            excluded_cnt += 1
        else:
            effective_cnt += 1
            sev_map = {}
            hits = detect_spool_anomalies(
                r, ref_date=ref_date, team_rule=team_rule,
                wip_warn_days=cfg['wip_warn_days'], wip_overdue_days=cfg['wip_overdue_days'],
                import_today=imp_today, present_cols=present_cols,
                mat_class_baselines=mat_class_baselines, pipe_class_map=pipe_class_map,
                severity_out=sev_map,
            )
            for code, detail in hits:
                detected_anomalies[(sp, code)] = (r, detail)
                if code in sev_map:
                    detected_severities[(sp, code)] = sev_map[code]

        old = existing.get(sp)
        if not old:
            added_cnt += 1
            if existing:
                changes.append((batch_id, project_no, sp, 'NEW', '', r['current_stage'], '新增管段', ts))
        elif old['is_active'] == 0:
            restored_cnt += 1
            changes.append((batch_id, project_no, sp, 'RESTORED', old['current_stage'], r['current_stage'], '清单重新出现自动恢复', ts))
        else:
            o_rank = STAGE_RANK.get(old['current_stage'], 0)
            n_rank = STAGE_RANK.get(r['current_stage'], 0)
            if n_rank > o_rank:
                progressed_cnt += 1
                changes.append((
                    batch_id, project_no, sp, 'STAGE_ADVANCE', old['current_stage'], r['current_stage'],
                    f"{STAGE_LABEL.get(old['current_stage'])} -> {STAGE_LABEL.get(r['current_stage'])}", ts,
                ))
            elif n_rank < o_rank:
                rollback_cnt += 1
                changes.append((
                    batch_id, project_no, sp, 'STAGE_ROLLBACK', old['current_stage'], r['current_stage'],
                    f"阶段回退: {STAGE_LABEL.get(old['current_stage'])} -> {STAGE_LABEL.get(r['current_stage'])}", ts,
                ))
            elif (
                old['revision'] != r['revision'] or abs((old['weight_kg'] or 0) - r['weight_kg']) > 0.01
                or old['cut_date'] != r['cut_date'] or old['fit_date'] != r['fit_date']
                or old['weld_date'] != r['weld_date'] or old['release_date'] != r['release_date']
                or old['handover_date'] != r['handover_date']
            ):
                updated_cnt += 1

        row_vals = []
        for col in spool_cols:
            if col == 'project_no': row_vals.append(project_no)
            elif col == 'is_active': row_vals.append(1)
            elif col == 'last_batch_id': row_vals.append(batch_id)
            elif col == 'removed_batch_id': row_vals.append(0)
            elif col == 'updated_at': row_vals.append(ts)
            else: row_vals.append(r.get(col, 0.0 if col in FLOAT_FIELDS else ''))
        upsert_params.append(tuple(row_vals))

    c.executemany(upsert_sql, upsert_params)

    removed_cnt = len(removed_keys)
    if removed_keys:
        c.executemany(
            'UPDATE project_spools SET is_active=0, removed_batch_id=?, updated_at=? WHERE project_no=? AND spool_no=?',
            [(batch_id, ts, project_no, sp) for sp in removed_keys],
        )
        for sp in removed_keys:
            changes.append((batch_id, project_no, sp, 'REMOVED', existing[sp]['current_stage'], '', '全量清单已移出(软删除)', ts))

    if changes:
        c.executemany(
            'INSERT INTO project_spool_changes(batch_id, project_no, spool_no, change_type, old_stage, new_stage, detail, created_at) '
            'VALUES(?,?,?,?,?,?,?,?)',
            changes,
        )

    cur_a = c.execute(
        'SELECT id, spool_no, anomaly_code, status, is_active FROM project_anomalies WHERE project_no=?',
        (project_no,),
    )
    existing_anom = {(row[1], row[2]): {'id': row[0], 'status': row[3], 'is_active': row[4]} for row in cur_a.fetchall()}

    anom_inserts = []
    anom_updates = []
    for (sp, code), (r, detail) in detected_anomalies.items():
        meta_a = pj.ANOMALY_META[code]
        sev_a = detected_severities.get((sp, code), meta_a['severity'])
        old_a = existing_anom.get((sp, code))
        if not old_a:
            anom_inserts.append((
                project_no, sp, code, meta_a['category'], meta_a['name'], sev_a, meta_a['dept'],
                detail, r['area1'], _short_block(r['block_no']), r['fab_pallet'], r['assigned_team'],
                'open', batch_id, batch_id, 1, ts,
            ))
        else:
            new_status = 'open' if old_a['status'] in ('closed', 'auto_closed') else old_a['status']
            anom_updates.append((
                meta_a['category'], meta_a['name'], sev_a, meta_a['dept'],
                detail, r['area1'], _short_block(r['block_no']), r['fab_pallet'], r['assigned_team'],
                new_status, batch_id, 1, ts, old_a['id'],
            ))

    if anom_inserts:
        c.executemany("""
INSERT INTO project_anomalies(
 project_no, spool_no, anomaly_code, category, anomaly_name, severity, dept,
 detail, area1, block_no, fab_pallet, assigned_team, status, first_batch_id, last_batch_id, is_active, updated_at
) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
""", anom_inserts)
    if anom_updates:
        c.executemany("""
UPDATE project_anomalies SET
 category=?, anomaly_name=?, severity=?, dept=?,
 detail=?, area1=?, block_no=?, fab_pallet=?, assigned_team=?,
 status=?, last_batch_id=?, is_active=?, updated_at=?
WHERE id=?
""", anom_updates)

    auto_close_ids = [
        v['id'] for k, v in existing_anom.items()
        if v['is_active'] == 1 and k not in detected_anomalies
    ]
    if auto_close_ids:
        c.executemany(
            "UPDATE project_anomalies SET is_active=0, status='auto_closed', closed_at=?, closed_by='系统自动核销', last_batch_id=?, updated_at=? WHERE id=?",
            [(ts, batch_id, ts, aid) for aid in auto_close_ids],
        )

    snap_date = ref_date or today_str()
    _write_progress_snapshot(c, project_no, snap_date, batch_id, cfg)
    _write_anomaly_snapshot(c, project_no, snap_date, batch_id)

    c.execute("""
UPDATE project_import_batches SET
 total_rows=?, effective_rows=?, excluded_rows=?,
 added_cnt=?, progressed_cnt=?, rollback_cnt=?, updated_cnt=?,
 removed_cnt=?, restored_cnt=?, anomaly_cnt=?, auto_closed_anomalies=?
WHERE id=?
""", (
        len(recs), effective_cnt, excluded_cnt,
        added_cnt, progressed_cnt, rollback_cnt, updated_cnt,
        removed_cnt, restored_cnt, len(detected_anomalies), len(auto_close_ids),
        batch_id,
    ))
    c.commit()

    return {
        'batch_id': batch_id, 'project_no': project_no, 'ref_date': ref_date,
        'total_rows': len(recs), 'effective_rows': effective_cnt, 'excluded_rows': excluded_cnt,
        'superseded_rows': meta.get('superseded_rows', 0),
        'is_offshore_format': bool(meta.get('is_offshore_format')),
        'project_type': cfg.get('project_type', '商船'),
        'added_cnt': added_cnt, 'restored_cnt': restored_cnt, 'progressed_cnt': progressed_cnt,
        'rollback_cnt': rollback_cnt, 'updated_cnt': updated_cnt, 'removed_cnt': removed_cnt,
        'anomaly_cnt': len(detected_anomalies), 'auto_closed_anomalies': len(auto_close_ids),
    }


def _build_spool_where(project_no, area1='', area2='', block='', pallet='', stage='',
                       team='', material='', dn_band='', wip_overdue='', excluded='0', q=''):
    where = ['project_no=?', 'is_active=1']
    params = [project_no]
    if excluded == '0': where.append('is_excluded=0')
    elif excluded == '1': where.append('is_excluded=1')
    if area1 and area1 != 'all': where.append('area1=?'); params.append(area1)
    if area2 and area2 != 'all': where.append('area2=?'); params.append(area2)
    if block and block != 'all':
        where.append('(block_no=? OR block_no LIKE ?)')
        params.extend([block, f'%/{block}'])
    if pallet and pallet != 'all': where.append('fab_pallet=?'); params.append(pallet)
    if stage and stage != 'all':
        if stage == 'issued': pass
        elif stage == 'mat_ready': where.append("mat_ready_date != ''")
        elif stage == 'open': where.append("open_date != ''")
        elif stage == 'paint_in': where.append("paint_in_date != ''")
        elif stage == 'paint_out': where.append("paint_out_date != ''")
        elif stage == 'ndt': where.append("ndt_date != ''")
        elif stage == 'test': where.append("test_date != ''")
        elif stage == 'hoist': where.append("COALESCE(hoist_date,'') != ''")
        elif stage == 'install_done': where.append("COALESCE(install_done_date,'') != ''")
        elif stage == 'un_hoist': where.append("handover_date != '' AND COALESCE(hoist_date,'') = ''")
        elif stage == 'un_install': where.append("COALESCE(hoist_date,'') != '' AND COALESCE(install_done_date,'') = ''")
        elif stage == 'has_dcr': where.append("COALESCE(dcr_no,'') != ''")
        elif stage == 'wip': where.append("current_stage IN ('cut','fit','weld','release')")
        elif stage == 'unfinished': where.append("current_stage != 'handover'")
        else: where.append('current_stage=?'); params.append(stage)
    if team and team != 'all': where.append('assigned_team=?'); params.append(team)
    if material and material != 'all':
        if material == 'SS_ALL': where.append("(material IN ('SS','DSS','SDSS') OR material LIKE '%316%' OR material LIKE '%SS%')")
        else: where.append('material=?'); params.append(material)
    if dn_band and dn_band != 'all':
        if dn_band == 'small': where.append('dn_mm <= 50')
        elif dn_band == 'medium': where.append('dn_mm > 50 AND dn_mm <= 150')
        elif dn_band == 'large': where.append('dn_mm > 150 AND dn_mm <= 300')
        elif dn_band == 'xlarge': where.append('dn_mm > 300')
    q = (q or '').strip()
    if q:
        where.append('(spool_no LIKE ? OR fab_pallet LIKE ? OR block_no LIKE ? OR process_system LIKE ? OR COALESCE(dcr_no,"") LIKE ? OR COALESCE(install_team,"") LIKE ?)')
        lk = f'%{q}%'
        params.extend([lk, lk, lk, lk, lk, lk])
    return ' AND '.join(where), params
