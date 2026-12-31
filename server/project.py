# -*- coding: utf-8 -*-
"""项目看板后端模块：单船/单项目管段全量导入、进度总览、项目特征大数据、标准化数据异常与整改闭环。"""
import hashlib
import io
import json
import os
import re
import sqlite3
import time
import traceback
from collections import Counter, defaultdict
from datetime import datetime, date
from pathlib import Path
from urllib.parse import urlparse, parse_qs

import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from .material_class import build_pipe_class_baselines, check_material_class_conflict

STAGE_ORDER = (
    ('not_started', '未开始', 0),
    ('cut', '已下料待组对', 1),
    ('fit', '已组对待焊接', 2),
    ('weld', '已焊接待放行', 3),
    ('release', '已放行待交接', 4),
    ('handover', '已交接集配', 5),
)
STAGE_RANK = {k: r for k, _, r in STAGE_ORDER}
STAGE_LABEL = {k: lbl for k, lbl, _ in STAGE_ORDER}

EXCLUDED_REMARK_KEYWORDS = ('不制作', '厂家供', '取消', '作废', '外购')

DEFAULT_TEAM_RULES = {
    'S416-1': {
        'mode': 'cs_dn_threshold',
        'dn_threshold': 100.0,
        'team_above': '集萃班组',
        'team_other': '惠森班组',
        'description': '碳钢管(C.S)管径4寸(DN100)及以上为集萃班组，其余为惠森班组',
    },
}

ANOMALY_DEFS = (
    ('TECH_WEIGHT_ZERO', 'tech', '管段重量为零或缺失', 'P0', '技术部'),
    ('TECH_MAT_CLASS_CONFLICT', 'tech', '材质与管道等级冲突', 'P1', '技术部'),
    ('TECH_NDT_RULE_CONFLICT', 'tech', '高级别管道NDT比例缺失', 'P0', '技术部'),
    ('TECH_STAGE_PLACEHOLDER', 'tech', '作业阶段为占位符/缺失', 'P1', '技术部'),
    ('TECH_SURFACE_ROUTE_MISSING', 'tech', '需表面处理管段工艺路线缺失', 'P1', '技术部'),
    ('TECH_LR2_TEST_PRESS_ZERO', 'tech', '高级别管道试压压力缺失', 'P1', '技术部'),
    ('TECH_LENGTH_EXTREME', 'tech', '管段长度异常(≤0或超12m)', 'P1', '技术部'),
    ('TECH_OPER_TEMP_INVALID', 'tech', '工作温度极值污染', 'P2', '技术部'),
    ('TECH_DESIGN_PARAM_MISSING', 'tech', '高级别管道设计压力或温度缺失', 'P2', '技术部'),
    ('PROD_STEP_SKIP', 'prod', '工序跳步漏报工', 'P0', '生产调度'),
    ('PROD_DATE_INVERSION', 'prod', '工序日期倒挂', 'P0', '生产调度'),
    ('PROD_TEAM_MISMATCH', 'prod', '班组归属冲突或跨班组', 'P0', '生产调度'),
    ('PROD_SHOP_TEST_MISSING', 'prod', '应试压管段放行无试压记录', 'P0', '生产调度'),
    ('PROD_WIP_OVERDUE_14D', 'prod', '在制工序超期滞留(>14天)', 'P1', '生产调度'),
    ('PROD_FUTURE_DATE', 'prod', '报工日期超前(未来日期)', 'P1', '生产调度'),
    ('PROD_RELEASE_NO_SUP', 'prod', '已交接未主管确认', 'P1', '车间主管'),
    ('PROD_SUP_DATE_INVERSION', 'prod', '主管确认日期倒挂', 'P1', '车间主管'),
    ('PROD_WIP_OVERDUE_7D', 'prod', '在制工序滞留预警(8-14天)', 'P2', '生产调度'),
    ('PROD_DATE_TEAM_UNPAIRED', 'prod', '已报工缺少班组', 'P2', '生产调度'),
    ('QUAL_NDT_MISSING', 'qual', '100%NDT管段放行无检测记录', 'P0', '质量部(QC)'),
    ('QUAL_RELEASE_NO_QC', 'qual', '已交接未质检确认', 'P1', '质量部(QC)'),
    ('QUAL_SIGN_DATE_INVERSION', 'qual', '质检签审日期倒挂', 'P1', '质量部(QC)'),
)
ANOMALY_META = {
    code: {'code': code, 'category': cat, 'name': name, 'severity': sev, 'dept': dept}
    for code, cat, name, sev, dept in ANOMALY_DEFS
}
CATEGORY_LABELS = {'tech': '技术数据异常', 'prod': '生产数据异常', 'qual': '质量数据异常'}
STATUS_LABELS = {
    'open': '待处理',
    'forwarded': '已转发处理',
    'closed': '已闭环',
    'auto_closed': '已闭环(自动核销)',
    'ignored': '已忽略',
}


def now_ts():
    return time.strftime('%Y-%m-%d %H:%M:%S')


def today_str():
    return time.strftime('%Y-%m-%d')


def init_project_db(c):
    c.executescript("""
CREATE TABLE IF NOT EXISTS project_configs(
 project_no TEXT PRIMARY KEY,
 project_name TEXT DEFAULT '',
 project_type TEXT DEFAULT '商船',
 team_rule_json TEXT DEFAULT '{}',
 wip_warn_days INTEGER DEFAULT 7,
 wip_overdue_days INTEGER DEFAULT 14,
 updated_by TEXT DEFAULT '',
 updated_at TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS project_import_batches(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 project_no TEXT NOT NULL,
 filename TEXT DEFAULT '',
 file_sha256 TEXT DEFAULT '',
 imported_by TEXT DEFAULT '',
 imported_at TEXT DEFAULT '',
 ref_date TEXT DEFAULT '',
 total_rows INTEGER DEFAULT 0,
 effective_rows INTEGER DEFAULT 0,
 excluded_rows INTEGER DEFAULT 0,
 added_cnt INTEGER DEFAULT 0,
 progressed_cnt INTEGER DEFAULT 0,
 rollback_cnt INTEGER DEFAULT 0,
 updated_cnt INTEGER DEFAULT 0,
 removed_cnt INTEGER DEFAULT 0,
 restored_cnt INTEGER DEFAULT 0,
 anomaly_cnt INTEGER DEFAULT 0,
 auto_closed_anomalies INTEGER DEFAULT 0,
 notes TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_proj_batches_proj ON project_import_batches(project_no, id DESC);

CREATE TABLE IF NOT EXISTS project_spools(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 project_no TEXT NOT NULL,
 spool_no TEXT NOT NULL,
 revision TEXT DEFAULT '0',
 area1 TEXT DEFAULT '',
 area2 TEXT DEFAULT '',
 grand_block TEXT DEFAULT '',
 block_no TEXT DEFAULT '',
 iso_id TEXT DEFAULT '',
 iso_alias TEXT DEFAULT '',
 spool_type TEXT DEFAULT '',
 pipe_grade TEXT DEFAULT '',
 working_stage TEXT DEFAULT '',
 fab_pallet TEXT DEFAULT '',
 install_pallet TEXT DEFAULT '',
 material TEXT DEFAULT '',
 length_mm REAL DEFAULT 0,
 weight_kg REAL DEFAULT 0,
 in_surface TEXT DEFAULT '',
 out_surface TEXT DEFAULT '',
 paint_code TEXT DEFAULT '',
 surface_route TEXT DEFAULT '',
 in_area_m2 REAL DEFAULT 0,
 out_area_m2 REAL DEFAULT 0,
 dn_mm REAL DEFAULT 0,
 process_system TEXT DEFAULT '',
 pipe_class TEXT DEFAULT '',
 insulation_thick REAL DEFAULT 0,
 design_pressure TEXT DEFAULT '',
 design_temp TEXT DEFAULT '',
 operate_pressure TEXT DEFAULT '',
 operate_temp TEXT DEFAULT '',
 rt_pct REAL DEFAULT 0,
 ut_pct REAL DEFAULT 0,
 mt_pct REAL DEFAULT 0,
 pt_pct REAL DEFAULT 0,
 shop_test_pressure TEXT DEFAULT '',
 update_date TEXT DEFAULT '',
 issue_person TEXT DEFAULT '',
 remark TEXT DEFAULT '',
 is_valid TEXT DEFAULT 'Y',
 mat_ready_date TEXT DEFAULT '',
 open_date TEXT DEFAULT '',
 cut_date TEXT DEFAULT '',
 fit_date TEXT DEFAULT '',
 fit_team TEXT DEFAULT '',
 fit_sup_date TEXT DEFAULT '',
 fit_qc_date TEXT DEFAULT '',
 weld_date TEXT DEFAULT '',
 weld_team TEXT DEFAULT '',
 weld_sup_date TEXT DEFAULT '',
 weld_qc_date TEXT DEFAULT '',
 ndt_date TEXT DEFAULT '',
 ndt_result TEXT DEFAULT '',
 test_date TEXT DEFAULT '',
 release_date TEXT DEFAULT '',
 release_team TEXT DEFAULT '',
 release_sup_date TEXT DEFAULT '',
 release_sup_user TEXT DEFAULT '',
 release_qc_date TEXT DEFAULT '',
 release_qc_user TEXT DEFAULT '',
 handover_date TEXT DEFAULT '',
 collect_recv_date TEXT DEFAULT '',
 paint_in_date TEXT DEFAULT '',
 paint_out_date TEXT DEFAULT '',
 paint_handover_date TEXT DEFAULT '',
 assigned_team TEXT DEFAULT '',
 current_stage TEXT DEFAULT 'not_started',
 is_excluded INTEGER DEFAULT 0,
 exclude_reason TEXT DEFAULT '',
 is_active INTEGER DEFAULT 1,
 last_batch_id INTEGER DEFAULT 0,
 removed_batch_id INTEGER DEFAULT 0,
 updated_at TEXT DEFAULT '',
 extra_json TEXT DEFAULT '{}',
 UNIQUE(project_no, spool_no)
);
CREATE INDEX IF NOT EXISTS idx_proj_spools_proj_act ON project_spools(project_no, is_active, is_excluded);
CREATE INDEX IF NOT EXISTS idx_proj_spools_pallet ON project_spools(project_no, fab_pallet);
CREATE INDEX IF NOT EXISTS idx_proj_spools_area ON project_spools(project_no, area1, area2, block_no);
CREATE INDEX IF NOT EXISTS idx_proj_spools_stage ON project_spools(project_no, current_stage, assigned_team);

CREATE TABLE IF NOT EXISTS project_spool_changes(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 batch_id INTEGER NOT NULL,
 project_no TEXT NOT NULL,
 spool_no TEXT NOT NULL,
 change_type TEXT NOT NULL,
 old_stage TEXT DEFAULT '',
 new_stage TEXT DEFAULT '',
 detail TEXT DEFAULT '',
 created_at TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_proj_changes_batch ON project_spool_changes(batch_id);

CREATE TABLE IF NOT EXISTS project_import_snapshots(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 project_no TEXT NOT NULL,
 snapshot_date TEXT NOT NULL,
 batch_id INTEGER DEFAULT 0,
 total_spools INTEGER DEFAULT 0,
 effective_spools INTEGER DEFAULT 0,
 excluded_spools INTEGER DEFAULT 0,
 total_weight_kg REAL DEFAULT 0,
 cut_cnt INTEGER DEFAULT 0,
 cut_wt REAL DEFAULT 0,
 fit_cnt INTEGER DEFAULT 0,
 fit_wt REAL DEFAULT 0,
 weld_cnt INTEGER DEFAULT 0,
 weld_wt REAL DEFAULT 0,
 release_cnt INTEGER DEFAULT 0,
 release_wt REAL DEFAULT 0,
 handover_cnt INTEGER DEFAULT 0,
 handover_wt REAL DEFAULT 0,
 wip_total INTEGER DEFAULT 0,
 wip_overdue_7d INTEGER DEFAULT 0,
 wip_overdue_14d INTEGER DEFAULT 0,
 total_pallets INTEGER DEFAULT 0,
 complete_pallets INTEGER DEFAULT 0,
 breakdown_json TEXT DEFAULT '{}',
 created_at TEXT DEFAULT '',
 UNIQUE(project_no, snapshot_date)
);

CREATE TABLE IF NOT EXISTS project_anomalies(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 project_no TEXT NOT NULL,
 spool_no TEXT NOT NULL,
 anomaly_code TEXT NOT NULL,
 category TEXT NOT NULL,
 anomaly_name TEXT NOT NULL,
 severity TEXT DEFAULT 'P1',
 dept TEXT DEFAULT '',
 detail TEXT DEFAULT '',
 area1 TEXT DEFAULT '',
 block_no TEXT DEFAULT '',
 fab_pallet TEXT DEFAULT '',
 assigned_team TEXT DEFAULT '',
 status TEXT DEFAULT 'open',
 assignee TEXT DEFAULT '',
 due_date TEXT DEFAULT '',
 forward_note TEXT DEFAULT '',
 forwarded_by TEXT DEFAULT '',
 forwarded_at TEXT DEFAULT '',
 closed_at TEXT DEFAULT '',
 closed_by TEXT DEFAULT '',
 first_batch_id INTEGER DEFAULT 0,
 last_batch_id INTEGER DEFAULT 0,
 is_active INTEGER DEFAULT 1,
 updated_at TEXT DEFAULT '',
 UNIQUE(project_no, spool_no, anomaly_code)
);
CREATE INDEX IF NOT EXISTS idx_proj_anom_proj ON project_anomalies(project_no, is_active, category, status);
CREATE INDEX IF NOT EXISTS idx_proj_anom_code ON project_anomalies(project_no, anomaly_code);

CREATE TABLE IF NOT EXISTS project_anomaly_snapshots(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 project_no TEXT NOT NULL,
 snapshot_date TEXT NOT NULL,
 batch_id INTEGER DEFAULT 0,
 total_items INTEGER DEFAULT 0,
 total_spools INTEGER DEFAULT 0,
 tech_items INTEGER DEFAULT 0,
 prod_items INTEGER DEFAULT 0,
 qual_items INTEGER DEFAULT 0,
 by_code_json TEXT DEFAULT '{}',
 created_at TEXT DEFAULT '',
 UNIQUE(project_no, snapshot_date)
);
""")
    existing_cols = {r[1] for r in c.execute('PRAGMA table_info(project_spools)').fetchall()}
    for col_name, col_def in (('mat_ready_date', "TEXT DEFAULT ''"), ('open_date', "TEXT DEFAULT ''")):
        if col_name not in existing_cols:
            c.execute(f'ALTER TABLE project_spools ADD COLUMN {col_name} {col_def}')
    for old_code, new_code in (
        ('QUAL_RELEASE_NO_SUP', 'PROD_RELEASE_NO_SUP'),
        ('QUAL_SHOP_TEST_MISSING', 'PROD_SHOP_TEST_MISSING'),
    ):
        c.execute('UPDATE OR IGNORE project_anomalies SET anomaly_code=? WHERE anomaly_code=?', (new_code, old_code))
        c.execute('DELETE FROM project_anomalies WHERE anomaly_code=?', (old_code,))
    for acode, meta_a in ANOMALY_META.items():
        c.execute(
            'UPDATE project_anomalies SET category=?, anomaly_name=?, severity=?, dept=? '
            'WHERE anomaly_code=? AND (category!=? OR anomaly_name!=? OR severity!=? OR dept!=?)',
            (
                meta_a['category'], meta_a['name'], meta_a['severity'], meta_a['dept'],
                acode, meta_a['category'], meta_a['name'], meta_a['severity'], meta_a['dept'],
            ),
        )
    c.commit()


