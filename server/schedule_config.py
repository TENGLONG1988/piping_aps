# -*- coding: utf-8 -*-
"""计划排布输入设置中心与可排产准入引擎（Phase 1 底座）。

整合项目看板（需求/台账）、异常明细（作业阻塞）与下料作业（车间参数），
并补齐配料计划与组对计划所需的全局日历/策略、工位产能台账与人工缺件标记。

核心业务不变量（排产准入双条件）：
  1. 材料理论齐全：project_spools.open_date（开料日期）非空；
  2. 实际可作业：exceptions 表中该管段无未关闭异常（done_date 为空且 status != '已关闭'）。
  两条件同时满足，管段方可进入可排产池。
配料前置规则：
  下料完成（cut_date 非空）+ 异常已关闭 + 未人工勾选缺件标记 -> 可进入配料计划。
"""
import json
import math
import re
from datetime import datetime

STAGES = ('cutting', 'kitting', 'fitup')
STAGE_LABELS = {
    'cutting': '下料工序',
    'kitting': '配料工序',
    'fitup': '组对工序',
}
DAY_TYPES = ('workday', 'overtime', 'holiday', 'maintenance')
MATERIAL_SCOPES = ('ALL', 'C.S', 'SS_ALL')
CAP_UNITS = ('小时/天', '托盘/天', '寸径/天', '根/天', '吨/天')
CARRIER_TYPES = ('steel_pallet', 'long_rack', 'ground_slot')
CARRIER_TYPE_LABELS = {
    'steel_pallet': '实体铁托盘/料筐',
    'long_rack': '中管长料架',
    'ground_slot': '大管地面托位(不进铁托盘)',
}
DN_BANDS = ('small', 'medium', 'large')
DN_BAND_LABELS = {'small': '小管', 'medium': '中管', 'large': '大管'}
DEFAULT_KITTING_CONFIG = {
    'small_max_dn': 80,
    'medium_max_dn': 200,
    'small_min_per_spool': 6.0,
    'medium_min_per_spool': 12.0,
    'large_min_per_spool': 25.0,
    'carrier_setup_min': 10.0,
    'default_shift_hours': 7.5,
    'split_by_dn_band': 1,
    'allow_cross_day_split': 1,
    'small_pallet_merge_mode': 'separate',
    'large_pipe_mode': 'ground_slot',
    'require_full_pallet_cut': 0,
    'allow_partial_fittings': 0,
    'min_lead_days': 1,
    'max_lead_days': 3,
}
DEFAULT_FITUP_ALLOCATIONS = [
    ('ALL', '集萃班组', '碳钢车间', 'C.S', 10, 8.0, 25.0, '寸径/人·天', 1, '默认碳钢项目管工配置（暂不分大小管）'),
    ('ALL', '惠森班组', '不锈钢车间', 'SS_ALL', 4, 8.0, 22.0, '寸径/人·天', 1, '默认不锈钢项目管工配置（暂不分大小管）'),
]
DEFAULT_FITUP_QUOTA_CONFIG = {
    'quota_mode': 'inch_dia',   # inch_dia | labor_hour | joint_count
    'sheet_name': '',
    'header_row': 1,
    'col_mapping_json': json.dumps({
        'dn_col': '通径/DN（待定）',
        'wall_col': '壁厚/SCH（待定）',
        'material_col': '材质（待定）',
        'quota_val_col': '组对定额（待定）',
        'unit_col': '定额单位（待定）',
    }, ensure_ascii=False),
    'default_inch_per_hour': 3.0,
    'status_note': '表头待定：拿到正式组对定额表后，在下方填入实际 Excel 列名即可启用自动匹配',
}

DEFAULT_KITTING_CARRIERS = [
    ('CAR-CS-SM', '碳钢小管实体铁托盘', 'steel_pallet', 'C.S', 'small', 20, 1200.0, 50.0, 50, 30, 1, '小管直管段+管件散件筐装'),
    ('CAR-CS-MD', '碳钢中管长料架/铁托盘', 'long_rack', 'C.S', 'medium', 10, 2000.0, 60.0, 40, 25, 1, '中管受单重与长度双约束'),
    ('CAR-CS-LG', '碳钢大管地面托位(不进铁托盘)', 'ground_slot', 'C.S', 'large', 3, 4000.0, 80.0, 20, 15, 1, '大管不进铁托盘，行车吊运至大管枕木位'),
    ('CAR-SS-SM', '不锈钢小管专用铁托盘', 'steel_pallet', 'SS_ALL', 'small', 18, 1000.0, 45.0, 25, 15, 1, '不锈钢防渗碳隔离专用料筐'),
    ('CAR-SS-MD', '不锈钢中管专用料架', 'long_rack', 'SS_ALL', 'medium', 8, 1800.0, 55.0, 20, 12, 1, '不锈钢中管专用垫木料架'),
    ('CAR-SS-LG', '不锈钢大管隔离地面位(不进铁托盘)', 'ground_slot', 'SS_ALL', 'large', 2, 3500.0, 70.0, 12, 8, 1, '不锈钢大管不进铁托盘，专用隔离枕木位'),
]

DEFAULT_POLICY = {
    'horizon_days': 14,
    'freeze_days': 1,
    'weight_due': 50,
    'weight_kit': 35,
    'weight_setup': 15,
    'require_open_date': 1,
    'require_exc_closed': 1,
    'kitting_require_cut_date': 1,
    'kitting_buffer_days': 1,
    'kitting_daily_pallet_cap': 20,
    'fitup_wip_cap': 60,
}

DEFAULT_WORKCENTERS = [
    # 配料工序默认工位
    ('kitting', 'KIT-CS-01', '碳钢配料发料区', '碳钢车间', '集萃班组', 'C.S', 0, 1200, 12, '托盘/天', 25, 2, 1, '按托盘波次配齐管段与管件'),
    ('kitting', 'KIT-SS-01', '不锈钢配料发料区', '不锈钢车间', '惠森班组', 'SS_ALL', 0, 1200, 8, '托盘/天', 30, 2, 1, '不锈钢防污染专用配料区'),
    # 组对工序默认工位/班组线
    ('fitup', 'FIT-CS-SM', '碳钢小管组对线 (≤DN80)', '碳钢车间', '集萃班组', 'C.S', 0, 80, 120, '寸径/天', 12, 4, 1, '中小径碳钢管段流水组对'),
    ('fitup', 'FIT-CS-LG', '碳钢中大管组对平台 (>DN80)', '碳钢车间', '集萃班组', 'C.S', 81, 1200, 180, '寸径/天', 18, 6, 1, '中大径及厚壁碳钢管段平台组对'),
    ('fitup', 'FIT-SS-01', '不锈钢专用组对平台', '不锈钢车间', '惠森班组', 'SS_ALL', 0, 1200, 100, '寸径/天', 20, 4, 1, '不锈钢/双相钢独立隔离组对'),
]

_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_CODE_RE = re.compile(r'^[A-Za-z0-9_.\-]{2,40}$')


def _now_str():
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def _safe_int(val, default, lo, hi):
    try:
        v = int(val)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


def _safe_float(val, default, lo, hi):
    try:
        v = float(val)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(v):
        return default
    return max(lo, min(hi, v))