def _norm_header(h):
    if h is None:
        return ''
    s = str(h)
    first_line = s.split('\n')[0].strip()
    if not first_line and '\n' in s:
        first_line = s.split('\n')[1].strip()
    first_line = first_line.lstrip('*').strip()
    first_line = re.sub(r'[\s\r\n]+', '', first_line)
    first_line = first_line.replace('（', '(').replace('）', ')')
    return first_line


def _to_float(v, default=0.0):
    if v is None or isinstance(v, bool):
        return default
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(',', '')
    if not s or s in ('-', '--', '/', 'N/A', '#N/A', '#DIV/0!', '#VALUE!'):
        return default
    try:
        return float(s)
    except ValueError:
        return default


def _to_str(v):
    if v is None:
        return ''
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    s = str(v).strip()
    if s.lower() == 'nan':
        return ''
    return s


def _to_date_str(v):
    if v is None:
        return ''
    if isinstance(v, datetime):
        return v.strftime('%Y-%m-%d')
    if isinstance(v, date):
        return v.strftime('%Y-%m-%d')
    s = str(v).strip()
    if not s or s in ('-', '--', '/', 'NaT', 'None', 'nan'):
        return ''
    m = re.match(r'^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})', s)
    if m:
        return f'{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}'
    return ''


def _to_milestone_str(v):
    d = _to_date_str(v)
    if d:
        return d
    s = _to_str(v)
    if not s:
        return ''
    low = s.lower()
    if low in ('-', '--', '/', 'n', 'no', '0', 'false', '未配齐', '未齐套', '未开料', '否', '无', '未完成'):
        return ''
    if low in ('y', 'yes', '1', 'true', 'ok', '是', '已配齐', '配齐', '已齐套', '齐套', '已开料', '完成', '已完成'):
        return 'Y'
    return s


def _days_between(d1, d2):
    if not d1 or not d2:
        return None
    try:
        dt1 = datetime.strptime(d1[:10], '%Y-%m-%d').date()
        dt2 = datetime.strptime(d2[:10], '%Y-%m-%d').date()
        return (dt2 - dt1).days
    except ValueError:
        return None


def _short_block(block_no):
    s = (block_no or '').strip()
    if '/' in s:
        return s.split('/')[-1]
    return s


def _is_surface_treated(val):
    s = (val or '').strip()
    return bool(s) and s not in ('无', '无要求', '不处理', '未标注', '-', '/', 'N/A', 'NA', 'NONE', 'none')


def _is_high_pipe_grade(pgrade):
    s = (pgrade or '').strip().upper()
    if not s:
        return False
    return bool(re.match(r'^(?:(?:LR|CCS|DNV|ABS|BV|NK|RINA|KR|GL|CLASS)\s*)?(?:I{1,2}|[ⅠⅡ]|[12])(?:级)?$', s))


def get_project_config(c, project_no):
    row = c.execute('SELECT * FROM project_configs WHERE project_no=?', (project_no,)).fetchone()
    if row:
        cols = [d[0] for d in c.execute('SELECT * FROM project_configs LIMIT 0').description]
        cfg = dict(zip(cols, row))
        try:
            cfg['team_rule'] = json.loads(cfg.get('team_rule_json') or '{}')
        except ValueError:
            cfg['team_rule'] = {}
        return cfg
    rule = DEFAULT_TEAM_RULES.get(project_no) or DEFAULT_TEAM_RULES['S416-1']
    return {
        'project_no': project_no,
        'project_name': project_no,
        'project_type': '商船',
        'team_rule': dict(rule),
        'wip_warn_days': 7,
        'wip_overdue_days': 14,
    }


def save_project_config(c, payload, who=''):
    project_no = _to_str(payload.get('project_no'))
    if not project_no:
        raise ValueError('缺少项目号 project_no')
    project_name = _to_str(payload.get('project_name')) or project_no
    project_type = _to_str(payload.get('project_type')) or '商船'
    if project_type not in ('商船', '海工'):
        project_type = '商船'
    team_rule = payload.get('team_rule')
    if not isinstance(team_rule, dict):
        team_rule = DEFAULT_TEAM_RULES.get(project_no) or DEFAULT_TEAM_RULES['S416-1']
    wip_warn = max(1, int(_to_float(payload.get('wip_warn_days'), 7)))
    wip_over = max(wip_warn + 1, int(_to_float(payload.get('wip_overdue_days'), 14)))
    ts = now_ts()
    c.execute("""
INSERT INTO project_configs(project_no, project_name, project_type, team_rule_json, wip_warn_days, wip_overdue_days, updated_by, updated_at)
VALUES(?,?,?,?,?,?,?,?)
ON CONFLICT(project_no) DO UPDATE SET
 project_name=excluded.project_name,
 project_type=excluded.project_type,
 team_rule_json=excluded.team_rule_json,
 wip_warn_days=excluded.wip_warn_days,
 wip_overdue_days=excluded.wip_overdue_days,
 updated_by=excluded.updated_by,
 updated_at=excluded.updated_at
""", (project_no, project_name, project_type, json.dumps(team_rule, ensure_ascii=False), wip_warn, wip_over, who, ts))

    cur = c.execute(
        'SELECT id, material, dn_mm, fit_team, weld_team, release_team FROM project_spools WHERE project_no=? AND is_active=1',
        (project_no,),
    )
    updates = []
    for sid, mat, dn, ft, wt, rt in cur.fetchall():
        team = compute_assigned_team(mat, dn, team_rule, ft, wt, rt)
        updates.append((team, sid))
    if updates:
        c.executemany('UPDATE project_spools SET assigned_team=? WHERE id=?', updates)
    c.commit()
    return get_project_config(c, project_no)


def compute_assigned_team(material, dn_mm, team_rule, fit_team='', weld_team='', release_team=''):
    rule = team_rule or {}
    mode = rule.get('mode') or 'cs_dn_threshold'
    if mode == 'cs_dn_threshold':
        thr = float(rule.get('dn_threshold', 100.0))
        t_above = rule.get('team_above') or '集萃班组'
        t_other = rule.get('team_other') or '惠森班组'
        if (material or '').strip().upper() == 'C.S' and float(dn_mm or 0) >= thr:
            return t_above
        return t_other
    if mode == 'actual_only':
        for t in (fit_team, weld_team, release_team):
            if t:
                return _extract_contractor(t) or t
        return '未分配'
    return '未分配'


def _extract_contractor(team_str):
    s = (team_str or '').strip()
    if not s:
        return ''
    if '集萃' in s:
        return '集萃班组'
    if '惠森' in s:
        return '惠森班组'
    return s


def compute_current_stage(rec):
    if rec.get('handover_date'):
        return 'handover'
    if rec.get('release_date'):
        return 'release'
    if rec.get('weld_date'):
        return 'weld'
    if rec.get('fit_date'):
        return 'fit'
    if rec.get('cut_date'):
        return 'cut'
    return 'not_started'


def compute_exclusion(remark, is_valid):
    if is_valid and is_valid.upper() != 'Y':
        return 1, f'是否有效={is_valid}'
    rmk = (remark or '').strip()
    for kw in EXCLUDED_REMARK_KEYWORDS:
        if kw in rmk:
            return 1, f'备注:{rmk}'
    return 0, ''


HEADER_ALIASES = {
    '一级区域': 'area1', '二级区域/模块号': 'area2', '总段号/甲板层': 'grand_block',
    '分段号/片体号': 'block_no', 'ISOID': 'iso_id', '管段号': 'spool_no',
    '管段版本号': 'revision', 'ISO属性号': 'iso_alias', '管段类型': 'spool_type',
    '管道级别': 'pipe_grade', '作业阶段': 'working_stage', '托盘号(制作)': 'fab_pallet',
    '托盘号(安装)': 'install_pallet', '材质': 'material', '管段总长': 'length_mm',
    '重量': 'weight_kg', '内表面处理': 'in_surface', '外表面处理': 'out_surface',
    '油漆代码': 'paint_code', '表面处理工艺路线': 'surface_route',
    '管子内表面积': 'in_area_m2', '管子外表面积': 'out_area_m2', '通径': 'dn_mm',
    '工艺系统代码': 'process_system', '管道等级': 'pipe_class', '绝缘厚度': 'insulation_thick',
    '设计压力': 'design_pressure', '设计温度': 'design_temp', '工作压力': 'operate_pressure',
    '工作温度': 'operate_temp', 'RT(%)': 'rt_pct', 'UT(%)': 'ut_pct', 'MT(%)': 'mt_pct',
    'PT(%)': 'pt_pct', '车间试压压力': 'shop_test_pressure', '更新时间': 'update_date',
    '提交人': 'issue_person', '备注': 'remark', '是否有效': 'is_valid',
    '材料配齐': 'mat_ready_date', '材料配齐日期': 'mat_ready_date', '材料配齐时间': 'mat_ready_date',
    '材料齐套': 'mat_ready_date', '材料齐套日期': 'mat_ready_date', '材料齐套时间': 'mat_ready_date',
    '配齐日期': 'mat_ready_date', '配齐时间': 'mat_ready_date', '齐套日期': 'mat_ready_date',
    '齐套状态': 'mat_ready_date', '配料日期': 'mat_ready_date', '领料日期': 'mat_ready_date',
    '开料': 'open_date', '开料日期': 'open_date', '开料时间': 'open_date',
    '套料日期': 'open_date', '套料时间': 'open_date', '开料单日期': 'open_date', '开料下发日期': 'open_date',
    '下料日期': 'cut_date', '组对日期': 'fit_date', '组对班组': 'fit_team',
    '组对主管确认时间': 'fit_sup_date', '组对质检确认时间': 'fit_qc_date',
    '焊接日期': 'weld_date', '焊接班组': 'weld_team', '焊接主管确认时间': 'weld_sup_date',
    '焊接质检确认时间': 'weld_qc_date', 'NDT抽检日期': 'ndt_date', 'NDT结果': 'ndt_result',
    '试压日期': 'test_date', '放行日期': 'release_date', '放行班组': 'release_team',
    '放行主管确认时间': 'release_sup_date', '放行主管确认人': 'release_sup_user',
    '放行质检确认时间': 'release_qc_date', '放行质检确认人': 'release_qc_user',
    '交接集配时间': 'handover_date', '集配接收时间': 'collect_recv_date',
    '进涂时间': 'paint_in_date', '出涂时间': 'paint_out_date', '涂装交接集配时间': 'paint_handover_date',
}
DATE_FIELDS = {
    'update_date', 'cut_date', 'fit_date', 'fit_sup_date', 'fit_qc_date',
    'weld_date', 'weld_sup_date', 'weld_qc_date', 'ndt_date', 'test_date',
    'release_date', 'release_sup_date', 'release_qc_date', 'handover_date',
    'collect_recv_date', 'paint_in_date', 'paint_out_date', 'paint_handover_date',
}
FLOAT_FIELDS = {
    'length_mm', 'weight_kg', 'in_area_m2', 'out_area_m2', 'dn_mm',
    'insulation_thick', 'rt_pct', 'ut_pct', 'mt_pct', 'pt_pct',
}
MILESTONE_FIELDS = {'mat_ready_date', 'open_date'}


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

    col_map = {}
    for ci, h in enumerate(header_row):
        if not h:
            continue
        if h in HEADER_ALIASES and HEADER_ALIASES[h] not in col_map:
            col_map[HEADER_ALIASES[h]] = ci

    if 'spool_no' not in col_map:
        wb.close()
        raise ValueError('缺少必填列「管段号」')

    recs = []
    seen = {}
    dup_rows = []
    max_prod_date = ''
    for r_idx, row in enumerate(rows_iter, start=header_idx + 1):
        if not row:
            continue
        ci_sp = col_map['spool_no']
        spool_no = _to_str(row[ci_sp]) if ci_sp < len(row) else ''
        if not spool_no:
            continue
        if spool_no in seen:
            dup_rows.append(f'第{r_idx}行「{spool_no}」(与第{seen[spool_no]}行重复)')
            continue
        seen[spool_no] = r_idx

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

        for field in HEADER_ALIASES.values():
            if field not in rec:
                rec[field] = 0.0 if field in FLOAT_FIELDS else ''

        if not rec['is_valid']:
            rec['is_valid'] = 'Y'
        rec['current_stage'] = compute_current_stage(rec)
        excl, reason = compute_exclusion(rec['remark'], rec['is_valid'])
        rec['is_excluded'] = excl
        rec['exclude_reason'] = reason
        rec['assigned_team'] = compute_assigned_team(
            rec['material'], rec['dn_mm'], team_rule,
            rec['fit_team'], rec['weld_team'], rec['release_team'],
        )
        cur_today = today_str()
        for dcol in ('cut_date', 'fit_date', 'weld_date', 'release_date', 'handover_date'):
            if rec[dcol] and rec[dcol] <= cur_today and rec[dcol] > max_prod_date:
                max_prod_date = rec[dcol]
        recs.append(rec)

    wb.close()
    if dup_rows:
        sample = '、'.join(dup_rows[:5])
        raise ValueError(f'文件内存在 {len(dup_rows)} 行重复管段号（{sample}），请先去重后再导入')
    if not recs:
        raise ValueError('未解析到有效管段行')

    return recs, {
        'header_row': header_idx,
        'matched_cols': len(col_map),
        'max_prod_date': max_prod_date or today_str(),
    }


def detect_spool_anomalies(rec, ref_date=None, team_rule=None, wip_warn_days=7, wip_overdue_days=14, import_today=None, mat_class_baselines=None, pipe_class_map=None, severity_out=None):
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
    if length <= 0 or length > 12000:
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
    for lbl, dv, tv in (
        ('组对', d_fit, rec.get('fit_team')),
        ('焊接', d_weld, rec.get('weld_team')),
        ('放行', d_rel, rec.get('release_team')),
    ):
        if dv and not tv:
            unpaired.append(f'{lbl}已报工({dv})但缺少班组')
    if unpaired:
        hits.append(('PROD_DATE_TEAM_UNPAIRED', '；'.join(unpaired)))

    if sp_val > 0 and d_rel and not d_test:
        hits.append(('PROD_SHOP_TEST_MISSING', f'需试压{sp_val:g}BAR，已放行({d_rel})但无试压日期'))
    if d_hand and not d_rsup:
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

    return hits


def preview_full_import(c, project_no, filename, data):
    project_no = _to_str(project_no)
    if not project_no:
        raise ValueError('请指定项目号（如 S416-1）')
    cfg = get_project_config(c, project_no)
    team_rule = cfg['team_rule']
    recs, meta = parse_spools_xlsx(data, team_rule=team_rule)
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
                import_today=imp_today,
            )
            if hits:
                anom_spools.add(sp)
                for code, _ in hits:
                    anom_by_cat[ANOMALY_META[code]['category']] += 1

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
    c.execute("""
INSERT OR IGNORE INTO project_configs(project_no, project_name, project_type, team_rule_json, wip_warn_days, wip_overdue_days, updated_by, updated_at)
VALUES(?,?,?,?,?,?,?,?)
""", (
        project_no, cfg['project_name'], cfg['project_type'],
        json.dumps(team_rule, ensure_ascii=False),
        cfg['wip_warn_days'], cfg['wip_overdue_days'], who, ts,
    ))

    recs, meta = parse_spools_xlsx(data, team_rule=team_rule)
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
                import_today=imp_today, mat_class_baselines=mat_class_baselines,
                pipe_class_map=pipe_class_map, severity_out=sev_map,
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
        meta_a = ANOMALY_META[code]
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
        'added_cnt': added_cnt, 'restored_cnt': restored_cnt, 'progressed_cnt': progressed_cnt,
        'rollback_cnt': rollback_cnt, 'updated_cnt': updated_cnt, 'removed_cnt': removed_cnt,
        'anomaly_cnt': len(detected_anomalies), 'auto_closed_anomalies': len(auto_close_ids),
    }


def _write_progress_snapshot(c, project_no, snap_date, batch_id, cfg):
    rows = c.execute("""
SELECT is_excluded, weight_kg, cut_date, fit_date, weld_date, release_date, handover_date,
       current_stage, fab_pallet, assigned_team
FROM project_spools WHERE project_no=? AND is_active=1
""", (project_no,)).fetchall()

    total_sp = len(rows)
    eff_sp = excl_sp = 0
    total_wt = cut_wt = fit_wt = weld_wt = rel_wt = hand_wt = 0.0
    cut_c = fit_c = weld_c = rel_c = hand_c = 0
    wip_total = wip_7 = wip_14 = 0
    pallets = defaultdict(lambda: [0, 0])
    by_team = defaultdict(lambda: {'total': 0, 'handover': 0, 'wt': 0.0, 'hand_wt': 0.0})

    w_warn = cfg.get('wip_warn_days', 7)
    w_over = cfg.get('wip_overdue_days', 14)

    for is_ex, wt, d_cut, d_fit, d_weld, d_rel, d_hand, st, pal, team in rows:
        if is_ex:
            excl_sp += 1
            continue
        eff_sp += 1
        wt = float(wt or 0)
        total_wt += wt
        if d_cut: cut_c += 1; cut_wt += wt
        if d_fit: fit_c += 1; fit_wt += wt
        if d_weld: weld_c += 1; weld_wt += wt
        if d_rel: rel_c += 1; rel_wt += wt
        if d_hand: hand_c += 1; hand_wt += wt
        if st in ('cut', 'fit', 'weld', 'release'):
            wip_total += 1
            st_dt = {'cut': d_cut, 'fit': d_fit, 'weld': d_weld, 'release': d_rel}[st]
            age = _days_between(st_dt, snap_date)
            if age is not None:
                if age > w_over: wip_14 += 1
                if age > w_warn: wip_7 += 1
        if pal:
            pallets[pal][0] += 1
            if d_hand: pallets[pal][1] += 1
        tm = by_team[team or '未分配']
        tm['total'] += 1; tm['wt'] += wt
        if d_hand: tm['handover'] += 1; tm['hand_wt'] += wt

    total_pal = len(pallets)
    comp_pal = sum(1 for t, h in pallets.values() if t > 0 and h == t)
    ts = now_ts()
    c.execute("""
INSERT INTO project_import_snapshots(
 project_no, snapshot_date, batch_id, total_spools, effective_spools, excluded_spools, total_weight_kg,
 cut_cnt, cut_wt, fit_cnt, fit_wt, weld_cnt, weld_wt, release_cnt, release_wt, handover_cnt, handover_wt,
 wip_total, wip_overdue_7d, wip_overdue_14d, total_pallets, complete_pallets, breakdown_json, created_at
) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
ON CONFLICT(project_no, snapshot_date) DO UPDATE SET
 batch_id=excluded.batch_id, total_spools=excluded.total_spools, effective_spools=excluded.effective_spools,
 excluded_spools=excluded.excluded_spools, total_weight_kg=excluded.total_weight_kg,
 cut_cnt=excluded.cut_cnt, cut_wt=excluded.cut_wt, fit_cnt=excluded.fit_cnt, fit_wt=excluded.fit_wt,
 weld_cnt=excluded.weld_cnt, weld_wt=excluded.weld_wt, release_cnt=excluded.release_cnt, release_wt=excluded.release_wt,
 handover_cnt=excluded.handover_cnt, handover_wt=excluded.handover_wt,
 wip_total=excluded.wip_total, wip_overdue_7d=excluded.wip_overdue_7d, wip_overdue_14d=excluded.wip_overdue_14d,
 total_pallets=excluded.total_pallets, complete_pallets=excluded.complete_pallets,
 breakdown_json=excluded.breakdown_json, created_at=excluded.created_at
""", (
        project_no, snap_date, batch_id, total_sp, eff_sp, excl_sp, round(total_wt, 2),
        cut_c, round(cut_wt, 2), fit_c, round(fit_wt, 2), weld_c, round(weld_wt, 2),
        rel_c, round(rel_wt, 2), hand_c, round(hand_wt, 2),
        wip_total, wip_7, wip_14, total_pal, comp_pal,
        json.dumps(by_team, ensure_ascii=False), ts,
    ))