def init_schedule_config_db(c):
    c.execute('''CREATE TABLE IF NOT EXISTS aps_sched_policy (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        horizon_days INTEGER NOT NULL DEFAULT 14,
        freeze_days INTEGER NOT NULL DEFAULT 1,
        weight_due INTEGER NOT NULL DEFAULT 50,
        weight_kit INTEGER NOT NULL DEFAULT 35,
        weight_setup INTEGER NOT NULL DEFAULT 15,
        require_open_date INTEGER NOT NULL DEFAULT 1,
        require_exc_closed INTEGER NOT NULL DEFAULT 1,
        kitting_require_cut_date INTEGER NOT NULL DEFAULT 1,
        kitting_buffer_days INTEGER NOT NULL DEFAULT 1,
        kitting_daily_pallet_cap INTEGER NOT NULL DEFAULT 20,
        fitup_wip_cap INTEGER NOT NULL DEFAULT 60,
        updated_by TEXT DEFAULT '',
        updated_at TEXT DEFAULT ''
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS aps_sched_workcenters (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        stage TEXT NOT NULL,
        code TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        workshop TEXT DEFAULT '',
        team_name TEXT DEFAULT '',
        material_scope TEXT DEFAULT 'ALL',
        dn_min REAL DEFAULT 0,
        dn_max REAL DEFAULT 1200,
        daily_cap_value REAL DEFAULT 0,
        cap_unit TEXT DEFAULT '寸径/天',
        std_min_per_unit REAL DEFAULT 15,
        headcount INTEGER DEFAULT 1,
        enabled INTEGER NOT NULL DEFAULT 1,
        note TEXT DEFAULT '',
        updated_by TEXT DEFAULT '',
        updated_at TEXT DEFAULT ''
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS aps_sched_calendars (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        cal_date TEXT NOT NULL,
        scope TEXT NOT NULL DEFAULT 'ALL',
        day_type TEXT NOT NULL DEFAULT 'holiday',
        shift_hours REAL NOT NULL DEFAULT 0,
        note TEXT DEFAULT '',
        updated_by TEXT DEFAULT '',
        updated_at TEXT DEFAULT '',
        UNIQUE(cal_date, scope)
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS aps_kitting_shortages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_no TEXT NOT NULL,
        spool_no TEXT NOT NULL,
        fab_pallet TEXT DEFAULT '',
        is_shortage INTEGER NOT NULL DEFAULT 1,
        shortage_note TEXT DEFAULT '',
        marked_by TEXT DEFAULT '',
        marked_at TEXT DEFAULT '',
        UNIQUE(project_no, spool_no)
    )''')
    c.execute('INSERT OR IGNORE INTO aps_sched_policy (id) VALUES (1)')
    wc_cnt = c.execute('SELECT COUNT(*) FROM aps_sched_workcenters').fetchone()[0]
    if wc_cnt == 0:
        ts = _now_str()
        c.executemany(
            '''INSERT OR IGNORE INTO aps_sched_workcenters
               (stage, code, name, workshop, team_name, material_scope,
                dn_min, dn_max, daily_cap_value, cap_unit, std_min_per_unit,
                headcount, enabled, note, updated_by, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
            [row + ('system', ts) for row in DEFAULT_WORKCENTERS],
        )
    c.execute('''CREATE TABLE IF NOT EXISTS aps_kitting_config (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        small_max_dn INTEGER NOT NULL DEFAULT 80,
        medium_max_dn INTEGER NOT NULL DEFAULT 200,
        small_min_per_spool REAL NOT NULL DEFAULT 6.0,
        medium_min_per_spool REAL NOT NULL DEFAULT 12.0,
        large_min_per_spool REAL NOT NULL DEFAULT 25.0,
        carrier_setup_min REAL NOT NULL DEFAULT 10.0,
        default_shift_hours REAL NOT NULL DEFAULT 7.5,
        split_by_dn_band INTEGER NOT NULL DEFAULT 1,
        allow_cross_day_split INTEGER NOT NULL DEFAULT 1,
        small_pallet_merge_mode TEXT NOT NULL DEFAULT 'separate',
        large_pipe_mode TEXT NOT NULL DEFAULT 'ground_slot',
        require_full_pallet_cut INTEGER NOT NULL DEFAULT 0,
        allow_partial_fittings INTEGER NOT NULL DEFAULT 0,
        min_lead_days INTEGER NOT NULL DEFAULT 1,
        max_lead_days INTEGER NOT NULL DEFAULT 3,
        updated_by TEXT DEFAULT '',
        updated_at TEXT DEFAULT ''
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS aps_kitting_carriers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        code TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        carrier_type TEXT NOT NULL DEFAULT 'steel_pallet',
        material_scope TEXT NOT NULL DEFAULT 'C.S',
        dn_band TEXT NOT NULL DEFAULT 'small',
        max_spools INTEGER NOT NULL DEFAULT 15,
        max_weight_kg REAL NOT NULL DEFAULT 1500.0,
        max_inch_dia REAL NOT NULL DEFAULT 50.0,
        total_pool_qty INTEGER NOT NULL DEFAULT 30,
        buffer_slot_cap INTEGER NOT NULL DEFAULT 20,
        enabled INTEGER NOT NULL DEFAULT 1,
        note TEXT DEFAULT '',
        updated_by TEXT DEFAULT '',
        updated_at TEXT DEFAULT ''
    )''')
    c.execute('INSERT OR IGNORE INTO aps_kitting_config (id) VALUES (1)')
    car_cnt = c.execute('SELECT COUNT(*) FROM aps_kitting_carriers').fetchone()[0]
    if car_cnt == 0:
        ts = _now_str()
        c.executemany(
            '''INSERT OR IGNORE INTO aps_kitting_carriers
               (code, name, carrier_type, material_scope, dn_band, max_spools,
                max_weight_kg, max_inch_dia, total_pool_qty, buffer_slot_cap,
                enabled, note, updated_by, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
            [row + ('system', ts) for row in DEFAULT_KITTING_CARRIERS],
        )
    c.execute('''CREATE TABLE IF NOT EXISTS aps_fitup_allocations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_no TEXT NOT NULL DEFAULT 'ALL',
        team_name TEXT NOT NULL,
        workshop TEXT DEFAULT '',
        material_scope TEXT NOT NULL DEFAULT 'ALL',
        fitter_count INTEGER NOT NULL DEFAULT 6,
        daily_hours REAL NOT NULL DEFAULT 8.0,
        quota_per_person_day REAL NOT NULL DEFAULT 25.0,
        quota_unit TEXT NOT NULL DEFAULT '寸径/人·天',
        enabled INTEGER NOT NULL DEFAULT 1,
        note TEXT DEFAULT '',
        updated_by TEXT DEFAULT '',
        updated_at TEXT DEFAULT '',
        UNIQUE(project_no, team_name, material_scope)
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS aps_fitup_overtime (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        plan_date TEXT NOT NULL,
        project_no TEXT NOT NULL DEFAULT 'ALL',
        team_name TEXT NOT NULL DEFAULT 'ALL',
        extra_fitters INTEGER NOT NULL DEFAULT 0,
        overtime_hours REAL NOT NULL DEFAULT 2.0,
        note TEXT DEFAULT '',
        updated_by TEXT DEFAULT '',
        updated_at TEXT DEFAULT '',
        UNIQUE(plan_date, project_no, team_name)
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS aps_cutting_surface_rules (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        tier1_keywords_json TEXT NOT NULL DEFAULT '["涂塑","FBE","熔结环氧","衬塑","衬胶","3PE","内涂塑"]',
        tier2_keywords_json TEXT NOT NULL DEFAULT '["内环氧","环氧","镀锌","热镀锌","HDG","酸洗","酸洗磷化","酸洗涂油","酸洗钝化","磷化","钝化"]',
        tier1_spool_types_json TEXT NOT NULL DEFAULT '["成品管","穿舱件","穿舱管","穿舱"]',
        allow_cross_tier_mix INTEGER NOT NULL DEFAULT 0,
        due_window_days INTEGER NOT NULL DEFAULT 3,
        updated_by TEXT DEFAULT '',
        updated_at TEXT DEFAULT ''
    )''')
    _sr_cols = {r[1] for r in c.execute('PRAGMA table_info(aps_cutting_surface_rules)').fetchall()}
    if 'tier1_spool_types_json' not in _sr_cols:
        c.execute('''ALTER TABLE aps_cutting_surface_rules ADD COLUMN tier1_spool_types_json TEXT NOT NULL DEFAULT '["成品管","穿舱件","穿舱管","穿舱"]' ''')
    c.execute('INSERT OR IGNORE INTO aps_cutting_surface_rules (id) VALUES (1)')

    c.execute('''CREATE TABLE IF NOT EXISTS aps_fitup_quota_config (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        quota_mode TEXT NOT NULL DEFAULT 'inch_dia',
        sheet_name TEXT DEFAULT '',
        header_row INTEGER NOT NULL DEFAULT 1,
        col_mapping_json TEXT DEFAULT '{}',
        default_inch_per_hour REAL NOT NULL DEFAULT 3.0,
        status_note TEXT DEFAULT '',
        updated_by TEXT DEFAULT '',
        updated_at TEXT DEFAULT ''
    )''')
    c.execute(
        'INSERT OR IGNORE INTO aps_fitup_quota_config (id, quota_mode, sheet_name, header_row, col_mapping_json, default_inch_per_hour, status_note) '
        'VALUES (1, ?, ?, ?, ?, ?, ?)',
        (
            DEFAULT_FITUP_QUOTA_CONFIG['quota_mode'],
            DEFAULT_FITUP_QUOTA_CONFIG['sheet_name'],
            DEFAULT_FITUP_QUOTA_CONFIG['header_row'],
            DEFAULT_FITUP_QUOTA_CONFIG['col_mapping_json'],
            DEFAULT_FITUP_QUOTA_CONFIG['default_inch_per_hour'],
            DEFAULT_FITUP_QUOTA_CONFIG['status_note'],
        ),
    )
    alloc_cnt = c.execute('SELECT COUNT(*) FROM aps_fitup_allocations').fetchone()[0]
    if alloc_cnt == 0:
        ts = _now_str()
        c.executemany(
            '''INSERT OR IGNORE INTO aps_fitup_allocations
               (project_no, team_name, workshop, material_scope, fitter_count,
                daily_hours, quota_per_person_day, quota_unit, enabled, note, updated_by, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''',
            [row + ('system', ts) for row in DEFAULT_FITUP_ALLOCATIONS],
        )
    c.commit()


def list_fitup_allocations(c):
    rows = c.execute(
        'SELECT * FROM aps_fitup_allocations ORDER BY '
        "CASE WHEN project_no='ALL' THEN 1 ELSE 0 END, project_no ASC, team_name ASC"
    ).fetchall()
    return [dict(r) for r in rows]


def upsert_fitup_allocation(c, data, username=''):
    pno = str(data.get('project_no') or 'ALL').strip() or 'ALL'
    team = str(data.get('team_name') or '').strip()
    if not team:
        return False, '班组/管工组名称不能为空', None
    ws = str(data.get('workshop') or '').strip()
    mat = str(data.get('material_scope') or 'ALL').strip()
    if mat not in MATERIAL_SCOPES:
        mat = 'ALL'
    fitters = _safe_int(data.get('fitter_count', 6), 6, 1, 200)
    hours = _safe_float(data.get('daily_hours', 8.0), 8.0, 1.0, 24.0)
    quota = _safe_float(data.get('quota_per_person_day', 25.0), 25.0, 1.0, 500.0)
    qunit = str(data.get('quota_unit') or '寸径/人·天').strip()
    if qunit not in ('寸径/人·天', '根/人·天', '小时/人·天'):
        qunit = '寸径/人·天'
    enabled = 1 if int(data.get('enabled', 1)) else 0
    note = str(data.get('note') or '').strip()[:200]
    ts = _now_str()
    c.execute(
        '''INSERT INTO aps_fitup_allocations
           (project_no, team_name, workshop, material_scope, fitter_count,
            daily_hours, quota_per_person_day, quota_unit, enabled, note, updated_by, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(project_no, team_name, material_scope) DO UPDATE SET
            workshop=excluded.workshop, fitter_count=excluded.fitter_count,
            daily_hours=excluded.daily_hours, quota_per_person_day=excluded.quota_per_person_day,
            quota_unit=excluded.quota_unit, enabled=excluded.enabled,
            note=excluded.note, updated_by=excluded.updated_by, updated_at=excluded.updated_at''',
        (pno, team, ws, mat, fitters, hours, quota, qunit, enabled, note, username or '', ts),
    )
    c.commit()
    row = c.execute(
        'SELECT * FROM aps_fitup_allocations WHERE project_no=? AND team_name=? AND material_scope=?',
        (pno, team, mat),
    ).fetchone()
    return True, '', dict(row) if row else None


def delete_fitup_allocation(c, alloc_id):
    try:
        aid = int(alloc_id)
    except (TypeError, ValueError):
        return False, '无效的分配记录 ID'
    cur = c.execute('DELETE FROM aps_fitup_allocations WHERE id=?', (aid,))
    c.commit()
    if cur.rowcount == 0:
        return False, '未找到该管工项目分配记录'
    return True, ''


def list_fitup_overtime(c):
    rows = c.execute(
        'SELECT * FROM aps_fitup_overtime ORDER BY plan_date ASC, project_no ASC, team_name ASC'
    ).fetchall()
    return [dict(r) for r in rows]


def upsert_fitup_overtime(c, data, username=''):
    dt = str(data.get('plan_date') or '').strip()[:10]
    if not _DATE_RE.match(dt):
        return False, '加班日期格式应为 YYYY-MM-DD', None
    pno = str(data.get('project_no') or 'ALL').strip() or 'ALL'
    team = str(data.get('team_name') or 'ALL').strip() or 'ALL'
    extra = _safe_int(data.get('extra_fitters', 0), 0, 0, 100)
    ot_h = _safe_float(data.get('overtime_hours', 2.0), 2.0, 0.0, 16.0)
    if extra == 0 and ot_h <= 0:
        return False, '增援管工人数与加班小时数不能同时为 0', None
    note = str(data.get('note') or '').strip()[:200]
    ts = _now_str()
    c.execute(
        '''INSERT INTO aps_fitup_overtime
           (plan_date, project_no, team_name, extra_fitters, overtime_hours, note, updated_by, updated_at)
           VALUES (?,?,?,?,?,?,?,?)
           ON CONFLICT(plan_date, project_no, team_name) DO UPDATE SET
            extra_fitters=excluded.extra_fitters, overtime_hours=excluded.overtime_hours,
            note=excluded.note, updated_by=excluded.updated_by, updated_at=excluded.updated_at''',
        (dt, pno, team, extra, ot_h, note, username or '', ts),
    )
    c.commit()
    row = c.execute(
        'SELECT * FROM aps_fitup_overtime WHERE plan_date=? AND project_no=? AND team_name=?',
        (dt, pno, team),
    ).fetchone()
    return True, '', dict(row) if row else None


def delete_fitup_overtime(c, ot_id):
    try:
        oid = int(ot_id)
    except (TypeError, ValueError):
        return False, '无效的加班记录 ID'
    cur = c.execute('DELETE FROM aps_fitup_overtime WHERE id=?', (oid,))
    c.commit()
    if cur.rowcount == 0:
        return False, '未找到该加班计划记录'
    return True, ''




# ---------------------------------------------------------------------------
# 公共：内表面处理三级优先级分类器（下料 / 套料 / 配料 / 组对全工序统一口径）
#   T1 第一优先级：涂塑、FBE 等长周期外协表面处理
#   T2 第二优先级：内环氧、镀锌、酸洗大类（含酸洗磷化、酸洗涂油、酸洗钝化）
#   T3 第三优先级：无表面处理 / 常规直发
# ---------------------------------------------------------------------------
DEFAULT_SURFACE_PRIORITY_RULES = {
    'tier1_keywords': ['涂塑', 'FBE', '熔结环氧', '衬塑', '衬胶', '3PE', '内涂塑'],
    'tier2_keywords': ['内环氧', '环氧', '镀锌', '热镀锌', 'HDG', '酸洗', '酸洗磷化', '酸洗涂油', '酸洗钝化', '磷化', '钝化'],
    'tier1_spool_types': ['成品管', '穿舱件', '穿舱管', '穿舱'],
    'allow_cross_tier_mix': 0,
    'due_window_days': 3,
}

SURFACE_TIER_LABELS = {
    1: 'T1 涂塑/FBE/成品管(穿舱件)',
    2: 'T2 内环氧/镀锌/酸洗',
    3: 'T3 无表面处理',
}

_EMPTY_SURFACE_TOKENS = {'', '无', '无要求', '不处理', '未标注', '-', '/', 'N/A', 'NA', 'NONE', 'NULL'}


def _norm_kw_list(val, fallback):
    if isinstance(val, str):
        val = [x.strip() for x in val.replace('，', ',').replace('、', ',').replace(';', ',').split(',') if x.strip()]
    if not isinstance(val, list):
        return list(fallback)
    out = []
    for x in val:
        xs = str(x or '').strip()
        if xs and xs not in out:
            out.append(xs)
    return out or list(fallback)


def get_surface_priority_rules(c):
    _cols = {r[1] for r in c.execute('PRAGMA table_info(aps_cutting_surface_rules)').fetchall()}
    has_st = 'tier1_spool_types_json' in _cols
    if has_st:
        row = c.execute(
            '''SELECT tier1_keywords_json, tier2_keywords_json, allow_cross_tier_mix,
                      due_window_days, updated_by, updated_at, tier1_spool_types_json
               FROM aps_cutting_surface_rules WHERE id=1'''
        ).fetchone()
    else:
        row = c.execute(
            '''SELECT tier1_keywords_json, tier2_keywords_json, allow_cross_tier_mix,
                      due_window_days, updated_by, updated_at
               FROM aps_cutting_surface_rules WHERE id=1'''
        ).fetchone()
    if not row:
        return dict(DEFAULT_SURFACE_PRIORITY_RULES, updated_by='', updated_at='')
    try:
        t1 = json.loads(row[0] or '[]')
    except Exception:
        t1 = list(DEFAULT_SURFACE_PRIORITY_RULES['tier1_keywords'])
    try:
        t2 = json.loads(row[1] or '[]')
    except Exception:
        t2 = list(DEFAULT_SURFACE_PRIORITY_RULES['tier2_keywords'])
    try:
        t1_st = json.loads((row[6] if has_st else None) or '[]')
    except Exception:
        t1_st = list(DEFAULT_SURFACE_PRIORITY_RULES['tier1_spool_types'])
    return {
        'tier1_keywords': _norm_kw_list(t1, DEFAULT_SURFACE_PRIORITY_RULES['tier1_keywords']),
        'tier2_keywords': _norm_kw_list(t2, DEFAULT_SURFACE_PRIORITY_RULES['tier2_keywords']),
        'tier1_spool_types': _norm_kw_list(t1_st, DEFAULT_SURFACE_PRIORITY_RULES['tier1_spool_types']),
        'allow_cross_tier_mix': 1 if int(row[2] or 0) else 0,
        'due_window_days': max(0, min(60, int(row[3] if row[3] is not None else 3))),
        'updated_by': row[4] or '',
        'updated_at': row[5] or '',
    }


def save_surface_priority_rules(c, body, who=''):
    cur = get_surface_priority_rules(c)
    t1 = _norm_kw_list(body.get('tier1_keywords', cur['tier1_keywords']), DEFAULT_SURFACE_PRIORITY_RULES['tier1_keywords'])
    t2 = _norm_kw_list(body.get('tier2_keywords', cur['tier2_keywords']), DEFAULT_SURFACE_PRIORITY_RULES['tier2_keywords'])
    t1_st = _norm_kw_list(body.get('tier1_spool_types', cur['tier1_spool_types']), DEFAULT_SURFACE_PRIORITY_RULES['tier1_spool_types'])
    mix = 1 if int(body.get('allow_cross_tier_mix', cur['allow_cross_tier_mix']) or 0) else 0
    win = max(0, min(60, int(body.get('due_window_days', cur['due_window_days']) if body.get('due_window_days') is not None else cur['due_window_days'])))
    now = _now_str()
    _cols = {r[1] for r in c.execute('PRAGMA table_info(aps_cutting_surface_rules)').fetchall()}
    if 'tier1_spool_types_json' not in _cols:
        c.execute('''ALTER TABLE aps_cutting_surface_rules ADD COLUMN tier1_spool_types_json TEXT NOT NULL DEFAULT '["成品管","穿舱件","穿舱管","穿舱"]' ''')
    c.execute(
        '''UPDATE aps_cutting_surface_rules SET
           tier1_keywords_json=?, tier2_keywords_json=?, tier1_spool_types_json=?,
           allow_cross_tier_mix=?, due_window_days=?, updated_by=?, updated_at=?
           WHERE id=1''',
        (json.dumps(t1, ensure_ascii=False), json.dumps(t2, ensure_ascii=False),
         json.dumps(t1_st, ensure_ascii=False), mix, win, who or '', now),
    )
    c.commit()
    return get_surface_priority_rules(c)


def classify_surface_tier(in_surface, rules=None, spool_type=''):
    """返回 (tier: 1|2|3, label: str, matched_kw: str)。
    优先判定管段类型（成品管/穿舱件直接归 T1），再判内表面处理 T1 -> T2 -> T3，避免熔结环氧误落入 T2。
    """
    r = rules or DEFAULT_SURFACE_PRIORITY_RULES
    st_raw = str(spool_type or '').strip()
    if st_raw and st_raw.upper() not in _EMPTY_SURFACE_TOKENS:
        st_up = st_raw.upper()
        for kw in r.get('tier1_spool_types') or DEFAULT_SURFACE_PRIORITY_RULES['tier1_spool_types']:
            if kw and kw.upper() in st_up:
                return 1, SURFACE_TIER_LABELS[1], '管段类型:' + kw
    raw = str(in_surface or '').strip()
    if raw.upper() in _EMPTY_SURFACE_TOKENS:
        return 3, SURFACE_TIER_LABELS[3], ''
    up = raw.upper()
    for kw in r.get('tier1_keywords') or DEFAULT_SURFACE_PRIORITY_RULES['tier1_keywords']:
        if kw and kw.upper() in up:
            return 1, SURFACE_TIER_LABELS[1], kw
    for kw in r.get('tier2_keywords') or DEFAULT_SURFACE_PRIORITY_RULES['tier2_keywords']:
        if kw and kw.upper() in up:
            return 2, SURFACE_TIER_LABELS[2], kw
    return 3, SURFACE_TIER_LABELS[3], ''


def get_fitup_quota_config(c):
    row = c.execute('SELECT * FROM aps_fitup_quota_config WHERE id=1').fetchone()
    if not row:
        d = dict(DEFAULT_FITUP_QUOTA_CONFIG)
    else:
        d = dict(row)
        d.pop('id', None)
    try:
        d['col_mapping'] = json.loads(d.get('col_mapping_json') or '{}')
    except Exception:
        d['col_mapping'] = {}
    return d


def update_fitup_quota_config(c, data, username=''):
    cur = get_fitup_quota_config(c)
    qmode = str(data.get('quota_mode', cur['quota_mode']) or 'inch_dia').strip()
    if qmode not in ('inch_dia', 'labor_hour', 'joint_count'):
        qmode = 'inch_dia'
    sheet = str(data.get('sheet_name', cur['sheet_name']) or '').strip()[:80]
    hrow = _safe_int(data.get('header_row', cur['header_row']), 1, 1, 50)
    iph = _safe_float(data.get('default_inch_per_hour', cur['default_inch_per_hour']), 3.0, 0.2, 50.0)
    note = str(data.get('status_note', cur['status_note']) or '').strip()[:300]
    mapping = data.get('col_mapping')
    if isinstance(mapping, dict):
        cmap_json = json.dumps({str(k): str(v) for k, v in mapping.items()}, ensure_ascii=False)
    else:
        cmap_json = str(data.get('col_mapping_json') or cur.get('col_mapping_json') or '{}')
    c.execute(
        '''UPDATE aps_fitup_quota_config SET
           quota_mode=?, sheet_name=?, header_row=?, col_mapping_json=?,
           default_inch_per_hour=?, status_note=?, updated_by=?, updated_at=?
           WHERE id=1''',
        (qmode, sheet, hrow, cmap_json, iph, note, username or '', _now_str()),
    )
    c.commit()
    return True, '', get_fitup_quota_config(c)


def classify_dn_band(dn_mm, kitting_cfg=None):
    cfg = kitting_cfg or DEFAULT_KITTING_CONFIG
    try:
        dn = float(dn_mm or 0)
    except (TypeError, ValueError):
        dn = 0.0
    sm = float(cfg.get('small_max_dn', 80))
    md = float(cfg.get('medium_max_dn', 200))
    if dn <= sm:
        return 'small'
    if dn <= md:
        return 'medium'
    return 'large'


def get_kitting_config(c):
    row = c.execute('SELECT * FROM aps_kitting_config WHERE id=1').fetchone()
    if not row:
        return dict(DEFAULT_KITTING_CONFIG)
    d = dict(row)
    d.pop('id', None)
    return d


def update_kitting_config(c, data, username=''):
    cur = get_kitting_config(c)
    sm = _safe_int(data.get('small_max_dn', cur['small_max_dn']), 80, 15, 300)
    md = _safe_int(data.get('medium_max_dn', cur['medium_max_dn']), 200, sm + 10, 1000)
    sm_min = _safe_float(data.get('small_min_per_spool', cur['small_min_per_spool']), 6.0, 0.5, 180.0)
    md_min = _safe_float(data.get('medium_min_per_spool', cur['medium_min_per_spool']), 12.0, 0.5, 240.0)
    lg_min = _safe_float(data.get('large_min_per_spool', cur['large_min_per_spool']), 25.0, 1.0, 480.0)
    setup_min = _safe_float(data.get('carrier_setup_min', cur['carrier_setup_min']), 10.0, 0.0, 120.0)
    shift_h = _safe_float(data.get('default_shift_hours', cur['default_shift_hours']), 7.5, 1.0, 24.0)
    split_dn = 1 if int(data.get('split_by_dn_band', cur['split_by_dn_band'])) else 0
    cross_day = 1 if int(data.get('allow_cross_day_split', cur['allow_cross_day_split'])) else 0
    merge_mode = str(data.get('small_pallet_merge_mode', cur['small_pallet_merge_mode']) or 'separate').strip()
    if merge_mode not in ('separate', 'merge_same_team'):
        merge_mode = 'separate'
    large_mode = str(data.get('large_pipe_mode', cur['large_pipe_mode']) or 'ground_slot').strip()
    if large_mode not in ('ground_slot', 'crane_direct'):
        large_mode = 'ground_slot'
    req_full = 1 if int(data.get('require_full_pallet_cut', cur['require_full_pallet_cut'])) else 0
    allow_part = 1 if int(data.get('allow_partial_fittings', cur['allow_partial_fittings'])) else 0
    min_lead = _safe_int(data.get('min_lead_days', cur['min_lead_days']), 1, 0, 14)
    max_lead = _safe_int(data.get('max_lead_days', cur['max_lead_days']), 3, min_lead, 30)

    c.execute(
        '''UPDATE aps_kitting_config SET
           small_max_dn=?, medium_max_dn=?, small_min_per_spool=?, medium_min_per_spool=?,
           large_min_per_spool=?, carrier_setup_min=?, default_shift_hours=?,
           split_by_dn_band=?, allow_cross_day_split=?, small_pallet_merge_mode=?,
           large_pipe_mode=?, require_full_pallet_cut=?, allow_partial_fittings=?,
           min_lead_days=?, max_lead_days=?, updated_by=?, updated_at=?
           WHERE id=1''',
        (sm, md, sm_min, md_min, lg_min, setup_min, shift_h,
         split_dn, cross_day, merge_mode, large_mode, req_full, allow_part,
         min_lead, max_lead, username or '', _now_str()),
    )
    c.commit()
    return True, '', get_kitting_config(c)


def list_kitting_carriers(c):
    rows = c.execute(
        'SELECT * FROM aps_kitting_carriers ORDER BY material_scope ASC, '
        "CASE dn_band WHEN 'small' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END, code ASC"
    ).fetchall()
    return [dict(r) for r in rows]


def upsert_kitting_carrier(c, data, username=''):
    code = str(data.get('code') or '').strip().upper()
    if not _CODE_RE.match(code):
        return False, '载具编码仅支持 2-40 位字母、数字、点或短横线', None
    name = str(data.get('name') or '').strip()
    if not name:
        return False, '载具名称不能为空', None
    dn_band = str(data.get('dn_band') or 'small').strip().lower()
    if dn_band not in DN_BANDS:
        return False, '口径档位仅支持 small / medium / large', None
    ctype = str(data.get('carrier_type') or ('ground_slot' if dn_band == 'large' else 'steel_pallet')).strip()
    if ctype not in CARRIER_TYPES:
        ctype = 'ground_slot' if dn_band == 'large' else 'steel_pallet'
    # 强约束：大管不进铁托盘
    if dn_band == 'large' and ctype == 'steel_pallet':
        ctype = 'ground_slot'
    mat_scope = str(data.get('material_scope') or 'C.S').strip()
    if mat_scope not in MATERIAL_SCOPES:
        mat_scope = 'ALL'
    max_spools = _safe_int(data.get('max_spools', 15), 15, 1, 500)
    max_wt = _safe_float(data.get('max_weight_kg', 1500.0), 1500.0, 50.0, 50000.0)
    max_inch = _safe_float(data.get('max_inch_dia', 50.0), 50.0, 5.0, 1000.0)
    pool_qty = _safe_int(data.get('total_pool_qty', 30), 30, 1, 2000)
    buf_cap = _safe_int(data.get('buffer_slot_cap', 20), 20, 1, 2000)
    enabled = 1 if int(data.get('enabled', 1)) else 0
    note = str(data.get('note') or '').strip()[:200]
    ts = _now_str()

    c.execute(
        '''INSERT INTO aps_kitting_carriers
           (code, name, carrier_type, material_scope, dn_band, max_spools,
            max_weight_kg, max_inch_dia, total_pool_qty, buffer_slot_cap,
            enabled, note, updated_by, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(code) DO UPDATE SET
            name=excluded.name, carrier_type=excluded.carrier_type,
            material_scope=excluded.material_scope, dn_band=excluded.dn_band,
            max_spools=excluded.max_spools, max_weight_kg=excluded.max_weight_kg,
            max_inch_dia=excluded.max_inch_dia, total_pool_qty=excluded.total_pool_qty,
            buffer_slot_cap=excluded.buffer_slot_cap, enabled=excluded.enabled,
            note=excluded.note, updated_by=excluded.updated_by, updated_at=excluded.updated_at''',
        (code, name, ctype, mat_scope, dn_band, max_spools, max_wt, max_inch,
         pool_qty, buf_cap, enabled, note, username or '', ts),
    )
    c.commit()
    row = c.execute('SELECT * FROM aps_kitting_carriers WHERE code=?', (code,)).fetchone()
    return True, '', dict(row) if row else None


def delete_kitting_carrier(c, code):
    code = str(code or '').strip().upper()
    if not code:
        return False, '缺少载具编码'
    cur = c.execute('DELETE FROM aps_kitting_carriers WHERE code=?', (code,))
    c.commit()
    if cur.rowcount == 0:
        return False, '未找到该载具记录'
    return True, ''


def _table_exists(c, name):
    row = c.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return bool(row)


def get_policy(c):
    row = c.execute('SELECT * FROM aps_sched_policy WHERE id=1').fetchone()
    if not row:
        return dict(DEFAULT_POLICY)
    return {k: row[k] for k in row.keys() if k != 'id'}


def update_policy(c, data, user_name):
    cur = get_policy(c)
    horizon_days = _safe_int(data.get('horizon_days', cur['horizon_days']), cur['horizon_days'], 1, 90)
    freeze_days = _safe_int(data.get('freeze_days', cur['freeze_days']), cur['freeze_days'], 0, 14)
    w_due = _safe_int(data.get('weight_due', cur['weight_due']), cur['weight_due'], 0, 100)
    w_kit = _safe_int(data.get('weight_kit', cur['weight_kit']), cur['weight_kit'], 0, 100)
    w_setup = _safe_int(data.get('weight_setup', cur['weight_setup']), cur['weight_setup'], 0, 100)
    if w_due + w_kit + w_setup <= 0:
        return False, '排程优化权重之和必须大于 0', None
    req_open = 1 if data.get('require_open_date', cur['require_open_date']) else 0
    req_exc = 1 if data.get('require_exc_closed', cur['require_exc_closed']) else 0
    kit_cut = 1 if data.get('kitting_require_cut_date', cur['kitting_require_cut_date']) else 0
    kit_buf = _safe_int(data.get('kitting_buffer_days', cur['kitting_buffer_days']), cur['kitting_buffer_days'], 0, 14)
    kit_cap = _safe_int(data.get('kitting_daily_pallet_cap', cur['kitting_daily_pallet_cap']), cur['kitting_daily_pallet_cap'], 1, 500)
    fit_wip = _safe_int(data.get('fitup_wip_cap', cur['fitup_wip_cap']), cur['fitup_wip_cap'], 1, 5000)
    ts = _now_str()
    c.execute(
        '''UPDATE aps_sched_policy SET
           horizon_days=?, freeze_days=?, weight_due=?, weight_kit=?, weight_setup=?,
           require_open_date=?, require_exc_closed=?, kitting_require_cut_date=?,
           kitting_buffer_days=?, kitting_daily_pallet_cap=?, fitup_wip_cap=?,
           updated_by=?, updated_at=? WHERE id=1''',
        (horizon_days, freeze_days, w_due, w_kit, w_setup,
         req_open, req_exc, kit_cut, kit_buf, kit_cap, fit_wip,
         user_name or '', ts),
    )
    c.commit()
    return True, '', get_policy(c)


def list_workcenters(c, stage=None):
    if stage and stage in STAGES:
        rows = c.execute(
            'SELECT * FROM aps_sched_workcenters WHERE stage=? ORDER BY id ASC',
            (stage,),
        ).fetchall()
    else:
        rows = c.execute(
            'SELECT * FROM aps_sched_workcenters ORDER BY stage ASC, id ASC'
        ).fetchall()
    return [dict(r) for r in rows]


def upsert_workcenter(c, data, user_name):
    stage = str(data.get('stage') or '').strip()
    if stage not in ('kitting', 'fitup'):
        return False, '工序类型仅支持 kitting（配料）或 fitup（组对）', None
    code = str(data.get('code') or '').strip().upper()
    if not _CODE_RE.match(code):
        return False, '工位/班组编号须为 2-40 位字母、数字或短横线', None
    name = str(data.get('name') or '').strip()
    if not name or len(name) > 80:
        return False, '工位/班组名称不能为空且不超过 80 字', None
    workshop = str(data.get('workshop') or '').strip()[:40]
    team_name = str(data.get('team_name') or '').strip()[:40]
    mat = str(data.get('material_scope') or 'ALL').strip()
    if mat not in MATERIAL_SCOPES:
        mat = 'ALL'
    dn_min = _safe_float(data.get('dn_min', 0), 0.0, 0.0, 5000.0)
    dn_max = _safe_float(data.get('dn_max', 1200), 1200.0, 0.0, 5000.0)
    if dn_max < dn_min:
        return False, '最大管径不能小于最小管径', None
    daily_cap = _safe_float(data.get('daily_cap_value', 0), 0.0, 0.0, 100000.0)
    cap_unit = str(data.get('cap_unit') or '寸径/天').strip()
    if cap_unit not in CAP_UNITS:
        cap_unit = CAP_UNITS[0] if stage == 'kitting' else CAP_UNITS[1]
    std_min = _safe_float(data.get('std_min_per_unit', 15), 15.0, 0.1, 10000.0)
    headcount = _safe_int(data.get('headcount', 1), 1, 0, 200)
    enabled = 1 if data.get('enabled', 1) else 0
    note = str(data.get('note') or '').strip()[:200]
    ts = _now_str()
    c.execute(
        '''INSERT INTO aps_sched_workcenters
           (stage, code, name, workshop, team_name, material_scope,
            dn_min, dn_max, daily_cap_value, cap_unit, std_min_per_unit,
            headcount, enabled, note, updated_by, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(code) DO UPDATE SET
            stage=excluded.stage, name=excluded.name, workshop=excluded.workshop,
            team_name=excluded.team_name, material_scope=excluded.material_scope,
            dn_min=excluded.dn_min, dn_max=excluded.dn_max,
            daily_cap_value=excluded.daily_cap_value, cap_unit=excluded.cap_unit,
            std_min_per_unit=excluded.std_min_per_unit, headcount=excluded.headcount,
            enabled=excluded.enabled, note=excluded.note,
            updated_by=excluded.updated_by, updated_at=excluded.updated_at''',
        (stage, code, name, workshop, team_name, mat,
         dn_min, dn_max, daily_cap, cap_unit, std_min,
         headcount, enabled, note, user_name or '', ts),
    )
    c.commit()
    row = c.execute('SELECT * FROM aps_sched_workcenters WHERE code=?', (code,)).fetchone()
    return True, '', dict(row)


def delete_workcenter(c, code):
    code = str(code or '').strip().upper()
    if not code:
        return False, '缺少工位编号'
    cur = c.execute('DELETE FROM aps_sched_workcenters WHERE code=?', (code,))
    c.commit()
    if cur.rowcount == 0:
        return False, '未找到指定工位'
    return True, ''


def list_calendars(c):
    rows = c.execute(
        'SELECT * FROM aps_sched_calendars ORDER BY cal_date ASC, scope ASC'
    ).fetchall()
    return [dict(r) for r in rows]


def upsert_calendar(c, data, user_name):
    cal_date = str(data.get('cal_date') or '').strip()
    if not _DATE_RE.match(cal_date):
        return False, '日期格式必须为 YYYY-MM-DD', None
    try:
        datetime.strptime(cal_date, '%Y-%m-%d')
    except ValueError:
        return False, '无效日期', None
    scope = str(data.get('scope') or 'ALL').strip()[:40] or 'ALL'
    day_type = str(data.get('day_type') or 'holiday').strip()
    if day_type not in DAY_TYPES:
        return False, '日历类型不合法', None
    default_hours = 0.0 if day_type in ('holiday', 'maintenance') else (10.0 if day_type == 'overtime' else 8.0)
    shift_hours = _safe_float(data.get('shift_hours', default_hours), default_hours, 0.0, 24.0)
    note = str(data.get('note') or '').strip()[:200]
    ts = _now_str()
    c.execute(
        '''INSERT INTO aps_sched_calendars
           (cal_date, scope, day_type, shift_hours, note, updated_by, updated_at)
           VALUES (?,?,?,?,?,?,?)
           ON CONFLICT(cal_date, scope) DO UPDATE SET
            day_type=excluded.day_type, shift_hours=excluded.shift_hours,
            note=excluded.note, updated_by=excluded.updated_by, updated_at=excluded.updated_at''',
        (cal_date, scope, day_type, shift_hours, note, user_name or '', ts),
    )
    c.commit()
    row = c.execute(
        'SELECT * FROM aps_sched_calendars WHERE cal_date=? AND scope=?',
        (cal_date, scope),
    ).fetchone()
    return True, '', dict(row)


def delete_calendar(c, cid):
    try:
        cid_int = int(cid)
    except (TypeError, ValueError):
        return False, '无效日历记录 ID'
    cur = c.execute('DELETE FROM aps_sched_calendars WHERE id=?', (cid_int,))
    c.commit()
    return (True, '') if cur.rowcount else (False, '未找到日历记录')


def _get_cutting_params_summary(c):
    """只读整合现有下料作业 params 表（key-value 结构），避免重复录入。"""
    if not _table_exists(c, 'params'):
        return []
    rows = c.execute(
        'SELECT workshop, pkey, pvalue, updated_at FROM params ORDER BY workshop ASC, pkey ASC'
    ).fetchall()
    by_ws = {}
    for r in rows:
        ws = r['workshop'] or 'default'
        entry = by_ws.setdefault(ws, {'workshop': ws, 'updated_at': '', 'values': {}})
        entry['values'][r['pkey']] = r['pvalue']
        upd = r['updated_at'] or ''
        if upd > entry['updated_at']:
            entry['updated_at'] = upd
    out = []
    for ws in sorted(by_ws.keys()):
        entry = by_ws[ws]
        entry['param_count'] = len(entry['values'])
        out.append(entry)
    return out


def _get_project_sources_summary(c):
    """只读整合现有项目看板项目配置与需求计划统计（SSOT）。"""
    if not _table_exists(c, 'project_spools'):
        return []
    proj_rows = c.execute(
        '''SELECT project_no,
                  COUNT(*) AS total_spools,
                  SUM(CASE WHEN is_active=1 AND is_excluded=0 THEN 1 ELSE 0 END) AS active_spools,
                  SUM(CASE WHEN is_active=1 AND is_excluded=0 AND TRIM(COALESCE(open_date,''))!='' THEN 1 ELSE 0 END) AS with_open_date,
                  SUM(CASE WHEN is_active=1 AND is_excluded=0 AND TRIM(COALESCE(cut_date,''))!='' THEN 1 ELSE 0 END) AS with_cut_date,
                  SUM(CASE WHEN is_active=1 AND is_excluded=0 AND TRIM(COALESCE(handover_date,''))='' THEN 1 ELSE 0 END) AS unfinished_spools
           FROM project_spools
           GROUP BY project_no
           ORDER BY project_no ASC'''
    ).fetchall()
    cfg_map = {}
    if _table_exists(c, 'project_configs'):
        for r in c.execute('SELECT project_no, project_name, project_type FROM project_configs').fetchall():
            cfg_map[r['project_no']] = {'project_name': r['project_name'] or '', 'project_type': r['project_type'] or '商船'}
    dp_map = {}
    if _table_exists(c, 'project_demand_plans'):
        for r in c.execute(
            '''SELECT project_no, COUNT(*) AS demand_pallets,
                      SUM(CASE WHEN TRIM(COALESCE(install_req_date,''))!='' OR TRIM(COALESCE(proj_plan_end,''))!='' THEN 1 ELSE 0 END) AS dated_pallets
               FROM project_demand_plans GROUP BY project_no'''
        ).fetchall():
            dp_map[r['project_no']] = {
                'demand_pallets': r['demand_pallets'] or 0,
                'dated_pallets': r['dated_pallets'] or 0,
            }
    res = []
    for r in proj_rows:
        pno = r['project_no']
        cfg = cfg_map.get(pno, {})
        dp = dp_map.get(pno, {})
        res.append({
            'project_no': pno,
            'project_name': cfg.get('project_name', ''),
            'project_type': cfg.get('project_type', '商船'),
            'active_spools': r['active_spools'] or 0,
            'unfinished_spools': r['unfinished_spools'] or 0,
            'with_open_date': r['with_open_date'] or 0,
            'with_cut_date': r['with_cut_date'] or 0,
            'demand_pallets': dp.get('demand_pallets', 0),
            'dated_pallets': dp.get('dated_pallets', 0),
        })
    return res


def toggle_shortage(c, data, user_name):
    project_no = str(data.get('project_no') or '').strip()
    spool_no = str(data.get('spool_no') or '').strip()
    if not project_no or not spool_no:
        return False, '缺少项目号或管段号', None
    fab_pallet = str(data.get('fab_pallet') or '').strip()[:80]
    is_shortage = 1 if data.get('is_shortage') else 0
    note = str(data.get('shortage_note') or '').strip()[:200]
    ts = _now_str()
    if not is_shortage and not note:
        c.execute(
            'DELETE FROM aps_kitting_shortages WHERE project_no=? AND spool_no=?',
            (project_no, spool_no),
        )
    else:
        c.execute(
            '''INSERT INTO aps_kitting_shortages
               (project_no, spool_no, fab_pallet, is_shortage, shortage_note, marked_by, marked_at)
               VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(project_no, spool_no) DO UPDATE SET
                fab_pallet=excluded.fab_pallet,
                is_shortage=excluded.is_shortage,
                shortage_note=excluded.shortage_note,
                marked_by=excluded.marked_by,
                marked_at=excluded.marked_at''',
            (project_no, spool_no, fab_pallet, is_shortage, note, user_name or '', ts),
        )
    c.commit()
    return True, '', {
        'project_no': project_no,
        'spool_no': spool_no,
        'fab_pallet': fab_pallet,
        'is_shortage': bool(is_shortage),
        'shortage_note': note,
        'marked_by': user_name or '',
        'marked_at': ts,
    }


def evaluate_readiness(c, project_no='', status_filter='all', q='', page=1, page_size=50):
    """按第一性原理双条件评估管段排产准入池与配料/组对就绪度。"""
    policy = get_policy(c)
    req_open = bool(policy.get('require_open_date', 1))
    req_exc = bool(policy.get('require_exc_closed', 1))
    kit_req_cut = bool(policy.get('kitting_require_cut_date', 1))

    summary = {
        'total_active': 0,
        'has_open_date': 0,
        'exc_clear': 0,
        'schedulable_cnt': 0,
        'kitting_ready_cnt': 0,
        'fitup_ready_cnt': 0,
        'blocked_no_open_cnt': 0,
        'blocked_open_exc_cnt': 0,
        'blocked_shortage_cnt': 0,
    }
    if not _table_exists(c, 'project_spools'):
        return {'policy': policy, 'summary': summary, 'items': [], 'total_filtered': 0, 'page': 1, 'page_size': page_size}

    # 1. 收集未关闭的异常明细（按 pipe_no 聚合）
    open_exc_map = {}
    if _table_exists(c, 'exceptions'):
        exc_rows = c.execute(
            '''SELECT pipe_no, COUNT(*) AS cnt,
                      GROUP_CONCAT(COALESCE(cat1,'') || '/' || COALESCE(cat2,''), '；') AS cats
               FROM exceptions
               WHERE TRIM(COALESCE(pipe_no,'')) != ''
                 AND TRIM(COALESCE(done_date,'')) = ''
                 AND COALESCE(status,'') != '已关闭'
               GROUP BY pipe_no'''
        ).fetchall()
        for r in exc_rows:
            open_exc_map[str(r['pipe_no']).strip()] = {
                'cnt': r['cnt'],
                'cats': (r['cats'] or '')[:120],
            }

    # 2. 收集人工缺件标记
    shortage_map = {}
    for r in c.execute(
        'SELECT project_no, spool_no, is_shortage, shortage_note, marked_by, marked_at FROM aps_kitting_shortages'
    ).fetchall():
        shortage_map[(r['project_no'], r['spool_no'])] = {
            'is_shortage': bool(r['is_shortage']),
            'shortage_note': r['shortage_note'] or '',
            'marked_by': r['marked_by'] or '',
            'marked_at': r['marked_at'] or '',
        }

    # 3. 收集项目需求交期（按 project_no + fab_pallet）
    demand_map = {}
    if _table_exists(c, 'project_demand_plans'):
        for r in c.execute(
            'SELECT project_no, fab_pallet, install_req_date, proj_plan_end FROM project_demand_plans'
        ).fetchall():
            demand_map[(r['project_no'], r['fab_pallet'])] = (
                (r['install_req_date'] or '').strip() or (r['proj_plan_end'] or '').strip()
            )

    # 4. 读取有效未交接管段
    where = ["is_active = 1", "is_excluded = 0", "TRIM(COALESCE(handover_date,'')) = ''"]
    params = []
    if project_no and project_no != 'all':
        where.append("project_no = ?")
        params.append(project_no)
    sql = (
        "SELECT project_no, spool_no, fab_pallet, block_no, material, dn_mm, weight_kg, "
        "assigned_team, open_date, cut_date, fit_date, current_stage "
        "FROM project_spools WHERE " + " AND ".join(where) +
        " ORDER BY project_no ASC, fab_pallet ASC, spool_no ASC"
    )
    rows = c.execute(sql, params).fetchall()

    q_low = (q or '').strip().lower()
    filtered = []
    for r in rows:
        pno = r['project_no']
        sno = str(r['spool_no'] or '').strip()
        pal = str(r['fab_pallet'] or '').strip()
        open_dt = str(r['open_date'] or '').strip()
        cut_dt = str(r['cut_date'] or '').strip()
        fit_dt = str(r['fit_date'] or '').strip()

        has_open = bool(open_dt)
        has_cut = bool(cut_dt)
        has_fit = bool(fit_dt)
        exc_info = open_exc_map.get(sno)
        open_exc_cnt = exc_info['cnt'] if exc_info else 0
        exc_clear = (open_exc_cnt == 0)
        sh = shortage_map.get((pno, sno), {})
        is_shortage = bool(sh.get('is_shortage', False))

        # 双条件排产准入判定
        cond_open_ok = (has_open if req_open else True)
        cond_exc_ok = (exc_clear if req_exc else True)
        schedulable = cond_open_ok and cond_exc_ok

        # 配料就绪判定：满足排产准入 + （若开启则需已下料）+ 无人工缺件标记
        kitting_ready = schedulable and (has_cut if kit_req_cut else True) and (not is_shortage)
        # 组对候选判定：配料就绪且尚未组对
        fitup_ready = kitting_ready and (not has_fit)

        summary['total_active'] += 1
        if has_open:
            summary['has_open_date'] += 1
        else:
            summary['blocked_no_open_cnt'] += 1
        if exc_clear:
            summary['exc_clear'] += 1
        else:
            summary['blocked_open_exc_cnt'] += 1
        if schedulable:
            summary['schedulable_cnt'] += 1
        if kitting_ready:
            summary['kitting_ready_cnt'] += 1
        if fitup_ready:
            summary['fitup_ready_cnt'] += 1
        if is_shortage:
            summary['blocked_shortage_cnt'] += 1

        # 过滤条件
        if status_filter == 'schedulable' and not schedulable:
            continue
        if status_filter == 'kitting_ready' and not kitting_ready:
            continue
        if status_filter == 'fitup_ready' and not fitup_ready:
            continue
        if status_filter == 'blocked_no_open' and has_open:
            continue
        if status_filter == 'blocked_exc' and exc_clear:
            continue
        if status_filter == 'blocked_shortage' and not is_shortage:
            continue

        if q_low:
            hay = f"{pno} {sno} {pal} {r['block_no'] or ''} {r['assigned_team'] or ''}".lower()
            if q_low not in hay:
                continue

        reasons = []
        if not cond_open_ok:
            reasons.append('无开料日期(材料未齐)')
        if not cond_exc_ok:
            reasons.append(f'存在{open_exc_cnt}条未闭环异常')
        if is_shortage:
            reasons.append('人工标记缺件')

        filtered.append({
            'project_no': pno,
            'spool_no': sno,
            'fab_pallet': pal,
            'block_no': r['block_no'] or '',
            'material': r['material'] or '',
            'dn_mm': r['dn_mm'] or 0,
            'weight_kg': r['weight_kg'] or 0,
            'assigned_team': r['assigned_team'] or '',
            'due_date': demand_map.get((pno, pal), ''),
            'open_date': open_dt,
            'cut_date': cut_dt,
            'fit_date': fit_dt,
            'open_exc_cnt': open_exc_cnt,
            'open_exc_cats': exc_info['cats'] if exc_info else '',
            'is_shortage': is_shortage,
            'shortage_note': sh.get('shortage_note', ''),
            'schedulable': schedulable,
            'kitting_ready': kitting_ready,
            'fitup_ready': fitup_ready,
            'block_reasons': reasons,
        })

    # 按交期升序（有交期优先）、可排产优先排序
    filtered.sort(key=lambda x: (
        0 if x['due_date'] else 1,
        x['due_date'] or '9999-99-99',
        0 if x['kitting_ready'] else (1 if x['schedulable'] else 2),
        x['project_no'],
        x['fab_pallet'],
        x['spool_no'],
    ))

    page = max(1, _safe_int(page, 1, 1, 10000))
    page_size = _safe_int(page_size, 50, 10, 200)
    total_filtered = len(filtered)
    start = (page - 1) * page_size
    items = filtered[start:start + page_size]

    return {
        'policy': policy,
        'summary': summary,
        'items': items,
        'total_filtered': total_filtered,
        'page': page,
        'page_size': page_size,
    }


def install_routes(app_mod):
    """以模块化方式挂载排程输入设置数据库表与 /api/schedule/* 路由。"""
    if getattr(app_mod, '_schedule_config_routes_installed', False):
        return
    app_mod._schedule_config_routes_installed = True

    from urllib.parse import urlparse, parse_qs
    from server import auth as _auth

    orig_init_db = app_mod.init_db

    def _wrapped_init_db():
        orig_init_db()
        c = app_mod.db()
        try:
            init_schedule_config_db(c)
        finally:
            c.close()

    app_mod.init_db = _wrapped_init_db

    Handler = app_mod.Handler
    orig_do_get = Handler.do_GET
    orig_post_inner = Handler._do_POST_inner

    def _sched_do_get(self):
        u = urlparse(self.path)
        p, q = u.path, parse_qs(u.query)
        if not p.startswith('/api/schedule/'):
            return orig_do_get(self)
        c = app_mod.db()
        try:
            init_schedule_config_db(c)
            if p == '/api/schedule/config':
                return self.send_json({
                    'ok': True,
                    'policy': get_policy(c),
                    'workcenters': list_workcenters(c),
                    'calendars': list_calendars(c),
                    'cutting_params': _get_cutting_params_summary(c),
                    'projects': _get_project_sources_summary(c),
                    'kitting_config': get_kitting_config(c),
                    'kitting_carriers': list_kitting_carriers(c),
                    'fitup_allocations': list_fitup_allocations(c),
                    'fitup_overtime': list_fitup_overtime(c),
                    'fitup_quota_config': get_fitup_quota_config(c),
                })
            if p == '/api/schedule/readiness':
                proj = (q.get('project_no') or ['all'])[0].strip() or 'all'
                st_flt = (q.get('status') or ['all'])[0].strip() or 'all'
                kw = (q.get('q') or [''])[0].strip()
                page = (q.get('page') or ['1'])[0]
                ps = (q.get('page_size') or ['50'])[0]
                return self.send_json({
                    'ok': True,
                    **evaluate_readiness(c, project_no=proj, status_filter=st_flt, q=kw, page=page, page_size=ps),
                })
            return self.send_json({'ok': False, 'error': '未知排程接口 ' + p}, 404)
        finally:
            c.close()

    def _sched_post_inner(self):
        u = urlparse(self.path)
        p = u.path
        if not p.startswith('/api/schedule/'):
            return orig_post_inner(self)
        c = app_mod.db()
        try:
            init_schedule_config_db(c)
            user = self.sess_user(c)
            if not user:
                return self.send_json({'ok': False, 'error': '请先登录后修改排程设置'}, 401)
            if not (self.user_can(user, 'plan_edit') or user.get('role') == 'admin'):
                return self.send_json({'ok': False, 'error': '需要「计划编辑」或管理员权限'}, 403)
            body = self.body_json() or {}
            uname = user.get('name') or user.get('email') or ''

            if p == '/api/schedule/policy':
                ok, err, pol = update_policy(c, body, uname)
                if not ok:
                    return self.send_json({'ok': False, 'error': err}, 400)
                return self.send_json({'ok': True, 'policy': pol})

            if p == '/api/schedule/workcenter':
                ok, err, wc = upsert_workcenter(c, body, uname)
                if not ok:
                    return self.send_json({'ok': False, 'error': err}, 400)
                return self.send_json({'ok': True, 'workcenter': wc})

            if p == '/api/schedule/workcenter/delete':
                ok, err = delete_workcenter(c, body.get('code'))
                if not ok:
                    return self.send_json({'ok': False, 'error': err}, 400)
                return self.send_json({'ok': True})

            if p == '/api/schedule/calendar':
                if body.get('action') == 'delete':
                    ok, err = delete_calendar(c, body.get('id'))
                    if not ok:
                        return self.send_json({'ok': False, 'error': err}, 400)
                    return self.send_json({'ok': True})
                ok, err, cal = upsert_calendar(c, body, uname)
                if not ok:
                    return self.send_json({'ok': False, 'error': err}, 400)
                return self.send_json({'ok': True, 'calendar': cal})

            if p == '/api/schedule/shortage':
                ok, err, rec = toggle_shortage(c, body, uname)
                if not ok:
                    return self.send_json({'ok': False, 'error': err}, 400)
                return self.send_json({'ok': True, 'shortage': rec})

            if p == '/api/schedule/kitting-config':
                ok, err, kcfg = update_kitting_config(c, body, uname)
                if not ok:
                    return self.send_json({'ok': False, 'error': err}, 400)
                return self.send_json({'ok': True, 'kitting_config': kcfg})

            if p == '/api/schedule/kitting-carrier':
                ok, err, car = upsert_kitting_carrier(c, body, uname)
                if not ok:
                    return self.send_json({'ok': False, 'error': err}, 400)
                return self.send_json({'ok': True, 'carrier': car})

            if p == '/api/schedule/kitting-carrier/delete':
                ok, err = delete_kitting_carrier(c, body.get('code'))
                if not ok:
                    return self.send_json({'ok': False, 'error': err}, 400)
                return self.send_json({'ok': True})

            if p == '/api/schedule/fitup-allocation':
                ok, err, rec = upsert_fitup_allocation(c, body, uname)
                if not ok:
                    return self.send_json({'ok': False, 'error': err}, 400)
                return self.send_json({'ok': True, 'allocation': rec})

            if p == '/api/schedule/fitup-allocation/delete':
                ok, err = delete_fitup_allocation(c, body.get('id'))
                if not ok:
                    return self.send_json({'ok': False, 'error': err}, 400)
                return self.send_json({'ok': True})

            if p == '/api/schedule/fitup-overtime':
                ok, err, rec = upsert_fitup_overtime(c, body, uname)
                if not ok:
                    return self.send_json({'ok': False, 'error': err}, 400)
                return self.send_json({'ok': True, 'overtime': rec})

            if p == '/api/schedule/fitup-overtime/delete':
                ok, err = delete_fitup_overtime(c, body.get('id'))
                if not ok:
                    return self.send_json({'ok': False, 'error': err}, 400)
                return self.send_json({'ok': True})

            if p == '/api/schedule/fitup-quota-config':
                ok, err, qcfg = update_fitup_quota_config(c, body, uname)
                if not ok:
                    return self.send_json({'ok': False, 'error': err}, 400)
                return self.send_json({'ok': True, 'fitup_quota_config': qcfg})

            return self.send_json({'ok': False, 'error': '未知排程写接口 ' + p}, 404)
        finally:
            c.close()

    Handler.do_GET = _sched_do_get
    Handler._do_POST_inner = _sched_post_inner