def _write_anomaly_snapshot(c, project_no, snap_date, batch_id):
    rows = c.execute(
        'SELECT spool_no, category, anomaly_code FROM project_anomalies WHERE project_no=? AND is_active=1',
        (project_no,),
    ).fetchall()
    spools = {r[0] for r in rows}
    by_cat = Counter(r[1] for r in rows)
    by_code = Counter(r[2] for r in rows)
    ts = now_ts()
    c.execute("""
INSERT INTO project_anomaly_snapshots(
 project_no, snapshot_date, batch_id, total_items, total_spools, tech_items, prod_items, qual_items, by_code_json, created_at
) VALUES(?,?,?,?,?,?,?,?,?,?)
ON CONFLICT(project_no, snapshot_date) DO UPDATE SET
 batch_id=excluded.batch_id, total_items=excluded.total_items, total_spools=excluded.total_spools,
 tech_items=excluded.tech_items, prod_items=excluded.prod_items, qual_items=excluded.qual_items,
 by_code_json=excluded.by_code_json, created_at=excluded.created_at
""", (
        project_no, snap_date, batch_id, len(rows), len(spools),
        by_cat['tech'], by_cat['prod'], by_cat['qual'],
        json.dumps(dict(by_code), ensure_ascii=False), ts,
    ))


def list_projects(c):
    rows = c.execute("""
SELECT s.project_no,
       COUNT(*) AS total_rows,
       SUM(CASE WHEN s.is_excluded=0 THEN 1 ELSE 0 END) AS effective_rows,
       SUM(CASE WHEN s.is_excluded=0 THEN s.weight_kg ELSE 0 END) AS weight_kg,
       SUM(CASE WHEN s.is_excluded=0 AND s.handover_date!='' THEN 1 ELSE 0 END) AS handover_cnt,
       SUM(CASE WHEN s.is_excluded=0 AND s.handover_date!='' THEN s.weight_kg ELSE 0 END) AS handover_wt
FROM project_spools s
WHERE s.is_active=1
GROUP BY s.project_no
ORDER BY s.project_no ASC
""").fetchall()
    out = []
    for proj, tot, eff, wt, hc, hwt in rows:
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
            'handover_cnt': hc, 'handover_pct': round(hc * 100.0 / eff, 1) if eff else 0.0,
            'handover_wt_pct': round((hwt or 0) * 100.0 / wt, 1) if wt else 0.0,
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

    where = ['project_no=?', 'is_active=1']
    params = [project_no]
    if team and team != 'all': where.append('assigned_team=?'); params.append(team)
    if material and material != 'all':
        if material == 'SS_ALL': where.append("material IN ('SS','DSS')")
        else: where.append('material=?'); params.append(material)
    if working_stage and working_stage != 'all': where.append('working_stage=?'); params.append(working_stage)

    sql = f"""
SELECT spool_no, area1, area2, grand_block, block_no, fab_pallet, material, dn_mm, weight_kg,
       working_stage, assigned_team, current_stage, is_excluded,
       mat_ready_date, open_date,
       cut_date, fit_date, weld_date, release_date, release_sup_date, release_qc_date, handover_date,
       paint_in_date, paint_out_date, paint_handover_date
FROM project_spools WHERE {' AND '.join(where)}
"""
    rows = c.execute(sql, params).fetchall()

    total_all = len(rows)
    excluded_cnt = eff_cnt = 0
    total_wt = 0.0
    funnel = {k: {'cnt': 0, 'wt': 0.0} for k in ('mat_ready', 'open', 'cut', 'fit', 'weld', 'release', 'handover', 'paint_in', 'paint_out')}
    wip_ages = defaultdict(list)
    wip_counts = Counter()
    wip_weights = defaultdict(float)
    rel_sup_cnt = rel_qc_cnt = 0
    teams = defaultdict(lambda: {
        'total': 0, 'wt': 0.0, 'cut': 0, 'fit': 0, 'weld': 0, 'release': 0, 'handover': 0, 'hand_wt': 0.0,
        'wip_cnt': 0, 'wip_wt': 0.0, 'wip_overdue_7d': 0, 'wip_overdue_14d': 0,
        'st_not_started': 0, 'st_cut': 0, 'st_fit': 0, 'st_weld': 0, 'st_release': 0, 'st_handover': 0,
    })
    areas = defaultdict(lambda: {
        'total': 0, 'wt': 0.0, 'not_started': 0, 'cut': 0, 'fit': 0, 'weld': 0, 'release': 0, 'handover': 0, 'hand_wt': 0.0,
        'wip_overdue_7d': 0,
        'children': defaultdict(lambda: {
            'total': 0, 'wt': 0.0, 'not_started': 0, 'cut': 0, 'fit': 0, 'weld': 0, 'release': 0, 'handover': 0, 'hand_wt': 0.0,
        }),
    })
    pallets = defaultdict(lambda: {
        'area1': '', 'block': '', 'total': 0, 'wt': 0.0,
        'not_started': 0, 'cut': 0, 'fit': 0, 'weld': 0, 'release': 0, 'handover': 0, 'hand_wt': 0.0,
    })
    daily = defaultdict(lambda: {'cut': 0, 'fit': 0, 'weld': 0, 'release': 0, 'handover': 0, 'handover_wt': 0.0})

    w_warn, w_over = cfg['wip_warn_days'], cfg['wip_overdue_days']
    wip_over_7 = wip_over_14 = 0
    has_paint_data = False

    for (
        sp, a1, a2, gb, blk, pal, mat, dn, wt, ws_stage, asg_team, cur_st, is_ex,
        d_mat, d_open,
        d_cut, d_fit, d_weld, d_rel, d_rsup, d_rqc, d_hand, d_pin, d_pout, d_phand
    ) in rows:
        if is_ex: excluded_cnt += 1; continue
        eff_cnt += 1
        wt = float(wt or 0); total_wt += wt
        if d_mat: funnel['mat_ready']['cnt'] += 1; funnel['mat_ready']['wt'] += wt
        if d_open: funnel['open']['cnt'] += 1; funnel['open']['wt'] += wt
        if d_cut: funnel['cut']['cnt'] += 1; funnel['cut']['wt'] += wt; daily[d_cut]['cut'] += 1
        if d_fit: funnel['fit']['cnt'] += 1; funnel['fit']['wt'] += wt; daily[d_fit]['fit'] += 1
        if d_weld: funnel['weld']['cnt'] += 1; funnel['weld']['wt'] += wt; daily[d_weld]['weld'] += 1
        if d_rel:
            funnel['release']['cnt'] += 1; funnel['release']['wt'] += wt; daily[d_rel]['release'] += 1
            if d_rsup: rel_sup_cnt += 1
            if d_rqc: rel_qc_cnt += 1
        if d_hand:
            funnel['handover']['cnt'] += 1; funnel['handover']['wt'] += wt
            daily[d_hand]['handover'] += 1; daily[d_hand]['handover_wt'] += wt
        if d_pin: has_paint_data = True; funnel['paint_in']['cnt'] += 1; funnel['paint_in']['wt'] += wt
        if d_pout: has_paint_data = True; funnel['paint_out']['cnt'] += 1; funnel['paint_out']['wt'] += wt

        wip_counts[cur_st] += 1; wip_weights[cur_st] += wt
        age = None
        if cur_st in ('cut', 'fit', 'weld', 'release'):
            st_dt = {'cut': d_cut, 'fit': d_fit, 'weld': d_weld, 'release': d_rel}[cur_st]
            age = _days_between(st_dt, ref_date)
            if age is not None:
                wip_ages[cur_st].append(age)
                if age > w_warn: wip_over_7 += 1
                if age > w_over: wip_over_14 += 1

        tm = teams[asg_team or '未分配']
        tm['total'] += 1; tm['wt'] += wt
        st_key = 'st_' + cur_st
        if st_key in tm:
            tm[st_key] += 1
        if cur_st in ('cut', 'fit', 'weld', 'release'):
            tm['wip_cnt'] += 1; tm['wip_wt'] += wt
            if age is not None:
                if age > w_warn: tm['wip_overdue_7d'] += 1
                if age > w_over: tm['wip_overdue_14d'] += 1
        if d_cut: tm['cut'] += 1
        if d_fit: tm['fit'] += 1
        if d_weld: tm['weld'] += 1
        if d_rel: tm['release'] += 1
        if d_hand: tm['handover'] += 1; tm['hand_wt'] += wt

        ar = areas[a1 or '未分区']
        ar['total'] += 1; ar['wt'] += wt; ar[cur_st] += 1
        if age is not None and age > w_warn:
            ar['wip_overdue_7d'] += 1
        if d_hand: ar['hand_wt'] += wt
        sub = ar['children'][a2 or '未分子区']
        sub['total'] += 1; sub['wt'] += wt; sub[cur_st] += 1
        if d_hand: sub['hand_wt'] += wt

        if pal:
            pl = pallets[pal]
            pl['area1'] = a1; pl['block'] = _short_block(blk); pl['total'] += 1; pl['wt'] += wt
            if cur_st == 'not_started': pl['not_started'] += 1
            if d_cut: pl['cut'] += 1
            if d_fit: pl['fit'] += 1
            if d_weld: pl['weld'] += 1
            if d_rel: pl['release'] += 1
            if d_hand: pl['handover'] += 1; pl['hand_wt'] += wt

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
        cnt = funnel[key]['cnt']; wt_t = round(funnel[key]['wt'] / 1000.0, 2); ages = wip_ages.get(key, [])
        conv_pct = round(cnt * 100.0 / prev_cnt, 1) if prev_cnt else 0.0
        prev_cnt = cnt if key in ('cut', 'fit', 'weld', 'release', 'handover') else prev_cnt
        funnel_steps.append({
            'key': key, 'label': label, 'cum_cnt': cnt,
            'cum_pct': round(cnt * 100.0 / eff_cnt, 1) if eff_cnt else 0.0,
            'cum_wt_t': wt_t, 'cum_wt_pct': round(funnel[key]['wt'] * 100.0 / total_wt, 1) if total_wt else 0.0,
            'wip_cnt': wip_counts[key] if key != 'handover' else 0,
            'wip_wt_t': round(wip_weights[key] / 1000.0, 2) if key != 'handover' else 0.0,
            'median_dwell': _median(ages),
            'overdue_7d': sum(1 for a in ages if a > w_warn),
            'overdue_14d': sum(1 for a in ages if a > w_over),
            'conv_pct': conv_pct,
            'is_bottleneck': bool(max_wip_cnt > 0 and key == max_wip_key),
        })

    funnel_by_key = {f['key']: f for f in funnel_steps}
    process_bars = [
        {
            'key': 'issued', 'label': '发图', 'group': 'prep',
            'cnt': eff_cnt, 'cnt_pct': 100.0 if eff_cnt else 0.0,
            'wt_t': round(total_wt / 1000.0, 2), 'wt_pct': 100.0 if total_wt else 0.0,
            'filled': bool(eff_cnt > 0), 'wip_cnt': 0, 'wip_wt_t': 0.0, 'median_dwell': 0,
            'overdue_7d': 0, 'overdue_14d': 0, 'is_bottleneck': False,
        },
        {
            'key': 'mat_ready', 'label': '材料配齐', 'group': 'prep',
            'cnt': funnel['mat_ready']['cnt'],
            'cnt_pct': round(funnel['mat_ready']['cnt'] * 100.0 / eff_cnt, 1) if eff_cnt else 0.0,
            'wt_t': round(funnel['mat_ready']['wt'] / 1000.0, 2),
            'wt_pct': round(funnel['mat_ready']['wt'] * 100.0 / total_wt, 1) if total_wt else 0.0,
            'filled': bool(funnel['mat_ready']['cnt'] > 0), 'wip_cnt': 0, 'wip_wt_t': 0.0, 'median_dwell': 0,
            'overdue_7d': 0, 'overdue_14d': 0, 'is_bottleneck': False,
        },
        {
            'key': 'open', 'label': '开料', 'group': 'prep',
            'cnt': funnel['open']['cnt'],
            'cnt_pct': round(funnel['open']['cnt'] * 100.0 / eff_cnt, 1) if eff_cnt else 0.0,
            'wt_t': round(funnel['open']['wt'] / 1000.0, 2),
            'wt_pct': round(funnel['open']['wt'] * 100.0 / total_wt, 1) if total_wt else 0.0,
            'filled': bool(funnel['open']['cnt'] > 0), 'wip_cnt': 0, 'wip_wt_t': 0.0, 'median_dwell': 0,
            'overdue_7d': 0, 'overdue_14d': 0, 'is_bottleneck': False,
        },
    ]
    for f in funnel_steps:
        grp = 'deliver' if f['key'] in ('handover', 'paint_in', 'paint_out') else 'fab'
        process_bars.append({
            'key': f['key'], 'label': f['label'], 'group': grp,
            'cnt': f['cum_cnt'], 'cnt_pct': f['cum_pct'],
            'wt_t': f['cum_wt_t'], 'wt_pct': f['cum_wt_pct'],
            'filled': True, 'wip_cnt': f['wip_cnt'], 'wip_wt_t': f['wip_wt_t'], 'median_dwell': f['median_dwell'],
            'overdue_7d': f['overdue_7d'], 'overdue_14d': f['overdue_14d'],
            'is_bottleneck': f['is_bottleneck'],
        })

    stage_dist = []
    for sk, slbl in (
        ('handover', '已交接集配'),
        ('release', '已放行待交接'),
        ('weld', '已焊接待放行'),
        ('fit', '已组对待焊接'),
        ('cut', '已下料待组对'),
        ('not_started', '未开始'),
    ):
        sc = wip_counts[sk]
        sw = wip_weights[sk]
        stage_dist.append({
            'key': sk, 'label': slbl, 'cnt': sc,
            'cnt_pct': round(sc * 100.0 / eff_cnt, 1) if eff_cnt else 0.0,
            'wt_t': round(sw / 1000.0, 2),
            'wt_pct': round(sw * 100.0 / total_wt, 1) if total_wt else 0.0,
        })

    team_rows = [{
        'team': tname, 'total': td['total'],
        'cnt_share': round(td['total'] * 100.0 / eff_cnt, 1) if eff_cnt else 0.0,
        'wt_t': round(td['wt'] / 1000.0, 2),
        'wt_share': round(td['wt'] * 100.0 / total_wt, 1) if total_wt else 0.0,
        'cut': td['cut'], 'fit': td['fit'], 'weld': td['weld'], 'release': td['release'], 'handover': td['handover'],
        'handover_pct': round(td['handover'] * 100.0 / td['total'], 1) if td['total'] else 0.0,
        'hand_wt_t': round(td['hand_wt'] / 1000.0, 2),
        'hand_wt_pct': round(td['hand_wt'] * 100.0 / td['wt'], 1) if td['wt'] else 0.0,
        'wip_cnt': td['wip_cnt'], 'wip_wt_t': round(td['wip_wt'] / 1000.0, 2),
        'wip_overdue_7d': td['wip_overdue_7d'], 'wip_overdue_14d': td['wip_overdue_14d'],
        'st_not_started': td['st_not_started'], 'st_cut': td['st_cut'], 'st_fit': td['st_fit'],
        'st_weld': td['st_weld'], 'st_release': td['st_release'], 'st_handover': td['st_handover'],
    } for tname, td in sorted(teams.items(), key=lambda kv: -kv[1]['wt'])]

    area_rows = []
    for a1, ad in sorted(areas.items(), key=lambda kv: -kv[1]['total']):
        children = [{
            'area2': a2, 'total': sd['total'], 'wt_t': round(sd['wt'] / 1000.0, 2),
            'not_started': sd['not_started'], 'cut': sd['cut'], 'fit': sd['fit'],
            'weld': sd['weld'], 'release': sd['release'], 'handover': sd['handover'],
            'handover_pct': round(sd['handover'] * 100.0 / sd['total'], 1) if sd['total'] else 0.0,
            'hand_wt_pct': round(sd['hand_wt'] * 100.0 / sd['wt'], 1) if sd['wt'] else 0.0,
        } for a2, sd in sorted(ad['children'].items(), key=lambda kv: -kv[1]['total'])]
        area_rows.append({
            'area1': a1, 'total': ad['total'], 'wt_t': round(ad['wt'] / 1000.0, 2),
            'not_started': ad['not_started'], 'cut': ad['cut'], 'fit': ad['fit'],
            'weld': ad['weld'], 'release': ad['release'], 'handover': ad['handover'],
            'wip_overdue_7d': ad['wip_overdue_7d'],
            'handover_pct': round(ad['handover'] * 100.0 / ad['total'], 1) if ad['total'] else 0.0,
            'hand_wt_pct': round(ad['hand_wt'] * 100.0 / ad['wt'], 1) if ad['wt'] else 0.0,
            'children': children,
        })

    total_pallets = len(pallets)
    complete_pallets = in_progress_pallets = not_started_pallets = near_complete_pallets = 0
    tail_pallets = []
    for pal_no, pd_info in pallets.items():
        tot = pd_info['total']; hand = pd_info['handover']; rem = tot - hand
        pct = round(hand * 100.0 / tot, 1) if tot else 0.0
        if hand == tot and tot > 0: complete_pallets += 1
        elif pd_info['cut'] == 0 and pd_info['fit'] == 0: not_started_pallets += 1
        else:
            in_progress_pallets += 1
            if rem <= 5:
                near_complete_pallets += 1
            if hand > 0 or rem <= 5:
                tail_pallets.append({
                    'fab_pallet': pal_no, 'area1': pd_info['area1'], 'block': pd_info['block'],
                    'total': tot, 'handover': hand, 'remaining': rem, 'handover_pct': pct,
                    'wt_t': round(pd_info['wt'] / 1000.0, 2),
                    'not_started': pd_info['not_started'],
                    'cut': pd_info['cut'], 'fit': pd_info['fit'], 'weld': pd_info['weld'], 'release': pd_info['release'],
                })
    tail_pallets.sort(key=lambda x: (0 if x['remaining'] <= 5 else 1, -x['handover_pct'], x['remaining']))

    all_daily_dates = sorted(daily.keys())
    daily_dates = all_daily_dates[-14:]
    daily_trend = [{
        'date': d, 'cut': daily[d]['cut'], 'fit': daily[d]['fit'],
        'weld': daily[d]['weld'], 'release': daily[d]['release'],
        'handover': daily[d]['handover'], 'handover_wt_t': round(daily[d]['handover_wt'] / 1000.0, 2),
    } for d in daily_dates]

    recent_7 = all_daily_dates[-7:]
    n7 = len(recent_7)
    rem_cnt = max(0, eff_cnt - funnel['handover']['cnt'])
    rem_wt_t = round(max(0.0, total_wt - funnel['handover']['wt']) / 1000.0, 2)
    avg_hand_7 = round(sum(daily[d]['handover'] for d in recent_7) / n7, 1) if n7 else 0.0
    avg_hand_wt_7 = round(sum(daily[d]['handover_wt'] for d in recent_7) / (1000.0 * n7), 2) if n7 else 0.0
    avg_cut_7 = round(sum(daily[d]['cut'] for d in recent_7) / n7, 1) if n7 else 0.0
    pace = {
        'active_days': n7,
        'avg_cut': avg_cut_7,
        'avg_handover': avg_hand_7,
        'avg_handover_wt_t': avg_hand_wt_7,
        'remaining_cnt': rem_cnt,
        'remaining_wt_t': rem_wt_t,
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

    anom_cnt = c.execute('SELECT COUNT(*) FROM project_anomalies WHERE project_no=? AND is_active=1', (project_no,)).fetchone()[0]
    anom_p0 = c.execute("SELECT COUNT(*) FROM project_anomalies WHERE project_no=? AND is_active=1 AND severity='P0'", (project_no,)).fetchone()[0]
    wip_total = wip_counts['cut'] + wip_counts['fit'] + wip_counts['weld'] + wip_counts['release']
    return {
        'project_no': project_no, 'config': cfg, 'last_batch': last_batch, 'delta': delta,
        'pace': pace, 'stage_dist': stage_dist, 'process_bars': process_bars,
        'kpi': {
            'total_all': total_all, 'effective_cnt': eff_cnt, 'excluded_cnt': excluded_cnt,
            'total_wt_t': round(total_wt / 1000.0, 2),
            'handover_cnt': funnel['handover']['cnt'],
            'handover_pct': round(funnel['handover']['cnt'] * 100.0 / eff_cnt, 1) if eff_cnt else 0.0,
            'handover_wt_t': round(funnel['handover']['wt'] / 1000.0, 2),
            'handover_wt_pct': round(funnel['handover']['wt'] * 100.0 / total_wt, 1) if total_wt else 0.0,
            'not_started_cnt': wip_counts['not_started'], 'wip_total': wip_total,
            'wip_wt_t': round((wip_weights['cut'] + wip_weights['fit'] + wip_weights['weld'] + wip_weights['release']) / 1000.0, 2),
            'wip_overdue_7d': wip_over_7, 'wip_overdue_14d': wip_over_14,
            'total_pallets': total_pallets, 'complete_pallets': complete_pallets,
            'in_progress_pallets': in_progress_pallets, 'not_started_pallets': not_started_pallets,
            'near_complete_pallets': near_complete_pallets,
            'pallet_complete_pct': round(complete_pallets * 100.0 / total_pallets, 1) if total_pallets else 0.0,
            'rel_sup_rate': round(rel_sup_cnt * 100.0 / funnel['release']['cnt'], 1) if funnel['release']['cnt'] else 0.0,
            'rel_qc_rate': round(rel_qc_cnt * 100.0 / funnel['release']['cnt'], 1) if funnel['release']['cnt'] else 0.0,
            'active_anomalies': anom_cnt, 'active_anomalies_p0': anom_p0,
        },
        'funnel': funnel_steps, 'teams': team_rows, 'areas': area_rows,
        'tail_pallets': tail_pallets[:30], 'daily_trend': daily_trend, 's_curve': s_curve,
    }

def build_profile(c, project_no):
    cfg = get_project_config(c, project_no)
    rows = c.execute("""
SELECT area1, area2, grand_block, block_no, iso_alias, fab_pallet,
       material, dn_mm, length_mm, weight_kg, in_area_m2, out_area_m2,
       spool_type, pipe_grade, working_stage, process_system,
       in_surface, out_surface, surface_route, insulation_thick,
       rt_pct, ut_pct, mt_pct, pt_pct, shop_test_pressure,
       assigned_team, handover_date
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
        return {'cnt': 0, 'wt': 0.0, 'hand': 0, 'area': 0.0}

    def _pack_buckets(bmap, limit=None, include_area=False):
        items = []
        for k, v in bmap.items():
            item = {
                'name': k,
                'cnt': v['cnt'],
                'cnt_pct': round(v['cnt'] * 100.0 / eff_cnt, 1),
                'wt_t': round(v['wt'] / 1000.0, 2),
                'wt_pct': round(v['wt'] * 100.0 / tot_wt, 1) if tot_wt else 0.0,
                'hand_pct': round(v['hand'] * 100.0 / v['cnt'], 1) if v['cnt'] else 0.0,
            }
            if include_area:
                item['area_m2'] = round(v['area'], 1)
            items.append(item)
        items.sort(key=lambda x: (-x['cnt'], -x['wt_t'], x['name']))
        return items[:limit] if limit else items

    a1s, a2s, gbs, blks, isos, pals = set(), set(), set(), set(), set(), set()
    weights, lengths = [], []
    tot_wt = tot_len = tot_in_area = tot_out_area = 0.0
    dn_map = defaultdict(lambda: {'cnt': 0, 'wt': 0.0, 'hand': 0, 'hand_wt': 0.0})
    dn_bands = [
        ('小管(≤DN50)', 0, 50, 'small'),
        ('中管(DN65-150)', 50.001, 150, 'medium'),
        ('大管(DN200-300)', 150.001, 300, 'large'),
        ('超大管(>DN300)', 300.001, 99999, 'xlarge'),
    ]
    band_stats = {lbl: {'label': lbl, 'key': bk, 'cnt': 0, 'wt': 0.0, 'hand': 0, 'hand_wt': 0.0} for lbl, _, _, bk in dn_bands}
    sys_map = defaultdict(lambda: {'cnt': 0, 'wt': 0.0, 'hand': 0})
    mat_map = defaultdict(lambda: {'cnt': 0, 'wt': 0.0, 'hand': 0})
    grade_map = defaultdict(_new_bucket)
    stage_map = defaultdict(_new_bucket)
    type_map = defaultdict(_new_bucket)
    in_surf_map = defaultdict(_new_bucket)
    out_surf_map = defaultdict(_new_bucket)
    route_map = defaultdict(_new_bucket)

    insul_cnt = ndt_cnt = shop_test_cnt = 0
    rt_cnt = ut_cnt = mt_cnt = pt_cnt = 0
    rt_wt = ut_wt = mt_wt = pt_wt = shop_test_wt = insul_wt = 0.0
    in_req_cnt = out_req_cnt = dual_surf_cnt = route_miss_cnt = 0
    in_req_area = out_req_area = 0.0

    for (a1, a2, gb, blk, iso, pal, mat, dn, ln, wt, in_a, out_a,
         stype, pgrade, wstage, psys, insf, outsf, sroute, insul,
         rt, ut, mt, pt, sp_str, team, d_hand) in rows:
        if a1: a1s.add(a1)
        if a2: a2s.add(a2)
        if gb: gbs.add(gb)
        if blk: blks.add(blk)
        if iso: isos.add(iso)
        if pal: pals.add(pal)
        wt = float(wt or 0); ln = float(ln or 0); dn = float(dn or 0)
        in_a = float(in_a or 0); out_a = float(out_a or 0)
        tot_wt += wt; tot_len += ln; tot_in_area += in_a; tot_out_area += out_a
        weights.append(wt); lengths.append(ln)
        dn_key = int(dn) if dn.is_integer() else dn
        dm = dn_map[dn_key]; dm['cnt'] += 1; dm['wt'] += wt
        if d_hand: dm['hand'] += 1; dm['hand_wt'] += wt
        for lbl, lo, hi, _ in dn_bands:
            if lo <= dn <= hi:
                bs = band_stats[lbl]; bs['cnt'] += 1; bs['wt'] += wt
                if d_hand: bs['hand'] += 1; bs['hand_wt'] += wt
                break
        sm = sys_map[psys or '未标注']; sm['cnt'] += 1; sm['wt'] += wt
        if d_hand: sm['hand'] += 1
        mm = mat_map[mat or '未知']; mm['cnt'] += 1; mm['wt'] += wt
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
            bk['cnt'] += 1; bk['wt'] += wt; bk['area'] += area_v
            if d_hand: bk['hand'] += 1

        has_in = _is_treated(insf)
        has_out = _is_treated(outsf)
        if has_in:
            in_req_cnt += 1; in_req_area += in_a
        if has_out:
            out_req_cnt += 1; out_req_area += out_a
        if has_in and has_out:
            dual_surf_cnt += 1
        if not (sroute or '').strip():
            route_miss_cnt += 1

        if float(insul or 0) > 0:
            insul_cnt += 1; insul_wt += wt
        rt_v = float(rt or 0); ut_v = float(ut or 0); mt_v = float(mt or 0); pt_v = float(pt or 0)
        if rt_v > 0: rt_cnt += 1; rt_wt += wt
        if ut_v > 0: ut_cnt += 1; ut_wt += wt
        if mt_v > 0: mt_cnt += 1; mt_wt += wt
        if pt_v > 0: pt_cnt += 1; pt_wt += wt
        if (rt_v + ut_v + mt_v + pt_v) > 0: ndt_cnt += 1
        if _to_float(sp_str, 0.0) > 0:
            shop_test_cnt += 1; shop_test_wt += wt

    weights.sort(); lengths.sort()
    dn_series = []
    cum_wt = 0.0
    dn_thr = float((cfg.get('team_rule') or {}).get('dn_threshold', 100.0))
    for dn_val in sorted(dn_map.keys()):
        d = dn_map[dn_val]; cum_wt += d['wt']
        dn_series.append({
            'dn': dn_val, 'cnt': d['cnt'], 'wt_t': round(d['wt'] / 1000.0, 2),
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
        'hand_cnt': band_stats[lbl]['hand'],
        'hand_cnt_pct': round(band_stats[lbl]['hand'] * 100.0 / band_stats[lbl]['cnt'], 1) if band_stats[lbl]['cnt'] else 0.0,
        'hand_wt_pct': round(band_stats[lbl]['hand_wt'] * 100.0 / band_stats[lbl]['wt'], 1) if band_stats[lbl]['wt'] else 0.0,
    } for lbl, _, _, bk in dn_bands]

    sys_by_wt = sorted([
        {'system': k, 'cnt': v['cnt'], 'wt_t': round(v['wt'] / 1000.0, 2),
         'wt_pct': round(v['wt'] * 100.0 / tot_wt, 1) if tot_wt else 0.0,
         'hand_pct': round(v['hand'] * 100.0 / v['cnt'], 1) if v['cnt'] else 0.0}
        for k, v in sys_map.items()
    ], key=lambda x: -x['wt_t'])[:15]
    sys_by_cnt = sorted([
        {'system': k, 'cnt': v['cnt'], 'wt_t': round(v['wt'] / 1000.0, 2),
         'cnt_pct': round(v['cnt'] * 100.0 / eff_cnt, 1),
         'hand_pct': round(v['hand'] * 100.0 / v['cnt'], 1) if v['cnt'] else 0.0}
        for k, v in sys_map.items()
    ], key=lambda x: -x['cnt'])[:15]
    mat_list = sorted([
        {'material': k, 'cnt': v['cnt'], 'cnt_pct': round(v['cnt'] * 100.0 / eff_cnt, 1),
         'wt_t': round(v['wt'] / 1000.0, 2), 'wt_pct': round(v['wt'] * 100.0 / tot_wt, 1) if tot_wt else 0.0,
         'hand_pct': round(v['hand'] * 100.0 / v['cnt'], 1) if v['cnt'] else 0.0}
        for k, v in mat_map.items()
    ], key=lambda x: -x['cnt'])

    ndt_breakdown = [
        {'name': '车间试压', 'key': 'shop_test', 'cnt': shop_test_cnt, 'cnt_pct': round(shop_test_cnt * 100.0 / eff_cnt, 1),
         'wt_t': round(shop_test_wt / 1000.0, 2), 'wt_pct': round(shop_test_wt * 100.0 / tot_wt, 1) if tot_wt else 0.0},
        {'name': 'RT 射线', 'key': 'rt', 'cnt': rt_cnt, 'cnt_pct': round(rt_cnt * 100.0 / eff_cnt, 1),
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
        'summary': {
            'effective_spools': eff_cnt, 'total_wt_t': round(tot_wt / 1000.0, 2),
            'total_len_m': round(tot_len / 1000.0, 1),
            'in_area_m2': round(tot_in_area, 1), 'out_area_m2': round(tot_out_area, 1),
            'avg_wt_kg': round(tot_wt / eff_cnt, 1), 'median_wt_kg': round(weights[eff_cnt // 2], 1),
            'max_wt_kg': round(weights[-1], 1),
            'avg_len_m': round((tot_len / eff_cnt) / 1000.0, 2), 'median_len_m': round(lengths[eff_cnt // 2] / 1000.0, 2),
            'area1_cnt': len(a1s), 'area2_cnt': len(a2s), 'grand_block_cnt': len(gbs),
            'block_cnt': len(blks), 'iso_cnt': len(isos), 'pallet_cnt': len(pals),
            'system_cnt': len(sys_map), 'insulation_cnt': insul_cnt,
            'penetration_cnt': type_map.get('成品管（穿舱件）', {}).get('cnt', 0),
            'field_fit_cnt': type_map.get('现校管', {}).get('cnt', 0),
            'ndt_cnt': ndt_cnt, 'shop_test_cnt': shop_test_cnt,
            'in_req_cnt': in_req_cnt, 'out_req_cnt': out_req_cnt,
            'dual_surface_cnt': dual_surf_cnt, 'route_missing_cnt': route_miss_cnt,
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

    rule_hints = {
        'TECH_MAT_CLASS_CONFLICT': '两级规则：项目显式映射硬冲突(P0)；同等级N≥5且主导材质族≥90%的离群管段(P1)',
    }
    dictionary = [{
        'code': acode, 'category': acat, 'category_label': CATEGORY_LABELS[acat],
        'name': aname, 'severity': asev, 'dept': adept,
        'rule_hint': rule_hints.get(acode, ''),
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

    return {
        'project_no': project_no,
        'kpi': {
            'total_items': sum(cat_totals.values()), 'total_spools': total_active_spools,
            'tech': cat_totals['tech'], 'prod': cat_totals['prod'], 'qual': cat_totals['qual'],
            'forwarded_cnt': forwarded_cnt, 'auto_closed_cnt': auto_closed_cnt,
        },
        'delta': delta, 'qc_obs': qc_obs, 'dictionary': dictionary, 'trend': trend,
        'total_filtered': total_filtered, 'page': page, 'page_size': page_size, 'items': items,
    }


def _build_anomaly_where(project_no, category='all', code='all', severity='all', status='active', team='all', q=''):
    where = ['project_no=?']
    params = [project_no]
    if status == 'active': where.append('is_active=1')
    elif status == 'closed_all': where.append("status IN ('closed','auto_closed')")
    elif status and status != 'all': where.append('status=?'); params.append(status)
    if category and category != 'all': where.append('category=?'); params.append(category)
    if code and code != 'all': where.append('anomaly_code=?'); params.append(code)
    if severity and severity != 'all': where.append('severity=?'); params.append(severity)
    if team and team != 'all': where.append('assigned_team=?'); params.append(team)
    q = (q or '').strip()
    if q:
        where.append('(spool_no LIKE ? OR fab_pallet LIKE ? OR block_no LIKE ? OR detail LIKE ? OR assignee LIKE ?)')
        like = f'%{q}%'
        params.extend([like, like, like, like, like])
    return ' AND '.join(where), params


def forward_anomalies(c, payload, who=''):
    project_no = _to_str(payload.get('project_no'))
    if not project_no: raise ValueError('缺少项目号')
    assignee = _to_str(payload.get('assignee'))
    if not assignee: raise ValueError('请指定处理责任人')
    due_date = _to_date_str(payload.get('due_date')) or ''
    note = _to_str(payload.get('note'))
    ids = payload.get('ids') or []
    ts = now_ts()

    if ids:
        clean_ids = [int(x) for x in ids if str(x).isdigit()]
        if not clean_ids: raise ValueError('未选择有效异常记录')
        q_marks = ','.join('?' for _ in clean_ids)
        rows = c.execute(
            f'SELECT id, spool_no, category, anomaly_name, severity, fab_pallet, assigned_team, detail '
            f'FROM project_anomalies WHERE project_no=? AND id IN ({q_marks})',
            [project_no] + clean_ids,
        ).fetchall()
    else:
        flt = payload.get('filter') or {}
        where, params = _build_anomaly_where(
            project_no, flt.get('category', 'all'), flt.get('code', 'all'),
            flt.get('severity', 'all'), flt.get('status', 'active'),
            flt.get('team', 'all'), flt.get('q', ''),
        )
        rows = c.execute(
            f'SELECT id, spool_no, category, anomaly_name, severity, fab_pallet, assigned_team, detail '
            f'FROM project_anomalies WHERE {where}', params,
        ).fetchall()

    if not rows: raise ValueError('当前筛选无待转发的异常记录')

    target_ids = [r[0] for r in rows]
    c.executemany(
        "UPDATE project_anomalies SET status='forwarded', assignee=?, due_date=?, forward_note=?, forwarded_by=?, forwarded_at=?, updated_at=? WHERE id=?",
        [(assignee, due_date, note, who, ts, ts, tid) for tid in target_ids],
    )
    c.commit()

    by_name = Counter(r[3] for r in rows)
    by_cat = Counter(CATEGORY_LABELS.get(r[2], r[2]) for r in rows)
    cat_summary = '、'.join(f'{k} {v}项' for k, v in by_cat.most_common())
    top_types = '\n'.join(f'  · {k}：{v} 根' for k, v in by_name.most_common(6))
    sample_spools = '、'.join(dict.fromkeys(r[1] for r in rows[:6]))
    wecom_text = (
        f'【{project_no} 项目数据异常转发处理】\n'
        f'责任人：@{assignee}' + (f'  |  截止日期：{due_date}' if due_date else '') + '\n'
        f'异常合计：{len(rows)} 项（{cat_summary}）\n'
        f'主要异常项：\n{top_types}\n'
        f'示例管段：{sample_spools}' + (' 等' if len(rows) > 6 else '') + '\n'
        + (f'处理说明：{note}\n' if note else '')
        + f'请于源系统修正后通知调度重新全量导入，系统将自动核销闭环。（发起人：{who or "APS"}）'
    )
    return {'updated': len(target_ids), 'assignee': assignee, 'due_date': due_date, 'wecom_text': wecom_text}


def update_anomaly_status(c, payload, who=''):
    ids = [int(x) for x in (payload.get('ids') or []) if str(x).isdigit()]
    status = _to_str(payload.get('status'))
    if not ids or status not in ('open', 'forwarded', 'closed', 'ignored'):
        raise ValueError('无效的异常 ID 或状态')
    note = _to_str(payload.get('note'))
    ts = now_ts()
    if status == 'closed':
        c.executemany(
            'UPDATE project_anomalies SET status=?, is_active=0, closed_at=?, closed_by=?, forward_note=CASE WHEN ?!="" THEN ? ELSE forward_note END, updated_at=? WHERE id=?',
            [(status, ts, who, note, note, ts, tid) for tid in ids],
        )
    else:
        c.executemany(
            'UPDATE project_anomalies SET status=?, is_active=1, forward_note=CASE WHEN ?!="" THEN ? ELSE forward_note END, updated_at=? WHERE id=?',
            [(status, note, note, ts, tid) for tid in ids],
        )
    c.commit()
    return {'updated': len(ids), 'status': status}


def export_anomalies_xlsx(c, project_no, category='all', code='all', severity='all', status='active', team='all', q=''):
    where, params = _build_anomaly_where(project_no, category, code, severity, status, team, q)
    rows = c.execute(f"""
SELECT spool_no, area1, block_no, fab_pallet, assigned_team,
       category, anomaly_code, anomaly_name, severity, dept, detail,
       status, assignee, due_date, forward_note, forwarded_by, forwarded_at
FROM project_anomalies
WHERE {where}
ORDER BY CASE severity WHEN 'P0' THEN 0 WHEN 'P1' THEN 1 ELSE 2 END, category, anomaly_code, spool_no
""", params).fetchall()

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = '数据异常整改清单'
    headers = [
        '序号', '管段号', '一级区域', '分段', '制作托盘号', '应属班组',
        '异常大类', '异常编码', '标准化异常名称', '级别', '归口部门', '异常详情',
        '当前状态', '处理责任人', '整改截止日', '转发说明', '整改回复(填写)',
    ]
    widths = [6, 28, 10, 10, 26, 12, 14, 24, 24, 8, 12, 34, 14, 12, 13, 22, 24]
    _apply_sheet_header(ws, headers, widths)
    body_font = Font(name='Microsoft YaHei', size=10)
    thin = Side(style='thin', color='CBD5E1')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    for idx, r in enumerate(rows, start=1):
        ws.append([
            idx, r[0], r[1], r[2], r[3], r[4],
            CATEGORY_LABELS.get(r[5], r[5]), r[6], r[7], r[8], r[9], r[10],
            STATUS_LABELS.get(r[11], r[11]), r[12], r[13], r[14], '',
        ])
        for ci in range(1, len(headers) + 1):
            cell = ws.cell(idx + 1, ci)
            cell.font = body_font
            cell.border = border
            cell.alignment = Alignment(horizontal='center' if ci in (1, 3, 4, 6, 10, 13, 14, 15) else 'left', vertical='center')

    ws2 = wb.create_sheet('标准化异常汇总')
    _apply_sheet_header(ws2, ['异常大类', '异常编码', '标准化异常名称', '级别', '归口部门', '命中项数'], [16, 26, 26, 8, 14, 12])
    cnt_map = Counter((r[5], r[6], r[7], r[8], r[9]) for r in rows)
    for ri, ((cat, ac, an, sv, dp), cnt) in enumerate(cnt_map.most_common(), start=2):
        ws2.append([CATEGORY_LABELS.get(cat, cat), ac, an, sv, dp, cnt])
        for ci in range(1, 7):
            cell = ws2.cell(ri, ci); cell.font = body_font; cell.border = border

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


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
        elif stage == 'wip': where.append("current_stage IN ('cut','fit','weld','release')")
        elif stage == 'unfinished': where.append("current_stage != 'handover'")
        else: where.append('current_stage=?'); params.append(stage)
    if team and team != 'all': where.append('assigned_team=?'); params.append(team)
    if material and material != 'all':
        if material == 'SS_ALL': where.append("material IN ('SS','DSS')")
        else: where.append('material=?'); params.append(material)
    if dn_band and dn_band != 'all':
        if dn_band == 'small': where.append('dn_mm <= 50')
        elif dn_band == 'medium': where.append('dn_mm > 50 AND dn_mm <= 150')
        elif dn_band == 'large': where.append('dn_mm > 150 AND dn_mm <= 300')
        elif dn_band == 'xlarge': where.append('dn_mm > 300')
    q = (q or '').strip()
    if q:
        where.append('(spool_no LIKE ? OR fab_pallet LIKE ? OR block_no LIKE ? OR process_system LIKE ?)')
        lk = f'%{q}%'
        params.extend([lk, lk, lk, lk])
    return ' AND '.join(where), params


def query_spools(c, project_no, mode='spool', page=1, page_size=50, **flt):
    b = c.execute('SELECT ref_date FROM project_import_batches WHERE project_no=? ORDER BY id DESC LIMIT 1', (project_no,)).fetchone()
    ref_date = (b[0] if b and b[0] else today_str())
    where, params = _build_spool_where(project_no, **flt)

    if mode == 'pallet':
        rows = c.execute(f"""
SELECT fab_pallet, MAX(area1), MAX(block_no), COUNT(*), ROUND(SUM(weight_kg)/1000.0, 2),
       SUM(CASE WHEN cut_date!='' THEN 1 ELSE 0 END),
       SUM(CASE WHEN fit_date!='' THEN 1 ELSE 0 END),
       SUM(CASE WHEN weld_date!='' THEN 1 ELSE 0 END),
       SUM(CASE WHEN release_date!='' THEN 1 ELSE 0 END),
       SUM(CASE WHEN handover_date!='' THEN 1 ELSE 0 END)
FROM project_spools
WHERE {where}
GROUP BY fab_pallet
ORDER BY (COUNT(*) - SUM(CASE WHEN handover_date!='' THEN 1 ELSE 0 END)) ASC, fab_pallet ASC
""", params).fetchall()
        total = len(rows)
        page = max(1, int(page or 1)); page_size = min(200, max(10, int(page_size or 50)))
        sliced = rows[(page - 1) * page_size: page * page_size]
        items = [{
            'fab_pallet': r[0], 'area1': r[1], 'block': _short_block(r[2]),
            'total': r[3], 'wt_t': r[4], 'cut': r[5], 'fit': r[6], 'weld': r[7],
            'release': r[8], 'handover': r[9], 'remaining': r[3] - r[9],
            'handover_pct': round(r[9] * 100.0 / r[3], 1) if r[3] else 0.0,
        } for r in sliced]
        return {'mode': 'pallet', 'total': total, 'page': page, 'page_size': page_size, 'items': items, 'ref_date': ref_date}

    wip_over = flt.get('wip_overdue') or ''
    if wip_over in ('7', '14'):
        thr = int(wip_over)
        all_rows = c.execute(f"""
SELECT spool_no, area1, block_no, fab_pallet, material, dn_mm, length_mm, weight_kg,
       process_system, pipe_grade, working_stage, surface_route, assigned_team, current_stage,
       cut_date, fit_date, weld_date, release_date, handover_date, is_excluded, exclude_reason, remark
FROM project_spools WHERE {where} AND current_stage IN ('cut','fit','weld','release')
""", params).fetchall()
        filtered = []
        for r in all_rows:
            st = r[13]
            st_dt = {'cut': r[14], 'fit': r[15], 'weld': r[16], 'release': r[17]}[st]
            age = _days_between(st_dt, ref_date) or 0
            if age > thr:
                filtered.append((age, r))
        filtered.sort(key=lambda x: -x[0])
        total = len(filtered)
        page = max(1, int(page or 1)); page_size = min(200, max(10, int(page_size or 50)))
        sliced = filtered[(page - 1) * page_size: page * page_size]
        items = [_spool_row_to_dict(r, ref_date, age) for age, r in sliced]
        return {'mode': 'spool', 'total': total, 'page': page, 'page_size': page_size, 'items': items, 'ref_date': ref_date}

    total = c.execute(f'SELECT COUNT(*) FROM project_spools WHERE {where}', params).fetchone()[0]
    page = max(1, int(page or 1)); page_size = min(200, max(10, int(page_size or 50)))
    offset = (page - 1) * page_size
    cur = c.execute(f"""
SELECT spool_no, area1, block_no, fab_pallet, material, dn_mm, length_mm, weight_kg,
       process_system, pipe_grade, working_stage, surface_route, assigned_team, current_stage,
       cut_date, fit_date, weld_date, release_date, handover_date, is_excluded, exclude_reason, remark
FROM project_spools WHERE {where}
ORDER BY area1, fab_pallet, spool_no
LIMIT ? OFFSET ?
""", params + [page_size, offset])
    items = [_spool_row_to_dict(r, ref_date) for r in cur.fetchall()]
    return {'mode': 'spool', 'total': total, 'page': page, 'page_size': page_size, 'items': items, 'ref_date': ref_date}


def _spool_row_to_dict(r, ref_date, dwell_override=None):
    st = r[13]
    dwell = dwell_override
    if dwell is None and st in ('cut', 'fit', 'weld', 'release'):
        st_dt = {'cut': r[14], 'fit': r[15], 'weld': r[16], 'release': r[17]}[st]
        dwell = _days_between(st_dt, ref_date)
    return {
        'spool_no': r[0], 'area1': r[1], 'block': _short_block(r[2]), 'fab_pallet': r[3],
        'material': r[4], 'dn_mm': r[5], 'length_mm': round(r[6] or 0, 1), 'weight_kg': round(r[7] or 0, 2),
        'process_system': r[8], 'pipe_grade': r[9], 'working_stage': r[10], 'surface_route': r[11],
        'assigned_team': r[12], 'current_stage': st, 'stage_label': STAGE_LABEL.get(st, st),
        'cut_date': r[14], 'fit_date': r[15], 'weld_date': r[16], 'release_date': r[17], 'handover_date': r[18],
        'dwell_days': dwell, 'is_excluded': r[19], 'exclude_reason': r[20], 'remark': r[21],
    }


def export_spools_xlsx(c, project_no, **flt):
    where, params = _build_spool_where(project_no, **flt)
    rows = c.execute(f"""
SELECT spool_no, area1, block_no, fab_pallet, assigned_team, material, dn_mm, length_mm, weight_kg,
       process_system, pipe_grade, working_stage, surface_route, current_stage,
       cut_date, fit_date, weld_date, release_date, handover_date, remark
FROM project_spools WHERE {where}
ORDER BY area1, fab_pallet, spool_no
""", params).fetchall()

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = f'{project_no}_管段台账'
    headers = [
        '管段号', '一级区域', '分段', '制作托盘号', '应属班组', '材质', '通径(DN)', '长度(mm)', '重量(kg)',
        '工艺系统', '管道级别', '作业阶段', '工艺路线', '当前阶段',
        '下料日期', '组对日期', '焊接日期', '放行日期', '交接集配', '备注',
    ]
    widths = [28, 9, 9, 26, 11, 8, 9, 10, 10, 10, 9, 12, 10, 14, 12, 12, 12, 12, 12, 16]
    _apply_sheet_header(ws, headers, widths)
    for r in rows:
        ws.append([
            r[0], r[1], _short_block(r[2]), r[3], r[4], r[5], r[6], r[7], r[8],
            r[9], r[10], r[11], r[12], STAGE_LABEL.get(r[13], r[13]),
            r[14], r[15], r[16], r[17], r[18], r[19],
        ])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def list_batches(c, project_no):
    cur = c.execute("""
SELECT id, filename, file_sha256, imported_by, imported_at, ref_date,
       total_rows, effective_rows, excluded_rows,
       added_cnt, progressed_cnt, rollback_cnt, updated_cnt, removed_cnt, restored_cnt,
       anomaly_cnt, auto_closed_anomalies
FROM project_import_batches
WHERE project_no=?
ORDER BY id DESC LIMIT 30
""", (project_no,))
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _apply_sheet_header(ws, headers, widths):
    fill = PatternFill('solid', fgColor='1E3A5F')
    font = Font(name='Microsoft YaHei', size=10, bold=True, color='FFFFFF')
    thin = Side(style='thin', color='CBD5E1')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    ws.append(headers)
    ws.row_dimensions[1].height = 26
    for ci, w in enumerate(widths, start=1):
        cell = ws.cell(1, ci)
        cell.fill = fill; cell.font = font
        cell.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
        cell.border = border
        ws.column_dimensions[openpyxl.utils.get_column_letter(ci)].width = w


_CLOUD_LOADER_SNIPPET = """
/* 项目看板模块按需挂载（project.css + project.js） */
(function () {
  if (typeof document === 'undefined' || document.getElementById('apsProjectCss')) return;
  var lnk = document.createElement('link');
  lnk.id = 'apsProjectCss';
  lnk.rel = 'stylesheet';
  lnk.href = 'project.css';
  document.head.appendChild(lnk);
  var sc = document.createElement('script');
  sc.defer = true;
  sc.src = 'project.js';
  document.head.appendChild(sc);
})();
"""


_PROJECT_PERM_DEFS = (
    ('project_import', '管段状态导入'),
    ('project_demand_import', '需求计划导入'),
    ('project_manage', '项目规则与异常'),
)


def _register_project_permission(_auth):
    for key, label in _PROJECT_PERM_DEFS:
        if key not in _auth.PERMS:
            _auth.PERMS = tuple(_auth.PERMS) + (key,)
        _auth.PERM_NAMES[key] = label
        for role in ('admin', 'editor'):
            cur_p = _auth.ROLE_PERMS.get(role, ())
            if key not in cur_p:
                _auth.ROLE_PERMS[role] = tuple(cur_p) + (key,)


def _can_project_perm(handler, user, perm_key):
    if not user:
        return False
    return bool(handler.user_can(user, perm_key))


def _can_project_write(handler, user):
    return _can_project_perm(handler, user, 'project_import')


def install_routes(app_mod):
    if getattr(app_mod, '_project_routes_installed', False):
        return
    app_mod._project_routes_installed = True

    from server import auth as _auth
    _register_project_permission(_auth)

    orig_init_db = app_mod.init_db

    def _wrapped_init_db():
        orig_init_db()
        c = app_mod.db()
        try:
            init_project_db(c)
        finally:
            c.close()

    app_mod.init_db = _wrapped_init_db

    Handler = app_mod.Handler
    orig_do_get = Handler.do_GET
    orig_post_inner = Handler._do_POST_inner
    cloud_js_path = Path(__file__).resolve().parent.parent / 'aps_web' / 'cloud.js'

    def _project_do_get(self):
        u = urlparse(self.path)
        p, q = u.path, parse_qs(u.query)

        if p == '/cloud.js' and cloud_js_path.is_file():
            try:
                raw = cloud_js_path.read_text(encoding='utf-8')
                if 'apsProjectCss' not in raw:
                    raw = raw + '\n' + _CLOUD_LOADER_SNIPPET
                body = raw.encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/javascript; charset=utf-8')
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Cache-Control', 'no-cache')
                self.end_headers()
                self.wfile.write(body)
                return
            except Exception:
                return orig_do_get(self)

        if not p.startswith('/api/project/'):
            return orig_do_get(self)

        c = app_mod.db()
        try:
            init_project_db(c)
            proj = (q.get('project') or [''])[0].strip()

            if p == '/api/project/projects':
                return self.send_json({'ok': True, **list_projects(c)})

            if not proj:
                projs = list_projects(c)['projects']
                proj = projs[0]['project_no'] if projs else ''

            if p == '/api/project/overview':
                if not proj:
                    return self.send_json({'ok': True, 'empty': True, 'project_no': ''})
                team = (q.get('team') or ['all'])[0].strip() or 'all'
                mat = (q.get('material') or ['all'])[0].strip() or 'all'
                ws_st = (q.get('working_stage') or ['all'])[0].strip() or 'all'
                ck = ('/api/project/overview', proj, team, mat, ws_st, app_mod._db_cache_token(c))
                return self.send_cached_json(ck, lambda: {
                    'ok': True, 'empty': False,
                    **build_overview(c, proj, team=team, material=mat, working_stage=ws_st),
                })

            if p == '/api/project/profile':
                if not proj:
                    return self.send_json({'ok': True, 'empty': True, 'project_no': ''})
                ck = ('/api/project/profile', proj, app_mod._db_cache_token(c))
                return self.send_cached_json(ck, lambda: {'ok': True, **build_profile(c, proj)})

            if p == '/api/project/anomalies':
                if not proj:
                    return self.send_json({'ok': True, 'empty': True, 'project_no': '', 'items': [], 'dictionary': [], 'trend': []})
                return self.send_json({
                    'ok': True,
                    **build_anomalies_board(
                        c, proj,
                        category=(q.get('category') or ['all'])[0],
                        code=(q.get('code') or ['all'])[0],
                        severity=(q.get('severity') or ['all'])[0],
                        status=(q.get('status') or ['active'])[0],
                        team=(q.get('team') or ['all'])[0],
                        q=(q.get('q') or [''])[0],
                        page=(q.get('page') or ['1'])[0],
                        page_size=(q.get('page_size') or ['50'])[0],
                    ),
                })

            if p == '/api/project/anomalies/export':
                if not proj:
                    return self.send_json({'error': '请先选择项目'}, 400)
                data = export_anomalies_xlsx(
                    c, proj,
                    category=(q.get('category') or ['all'])[0],
                    code=(q.get('code') or ['all'])[0],
                    severity=(q.get('severity') or ['all'])[0],
                    status=(q.get('status') or ['active'])[0],
                    team=(q.get('team') or ['all'])[0],
                    q=(q.get('q') or [''])[0],
                )
                return self.send_xlsx(data, f'{proj}_数据异常整改清单.xlsx')

            if p == '/api/project/spools':
                if not proj:
                    return self.send_json({'ok': True, 'items': [], 'total': 0, 'page': 1, 'page_size': 50})
                return self.send_json({
                    'ok': True,
                    **query_spools(
                        c, proj,
                        mode=(q.get('mode') or ['spool'])[0],
                        page=(q.get('page') or ['1'])[0],
                        page_size=(q.get('page_size') or ['50'])[0],
                        area1=(q.get('area1') or [''])[0],
                        area2=(q.get('area2') or [''])[0],
                        block=(q.get('block') or [''])[0],
                        pallet=(q.get('pallet') or [''])[0],
                        stage=(q.get('stage') or [''])[0],
                        team=(q.get('team') or [''])[0],
                        material=(q.get('material') or [''])[0],
                        dn_band=(q.get('dn_band') or [''])[0],
                        wip_overdue=(q.get('wip_overdue') or [''])[0],
                        excluded=(q.get('excluded') or ['0'])[0],
                        q=(q.get('q') or [''])[0],
                    ),
                })

            if p == '/api/project/spools/export':
                if not proj:
                    return self.send_json({'error': '请先选择项目'}, 400)
                data = export_spools_xlsx(
                    c, proj,
                    area1=(q.get('area1') or [''])[0],
                    area2=(q.get('area2') or [''])[0],
                    block=(q.get('block') or [''])[0],
                    pallet=(q.get('pallet') or [''])[0],
                    stage=(q.get('stage') or [''])[0],
                    team=(q.get('team') or [''])[0],
                    material=(q.get('material') or [''])[0],
                    dn_band=(q.get('dn_band') or [''])[0],
                    excluded=(q.get('excluded') or ['0'])[0],
                    q=(q.get('q') or [''])[0],
                )
                return self.send_xlsx(data, f'{proj}_管段台账.xlsx')

            if p == '/api/project/batches':
                return self.send_json({'ok': True, 'batches': list_batches(c, proj) if proj else []})

            return self.send_json({'error': '未知接口 ' + p}, 404)
        except Exception as e:
            traceback.print_exc()
            return self.send_json({'ok': False, 'error': str(e)}, 500)
        finally:
            c.close()

    def _project_post_inner(self):
        u = urlparse(self.path)
        if not u.path.startswith('/api/project/'):
            return orig_post_inner(self)
        if not self._same_origin_ok():
            return self.send_json({'error': '跨站请求被拒绝'}, 403)
        c = app_mod.db()
        try:
            init_project_db(c)
            user = self.sess_user(c)
            if u.path in ('/api/project/preview_xlsx', '/api/project/import_xlsx'):
                need = 'project_import'
            elif u.path in ('/api/project/config', '/api/project/anomalies/forward', '/api/project/anomalies/status'):
                need = 'project_manage'
            else:
                return self.send_json({'error': '未知接口 ' + u.path}, 404)
            if not _can_project_perm(self, user, need):
                return self.send_json({'error': '无「%s」权限，请联系管理员开通' % _auth.PERM_NAMES.get(need, need)}, 403)
            who = user['name'] if user else self.who()

            if u.path in ('/api/project/preview_xlsx', '/api/project/import_xlsx'):
                parsed = self.parse_multipart()
                if parsed is None:
                    return self.send_json({'error': '需要 multipart/form-data'}, 400)
                fields, files = parsed
                if 'file' not in files:
                    return self.send_json({'error': '缺少 file 字段'}, 400)
                fn, data = files['file']
                proj = _to_str(fields.get('project_no')) or 'S416-1'
                if u.path == '/api/project/preview_xlsx':
                    res = preview_full_import(c, proj, fn, data)
                    return self.send_json({'ok': True, **res})
                force = str(fields.get('force') or '').lower() in ('1', 'true', 'yes')
                res = execute_full_import(c, proj, fn, data, who=who, force=force)
                app_mod.log_event(
                    c, '', '项目导入',
                    f'{proj} 全量导入 {os.path.basename(fn)}（有效 {res["effective_rows"]} / 推进 {res["progressed_cnt"]} / 移出 {res["removed_cnt"]} / 异常 {res["anomaly_cnt"]}）',
                    who,
                )
                return self.send_json({'ok': True, **res})

            body = self.body_json() or {}
            if u.path == '/api/project/config':
                cfg = save_project_config(c, body, who=who)
                app_mod.log_event(c, '', '项目配置', f'更新 {cfg["project_no"]} 班组判定与看板配置', who)
                return self.send_json({'ok': True, 'config': cfg})

            if u.path == '/api/project/anomalies/forward':
                res = forward_anomalies(c, body, who=who)
                app_mod.log_event(
                    c, '', '异常转发',
                    f'{body.get("project_no","")} 转发 {res["updated"]} 项数据异常给 {res["assignee"]}',
                    who,
                )
                return self.send_json({'ok': True, **res})

            if u.path == '/api/project/anomalies/status':
                res = update_anomaly_status(c, body, who=who)
                return self.send_json({'ok': True, **res})

            return self.send_json({'error': '未知接口 ' + u.path}, 404)
        except ValueError as e:
            return self.send_json({'ok': False, 'error': str(e)}, 400)
        except Exception as e:
            traceback.print_exc()
            return self.send_json({'ok': False, 'error': str(e)}, 500)
        finally:
            c.close()

    Handler.do_GET = _project_do_get
    Handler._do_POST_inner = _project_post_inner
