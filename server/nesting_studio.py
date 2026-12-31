# -*- coding: utf-8 -*-
"""下料段套料工作台（Nesting Studio）后端模块。

第一性原理：
- 下料段套料是下料工序的物理前置工艺：将通用下料段明细（2A Excel）+ 在库不定尺母料池
  + 车间余料库 + 下料设备工艺参数（切缝 kerf、前端修口、后端夹持余量、最小可回库余料）
  求解为 1D-CSP 排料方案，并直接输出兼容 engine/column_prep.py 的「切割计划」A–N 列标准清单，
  一键推送至下料批次打通四阶段排程（列准备 → DIN → APS → 派工单）。
"""
import base64
import io
import json
import math
import os
import re
import time
import urllib.parse
from datetime import datetime

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

import logging
from engine import remnant_nesting as rn
from engine import column_prep as cp

_LOG = logging.getLogger('aps.nesting_studio')


class InventoryConflictError(Exception):
    def __init__(self, message, conflicts=None):
        super().__init__(message)
        self.conflicts = conflicts or []


def _excel_safe(val):
    if isinstance(val, str) and val and val[0] in ('=', '+', '-', '@', '\t', '\r'):
        return "'" + val
    return val


_NPS_ANY_RE = re.compile(r'(?i)\bNPS\s+\d+(?:[\s\-]+\d+/\d+|/\d+|\.\d+)?')


def _canonical_mat_with_nps(mat, d_val, rules=None):
    mat_s = str(mat or '').strip()
    nps_tag = format_nps_label(d_val)
    try:
        r_obj = rules if rules is not None else cp.load_spec()
        parsed = cp.parse_nps(mat_s, r_obj)
    except Exception:
        parsed = None
    if parsed is not None and abs(float(parsed) - float(d_val or 0.0)) < 1e-3:
        return mat_s
    cleaned = re.sub(r'\s+', ' ', _NPS_ANY_RE.sub('', mat_s)).strip()
    return ('%s %s' % (cleaned, nps_tag)).strip() if cleaned else nps_tag


def _suggest_next_batch(c, batch):
    m = re.match(r'^(.+?)-R(\d+)$', str(batch or ''))
    base = m.group(1) if m else str(batch or 'BATCH')
    n = int(m.group(2)) + 1 if m else 2
    while n < 99:
        cand = '%s-R%d' % (base, n)
        if not c.execute('SELECT 1 FROM batches WHERE id=?', (cand,)).fetchone():
            return cand
        n += 1
    return '%s-R%d' % (base, int(time.time()) % 1000)
from server import schedule_config as sc

# 常见 DN (mm) -> NPS (inch) 对照表，便于通用 Excel 既支持 NPS 也支持 DN
DN_TO_NPS = {
    6: 0.125, 8: 0.25, 10: 0.375,
    15: 0.5, 20: 0.75, 25: 1.0, 32: 1.25, 40: 1.5, 50: 2.0, 65: 2.5,
    80: 3.0, 100: 4.0, 125: 5.0, 150: 6.0, 200: 8.0, 250: 10.0,
    300: 12.0, 350: 14.0, 400: 16.0, 450: 18.0, 500: 20.0, 550: 22.0,
    600: 24.0, 650: 26.0, 700: 28.0, 750: 30.0, 800: 32.0, 850: 34.0,
    900: 36.0, 950: 38.0, 1000: 40.0, 1050: 42.0, 1100: 44.0, 1200: 48.0, 1400: 56.0,
}

# ASME B36.10 / GB/T 17395 常见外径(mm) -> NPS(inch) 映射（支持 Φ168×7 / 219.1*8.18 解析）
OD_MM_TO_NPS = [
    (13.7, 0.25), (17.1, 0.375), (21.3, 0.5), (22.0, 0.5), (25.0, 0.75), (26.7, 0.75),
    (32.0, 1.0), (33.4, 1.0), (34.0, 1.0), (38.0, 1.25), (42.2, 1.25), (45.0, 1.5),
    (48.3, 1.5), (57.0, 2.0), (60.3, 2.0), (73.0, 2.5), (76.0, 2.5), (88.9, 3.0), (89.0, 3.0),
    (108.0, 4.0), (114.3, 4.0), (133.0, 5.0), (141.3, 5.0), (159.0, 6.0), (168.0, 6.0), (168.3, 6.0),
    (219.0, 8.0), (219.1, 8.0), (273.0, 10.0), (273.1, 10.0), (323.9, 12.0), (325.0, 12.0),
    (355.6, 14.0), (377.0, 14.0), (406.4, 16.0), (426.0, 16.0), (457.0, 18.0), (480.0, 18.0),
    (508.0, 20.0), (530.0, 20.0), (610.0, 24.0), (630.0, 24.0), (711.0, 28.0), (762.0, 30.0),
    (813.0, 32.0), (914.0, 36.0), (1016.0, 40.0), (1219.0, 48.0),
]

# 默认下料设备工艺与产能参数（与 spec/workshops.json 对齐，含碳钢与有色车间）
DEFAULT_CUTTING_DEVICES = [
    ('SAW', '无齿锯', 'ws_carbon', 0.5, 2.0, 3.0, 15.0, 20.0, 500.0, 500, '[6000]', 1, '小径直切设备，切缝 3mm，夹持端头余量小'),
    ('PLASMA_S', '小相贯', 'ws_carbon', 2.5, 12.0, 4.0, 25.0, 40.0, 600.0, 500, '[6000, 12000]', 1, '中小径相贯线等离子切割，含卡盘夹持尾料'),
    ('PLASMA_L', '大相贯', 'ws_carbon', 14.0, 36.0, 5.0, 30.0, 50.0, 800.0, 500, '[6000, 12000]', 1, '大径厚壁相贯线等离子切割'),
    ('FLAME', '磁力火焰', 'ws_carbon', 14.0, 60.0, 6.0, 30.0, 50.0, 800.0, 500, '[6000, 12000]', 1, '特大径/超厚壁火焰切割，切缝较宽'),
    ('NF_SAW', '有色金属专用锯床', 'ws_nonferrous', 0.5, 200.0, 3.0, 15.0, 20.0, 500.0, 500, '[6000]', 1, '有色金属管材专用锯切设备'),
    ('NF_PLASMA', '有色金属等离子切割机', 'ws_nonferrous', 2.5, 200.0, 4.0, 25.0, 40.0, 600.0, 500, '[6000, 12000]', 1, '有色金属管材等离子切割设备'),
]

_CODE_RE = re.compile(r'^[A-Za-z0-9_.\-]{2,40}$')
_FRAC_RE = re.compile(r'(?:NPS\s*)?(\d+)(?:\s+(\d+))?/(\d+)', re.I)
_DN_RE = re.compile(r'DN\s*(\d+(?:\.\d+)?)', re.I)
_NUM_RE = re.compile(r'(\d+(?:\.\d+)?)')

# 通用 2A / 标准套料导入模板 Excel 表头别名映射
SEG_HEADER_ALIASES = {
    'spool_no': ('管段号', '管段编号', '成品管段号', 'spool_no', 'spool'),
    'drawing_no': ('下料段号', '图号', '管段图号', '段号', '编号', 'drawing', 'part', 'piece'),
    'material_code': ('材料编码', '物料编码', '料号', 'material_code', 'mat_code'),
    'material': ('材料描述', '材质', '材料', '钢种', '管材材质', 'material', 'mat', 'spec'),
    'nps_raw': ('管径', 'nps', '公称直径', 'dn', '口径', '规格', 'size', 'diameter', 'd'),
    'wall_thk': ('壁厚', 'sch', '壁厚等级', 'schedule', 'thk', 'wall'),
    'len_mm': ('长度', '下料长度', '长度(mm)', '下料长度(mm)', '切段长度', 'length', 'len', 'len_mm'),
    'qty': ('数量', '根数', '件数', 'qty', 'quantity', 'count'),
    'bevel_code': ('坡口形式', '端面代码', '坡口代码', '坡口', '端面', '代码', 'bevel', 'end', 'code'),
    'tray': ('托盘号', '托盘', '发料托盘', 'tray', 'pallet'),
    'block_no': ('分段号', '分段', '区域', 'block_no', 'block'),
    'spool_type': ('管段类型', '成品管类型', '管件类型', 'spool_type', 'pipe_type'),
    'in_surface': ('内表面处理', '表面处理', '内防腐', '防腐', '涂层', 'in_surface', 'surface'),
    'note': ('备注', '说明', 'note', 'remark'),
}

STOCK_HEADER_ALIASES = {
    'stock_no': ('原材料编号', '母料编号', '原料编号', '管号', '编号', 'stock_no', 'id'),
    'material_code': ('材料编码', '物料编码', '料号', 'material_code', 'mat_code'),
    'material': ('材料描述', '材质', '材料', '钢种', 'material', 'mat'),
    'nps_raw': ('管径', 'nps', '公称直径', 'dn', '口径', '规格', 'size', 'd'),
    'wall_thk': ('壁厚', 'sch', '壁厚等级', 'schedule', 'thk', 'wall'),
    'len_mm': ('长度', '实际长度', '母料长度', '长度(mm)', '实际长度(mm)', 'length', 'len', 'len_mm'),
    'qty': ('根数', '数量', '支数', 'qty', 'quantity', 'count'),
    'priority': ('优先顺序', '优先级', '顺序', 'priority', 'prio'),
    'heat_no': ('炉批号', '批号', '炉号', 'heat', 'heat_no', 'lot'),
    'note': ('备注', '说明', 'note', 'remark'),
}

# 标准上传模板列名（严格对应 1、下料段模板.xlsx / 2、原材料模板.xlsx）
CUT_SEGMENTS_TEMPLATE_SHEET = '1、下料段'
CUT_SEGMENTS_TEMPLATE_HEADERS = ['材料编码', '材料描述', '管段号', '下料段号', '坡口形式', '长度']
RAW_MATERIALS_TEMPLATE_SHEET = '2、原材料'
RAW_MATERIALS_TEMPLATE_HEADERS = ['材料编码', '材料描述', '原材料编号', '长度', '根数', '优先顺序']


def _now_str():
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def _safe_float(val, default, lo, hi):
    try:
        v = float(val)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(v):
        return default
    return max(lo, min(hi, v))


def _safe_int(val, default, lo, hi):
    try:
        v = int(round(float(val)))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


def parse_nps_value(raw):
    """将 NPS/DN/英寸文本统一解析为数值型 NPS（英寸）。"""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        v = float(raw)
        if not math.isfinite(v) or v <= 0:
            return None
        return v
    s = str(raw).strip()
    if not s:
        return None
    m_dn = _DN_RE.search(s)
    if m_dn:
        dn_val = int(round(float(m_dn.group(1))))
        if dn_val in DN_TO_NPS:
            return DN_TO_NPS[dn_val]
        return round(dn_val / 25.0, 2)
    m_fr = _FRAC_RE.search(s)
    if m_fr:
        whole, num, den = m_fr.group(1), m_fr.group(2), m_fr.group(3)
        den_f = float(den)
        if den_f <= 0:
            return None
        if num is None:
            return round(float(whole) / den_f, 4)
        return round(float(whole) + float(num) / den_f, 4)
    m_num = _NUM_RE.search(s)
    if m_num:
        v = float(m_num.group(1))
        return v if v > 0 else None
    return None


_NPS_EXPLICIT_RE = re.compile(r'NPS\s*(\d+(?:\s+\d+/\d+|/\d+|\.\d+)?)', re.I)
_INCH_RE = re.compile(r'(\d+(?:\s+\d+/\d+|/\d+|\.\d+)?)\s*(?:"|″|”|寸|in\b)', re.I)
_OD_WT_RE = re.compile(r'(?:[ΦφØøD]|OD\s*)?(\d{2,4}(?:\.\d{1,2})?)\s*[×xX*]\s*(\d{1,2}(?:\.\d{1,2})?)')


def _od_mm_to_nps(od_mm):
    best_nps = None
    best_diff = 9999.0
    for ref_od, ref_nps in OD_MM_TO_NPS:
        diff = abs(od_mm - ref_od)
        if diff < best_diff:
            best_diff = diff
            best_nps = ref_nps
    if best_nps is not None and best_diff <= max(2.5, od_mm * 0.03):
        return best_nps
    return None


def _extract_nps_from_desc(raw):
    """从材料描述/编码中提取管径（支持 DN / NPS / 英寸 / 国产外径×壁厚如 Φ168×7、219.1*8.18）。"""
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    m_dn = _DN_RE.search(s)
    if m_dn:
        dn_val = int(round(float(m_dn.group(1))))
        if dn_val in DN_TO_NPS:
            return DN_TO_NPS[dn_val]
        return round(dn_val / 25.0, 2) if dn_val > 0 else None
    m_nps = _NPS_EXPLICIT_RE.search(s)
    if m_nps:
        return parse_nps_value(m_nps.group(1))
    m_in = _INCH_RE.search(s)
    if m_in:
        return parse_nps_value(m_in.group(1))
    m_od = _OD_WT_RE.search(s)
    if m_od:
        try:
            od_val = float(m_od.group(1))
            nps_v = _od_mm_to_nps(od_val)
            if nps_v is not None:
                return nps_v
        except Exception:
            pass
    return None


def _extract_wt_from_desc(raw):
    """从材料描述中提取壁厚（如 Φ168×7 -> 7mm，SCH80 -> SCH80）。"""
    s = str(raw or '').strip()
    if not s:
        return ''
    m_od = _OD_WT_RE.search(s)
    if m_od:
        return m_od.group(2) + 'mm'
    m_sch = re.search(r'\b(SCH\s*\d+S?|STD|XS|XXS)\b', s, re.I)
    if m_sch:
        return m_sch.group(1).upper().replace(' ', '')
    return ''


def _pick_sheet(wb, preferred_names):
    for nm in preferred_names:
        if nm in wb.sheetnames:
            return wb[nm]
    for nm in wb.sheetnames:
        cleaned = re.sub(r'\s+', '', str(nm))
        for pref in preferred_names:
            if pref in cleaned:
                return wb[nm]
    return wb[wb.sheetnames[0]]


def format_nps_label(d_val):
    """将数值型 d 格式化为 column_prep.py 可解析的标准 NPS 文本。"""
    frac_map = {
        0.5: '1/2', 0.75: '3/4', 1.25: '1 1/4', 1.5: '1 1/2', 2.5: '2 1/2',
    }
    d_f = round(float(d_val), 4)
    if d_f in frac_map:
        return 'NPS ' + frac_map[d_f]
    if abs(d_f - round(d_f)) < 1e-6:
        return 'NPS %d' % int(round(d_f))
    return 'NPS %g' % d_f


def _map_single_end(tok):
    t = str(tok or '').strip().upper()
    if t in ('BE', 'BW', 'V', 'BEVEL', '坡口', '对焊', '斜口'):
        return 'BE'
    if t in ('PE', 'SW', 'TE', 'PLAIN', '平口', '直切', '承插', '螺纹'):
        return 'PE'
    return None


def norm_bevel_code(raw):
    s = str(raw or '').strip().upper()
    if not s:
        return 'PE-PE'
    s = re.sub(r'[/_\s—–]+', '-', s)
    if s in ('BE-BE', 'BE-PE', 'PE-BE', 'PE-PE'):
        return s
    parts = [p for p in s.split('-') if p]
    if len(parts) >= 2:
        e1 = _map_single_end(parts[0])
        e2 = _map_single_end(parts[1])
        if e1 and e2:
            return '%s-%s' % (e1, e2)
    if len(parts) == 1:
        e = _map_single_end(parts[0])
        if e:
            return '%s-%s' % (e, e)
    return 'PE-PE'


def parse_fallback_lengths(raw):
    """解析补料候选定尺列表（支持 JSON 数组、逗号分隔或列表）。"""
    if isinstance(raw, list):
        vals = raw
    elif isinstance(raw, str):
        t = raw.strip()
        if t.startswith('['):
            try:
                vals = json.loads(t)
            except Exception:
                vals = re.split(r'[,，;\s]+', t.strip('[]'))
        else:
            vals = re.split(r'[,，;\s]+', t)
    else:
        vals = [6000, 12000]
    out = []
    for x in vals:
        try:
            v = int(round(float(str(x).strip())))
            if 500 <= v <= 24000 and v not in out:
                out.append(v)
        except (TypeError, ValueError):
            continue
    return sorted(out) if out else [6000, 12000]


def init_nesting_db(c):
    c.execute('''CREATE TABLE IF NOT EXISTS aps_cutting_device_profiles (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        code TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        workshop TEXT DEFAULT 'ws_carbon',
        d_min REAL NOT NULL DEFAULT 0.5,
        d_max REAL NOT NULL DEFAULT 60.0,
        kerf_mm REAL NOT NULL DEFAULT 3.0,
        trim_head_mm REAL NOT NULL DEFAULT 0.0,
        trim_tail_mm REAL NOT NULL DEFAULT 0.0,
        min_reusable_mm REAL NOT NULL DEFAULT 500.0,
        tray_mix_penalty INTEGER NOT NULL DEFAULT 500,
        default_stock_lengths TEXT DEFAULT '[6000, 12000]',
        enabled INTEGER NOT NULL DEFAULT 1,
        note TEXT DEFAULT '',
        updated_by TEXT DEFAULT '',
        updated_at TEXT DEFAULT ''
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS aps_nesting_jobs (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        batch TEXT DEFAULT '',
        workshop TEXT DEFAULT 'ws_carbon',
        device_mode TEXT NOT NULL DEFAULT 'auto',
        device_code TEXT DEFAULT '',
        fallback_lengths TEXT DEFAULT '[6000, 12000]',
        use_remnants INTEGER NOT NULL DEFAULT 1,
        status TEXT NOT NULL DEFAULT 'draft',
        summary_json TEXT DEFAULT '{}',
        result_json TEXT DEFAULT '{}',
        created_by TEXT DEFAULT '',
        created_at TEXT DEFAULT '',
        updated_at TEXT DEFAULT ''
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS aps_nesting_segments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id TEXT NOT NULL,
        drawing_no TEXT NOT NULL,
        material TEXT NOT NULL DEFAULT '',
        nps_raw TEXT DEFAULT '',
        d REAL NOT NULL,
        wall_thk TEXT DEFAULT '',
        len_mm REAL NOT NULL,
        qty INTEGER NOT NULL DEFAULT 1,
        bevel_code TEXT DEFAULT 'PE-PE',
        tray TEXT DEFAULT '',
        note TEXT DEFAULT ''
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS aps_nesting_stock (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id TEXT NOT NULL DEFAULT '',
        stock_no TEXT NOT NULL,
        material TEXT NOT NULL DEFAULT '',
        nps_raw TEXT DEFAULT '',
        d REAL NOT NULL,
        len_mm REAL NOT NULL,
        qty INTEGER NOT NULL DEFAULT 1,
        heat_no TEXT DEFAULT '',
        source_type TEXT DEFAULT 'stock_pool',
        status TEXT DEFAULT 'available',
        note TEXT DEFAULT ''
    )''')
    c.execute('CREATE INDEX IF NOT EXISTS idx_nesting_segs_job ON aps_nesting_segments(job_id)')
    c.execute('CREATE INDEX IF NOT EXISTS idx_nesting_stock_job ON aps_nesting_stock(job_id)')
    sc.init_schedule_config_db(c)
    c.execute('''CREATE TABLE IF NOT EXISTS aps_nesting_stock_reservations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id TEXT NOT NULL,
        stock_id INTEGER NOT NULL,
        qty INTEGER NOT NULL DEFAULT 1,
        created_at TEXT DEFAULT ''
    )''')
    c.execute('CREATE INDEX IF NOT EXISTS idx_nesting_stk_res_job ON aps_nesting_stock_reservations(job_id)')

    _existing_tbls = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    _mig_list = [
        ('aps_nesting_jobs', 'project_no', "TEXT DEFAULT ''"),
        ('aps_nesting_segments', 'material_code', "TEXT DEFAULT ''"),
        ('aps_nesting_segments', 'spool_no', "TEXT DEFAULT ''"),
        ('aps_nesting_segments', 'spool_type', "TEXT DEFAULT ''"),
        ('aps_nesting_segments', 'block_no', "TEXT DEFAULT ''"),
        ('aps_nesting_segments', 'in_surface', "TEXT DEFAULT ''"),
        ('aps_nesting_segments', 'manual_in_surface', "TEXT DEFAULT ''"),
        ('aps_nesting_segments', 'surface_tier', 'INTEGER NOT NULL DEFAULT 3'),
        ('aps_nesting_segments', 'match_status', "TEXT DEFAULT 'pending'"),
        ('aps_nesting_segments', 'install_req_date', "TEXT DEFAULT ''"),
        ('aps_nesting_stock', 'material_code', "TEXT DEFAULT ''"),
        ('aps_nesting_stock', 'wall_thk', "TEXT DEFAULT ''"),
        ('aps_nesting_stock', 'priority', 'INTEGER NOT NULL DEFAULT 0'),
        ('aps_cutting_device_profiles', 'machine_count', 'INTEGER NOT NULL DEFAULT 1'),
        ('aps_cutting_device_profiles', 'din_per_hour', 'REAL NOT NULL DEFAULT 15.0'),
        ('aps_cutting_device_profiles', 'setup_min', 'REAL NOT NULL DEFAULT 8.0'),
    ]
    if 'remnants' in _existing_tbls:
        _mig_list.extend([
            ('remnants', 'material_code', "TEXT DEFAULT ''"),
            ('remnants', 'material', "TEXT DEFAULT ''"),
            ('remnants', 'd', 'REAL DEFAULT 0'),
            ('remnants', 'wall_thk', "TEXT DEFAULT ''"),
            ('remnants', 'heat_no', "TEXT DEFAULT ''"),
            ('remnants', 'status', "TEXT DEFAULT 'available'"),
            ('remnants', 'reserved_by_job', "TEXT DEFAULT ''"),
            ('remnants', 'source_bin', "TEXT DEFAULT ''"),
            ('remnants', 'consumed_by_job', "TEXT DEFAULT ''"),
        ])
    for tbl, col, ddl in _mig_list:
        cols = {r[1] for r in c.execute(f'PRAGMA table_info({tbl})').fetchall()}
        if col not in cols:
            c.execute(f'ALTER TABLE {tbl} ADD COLUMN {col} {ddl}')

    ts = _now_str()
    c.executemany(
        '''INSERT OR IGNORE INTO aps_cutting_device_profiles
           (code, name, workshop, d_min, d_max, kerf_mm, trim_head_mm, trim_tail_mm,
            min_reusable_mm, tray_mix_penalty, default_stock_lengths, enabled, note, updated_by, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
        [row + ('system', ts) for row in DEFAULT_CUTTING_DEVICES],
    )
    c.commit()


def _row_to_dict(cur, row):
    if row is None:
        return None
    if hasattr(row, 'keys'):
        return dict(row)
    cols = [d[0] for d in cur.description]
    return dict(zip(cols, row))


def list_devices(c, workshop=None):
    if workshop:
        cur = c.execute(
            'SELECT * FROM aps_cutting_device_profiles WHERE workshop=? ORDER BY d_min ASC, id ASC',
            (str(workshop).strip(),),
        )
        rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
        if not rows:
            cur = c.execute('SELECT * FROM aps_cutting_device_profiles ORDER BY d_min ASC, id ASC')
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
    else:
        cur = c.execute('SELECT * FROM aps_cutting_device_profiles ORDER BY d_min ASC, id ASC')
        rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
    for r in rows:
        r['default_stock_lengths_list'] = parse_fallback_lengths(r.get('default_stock_lengths'))
    return rows


def match_device_for_d(devices, d_val, device_mode='auto', device_code=''):
    """按管径或指定设备代码返回工艺参数配置。"""
    enabled = [x for x in devices if int(x.get('enabled', 1)) == 1]
    if device_mode == 'manual' and device_code:
        for x in enabled:
            if x['code'] == device_code:
                return x
    # 自动匹配：寻找 d_min <= d <= d_max 的首个启用设备（优先区间更窄者）
    cands = [x for x in enabled if float(x['d_min']) <= float(d_val) <= float(x['d_max'])]
    if cands:
        cands.sort(key=lambda x: (float(x['d_max']) - float(x['d_min']), x['id']))
        return cands[0]
    if enabled:
        return enabled[0]
    return {
        'code': 'DEFAULT', 'name': '默认设备', 'kerf_mm': 3.0,
        'trim_head_mm': 0.0, 'trim_tail_mm': 0.0, 'min_reusable_mm': 500.0,
        'tray_mix_penalty': 500, 'default_stock_lengths_list': [6000, 12000],
    }


def _match_header_map(headers, alias_dict):
    """将 Excel 首行表头映射到规范字段名（先精确匹配，再子串匹配）。"""
    col_map = {}
    used_cols = set()
    cleaned = [re.sub(r'[\s_\-（）()\[\]【】]', '', str(raw or '').strip().lower()) for raw in headers]
    # Pass 1: 精确匹配
    for idx, h_clean in enumerate(cleaned):
        if not h_clean:
            continue
        for field, aliases in alias_dict.items():
            if field in col_map:
                continue
            for al in aliases:
                al_clean = re.sub(r'[\s_\-（）()\[\]【】]', '', al.lower())
                if h_clean == al_clean:
                    col_map[field] = idx
                    used_cols.add(idx)
                    break
            if idx in used_cols:
                break
    # Pass 2: 子串匹配
    for idx, h_clean in enumerate(cleaned):
        if not h_clean or idx in used_cols:
            continue
        for field, aliases in alias_dict.items():
            if field in col_map:
                continue
            for al in aliases:
                al_clean = re.sub(r'[\s_\-（）()\[\]【】]', '', al.lower())
                if len(al_clean) >= 2 and al_clean in h_clean:
                    col_map[field] = idx
                    used_cols.add(idx)
                    break
            if idx in used_cols:
                break
    return col_map


def parse_segments_excel(data_bytes):
    """解析通用 2A 下料段或《1、下料段模板.xlsx》Excel 明细表，返回 (rows, warnings)。"""
    wb = openpyxl.load_workbook(io.BytesIO(data_bytes), data_only=True)
    ws = _pick_sheet(wb, ('1、下料段', '下料段', '下料段明细'))
    # 自动探测表头行（前 5 行内匹配列最多的行）
    best_hdr_row = 1
    best_map = {}
    for r in range(1, min(6, ws.max_row + 1)):
        vals = [ws.cell(row=r, column=col).value for col in range(1, ws.max_column + 1)]
        cmap = _match_header_map(vals, SEG_HEADER_ALIASES)
        if len(cmap) > len(best_map):
            best_map = cmap
            best_hdr_row = r

    has_size_src = any(k in best_map for k in ('nps_raw', 'material', 'material_code'))
    if 'len_mm' not in best_map or not has_size_src:
        raise ValueError('未识别到必需表头（需包含「长度/下料长度」以及「管径/NPS」或「材料描述/材料编码」列），请下载标准模板核对')

    rows = []
    warnings = []
    for r in range(best_hdr_row + 1, ws.max_row + 1):
        vals = [ws.cell(row=r, column=col).value for col in range(1, ws.max_column + 1)]
        if all(v is None or str(v).strip() == '' for v in vals):
            continue
        def _g(k, default=''):
            idx = best_map.get(k)
            if idx is None or idx >= len(vals):
                return default
            v = vals[idx]
            return default if v is None else v

        spool_no = str(_g('spool_no', '')).strip()
        drawing_no = str(_g('drawing_no', '')).strip() or spool_no or ('SEG-%03d' % (len(rows) + 1))
        material_code = str(_g('material_code', '')).strip()
        material = str(_g('material', '')).strip() or material_code or 'CS'
        nps_raw = str(_g('nps_raw', '')).strip()
        d_val = parse_nps_value(nps_raw) if nps_raw else None
        if d_val is None:
            d_val = _extract_nps_from_desc(material) or _extract_nps_from_desc(material_code)
        if d_val is None and 'nps_raw' in best_map:
            d_val = parse_nps_value(material)
        if d_val is None:
            warnings.append('第 %d 行（%s）无法识别管径（请在材料描述中注明如 NPS 6 / DN150 / 6"），已跳过' % (r, drawing_no))
            continue
        len_mm = _safe_float(_g('len_mm', 0), 0.0, 0.0, 50000.0)
        if len_mm <= 0:
            warnings.append('第 %d 行（%s）下料长度无效，已跳过' % (r, drawing_no))
            continue
        qty = _safe_int(_g('qty', 1), 1, 1, 500)
        bevel_code = norm_bevel_code(_g('bevel_code', 'PE-PE'))
        tray = str(_g('tray', '')).strip()
        if not tray and len(drawing_no) >= 4:
            tray = drawing_no[:4]
        wall_thk = str(_g('wall_thk', '')).strip() or _extract_wt_from_desc(material)
        block_no = str(_g('block_no', '')).strip()
        spool_type = str(_g('spool_type', '')).strip()
        in_surface = str(_g('in_surface', '')).strip()
        note = str(_g('note', '')).strip()
        rows.append({
            'drawing_no': drawing_no,
            'spool_no': spool_no,
            'spool_type': spool_type,
            'material_code': material_code,
            'material': material,
            'nps_raw': nps_raw or format_nps_label(d_val),
            'd': d_val,
            'wall_thk': wall_thk,
            'len_mm': len_mm,
            'qty': qty,
            'bevel_code': bevel_code,
            'tray': tray,
            'block_no': block_no,
            'in_surface': in_surface,
            'note': note,
        })
    return rows, warnings


def parse_stock_excel(data_bytes):
    """解析不定尺母料池或《2、原材料模板.xlsx》Excel 明细表，返回 (rows, warnings)。"""
    wb = openpyxl.load_workbook(io.BytesIO(data_bytes), data_only=True)
    ws = _pick_sheet(wb, ('2、原材料', '原材料', '不定尺母料池'))
    best_hdr_row = 1
    best_map = {}
    for r in range(1, min(6, ws.max_row + 1)):
        vals = [ws.cell(row=r, column=col).value for col in range(1, ws.max_column + 1)]
        cmap = _match_header_map(vals, STOCK_HEADER_ALIASES)
        if len(cmap) > len(best_map):
            best_map = cmap
            best_hdr_row = r

    has_size_src = any(k in best_map for k in ('nps_raw', 'material', 'material_code'))
    if 'len_mm' not in best_map or not has_size_src:
        raise ValueError('未识别到必需表头（需包含「长度/实际长度」以及「管径/NPS」或「材料描述/材料编码」列），请下载模板核对')

    rows = []
    warnings = []
    for r in range(best_hdr_row + 1, ws.max_row + 1):
        vals = [ws.cell(row=r, column=col).value for col in range(1, ws.max_column + 1)]
        if all(v is None or str(v).strip() == '' for v in vals):
            continue
        def _g(k, default=''):
            idx = best_map.get(k)
            if idx is None or idx >= len(vals):
                return default
            v = vals[idx]
            return default if v is None else v

        stock_no = str(_g('stock_no', '')).strip() or ('STK-%03d' % (len(rows) + 1))
        material_code = str(_g('material_code', '')).strip()
        material = str(_g('material', '')).strip() or material_code or 'CS'
        nps_raw = str(_g('nps_raw', '')).strip()
        d_val = parse_nps_value(nps_raw) if nps_raw else None
        if d_val is None:
            d_val = _extract_nps_from_desc(material) or _extract_nps_from_desc(material_code)
        if d_val is None and 'nps_raw' in best_map:
            d_val = parse_nps_value(material)
        if d_val is None:
            warnings.append('第 %d 行（%s）无法识别管径（请在材料描述中注明如 NPS 6 / DN150 / 6"），已跳过' % (r, stock_no))
            continue
        len_mm = _safe_float(_g('len_mm', 0), 0.0, 0.0, 50000.0)
        if len_mm <= 0:
            warnings.append('第 %d 行（%s）实际长度无效，已跳过' % (r, stock_no))
            continue
        qty = _safe_int(_g('qty', 1), 1, 1, 500)
        priority = _safe_int(_g('priority', 0), 0, 0, 9999)
        wall_thk = str(_g('wall_thk', '')).strip() or _extract_wt_from_desc(material)
        heat_no = str(_g('heat_no', '')).strip()
        note = str(_g('note', '')).strip()
        rows.append({
            'stock_no': stock_no,
            'material_code': material_code,
            'material': material,
            'nps_raw': nps_raw or format_nps_label(d_val),
            'd': d_val,
            'wall_thk': wall_thk,
            'len_mm': len_mm,
            'qty': qty,
            'priority': priority,
            'heat_no': heat_no,
            'note': note,
        })
    return rows, warnings


def build_segments_template_xlsx():
    """生成通用 2A 下料段导入模板 .xlsx 字节流。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = '下料段明细'
    headers = ['图号', '材质', '管径(NPS)', '壁厚', '下料长度(mm)', '数量', '端面代码', '托盘号', '备注']
    ws.append(headers)
    fill = PatternFill('solid', fgColor='1E3A5F')
    font_h = Font(bold=True, color='FFFFFF')
    for col in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col)
        cell.fill = fill
        cell.font = font_h
        cell.alignment = Alignment(horizontal='center')
    samples = [
        ['K001-101-P1', 'ASTM A106B', 'NPS 6', 'SCH40', 2450, 1, 'BE-BE', 'K001', '示例行-可删除'],
        ['K001-101-P2', 'ASTM A106B', 'NPS 6', 'SCH40', 1820, 2, 'BE-PE', 'K001', ''],
        ['K002-205-P1', 'ASTM A106B', 'NPS 6', 'SCH40', 3100, 1, 'BE-BE', 'K002', ''],
        ['K001-308-P1', 'ASTM A312 TP304', 'NPS 2', 'SCH40S', 1650, 2, 'PE-PE', 'K001', '小径无齿锯'],
    ]
    for row in samples:
        ws.append(row)
    widths = [18, 18, 12, 10, 15, 8, 12, 12, 22]
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_stock_template_xlsx():
    """生成不定尺母料池导入模板 .xlsx 字节流。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = '不定尺母料池'
    headers = ['母料编号', '材质', '管径(NPS)', '实际长度(mm)', '根数', '炉批号', '备注']
    ws.append(headers)
    fill = PatternFill('solid', fgColor='0F5132')
    font_h = Font(bold=True, color='FFFFFF')
    for col in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col)
        cell.fill = fill
        cell.font = font_h
        cell.alignment = Alignment(horizontal='center')
    samples = [
        ['STK-6-01', 'ASTM A106B', 'NPS 6', 5850, 2, 'H2026-01', '实测不定尺'],
        ['STK-6-02', 'ASTM A106B', 'NPS 6', 6120, 3, 'H2026-02', ''],
        ['STK-2-01', 'ASTM A312 TP304', 'NPS 2', 5920, 2, 'S2026-09', ''],
    ]
    for row in samples:
        ws.append(row)
    widths = [14, 18, 12, 15, 8, 14, 22]
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_cut_segments_template_xlsx():
    """生成与《1、下料段模板.xlsx》表名、表头、格式完全一致的导入模板 .xlsx 字节流。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = CUT_SEGMENTS_TEMPLATE_SHEET
    ws.append(CUT_SEGMENTS_TEMPLATE_HEADERS)
    font_h = Font(name='宋体', size=11, bold=False)
    align_h = Alignment(horizontal='center', vertical='center')
    for col in range(1, len(CUT_SEGMENTS_TEMPLATE_HEADERS) + 1):
        cell = ws.cell(row=1, column=col)
        cell.font = font_h
        cell.alignment = align_h
    from openpyxl.comments import Comment
    ws.cell(row=1, column=3).comment = Comment('可选：所属管段编号（Spool No.），用于追踪与归集', 'APS')
    widths = [14, 28, 16, 16, 12, 10]
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_raw_materials_template_xlsx():
    """生成与《2、原材料模板.xlsx》表名、表头、格式完全一致的导入模板 .xlsx 字节流。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = RAW_MATERIALS_TEMPLATE_SHEET
    ws.append(RAW_MATERIALS_TEMPLATE_HEADERS)
    font_h = Font(name='宋体', size=11, bold=False)
    align_h = Alignment(horizontal='center', vertical='center')
    for col in range(1, len(RAW_MATERIALS_TEMPLATE_HEADERS) + 1):
        cell = ws.cell(row=1, column=col)
        cell.font = font_h
        cell.alignment = align_h
    widths = [14, 28, 16, 10, 8, 10]
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _table_exists(c, name):
    r = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
    return bool(r)


def list_projects_for_nesting(c):
    """汇总项目看板（project_demand_plans / project_spools）中的可用项目列表。"""
    proj_map = {}
    if _table_exists(c, 'project_demand_plans'):
        for r in c.execute(
            '''SELECT project_no, COUNT(*) AS demand_cnt,
                      MIN(NULLIF(TRIM(install_req_date), '')) AS earliest_due
               FROM project_demand_plans
               WHERE COALESCE(TRIM(project_no), '') != ''
               GROUP BY project_no'''
        ).fetchall():
            pno = str(r[0]).strip()
            proj_map[pno] = {
                'project_no': pno,
                'demand_count': int(r[1] or 0),
                'earliest_due': str(r[2] or ''),
                'spool_count': 0,
            }
    if _table_exists(c, 'project_spools'):
        for r in c.execute(
            '''SELECT project_no, COUNT(*) AS spool_cnt
               FROM project_spools
               WHERE COALESCE(TRIM(project_no), '') != ''
                 AND COALESCE(is_active, 1) = 1
                 AND COALESCE(is_excluded, 0) = 0
               GROUP BY project_no'''
        ).fetchall():
            pno = str(r[0]).strip()
            item = proj_map.setdefault(pno, {
                'project_no': pno, 'demand_count': 0, 'earliest_due': '', 'spool_count': 0,
            })
            item['spool_count'] = int(r[1] or 0)
    return sorted(proj_map.values(), key=lambda x: (-x['demand_count'], -x['spool_count'], x['project_no']))


def _norm_key(v):
    return str(v or '').strip().upper()


def _extract_spool_candidates(seg):
    """为下料段生成按优先级排列的管段号候选键（先显式 spool_no，再 drawing_no 原值与去尾缀）。"""
    cands = []
    for raw in (seg.get('spool_no'), seg.get('drawing_no')):
        s = _norm_key(raw)
        if not s:
            continue
        if s not in cands:
            cands.append(s)
        # 去掉 -P1 / #1 等切段尾缀作为次级候选
        stripped = re.sub(r'(?:-P\d+|#\d+)$', '', s)
        if stripped and stripped not in cands:
            cands.append(stripped)
    return cands


def enrich_job_segments(c, job_id, project_no=None):
    """关联项目台账(project_spools)与项目需求计划(project_demand_plans)，回填内表面处理/优先级档位/需求交期。

    设计硬约束（红蓝对抗审计要求）：
    - 绝不静默降级：凡未匹配到 project_spools 的下料段、或未匹配到 project_demand_plans 的托盘/分段，
      均显式记录在 unmatched_segments / missing_demand_trays 诊断告警中返回给前端。
    """
    cur = c.execute('SELECT * FROM aps_nesting_jobs WHERE id=?', (job_id,))
    job = _row_to_dict(cur, cur.fetchone())
    if not job:
        return {'ok': False, 'error': '套料任务不存在'}

    pno = str(project_no if project_no is not None else (job.get('project_no') or '')).strip()
    rules = sc.get_surface_priority_rules(c)

    cur_s = c.execute('SELECT * FROM aps_nesting_segments WHERE job_id=? ORDER BY id ASC', (job_id,))
    segs = [_row_to_dict(cur_s, r) for r in cur_s.fetchall()]

    # 1) 加载 project_spools 映射（同步拉取 spool_type，识别成品管/穿舱件）
    spool_map = {}
    if _table_exists(c, 'project_spools'):
        _ps_cols = {r[1] for r in c.execute('PRAGMA table_info(project_spools)').fetchall()}
        _st_expr = "COALESCE(spool_type, '')" if 'spool_type' in _ps_cols else "''"
        if pno:
            rows_sp = c.execute(
                f'''SELECT spool_no, fab_pallet, block_no, COALESCE(in_surface, '') AS in_surface, {_st_expr} AS spool_type
                    FROM project_spools
                    WHERE project_no=? AND COALESCE(is_active,1)=1 AND COALESCE(is_excluded,0)=0''',
                (pno,),
            ).fetchall()
        else:
            rows_sp = c.execute(
                f'''SELECT spool_no, fab_pallet, block_no, COALESCE(in_surface, '') AS in_surface, {_st_expr} AS spool_type
                    FROM project_spools
                    WHERE COALESCE(is_active,1)=1 AND COALESCE(is_excluded,0)=0'''
            ).fetchall()
        for r in rows_sp:
            k = _norm_key(r[0])
            if k and k not in spool_map:
                spool_map[k] = {
                    'spool_no': str(r[0] or '').strip(),
                    'fab_pallet': str(r[1] or '').strip(),
                    'block_no': str(r[2] or '').strip(),
                    'in_surface': str(r[3] or '').strip(),
                    'spool_type': str(r[4] or '').strip(),
                }

    # 2) 加载 project_demand_plans 交期映射（优先 fab_pallet，其次 block_no）
    demand_by_pallet = {}
    demand_by_block = {}
    if _table_exists(c, 'project_demand_plans'):
        if pno:
            rows_dp = c.execute(
                '''SELECT fab_pallet, block_no, install_req_date, cut_start
                   FROM project_demand_plans WHERE project_no=?''',
                (pno,),
            ).fetchall()
        else:
            rows_dp = c.execute(
                '''SELECT fab_pallet, block_no, install_req_date, cut_start
                   FROM project_demand_plans'''
            ).fetchall()
        for r in rows_dp:
            pal = _norm_key(r[0])
            blk = _norm_key(r[1])
            dt = str(r[2] or r[3] or '').strip()[:10]
            if not dt or len(dt) < 10:
                continue
            if pal:
                if pal not in demand_by_pallet or dt < demand_by_pallet[pal]:
                    demand_by_pallet[pal] = dt
            if blk:
                if blk not in demand_by_block or dt < demand_by_block[blk]:
                    demand_by_block[blk] = dt

    matched_cnt = 0
    manual_cnt = 0
    unmatched_segs = []
    missing_demand_set = []
    tier_counts = {'T1': 0, 'T2': 0, 'T3': 0}

    for seg in segs:
        sp_rec = None
        for cand in _extract_spool_candidates(seg):
            if cand in spool_map:
                sp_rec = spool_map[cand]
                break

        manual_surf = str(seg.get('manual_in_surface') or '').strip()
        if not manual_surf and seg.get('match_status') == 'manual_surface':
            manual_surf = str(seg.get('in_surface') or '').strip()
        tray_val = str(seg.get('tray') or '').strip()
        block_val = str(seg.get('block_no') or '').strip()
        spool_val = str(seg.get('spool_no') or '').strip()
        spool_type_val = str(seg.get('spool_type') or '').strip()

        if sp_rec:
            matched_cnt += 1
            match_status = 'matched'
            if not spool_val:
                spool_val = sp_rec['spool_no']
            if sp_rec['fab_pallet']:
                tray_val = sp_rec['fab_pallet']
            if sp_rec['block_no']:
                block_val = sp_rec['block_no']
            if sp_rec.get('spool_type'):
                spool_type_val = sp_rec['spool_type']
            in_surf = manual_surf or sp_rec['in_surface']
        elif manual_surf or spool_type_val:
            manual_cnt += 1
            match_status = 'manual_surface'
            in_surf = manual_surf
        else:
            match_status = 'unmatched'
            in_surf = ''
            unmatched_segs.append({
                'id': seg['id'],
                'drawing_no': seg['drawing_no'],
                'spool_no': spool_val,
                'tray': tray_val,
            })

        tier = sc.classify_surface_tier(in_surf, rules, spool_type=spool_type_val)[0]
        tier_counts['T%d' % tier] = tier_counts.get('T%d' % tier, 0) + int(seg.get('qty') or 1)

        # 交期匹配：托盘优先 -> 分段兜底
        due_date = ''
        tk = _norm_key(tray_val)
        bk = _norm_key(block_val)
        if tk and tk in demand_by_pallet:
            due_date = demand_by_pallet[tk]
        elif bk and bk in demand_by_block:
            due_date = demand_by_block[bk]
        else:
            miss_key = tray_val or block_val or seg['drawing_no']
            if miss_key and miss_key not in missing_demand_set:
                missing_demand_set.append(miss_key)

        c.execute(
            '''UPDATE aps_nesting_segments
               SET spool_no=?, spool_type=?, tray=?, block_no=?, in_surface=?,
                   surface_tier=?, match_status=?, install_req_date=?
               WHERE id=?''',
            (spool_val, spool_type_val, tray_val, block_val, in_surf, tier, match_status, due_date, seg['id']),
        )

    c.execute(
        'UPDATE aps_nesting_jobs SET project_no=?, updated_at=? WHERE id=?',
        (pno, _now_str(), job_id),
    )
    c.commit()
    cross_proj_warn = ''
    if not pno and _table_exists(c, 'project_spools'):
        p_cnt = c.execute("SELECT COUNT(DISTINCT project_no) FROM project_spools WHERE COALESCE(project_no,'') != ''").fetchone()[0]
        if p_cnt > 1:
            cross_proj_warn = '当前任务未绑定项目号，库内存在 %d 个项目，建议绑定具体项目号以避免同名托盘跨项目串单' % p_cnt
    return {
        'ok': True,
        'project_no': pno,
        'cross_project_warning': cross_proj_warn,
        'total_segments': len(segs),
        'matched_count': matched_cnt,
        'manual_surface_count': manual_cnt,
        'unmatched_count': len(unmatched_segs),
        'tier_counts': tier_counts,
        'unmatched_segments': unmatched_segs[:50],
        'missing_demand_trays': missing_demand_set[:50],
        'rules': rules,
    }


def build_demand_tray_xlsx(segments, use_composite_key=True):
    """根据项目需求计划交期与 3 级内表面处理档位动态生成「托盘需求计划」标准 .xlsx。

    列结构严格兼容 engine/column_prep.py::tray_rank 与 engine/aps_schedule.py::tray_deadlines：
    - 第 1 列：托盘号（复合键模式下为 `<托盘号>::T1/T2/T3`，同交期内字典序自然满足 T1 < T2 < T3）
    - 第 2 列：需求日期（YYYY-MM-DD；缺失需求交期的托盘降级为 2099-12-31 排在队尾，不硬阻断）
    """
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = '托盘需求计划'
    ws.append(['托盘号', '需求日期'])

    tray_due = {}
    for seg in (segments or []):
        raw_tray = str(seg.get('raw_tray') or seg.get('tray') or 'DEFAULT').strip() or 'DEFAULT'
        tier = int(seg.get('surface_tier') or 3)
        if tier not in (1, 2, 3):
            tier = 3
        key = ('%s::T%d' % (raw_tray, tier)) if use_composite_key else raw_tray
        due = str(seg.get('install_req_date') or '').strip()[:10]
        if not due or len(due) < 10:
            due = '2099-12-31'
        if key not in tray_due or due < tray_due[key]:
            tray_due[key] = due

    for key, due in sorted(tray_due.items(), key=lambda x: (x[1], x[0])):
        ws.append([key, due])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_cutting_plan_xlsx(job, result, use_composite_tray=False):
    """将套料求解结果导出为严格符合 spec/rules.json 的「切割计划」A–N 列标准 .xlsx。

    当 use_composite_tray=True 时，同步预填第 20 列（T 列）为复合调度托盘键（如 E201::T1），
    供 engine/column_prep.py 原样保留并联动项目需求优先级与 3 级内表面处理排序。
    """
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = '切割计划'

    # 第 1-2 行标题信息
    ws.cell(row=1, column=1, value='下料段套料切割计划 · %s' % (job.get('name') or job.get('id')))
    ws.cell(row=1, column=1).font = Font(bold=True, size=13)
    ws.cell(row=2, column=1, value='任务ID: %s | 导出时间: %s | 总利用率: %.2f%%' % (
        job.get('id', ''), _now_str(), float(result.get('overall_utilization_pct') or 0)))

    # 第 3 行表头：严格对齐 spec/rules.json columns.map A–N
    headers = ['序号', '型号', '材质', '批号', '长度', '数量', '图号', '代码', '长度', '数量', '进度', '余料', '利用率', '备注']
    fill = PatternFill('solid', fgColor='1E3A5F')
    font_h = Font(bold=True, color='FFFFFF')
    for idx, h in enumerate(headers, 1):
        cell = ws.cell(row=3, column=idx, value=h)
        cell.fill = fill
        cell.font = font_h
        cell.alignment = Alignment(horizontal='center')
    if use_composite_tray:
        ws.cell(row=3, column=20, value='托盘')

    cur_row = 4
    raw_seq = 0
    for grp in (result.get('groups') or []):
        d_val = grp.get('d', 0)
        mat = str(grp.get('mat') or '').strip()
        # 使用 engine.column_prep.parse_nps 严格验证，杜绝小写 nps / 连字符分数如 NPS 2-1/2 导致下游崩溃或错管径
        mat_col_c = _canonical_mat_with_nps(mat, d_val)
        dev_name = grp.get('device_name') or ''
        for b in (grp.get('bins') or []):
            segs = b.get('segments') or []
            if not segs:
                continue
            raw_seq += 1
            src_label = {'remnant': '车间余料', 'stock_pool': '在库不定尺', 'new_stock': '补领新料'}.get(b.get('type'), '')
            reus_label = '可回库余料' if b.get('reusable') else '废料'
            b_tier = int(b.get('surface_tier') or 3)
            tier_tag = sc.SURFACE_TIER_LABELS.get(b_tier, 'T3-无表面处理/常规')
            remark = '%s | %s | %s | %s' % (dev_name, src_label, reus_label, tier_tag)
            for s_idx, seg in enumerate(segs):
                if s_idx == 0:
                    ws.cell(row=cur_row, column=1, value=raw_seq)
                    ws.cell(row=cur_row, column=2, value=_excel_safe(b.get('bin_id', '')))
                    ws.cell(row=cur_row, column=3, value=_excel_safe(mat_col_c))
                    ws.cell(row=cur_row, column=4, value=_excel_safe(b.get('heat_no', '')))
                    ws.cell(row=cur_row, column=5, value=b.get('stock_len_mm', 0))
                    ws.cell(row=cur_row, column=6, value=1)
                    ws.cell(row=cur_row, column=12, value=b.get('offcut_mm', 0))
                    ws.cell(row=cur_row, column=13, value='%.2f%%' % float(b.get('utilization_pct') or 0))
                    ws.cell(row=cur_row, column=14, value=_excel_safe(remark))
                ws.cell(row=cur_row, column=7, value=_excel_safe(seg.get('id', '')))
                ws.cell(row=cur_row, column=8, value=_excel_safe(seg.get('h', 'PE-PE')))
                ws.cell(row=cur_row, column=9, value=seg.get('len_mm', 0))
                ws.cell(row=cur_row, column=10, value=1)
                if use_composite_tray:
                    raw_tr = str(seg.get('raw_tray') or seg.get('tray') or 'DEFAULT').strip() or 'DEFAULT'
                    stier = int(seg.get('surface_tier') or 3)
                    sched_tr = str(seg.get('sched_tray') or ('%s::T%d' % (raw_tr, stier)))
                    ws.cell(row=cur_row, column=20, value=_excel_safe(sched_tr))
                cur_row += 1

    widths = [7, 14, 24, 12, 10, 7, 18, 10, 10, 7, 8, 10, 10, 26]
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()




def _release_job_inventory(c, job_id):
    """原子释放某套料任务预占的余料与在库不定尺母料（绝不复活已物理核销 consumed 的余料）。"""
    if _table_exists(c, 'remnants'):
        cols = {r[1] for r in c.execute('PRAGMA table_info(remnants)').fetchall()}
        if 'reserved_by_job' in cols and 'status' in cols:
            c.execute(
                "UPDATE remnants SET status='available', reserved_by_job='' WHERE reserved_by_job=? AND COALESCE(status,'')='reserved'",
                (job_id,),
            )
    if _table_exists(c, 'aps_nesting_stock_reservations'):
        c.execute('DELETE FROM aps_nesting_stock_reservations WHERE job_id=?', (job_id,))


def _reserve_job_inventory(c, job_id, result):
    """写事务原子预占本次排程命中的余料与在库不定尺母料（校验 rowcount 与剩余库存，防并发超卖）。"""
    started_tx = False
    if not getattr(c, 'in_transaction', False):
        try:
            c.execute('BEGIN IMMEDIATE')
            started_tx = True
        except Exception:
            pass
    try:
        _release_job_inventory(c, job_id)
        rem_reserved = 0
        stk_reserved = 0
        stk_counts = {}
        conflicts = []
        ts = _now_str()
        for grp in (result.get('groups') or []):
            for bn in (grp.get('bins') or []):
                btype = bn.get('type')
                if btype == 'remnant':
                    rid = str(bn.get('source_remnant_id') or bn.get('bin_id') or '').strip()
                    if rid and _table_exists(c, 'remnants'):
                        cur = c.execute(
                            '''UPDATE remnants SET status='reserved', reserved_by_job=?
                               WHERE (remnant_no=? OR rkey=?)
                                 AND (COALESCE(status,'available')='available'
                                      OR (COALESCE(status,'')='reserved' AND reserved_by_job=?))''',
                            (job_id, rid, rid, job_id),
                        )
                        if cur.rowcount == 0:
                            conflicts.append('余料 %s 已被其他任务占用或已核销' % rid)
                        else:
                            rem_reserved += cur.rowcount
                elif btype == 'stock_pool':
                    sid_raw = str(bn.get('source_stock_id') or '').strip()
                    if sid_raw.isdigit():
                        sid = int(sid_raw)
                        stk_counts[sid] = stk_counts.get(sid, 0) + 1
        if stk_counts and _table_exists(c, 'aps_nesting_stock_reservations'):
            for sid, q in stk_counts.items():
                srow = c.execute('SELECT stock_no, qty, status FROM aps_nesting_stock WHERE id=?', (sid,)).fetchone()
                if not srow or str(srow['status'] or 'available') != 'available':
                    conflicts.append('在库母料 #%d 已不可用' % sid)
                    continue
                other_q = c.execute(
                    'SELECT COALESCE(SUM(qty),0) FROM aps_nesting_stock_reservations WHERE stock_id=? AND job_id!=?',
                    (sid, job_id),
                ).fetchone()[0]
                avail_q = int(srow['qty'] or 0) - int(other_q or 0)
                if avail_q < q:
                    conflicts.append('在库母料 %s 仅剩 %d 根可用，当前需 %d 根' % (srow['stock_no'] or sid, max(0, avail_q), q))
                    continue
                c.execute(
                    'INSERT INTO aps_nesting_stock_reservations(job_id, stock_id, qty, created_at) VALUES (?,?,?,?)',
                    (job_id, sid, q, ts),
                )
                stk_reserved += q
        if conflicts:
            c.rollback()
            raise InventoryConflictError('库存预占冲突，请重新执行套料求解：' + '；'.join(conflicts[:5]), conflicts)
        return {'remnants_reserved': rem_reserved, 'stock_bars_reserved': stk_reserved}
    except InventoryConflictError:
        raise
    except Exception:
        if started_tx:
            try:
                c.rollback()
            except Exception:
                pass
        raise


def build_warehouse_picking_xlsx(job, result):
    """生成车间仓库可直接执行的双 Sheet Excel：Sheet1《母管领料汇总单》+ Sheet2《余料回库标签单》。"""
    wb = openpyxl.Workbook()
    fill_h = PatternFill('solid', fgColor='1E3A5F')
    font_h = Font(bold=True, color='FFFFFF')

    ws1 = wb.active
    ws1.title = '母管领料汇总单'
    ws1.append(['来源区域', '材料编码', '材料描述', '管径(NPS)', '壁厚', '炉批号', '单根长度(mm)', '领用根数', '合计长度(m)', '涉及母管编号'])
    for ci in range(1, 11):
        cell = ws1.cell(row=1, column=ci)
        cell.fill = fill_h
        cell.font = font_h
        cell.alignment = Alignment(horizontal='center')

    agg = {}
    src_map = {'remnant': '1-车间余料区', 'stock_pool': '2-在库不定尺区', 'new_stock': '3-标准新料补领区'}
    for grp in (result.get('groups') or []):
        d_val = grp.get('d', 0)
        mat = str(grp.get('mat') or '')
        mc = str(grp.get('material_code') or '')
        wt = str(grp.get('wall_thk') or '')
        for bn in (grp.get('bins') or []):
            s_lbl = src_map.get(bn.get('type'), bn.get('type') or '')
            heat = str(bn.get('heat_no') or '')
            slen = int(round(float(bn.get('stock_len_mm') or 0)))
            key = (s_lbl, mc, mat, format_nps_label(d_val), wt, heat, slen)
            rec = agg.setdefault(key, {'cnt': 0, 'ids': []})
            rec['cnt'] += 1
            rec['ids'].append(str(bn.get('bin_id') or ''))

    for key, rec in sorted(agg.items()):
        s_lbl, mc, mat, nps, wt, heat, slen = key
        ws1.append([_excel_safe(s_lbl), _excel_safe(mc), _excel_safe(mat), _excel_safe(nps), _excel_safe(wt), _excel_safe(heat), slen, rec['cnt'], round(slen * rec['cnt'] / 1000.0, 3), _excel_safe(', '.join(rec['ids'][:10]))])
    for i, w in enumerate([16, 18, 26, 12, 10, 14, 14, 10, 12, 28], 1):
        ws1.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w

    ws2 = wb.create_sheet('余料回库标签单')
    ws2.append(['建议余料编号', '材料编码', '材料描述', '管径(NPS)', '壁厚', '炉批号', '可回库余长(mm)', '来源母管号', '归属表面档位'])
    for ci in range(1, 10):
        cell = ws2.cell(row=1, column=ci)
        cell.fill = fill_h
        cell.font = font_h
        cell.alignment = Alignment(horizontal='center')

    jid_tail = str(job.get('id') or 'JOB')[-4:]
    for g_idx, grp in enumerate(result.get('groups') or [], 1):
        d_val = grp.get('d', 0)
        mat = str(grp.get('mat') or '')
        mc = str(grp.get('material_code') or '')
        wt = str(grp.get('wall_thk') or '')
        for b_idx, bn in enumerate(grp.get('bins') or [], 1):
            if bn.get('reusable') and float(bn.get('offcut_mm') or 0) > 0:
                rno = 'REM-%s-%d-%d' % (jid_tail, g_idx, b_idx)
                t_lbl = sc.SURFACE_TIER_LABELS.get(int(bn.get('surface_tier') or 3), 'T3-无表面处理/常规')
                ws2.append([
                    _excel_safe(rno), _excel_safe(mc), _excel_safe(mat), _excel_safe(format_nps_label(d_val)), _excel_safe(wt),
                    _excel_safe(str(bn.get('heat_no') or '')), int(round(float(bn.get('offcut_mm') or 0))),
                    _excel_safe(str(bn.get('bin_id') or '')), _excel_safe(t_lbl),
                ])
    for i, w in enumerate([16, 18, 26, 12, 10, 14, 16, 16, 22], 1):
        ws2.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _send_xlsx(handler, data, filename):
    encoded = urllib.parse.quote(filename)
    handler.send_response(200)
    handler.send_header('Content-Type', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    handler.send_header('Content-Disposition', "attachment; filename=\"nesting.xlsx\"; filename*=UTF-8''" + encoded)
    handler.send_header('Content-Length', str(len(data)))
    handler.send_header('Cache-Control', 'no-store')
    handler.end_headers()
    handler.wfile.write(data)


def _extract_upload_bytes(handler):
    """兼容 multipart/form-data 与 JSON base64 两种上传方式。"""
    ctype = (handler.headers.get('Content-Type') or '').lower()
    if 'multipart/form-data' in ctype:
        parsed = handler.parse_multipart()
        if parsed is None:
            return None, None, 'multipart 解析失败'
        fields, files = parsed
        if 'file' not in files:
            return None, None, '缺少 file 字段'
        fn, data = files['file']
        return fields, (fn, data), None
    body = handler.body_json()
    b64 = body.get('content_b64') or ''
    if not b64:
        return body, None, '缺少文件内容'
    if ',' in b64:
        b64 = b64.split(',', 1)[1]
    try:
        data = base64.b64decode(b64)
    except Exception:
        return body, None, 'Base64 解码失败'
    return body, (body.get('filename') or 'upload.xlsx', data), None


def _can_edit_nesting(handler, user):
    return bool(
        handler.user_can(user, 'cut_run')
        or handler.user_can(user, 'cut_import')
        or handler.user_can(user, 'plan_edit')
        or handler.user_can(user, 'users')
    )


def install_routes(app_mod):
    """将下料段套料工作台 API 路由挂载到主应用服务器（server/app.py）。"""
    if getattr(app_mod.Handler, "_nesting_studio_installed", False):
        return
    app_mod.Handler._nesting_studio_installed = True
    orig_init_db = app_mod.init_db
    orig_api_get = app_mod.Handler.api_get
    orig_api_post = app_mod.Handler.api_post

    def patched_init_db():
        orig_init_db()
        c = app_mod.db()
        try:
            init_nesting_db(c)
        finally:
            c.close()

    def _ensure_tables(c):
        init_nesting_db(c)

    def patched_api_get(self, p, q):
        if p.startswith('/api/nesting/'):
            if os.environ.get('APS_REQUIRE_AUTH_READ') == '1':
                c_auth = app_mod.db()
                try:
                    if not self.sess_user(c_auth):
                        return self.send_json({'ok': False, 'error': '请先登录后查看数据'}, 401)
                finally:
                    c_auth.close()
            if p in ('/api/nesting/export', '/api/nesting/export-picking'):
                c_auth = app_mod.db()
                try:
                    if not self.sess_user(c_auth):
                        return self.send_json({'ok': False, 'error': '请先登录后导出套料与领料清单'}, 401)
                finally:
                    c_auth.close()

        if p == '/api/nesting/template':
            return _send_xlsx(self, build_segments_template_xlsx(), '下料段套料导入模板.xlsx')

        if p == '/api/nesting/stock-template':
            return _send_xlsx(self, build_stock_template_xlsx(), '不定尺母料导入模板.xlsx')

        if p == '/api/nesting/template-cut-segments':
            return _send_xlsx(self, build_cut_segments_template_xlsx(), '1、下料段模板.xlsx')

        if p == '/api/nesting/template-raw-materials':
            return _send_xlsx(self, build_raw_materials_template_xlsx(), '2、原材料模板.xlsx')

        if p == '/api/nesting/projects':
            c = app_mod.db()
            try:
                _ensure_tables(c)
                return self.send_json({'ok': True, 'projects': list_projects_for_nesting(c)})
            finally:
                c.close()

        if p == '/api/nesting/surface-rules':
            c = app_mod.db()
            try:
                _ensure_tables(c)
                return self.send_json({
                    'ok': True,
                    'rules': sc.get_surface_priority_rules(c),
                    'tier_labels': sc.SURFACE_TIER_LABELS,
                })
            finally:
                c.close()

        if p == '/api/nesting/devices':
            c = app_mod.db()
            try:
                _ensure_tables(c)
                return self.send_json({'ok': True, 'devices': list_devices(c)})
            finally:
                c.close()

        if p == '/api/nesting/jobs':
            c = app_mod.db()
            try:
                _ensure_tables(c)
                cur = c.execute(
                    '''SELECT id, name, batch, project_no, workshop, device_mode, device_code,
                              fallback_lengths, use_remnants, status, summary_json,
                              created_by, created_at, updated_at
                       FROM aps_nesting_jobs ORDER BY updated_at DESC, created_at DESC LIMIT 100'''
                )
                jobs = []
                for r in cur.fetchall():
                    d = _row_to_dict(cur, r)
                    try:
                        d['summary'] = json.loads(d.get('summary_json') or '{}')
                    except Exception:
                        d['summary'] = {}
                    d['fallback_lengths_list'] = parse_fallback_lengths(d.get('fallback_lengths'))
                    seg_cnt = c.execute(
                        'SELECT COALESCE(SUM(qty),0) FROM aps_nesting_segments WHERE job_id=?', (d['id'],)
                    ).fetchone()[0]
                    stk_cnt = c.execute(
                        'SELECT COALESCE(SUM(qty),0) FROM aps_nesting_stock WHERE job_id=?', (d['id'],)
                    ).fetchone()[0]
                    d['segment_count'] = int(seg_cnt or 0)
                    d['stock_count'] = int(stk_cnt or 0)
                    jobs.append(d)
                # 同步查车间全局可用余料数量
                rem_cnt = c.execute("SELECT COUNT(*) FROM remnants WHERE remnant_len > 0 AND COALESCE(status,'available')='available'").fetchone()[0]
                return self.send_json({'ok': True, 'jobs': jobs, 'workshop_remnant_count': int(rem_cnt or 0)})
            finally:
                c.close()

        if p == '/api/nesting/job':
            job_id = (q.get('id') or [''])[0].strip()
            if not job_id:
                return self.send_json({'ok': False, 'error': '缺少任务 id'}, 400)
            c = app_mod.db()
            try:
                _ensure_tables(c)
                cur = c.execute('SELECT * FROM aps_nesting_jobs WHERE id=?', (job_id,))
                job = _row_to_dict(cur, cur.fetchone())
                if not job:
                    return self.send_json({'ok': False, 'error': '套料任务不存在'}, 404)
                try:
                    job['summary'] = json.loads(job.get('summary_json') or '{}')
                except Exception:
                    job['summary'] = {}
                try:
                    job['result'] = json.loads(job.get('result_json') or '{}')
                except Exception:
                    job['result'] = {}
                job['fallback_lengths_list'] = parse_fallback_lengths(job.get('fallback_lengths'))

                cur_s = c.execute('SELECT * FROM aps_nesting_segments WHERE job_id=? ORDER BY id ASC', (job_id,))
                segments = [_row_to_dict(cur_s, r) for r in cur_s.fetchall()]

                cur_k = c.execute(
                    'SELECT * FROM aps_nesting_stock WHERE job_id=? OR job_id="" ORDER BY job_id DESC, id ASC',
                    (job_id,),
                )
                stock = [_row_to_dict(cur_k, r) for r in cur_k.fetchall()]

                # 查询车间余料库（优先取 remnants 自身物理规格，仅显示可用或本任务预占余料）
                cur_r = c.execute(
                    '''SELECT r.id, r.batch, r.rkey, r.remnant_len, r.remnant_no,
                              COALESCE(NULLIF(r.d, 0), dr.d, 0) AS d,
                              COALESCE(NULLIF(r.material, ''), dr.material, '') AS material,
                              COALESCE(r.material_code, '') AS material_code,
                              COALESCE(r.wall_thk, '') AS wall_thk,
                              COALESCE(r.status, 'available') AS status,
                              COALESCE(r.reserved_by_job, '') AS reserved_by_job
                       FROM remnants r
                       LEFT JOIN detail_rows dr ON dr.batch = r.batch
                         AND (dr.device || '|' || dr.raw_no || '|' || dr.cut_no) = r.rkey
                       WHERE r.remnant_len > 0
                         AND (COALESCE(r.status, 'available') = 'available' OR r.reserved_by_job = ?)
                       ORDER BY r.remnant_len DESC LIMIT 200''',
                    (job_id,),
                )
                remnants = [_row_to_dict(cur_r, r) for r in cur_r.fetchall()]
                return self.send_json({
                    'ok': True, 'job': job, 'segments': segments,
                    'stock': stock, 'remnants': remnants,
                })
            finally:
                c.close()

        if p == '/api/nesting/export':
            job_id = (q.get('job_id') or q.get('id') or [''])[0].strip()
            if not job_id:
                return self.send_json({'ok': False, 'error': '缺少 job_id'}, 400)
            c = app_mod.db()
            try:
                _ensure_tables(c)
                cur = c.execute('SELECT * FROM aps_nesting_jobs WHERE id=?', (job_id,))
                job = _row_to_dict(cur, cur.fetchone())
                if not job:
                    return self.send_json({'ok': False, 'error': '套料任务不存在'}, 404)
                res = json.loads(job.get('result_json') or '{}')
                if not res.get('groups'):
                    return self.send_json({'ok': False, 'error': '该任务尚未执行套料求解，无法导出'}, 400)
                data = build_cutting_plan_xlsx(job, res)
                fname = '套料清单_%s.xlsx' % re.sub(r'[^A-Za-z0-9_\-\u4e00-\u9fa5]', '_', job_id)
                return _send_xlsx(self, data, fname)
            finally:
                c.close()

        if p == '/api/nesting/export-picking':
            job_id = (q.get('job_id') or q.get('id') or [''])[0].strip()
            if not job_id:
                return self.send_json({'ok': False, 'error': '缺少 job_id'}, 400)
            c = app_mod.db()
            try:
                _ensure_tables(c)
                cur = c.execute('SELECT * FROM aps_nesting_jobs WHERE id=?', (job_id,))
                job = _row_to_dict(cur, cur.fetchone())
                if not job:
                    return self.send_json({'ok': False, 'error': '套料任务不存在'}, 404)
                res = json.loads(job.get('result_json') or '{}')
                if not res.get('groups'):
                    return self.send_json({'ok': False, 'error': '该任务尚未执行套料求解，无法导出领料单'}, 400)
                data = build_warehouse_picking_xlsx(job, res)
                fname = '领料汇总与余料回库单_%s.xlsx' % re.sub(r'[^A-Za-z0-9_\-\u4e00-\u9fa5]', '_', job_id)
                return _send_xlsx(self, data, fname)
            finally:
                c.close()

        return orig_api_get(self, p, q)

    def patched_api_post(self, p):
        # 跨模块保护 1：删除批次前拦截已被套料任务预占的余料，防止删旧批抽空新任务库存
        if p == '/api/batches/archive':
            raw_b = self.body_json()
            if (raw_b.get('action') or 'archive').strip().lower() == 'delete':
                bid = app_mod._safe_batch(raw_b.get('batch') or raw_b.get('id'))
                c_chk = app_mod.db()
                try:
                    _ensure_tables(c_chk)
                    if _table_exists(c_chk, 'remnants'):
                        res_rows = c_chk.execute(
                            "SELECT DISTINCT reserved_by_job FROM remnants WHERE batch=? AND COALESCE(status,'')='reserved' AND COALESCE(reserved_by_job,'')!=''",
                            (bid,),
                        ).fetchall()
                        if res_rows:
                            jlist = ', '.join(str(r[0]) for r in res_rows[:5])
                            return self.send_json({
                                'ok': False,
                                'error': '批次「%s」产出的余料正被套料任务（%s）预占，请先释放对应任务的库存占用后再删除批次' % (bid, jlist),
                            }, 409)
                finally:
                    c_chk.close()
            # 缓存已解析的 JSON 体供 orig_api_post 复用
            self._cached_body_json = raw_b
            return orig_api_post(self, p)

        # 跨模块保护 2：车间 /api/remnants 报工入库后自动回填 d 与 material，打通与套料工作台的余料互通
        if p == '/api/remnants':
            raw_b = self.body_json()
            self._cached_body_json = raw_b
            ret = orig_api_post(self, p)
            try:
                batch = app_mod._safe_batch(raw_b.get('batch') or '')
                rk_val = str(raw_b.get('key') or '').strip()
                if batch and rk_val:
                    c_bf = app_mod.db()
                    try:
                        _ensure_tables(c_bf)
                        dr = c_bf.execute(
                            "SELECT d, material FROM detail_rows WHERE batch=? AND (device || '|' || raw_no || '|' || cut_no)=? LIMIT 1",
                            (batch, rk_val),
                        ).fetchone()
                        if not dr and '|' in rk_val:
                            pts = rk_val.split('|')
                            if len(pts) >= 2:
                                dr = c_bf.execute(
                                    'SELECT d, material FROM detail_rows WHERE batch=? AND device=? AND CAST(raw_no AS TEXT)=? LIMIT 1',
                                    (batch, pts[0], pts[1]),
                                ).fetchone()
                        if dr:
                            c_bf.execute(
                                "UPDATE remnants SET d=COALESCE(NULLIF(d,0), ?), material=COALESCE(NULLIF(material,''), ?) WHERE batch=? AND rkey=?",
                                (float(dr['d'] or 0), str(dr['material'] or ''), batch, rk_val),
                            )
                            c_bf.commit()
                    finally:
                        c_bf.close()
            except Exception as ex:
                _LOG.warning('backfill shop-floor remnant metadata failed: %s', ex)
            return ret

        if not p.startswith('/api/nesting/') or p == '/api/nesting/optimize':
            return orig_api_post(self, p)

        c = app_mod.db()
        try:
            _ensure_tables(c)
            user = self.sess_user(c)
            if not _can_edit_nesting(self, user):
                return self.send_json({'ok': False, 'error': '无下料套料操作权限，请联系管理员开通'}, 403)
            who = user['name'] if user else self.who()

            # 1) 保存/新增下料设备工艺参数
            if p == '/api/nesting/devices/save':
                b = self.body_json()
                code = str(b.get('code') or '').strip().upper()
                name = str(b.get('name') or '').strip()
                if not code or not _CODE_RE.match(code):
                    return self.send_json({'ok': False, 'error': '设备代码需为 2-40 位字母/数字/下划线/短横线'}, 400)
                if not name or len(name) > 40:
                    return self.send_json({'ok': False, 'error': '设备名称必填且不超过 40 字'}, 400)
                d_min = _safe_float(b.get('d_min'), 0.5, 0.25, 100.0)
                d_max = _safe_float(b.get('d_max'), 60.0, d_min, 120.0)
                kerf = _safe_float(b.get('kerf_mm'), 3.0, 0.0, 30.0)
                trim_h = _safe_float(b.get('trim_head_mm'), 0.0, 0.0, 500.0)
                trim_t = _safe_float(b.get('trim_tail_mm'), 0.0, 0.0, 500.0)
                min_r = _safe_float(b.get('min_reusable_mm'), 500.0, 50.0, 5000.0)
                mix_p = _safe_int(b.get('tray_mix_penalty'), 500, 0, 5000)
                def_lens = json.dumps(parse_fallback_lengths(b.get('default_stock_lengths')))
                enabled = 1 if int(b.get('enabled', 1)) else 0
                workshop = str(b.get('workshop') or 'ws_carbon').strip()
                note = str(b.get('note') or '').strip()[:200]
                machine_cnt = _safe_int(b.get('machine_count'), 1, 1, 20)
                din_per_h = _safe_float(b.get('din_per_hour'), 15.0, 1.0, 500.0)
                setup_m = _safe_float(b.get('setup_min'), 8.0, 0.0, 120.0)
                ts = _now_str()
                c.execute(
                    '''INSERT INTO aps_cutting_device_profiles
                       (code, name, workshop, d_min, d_max, kerf_mm, trim_head_mm, trim_tail_mm,
                        min_reusable_mm, tray_mix_penalty, default_stock_lengths, enabled, note,
                        machine_count, din_per_hour, setup_min, updated_by, updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(code) DO UPDATE SET
                        name=excluded.name, workshop=excluded.workshop,
                        d_min=excluded.d_min, d_max=excluded.d_max,
                        kerf_mm=excluded.kerf_mm, trim_head_mm=excluded.trim_head_mm,
                        trim_tail_mm=excluded.trim_tail_mm, min_reusable_mm=excluded.min_reusable_mm,
                        tray_mix_penalty=excluded.tray_mix_penalty,
                        default_stock_lengths=excluded.default_stock_lengths,
                        enabled=excluded.enabled, note=excluded.note,
                        machine_count=excluded.machine_count,
                        din_per_hour=excluded.din_per_hour,
                        setup_min=excluded.setup_min,
                        updated_by=excluded.updated_by, updated_at=excluded.updated_at''',
                    (code, name, workshop, d_min, d_max, kerf, trim_h, trim_t, min_r, mix_p, def_lens,
                     enabled, note, machine_cnt, din_per_h, setup_m, who, ts),
                )
                c.commit()
                return self.send_json({'ok': True, 'devices': list_devices(c)})

            if p == '/api/nesting/devices/delete':
                b = self.body_json()
                code = str(b.get('code') or '').strip().upper()
                c.execute('DELETE FROM aps_cutting_device_profiles WHERE code=?', (code,))
                c.commit()
                return self.send_json({'ok': True, 'devices': list_devices(c)})

            if p == '/api/nesting/surface-rules':
                b = self.body_json()
                saved = sc.save_surface_priority_rules(c, b, who)
                return self.send_json({'ok': True, 'rules': saved, 'tier_labels': sc.SURFACE_TIER_LABELS})

            if p == '/api/nesting/enrich':
                b = self.body_json()
                jid = str(b.get('job_id') or '').strip()
                pno = b.get('project_no')
                info = enrich_job_segments(c, jid, project_no=pno)
                if not info.get('ok'):
                    return self.send_json(info, 404)
                cur_s = c.execute('SELECT * FROM aps_nesting_segments WHERE job_id=? ORDER BY id ASC', (jid,))
                info['segments'] = [_row_to_dict(cur_s, r) for r in cur_s.fetchall()]
                return self.send_json(info)

            # 2) 新建/删除套料任务
            if p == '/api/nesting/jobs/create':
                b = self.body_json()
                name = str(b.get('name') or '').strip() or ('套料任务-' + time.strftime('%m%d-%H%M'))
                jid = 'NEST-' + time.strftime('%Y%m%d-%H%M%S')
                if c.execute('SELECT 1 FROM aps_nesting_jobs WHERE id=?', (jid,)).fetchone():
                    jid = jid + '-' + str(int(time.time() * 1000) % 1000)
                batch = str(b.get('batch') or '').strip()
                project_no = str(b.get('project_no') or '').strip()
                workshop = str(b.get('workshop') or 'ws_carbon').strip()
                device_mode = 'manual' if b.get('device_mode') == 'manual' else 'auto'
                device_code = str(b.get('device_code') or '').strip().upper()
                fallbacks = json.dumps(parse_fallback_lengths(b.get('fallback_lengths')))
                use_rem = 1 if int(b.get('use_remnants', 1)) else 0
                ts = _now_str()
                c.execute(
                    '''INSERT INTO aps_nesting_jobs
                       (id, name, batch, project_no, workshop, device_mode, device_code, fallback_lengths,
                        use_remnants, status, summary_json, result_json, created_by, created_at, updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (jid, name[:80], batch, project_no, workshop, device_mode, device_code, fallbacks,
                     use_rem, 'draft', '{}', '{}', who, ts, ts),
                )
                c.commit()
                return self.send_json({'ok': True, 'id': jid, 'name': name[:80]})

            if p == '/api/nesting/jobs/delete':
                b = self.body_json()
                jid = str(b.get('id') or '').strip()
                _release_job_inventory(c, jid)
                c.execute('DELETE FROM aps_nesting_segments WHERE job_id=?', (jid,))
                c.execute('DELETE FROM aps_nesting_stock WHERE job_id=?', (jid,))
                c.execute('DELETE FROM aps_nesting_jobs WHERE id=?', (jid,))
                c.commit()
                return self.send_json({'ok': True})

            # 3) 导入通用 2A 下料段 Excel
            if p == '/api/nesting/segments/import':
                fields, fobj, err = _extract_upload_bytes(self)
                if err:
                    return self.send_json({'ok': False, 'error': err}, 400)
                jid = str((fields or {}).get('job_id') or '').strip()
                replace = str((fields or {}).get('replace') or '1') != '0'
                if not jid or not c.execute('SELECT 1 FROM aps_nesting_jobs WHERE id=?', (jid,)).fetchone():
                    return self.send_json({'ok': False, 'error': '请先选择或新建套料任务'}, 400)
                _, data = fobj
                try:
                    rows, warnings = parse_segments_excel(data)
                except ValueError as ve:
                    return self.send_json({'ok': False, 'error': str(ve)}, 400)
                except Exception as ex:
                    return self.send_json({'ok': False, 'error': 'Excel 解析失败: ' + str(ex)}, 400)
                if not rows:
                    return self.send_json({'ok': False, 'error': '未解析到有效下料段数据'}, 400)
                if replace:
                    c.execute('DELETE FROM aps_nesting_segments WHERE job_id=?', (jid,))
                rules = sc.get_surface_priority_rules(c)
                c.executemany(
                    '''INSERT INTO aps_nesting_segments
                       (job_id, drawing_no, material, nps_raw, d, wall_thk, len_mm, qty, bevel_code, tray, note,
                        material_code, spool_no, spool_type, block_no, in_surface, manual_in_surface, surface_tier, match_status)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    [(jid, r['drawing_no'], r['material'], r['nps_raw'], r['d'], r['wall_thk'],
                      r['len_mm'], r['qty'], r['bevel_code'], r['tray'], r['note'],
                      r.get('material_code', ''), r.get('spool_no', ''), r.get('spool_type', ''),
                      r.get('block_no', ''), r.get('in_surface', ''), r.get('in_surface', ''),
                      sc.classify_surface_tier(r.get('in_surface', ''), rules, spool_type=r.get('spool_type', ''))[0],
                      'manual_surface' if (r.get('in_surface') or r.get('spool_type')) else 'pending') for r in rows],
                )
                c.execute('UPDATE aps_nesting_jobs SET updated_at=?, status=? WHERE id=?', (_now_str(), 'draft', jid))
                c.commit()
                job_row = c.execute('SELECT project_no FROM aps_nesting_jobs WHERE id=?', (jid,)).fetchone()
                enr = None
                if job_row and str(job_row[0] or '').strip():
                    enr = enrich_job_segments(c, jid, project_no=str(job_row[0]).strip())
                dup_spools = []
                sp_list = sorted({str(r.get('spool_no') or '').strip() for r in rows if str(r.get('spool_no') or '').strip()})
                if sp_list:
                    ph = ','.join(['?'] * len(sp_list))
                    existing_sp = c.execute(
                        '''SELECT DISTINCT s.spool_no, s.job_id, j.name
                           FROM aps_nesting_segments s
                           JOIN aps_nesting_jobs j ON j.id = s.job_id
                           WHERE s.job_id != ? AND s.spool_no IN (%s)
                             AND COALESCE(j.status, '') IN ('solved', 'scheduled')''' % ph,
                        [jid] + sp_list,
                    ).fetchall()
                    for er in existing_sp:
                        dup_spools.append({'spool_no': er[0], 'job_id': er[1], 'job_name': er[2] or er[1]})
                if dup_spools:
                    warnings.insert(0, '检测到 %d 个管段号已在其他已排产任务中出现（如 %s），请核对避免重复下料' % (
                        len(dup_spools), ', '.join(x['spool_no'] for x in dup_spools[:5]),
                    ))
                return self.send_json({
                    'ok': True, 'imported': len(rows), 'warnings': warnings[:20],
                    'enrichment': enr, 'duplicate_spools': dup_spools[:50],
                })

            # 4) 单条增/改/删下料段
            if p == '/api/nesting/segments/save':
                b = self.body_json()
                action = b.get('action') or 'upsert'
                jid = str(b.get('job_id') or '').strip()
                if action == 'delete':
                    sid = _safe_int(b.get('id'), 0, 0, 10**9)
                    c.execute('DELETE FROM aps_nesting_segments WHERE id=? AND job_id=?', (sid, jid))
                    c.commit()
                    return self.send_json({'ok': True})
                if not jid or not c.execute('SELECT 1 FROM aps_nesting_jobs WHERE id=?', (jid,)).fetchone():
                    return self.send_json({'ok': False, 'error': '任务不存在'}, 404)
                drawing_no = str(b.get('drawing_no') or '').strip()
                if not drawing_no:
                    return self.send_json({'ok': False, 'error': '图号/管段号必填'}, 400)
                material = str(b.get('material') or 'CS').strip()
                nps_raw = str(b.get('nps_raw') or '').strip()
                d_val = parse_nps_value(nps_raw) or _safe_float(b.get('d'), 0.0, 0.0, 100.0)
                if not d_val or d_val <= 0:
                    return self.send_json({'ok': False, 'error': '管径(NPS)无效'}, 400)
                len_mm = _safe_float(b.get('len_mm'), 0.0, 1.0, 50000.0)
                qty = _safe_int(b.get('qty'), 1, 1, 500)
                bevel_code = norm_bevel_code(b.get('bevel_code'))
                tray = str(b.get('tray') or (drawing_no[:4] if len(drawing_no) >= 4 else '')).strip()
                wall_thk = str(b.get('wall_thk') or '').strip()
                spool_type = str(b.get('spool_type') or '').strip()
                in_surface = str(b.get('in_surface') or '').strip()
                rules = sc.get_surface_priority_rules(c)
                stier = sc.classify_surface_tier(in_surface, rules, spool_type=spool_type)[0]
                note = str(b.get('note') or '').strip()[:200]
                sid = _safe_int(b.get('id'), 0, 0, 10**9)
                if sid > 0:
                    c.execute(
                        '''UPDATE aps_nesting_segments SET
                           drawing_no=?, material=?, nps_raw=?, d=?, wall_thk=?,
                           len_mm=?, qty=?, bevel_code=?, tray=?, spool_type=?,
                           in_surface=?, surface_tier=?, note=?
                           WHERE id=? AND job_id=?''',
                        (drawing_no, material, nps_raw or format_nps_label(d_val), d_val, wall_thk,
                         len_mm, qty, bevel_code, tray, spool_type, in_surface, stier, note, sid, jid),
                    )
                else:
                    c.execute(
                        '''INSERT INTO aps_nesting_segments
                           (job_id, drawing_no, material, nps_raw, d, wall_thk, len_mm, qty, bevel_code, tray,
                            spool_type, in_surface, manual_in_surface, surface_tier, match_status, note)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                        (jid, drawing_no, material, nps_raw or format_nps_label(d_val), d_val, wall_thk,
                         len_mm, qty, bevel_code, tray, spool_type, in_surface, in_surface, stier,
                         'manual_surface' if (in_surface or spool_type) else 'pending', note),
                    )
                c.execute('UPDATE aps_nesting_jobs SET updated_at=? WHERE id=?', (_now_str(), jid))
                c.commit()
                return self.send_json({'ok': True})

            # 5) 导入不定尺母料池 Excel
            if p == '/api/nesting/stock/import':
                fields, fobj, err = _extract_upload_bytes(self)
                if err:
                    return self.send_json({'ok': False, 'error': err}, 400)
                jid = str((fields or {}).get('job_id') or '').strip()
                replace = str((fields or {}).get('replace') or '0') == '1'
                _, data = fobj
                try:
                    rows, warnings = parse_stock_excel(data)
                except ValueError as ve:
                    return self.send_json({'ok': False, 'error': str(ve)}, 400)
                except Exception as ex:
                    return self.send_json({'ok': False, 'error': 'Excel 解析失败: ' + str(ex)}, 400)
                if not rows:
                    return self.send_json({'ok': False, 'error': '未解析到有效母料数据'}, 400)
                if replace:
                    c.execute('DELETE FROM aps_nesting_stock WHERE job_id=?', (jid,))
                c.executemany(
                    '''INSERT INTO aps_nesting_stock
                       (job_id, stock_no, material, nps_raw, d, wall_thk, len_mm, qty, heat_no, source_type, status, note, material_code, priority)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    [(jid, r['stock_no'], r['material'], r['nps_raw'], r['d'], r.get('wall_thk', ''), r['len_mm'],
                      r['qty'], r['heat_no'], 'stock_pool', 'available', r['note'],
                      r.get('material_code', ''), int(r.get('priority') or 0)) for r in rows],
                )
                c.commit()
                return self.send_json({'ok': True, 'imported': len(rows), 'warnings': warnings[:20]})

            # 6) 单条增/改/删不定尺母料
            if p == '/api/nesting/stock/save':
                b = self.body_json()
                action = b.get('action') or 'upsert'
                jid = str(b.get('job_id') or '').strip()
                if action == 'delete':
                    sid = _safe_int(b.get('id'), 0, 0, 10**9)
                    c.execute('DELETE FROM aps_nesting_stock WHERE id=?', (sid,))
                    c.commit()
                    return self.send_json({'ok': True})
                stock_no = str(b.get('stock_no') or ('STK-' + str(int(time.time()) % 10000))).strip()
                material = str(b.get('material') or 'CS').strip()
                nps_raw = str(b.get('nps_raw') or '').strip()
                d_val = parse_nps_value(nps_raw) or _safe_float(b.get('d'), 0.0, 0.0, 100.0)
                if not d_val or d_val <= 0:
                    return self.send_json({'ok': False, 'error': '管径(NPS)无效'}, 400)
                len_mm = _safe_float(b.get('len_mm'), 0.0, 100.0, 30000.0)
                qty = _safe_int(b.get('qty'), 1, 1, 500)
                heat_no = str(b.get('heat_no') or '').strip()
                note = str(b.get('note') or '').strip()[:200]
                sid = _safe_int(b.get('id'), 0, 0, 10**9)
                if sid > 0:
                    c.execute(
                        '''UPDATE aps_nesting_stock SET
                           stock_no=?, material=?, nps_raw=?, d=?, len_mm=?, qty=?, heat_no=?, note=?
                           WHERE id=?''',
                        (stock_no, material, nps_raw or format_nps_label(d_val), d_val, len_mm, qty, heat_no, note, sid),
                    )
                else:
                    c.execute(
                        '''INSERT INTO aps_nesting_stock
                           (job_id, stock_no, material, nps_raw, d, len_mm, qty, heat_no, source_type, status, note)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?)''',
                        (jid, stock_no, material, nps_raw or format_nps_label(d_val), d_val, len_mm,
                         qty, heat_no, 'stock_pool', 'available', note),
                    )
                c.commit()
                return self.send_json({'ok': True})

            def _run_solve_for_job(jid, b):
                cur = c.execute('SELECT * FROM aps_nesting_jobs WHERE id=?', (jid,))
                job = _row_to_dict(cur, cur.fetchone())
                if not job:
                    return 404, {'ok': False, 'error': '套料任务不存在'}, None, None, None

                pno = str(b.get('project_no') if b.get('project_no') is not None else (job.get('project_no') or '')).strip()
                enr = None
                if pno or b.get('auto_enrich'):
                    enr = enrich_job_segments(c, jid, project_no=pno)
                    cur = c.execute('SELECT * FROM aps_nesting_jobs WHERE id=?', (jid,))
                    job = _row_to_dict(cur, cur.fetchone())

                surf_rules = sc.get_surface_priority_rules(c)
                allow_cross_tier = bool(
                    b.get('allow_cross_tier_mix')
                    if b.get('allow_cross_tier_mix') is not None
                    else surf_rules.get('allow_cross_tier_mix', False)
                )

                device_mode = b.get('device_mode') or job.get('device_mode') or 'auto'
                device_code = str(b.get('device_code') if b.get('device_code') is not None else (job.get('device_code') or '')).strip().upper()
                fallbacks = parse_fallback_lengths(
                    b.get('fallback_lengths') if b.get('fallback_lengths') is not None else job.get('fallback_lengths')
                )
                use_rem = 1 if int(b.get('use_remnants', job.get('use_remnants', 1))) else 0
                time_limit = _safe_float(b.get('time_limit_sec'), 3.0, 0.5, 15.0)

                cur_s = c.execute('SELECT * FROM aps_nesting_segments WHERE job_id=? ORDER BY id ASC', (jid,))
                raw_segs = [_row_to_dict(cur_s, r) for r in cur_s.fetchall()]
                if not raw_segs:
                    return 400, {'ok': False, 'error': '当前任务无下料段明细，请先导入或录入下料段'}, None, None, None

                segs_expanded = []
                tier_counts = {'T1': 0, 'T2': 0, 'T3': 0}
                for s in raw_segs:
                    q_cnt = max(1, int(s.get('qty') or 1))
                    stier = int(s.get('surface_tier') or sc.classify_surface_tier(s.get('in_surface', ''), surf_rules, spool_type=s.get('spool_type', ''))[0])
                    if stier not in (1, 2, 3):
                        stier = 3
                    raw_tr = str(s.get('tray') or 'DEFAULT').strip() or 'DEFAULT'
                    sched_tr = '%s::T%d' % (raw_tr, stier)
                    tier_counts['T%d' % stier] += q_cnt
                    for qi in range(1, q_cnt + 1):
                        seg_id = s['drawing_no'] if q_cnt == 1 else ('%s#%d' % (s['drawing_no'], qi))
                        segs_expanded.append({
                            'id': seg_id,
                            'len_mm': float(s['len_mm']),
                            'd': float(s['d']),
                            'mat': str(s['material'] or ''),
                            'tray': raw_tr,
                            'raw_tray': raw_tr,
                            'sched_tray': sched_tr,
                            'h': str(s['bevel_code'] or 'PE-PE'),
                            'wall_thk': str(s.get('wall_thk') or ''),
                            'spool_no': str(s.get('spool_no') or ''),
                            'spool_type': str(s.get('spool_type') or ''),
                            'material_code': str(s.get('material_code') or ''),
                            'in_surface': str(s.get('in_surface') or ''),
                            'surface_tier': stier,
                            'install_req_date': str(s.get('install_req_date') or ''),
                            'note': str(s.get('note') or ''),
                        })

                other_res = {}
                if _table_exists(c, 'aps_nesting_stock_reservations'):
                    for rr in c.execute(
                        'SELECT stock_id, SUM(qty) FROM aps_nesting_stock_reservations WHERE job_id != ? GROUP BY stock_id',
                        (jid,),
                    ).fetchall():
                        other_res[int(rr[0])] = int(rr[1] or 0)

                cur_k = c.execute(
                    """SELECT * FROM aps_nesting_stock
                       WHERE (job_id=? OR job_id='') AND status='available'
                       ORDER BY CASE WHEN COALESCE(priority, 0) > 0 THEN 0 ELSE 1 END,
                                COALESCE(priority, 0) ASC, id ASC""",
                    (jid,),
                )
                stock_items = []
                for r in cur_k.fetchall():
                    rd = _row_to_dict(cur_k, r)
                    avail_q = max(0, int(rd['qty'] or 1) - other_res.get(int(rd['id']), 0))
                    if avail_q <= 0:
                        continue
                    stock_items.append({
                        'id': rd['stock_no'],
                        'source_stock_id': str(rd['id']),
                        'len_mm': float(rd['len_mm']),
                        'd': float(rd['d']),
                        'mat': str(rd['material'] or ''),
                        'material_code': str(rd.get('material_code') or ''),
                        'wall_thk': str(rd.get('wall_thk') or ''),
                        'qty': avail_q,
                        'priority': int(rd.get('priority') or 0),
                        'heat_no': str(rd.get('heat_no') or ''),
                    })

                remnants_list = []
                if use_rem and _table_exists(c, 'remnants'):
                    cur_r = c.execute(
                        '''SELECT r.remnant_no, r.rkey, r.remnant_len,
                                  COALESCE(NULLIF(r.d, 0), dr.d, 0) AS d,
                                  COALESCE(NULLIF(r.material, ''), dr.material, '') AS material,
                                  COALESCE(r.material_code, '') AS material_code,
                                  COALESCE(r.wall_thk, '') AS wall_thk,
                                  COALESCE(r.heat_no, '') AS heat_no
                           FROM remnants r
                           LEFT JOIN detail_rows dr ON dr.batch = r.batch
                             AND (dr.device || '|' || dr.raw_no || '|' || dr.cut_no) = r.rkey
                           WHERE r.remnant_len > 0
                             AND (COALESCE(r.status, 'available') = 'available' OR r.reserved_by_job = ?)''',
                        (jid,),
                    )
                    for r in cur_r.fetchall():
                        rd = _row_to_dict(cur_r, r)
                        if float(rd['d'] or 0) > 0:
                            rid = rd['remnant_no'] or rd['rkey']
                            remnants_list.append({
                                'id': rid,
                                'source_remnant_id': rid,
                                'len_mm': float(rd['remnant_len']),
                                'd': float(rd['d']),
                                'mat': str(rd['material'] or ''),
                                'material_code': str(rd.get('material_code') or ''),
                                'wall_thk': str(rd.get('wall_thk') or ''),
                                'heat_no': str(rd.get('heat_no') or ''),
                            })

                devices = list_devices(c, workshop=(job.get('workshop') or 'ws_carbon'))

                def _dev_resolver(d_val, mat):
                    dv = match_device_for_d(devices, d_val, device_mode=device_mode, device_code=device_code)
                    return {
                        'device_code': dv['code'],
                        'device_name': dv['name'],
                        'kerf_mm': float(dv['kerf_mm']),
                        'trim_head_mm': float(dv['trim_head_mm']),
                        'trim_tail_mm': float(dv['trim_tail_mm']),
                        'min_reusable_mm': float(dv['min_reusable_mm']),
                        'tray_mix_penalty': int(dv['tray_mix_penalty']),
                        'fallback_lengths_mm': fallbacks or dv.get('default_stock_lengths_list') or [6000, 12000],
                    }

                max_gap_days = int(
                    b.get('max_mix_date_gap_days')
                    if b.get('max_mix_date_gap_days') is not None
                    else surf_rules.get('due_window_days', 7)
                )
                isolate_ov = bool(b.get('isolate_oversize', False))
                res = rn.optimize_batch(
                    segs_expanded,
                    remnants_all=remnants_list,
                    stock_items_all=stock_items,
                    fallback_lengths_mm=fallbacks,
                    time_limit_sec=time_limit,
                    device_resolver=_dev_resolver,
                    allow_cross_tier_mix=allow_cross_tier,
                    max_mix_date_gap_days=max_gap_days,
                    isolate_oversize=isolate_ov,
                )

                summary = {
                    'ok': res.get('ok', False),
                    'project_no': pno,
                    'allow_cross_tier_mix': allow_cross_tier,
                    'group_count': res.get('group_count', 0),
                    'total_demand_mm': res.get('total_demand_mm', 0),
                    'total_consumed_mm': res.get('total_consumed_mm', 0),
                    'overall_utilization_pct': res.get('overall_utilization_pct', 0),
                    'used_remnants': res.get('used_remnants', 0),
                    'stock_pool_used': res.get('stock_pool_used', 0),
                    'new_stock_used': res.get('new_stock_used', 0),
                    'new_reusable_count': res.get('new_reusable_count', 0),
                    'new_reusable_mm': res.get('new_reusable_mm', 0),
                    'new_steel_saving_pct': res.get('new_steel_saving_pct', 0),
                    'mixed_tray_bins': res.get('mixed_tray_bins', 0),
                    'tier_counts': tier_counts,
                    'unmatched_count': enr['unmatched_count'] if enr else 0,
                    'missing_demand_count': len(enr['missing_demand_trays']) if enr else 0,
                }
                status_val = 'solved' if res.get('ok') else 'infeasible'
                c.execute(
                    '''UPDATE aps_nesting_jobs SET
                       project_no=?, device_mode=?, device_code=?, fallback_lengths=?, use_remnants=?,
                       status=?, summary_json=?, result_json=?, updated_at=?
                       WHERE id=?''',
                    (pno, device_mode, device_code, json.dumps(fallbacks), use_rem,
                     status_val, json.dumps(summary, ensure_ascii=False),
                     json.dumps(res, ensure_ascii=False), _now_str(), jid),
                )
                c.commit()
                job['project_no'] = pno
                return 200, {'ok': True, 'summary': summary, 'result': res, 'enrichment': enr}, job, res, segs_expanded

            # 7) 执行 1D-CSP 联合套料求解
            if p == '/api/nesting/solve':
                b = self.body_json()
                jid = str(b.get('job_id') or '').strip()
                code, payload, _, _, _ = _run_solve_for_job(jid, b)
                return self.send_json(payload, code)

            # 7b) 一键套料 + 项目需求优先级直通 + 四阶段下料排程闭环
            if p == '/api/nesting/solve-and-schedule':
                b = self.body_json()
                jid = str(b.get('job_id') or '').strip()
                batch = app_mod._safe_batch(b.get('batch') or jid)
                if _table_exists(c, 'reports'):
                    rep_cnt = c.execute('SELECT COUNT(*) FROM reports WHERE batch=?', (batch,)).fetchone()[0]
                    # 已报工批次禁止带 freeze_completed 原地重套料（重套料会导致 raw_no 漂移污染报工）
                    if rep_cnt > 0 and not b.get('force_overwrite'):
                        sugg = _suggest_next_batch(c, batch)
                        return self.send_json({
                            'ok': False,
                            'error': '批次 %s 已有 %d 条现场报工记录；重套料会改变原材编号，禁止原地覆写，请改用新修订批次 %s' % (batch, rep_cnt, sugg),
                            'report_count': rep_cnt,
                            'suggested_batch': sugg,
                        }, 409)
                code, payload, job, res, segs_expanded = _run_solve_for_job(jid, b)
                if code != 200:
                    return self.send_json(payload, code)
                if not res.get('ok') or not res.get('groups'):
                    return self.send_json({
                        'ok': False,
                        'error': '套料求解不可行，无法进入下料排程，请检查下料段长度与母料池规格',
                        'summary': payload.get('summary'),
                        'result': res,
                        'enrichment': payload.get('enrichment'),
                    }, 400)

                stage_results = []
                with app_mod._batch_lock(batch):
                    # 锁内二次复核报工冲突与原子预占库存
                    if _table_exists(c, 'reports'):
                        rep_cnt = c.execute('SELECT COUNT(*) FROM reports WHERE batch=?', (batch,)).fetchone()[0]
                        if rep_cnt > 0 and not b.get('force_overwrite'):
                            sugg = _suggest_next_batch(c, batch)
                            return self.send_json({
                                'ok': False,
                                'error': '批次 %s 已有 %d 条现场报工记录，请改用新修订批次 %s' % (batch, rep_cnt, sugg),
                                'report_count': rep_cnt,
                                'suggested_batch': sugg,
                            }, 409)
                    try:
                        inv_res = _reserve_job_inventory(c, jid, res)
                    except InventoryConflictError as ice:
                        return self.send_json({'ok': False, 'error': str(ice), 'conflicts': ice.conflicts}, 409)

                    ws_id = str(b.get('workshop') or (job.get('workshop') if job else '') or 'ws_carbon').strip()
                    c.execute(
                        '''INSERT OR IGNORE INTO batches(id, name, workshop, status, creator, created_at, spec_version)
                           VALUES (?,?,?,?,?,?,?)''',
                        (batch, (job.get('name') or batch), ws_id, 'draft', who, app_mod.now(), 'v2'),
                    )

                    d_dir = os.path.join(app_mod.STORAGE, 'imports', batch)
                    os.makedirs(d_dir, exist_ok=True)
                    safe_jid = re.sub(r'[^A-Za-z0-9_\-]', '_', jid)

                    cut_bytes = build_cutting_plan_xlsx(job, res, use_composite_tray=True)
                    cut_fname = '套料清单_%s.xlsx' % safe_jid
                    cut_path = os.path.join(d_dir, cut_fname)
                    with open(cut_path, 'wb') as f:
                        f.write(cut_bytes)
                    cur_i1 = c.execute(
                        'INSERT INTO imports(batch,source,filename,size,path,operator,created_at) VALUES(?,?,?,?,?,?,?)',
                        (batch, 'nesting', cut_fname, len(cut_bytes), cut_path, who, app_mod.now()),
                    )
                    imp_id_1 = cur_i1.lastrowid

                    tray_bytes = build_demand_tray_xlsx(segs_expanded, use_composite_key=True)
                    tray_fname = '托盘需求优先级_%s.xlsx' % safe_jid
                    tray_path = os.path.join(d_dir, tray_fname)
                    with open(tray_path, 'wb') as f:
                        f.write(tray_bytes)
                    cur_i2 = c.execute(
                        'INSERT INTO imports(batch,source,filename,size,path,operator,created_at) VALUES(?,?,?,?,?,?,?)',
                        (batch, 'tray', tray_fname, len(tray_bytes), tray_path, who, app_mod.now()),
                    )
                    imp_id_2 = cur_i2.lastrowid

                    c.execute('UPDATE aps_nesting_jobs SET batch=?, updated_at=? WHERE id=?', (batch, _now_str(), jid))
                    app_mod.log_event(
                        c, batch, '一键套料排程',
                        '任务 %s 绑定项目 %s（直通项目需求+3级表面处理优先级，预占余料 %d 根 / 不定尺 %d 根）'
                        % (jid, job.get('project_no') or '未绑定', inv_res['remnants_reserved'], inv_res['stock_bars_reserved']),
                        who,
                    )
                    c.commit()

                    # 顺序执行 4 阶段下料排程管道；任一阶段失败立即回滚库存预占与脏导入记录
                    stage_opts = dict(b)
                    stage_opts.pop('freeze_completed', None)
                    for stg in app_mod.STAGES:
                        st_code, st_payload = self._execute_stage(c, batch, stg, who, opts=stage_opts)
                        stage_results.append({'stage': stg, 'code': st_code, 'result': st_payload})
                        if st_code != 200:
                            _release_job_inventory(c, jid)
                            c.execute('DELETE FROM imports WHERE id IN (?, ?)', (imp_id_1, imp_id_2))
                            c.commit()
                            return self.send_json({
                                'ok': False,
                                'error': '排程阶段 [%s] 失败（已自动释放库存预占）：%s' % (stg, st_payload.get('error') or '未知错误'),
                                'batch': batch,
                                'job_id': jid,
                                'summary': payload.get('summary'),
                                'enrichment': payload.get('enrichment'),
                                'stages': stage_results,
                            }, st_code)
                    c.execute('UPDATE aps_nesting_jobs SET status=?, updated_at=? WHERE id=?', ('scheduled', _now_str(), jid))
                    c.commit()

                return self.send_json({
                    'ok': True,
                    'batch': batch,
                    'job_id': jid,
                    'project_no': job.get('project_no') or '',
                    'summary': payload.get('summary'),
                    'enrichment': payload.get('enrichment'),
                    'reservations': inv_res,
                    'stages': stage_results,
                    'result': res,
                })

            # 8) 一键推送套料清单至下料批次（与 solve-and-schedule 统一口径：报工护栏 + 批次锁 + 原子预占）
            if p == '/api/nesting/push-to-batch':
                b = self.body_json()
                jid = str(b.get('job_id') or '').strip()
                batch = app_mod._safe_batch(b.get('batch') or jid)
                cur = c.execute('SELECT * FROM aps_nesting_jobs WHERE id=?', (jid,))
                job = _row_to_dict(cur, cur.fetchone())
                if not job:
                    return self.send_json({'ok': False, 'error': '套料任务不存在'}, 404)
                res = json.loads(job.get('result_json') or '{}')
                if not res.get('groups'):
                    return self.send_json({'ok': False, 'error': '请先执行套料求解再推送'}, 400)
                with app_mod._batch_lock(batch):
                    if _table_exists(c, 'reports'):
                        rep_cnt = c.execute('SELECT COUNT(*) FROM reports WHERE batch=?', (batch,)).fetchone()[0]
                        if rep_cnt > 0 and not b.get('force_overwrite'):
                            sugg = _suggest_next_batch(c, batch)
                            return self.send_json({
                                'ok': False,
                                'error': '批次 %s 已有 %d 条现场报工记录，禁止覆盖推送，请改用新修订批次 %s' % (batch, rep_cnt, sugg),
                                'report_count': rep_cnt,
                                'suggested_batch': sugg,
                            }, 409)
                    try:
                        inv_res = _reserve_job_inventory(c, jid, res)
                    except InventoryConflictError as ice:
                        return self.send_json({'ok': False, 'error': str(ice), 'conflicts': ice.conflicts}, 409)
                    ws_id = str(job.get('workshop') or 'ws_carbon').strip()
                    c.execute(
                        '''INSERT OR IGNORE INTO batches(id, name, workshop, status, creator, created_at, spec_version)
                           VALUES (?,?,?,?,?,?,?)''',
                        (batch, (job.get('name') or batch), ws_id, 'draft', who, app_mod.now(), 'v2'),
                    )
                    data = build_cutting_plan_xlsx(job, res, use_composite_tray=True)
                    d_dir = os.path.join(app_mod.STORAGE, 'imports', batch)
                    os.makedirs(d_dir, exist_ok=True)
                    safe_jid = re.sub(r'[^A-Za-z0-9_\-]', '_', jid)
                    fname = '套料清单_%s.xlsx' % safe_jid
                    fpath = os.path.join(d_dir, fname)
                    with open(fpath, 'wb') as f:
                        f.write(data)
                    c.execute(
                        'INSERT INTO imports(batch,source,filename,size,path,operator,created_at) VALUES(?,?,?,?,?,?,?)',
                        (batch, 'nesting', fname, len(data), fpath, who, app_mod.now()),
                    )
                    cur_s = c.execute('SELECT * FROM aps_nesting_segments WHERE job_id=? ORDER BY id ASC', (jid,))
                    seg_rows = [_row_to_dict(cur_s, r) for r in cur_s.fetchall()]
                    tray_bytes = build_demand_tray_xlsx(seg_rows, use_composite_key=True)
                    tray_fname = '托盘需求优先级_%s.xlsx' % safe_jid
                    tray_path = os.path.join(d_dir, tray_fname)
                    with open(tray_path, 'wb') as f:
                        f.write(tray_bytes)
                    c.execute(
                        'INSERT INTO imports(batch,source,filename,size,path,operator,created_at) VALUES(?,?,?,?,?,?,?)',
                        (batch, 'tray', tray_fname, len(tray_bytes), tray_path, who, app_mod.now()),
                    )
                    c.execute('UPDATE aps_nesting_jobs SET batch=?, updated_at=? WHERE id=?', (batch, _now_str(), jid))
                    app_mod.log_event(c, batch, '套料推送', '从下料段套料推送 ' + fname + '（含项目需求+3级表面优先级）', who)
                    c.commit()
                return self.send_json({'ok': True, 'batch': batch, 'filename': fname, 'tray_filename': tray_fname, 'size': len(data), 'reservations': inv_res})

            # 9) 可复用余料回库 + 物理核销已消耗父余料与不定尺母料（幂等，绝不覆盖他人占用）
            if p == '/api/nesting/commit-remnants':
                b = self.body_json()
                jid = str(b.get('job_id') or '').strip()
                batch = app_mod._safe_batch(b.get('batch') or jid)
                cur = c.execute('SELECT * FROM aps_nesting_jobs WHERE id=?', (jid,))
                job = _row_to_dict(cur, cur.fetchone())
                if not job:
                    return self.send_json({'ok': False, 'error': '套料任务不存在'}, 404)
                res = json.loads(job.get('result_json') or '{}')
                added = 0
                skipped_locked = 0
                consumed_parents = 0
                consumed_stock = 0
                for g_idx, grp in enumerate(res.get('groups') or [], 1):
                    g_d = float(grp.get('d') or 0)
                    g_mat = str(grp.get('mat') or '')
                    g_mc = str(grp.get('material_code') or '')
                    g_wt = str(grp.get('wall_thk') or '')
                    for b_idx, bn in enumerate(grp.get('bins') or [], 1):
                        # 核销本次物理消耗的父余料，防止后续释放/删任务导致“一根变两根”
                        if bn.get('type') == 'remnant':
                            prid = str(bn.get('source_remnant_id') or bn.get('bin_id') or '').strip()
                            if prid:
                                cur_p = c.execute(
                                    '''UPDATE remnants
                                       SET status='consumed', consumed_by_job=?, reserved_by_job=''
                                       WHERE (remnant_no=? OR rkey=?)
                                         AND ((COALESCE(status,'')='reserved' AND reserved_by_job=?)
                                              OR COALESCE(status,'available')='available')''',
                                    (jid, prid, prid, jid),
                                )
                                consumed_parents += cur_p.rowcount
                        if bn.get('reusable') and float(bn.get('offcut_mm') or 0) > 0:
                            rkey = 'NEST|%s|G%d-B%d' % (jid, g_idx, b_idx)
                            rno = 'REM-%s-%d-%d' % (jid[-4:], g_idx, b_idx)
                            ex = c.execute(
                                "SELECT id, COALESCE(status,'available') AS st, COALESCE(reserved_by_job,'') AS rj FROM remnants WHERE batch=? AND rkey=?",
                                (batch, rkey),
                            ).fetchone()
                            if ex and (ex['st'] != 'available' or ex['rj'] != ''):
                                skipped_locked += 1
                                continue
                            c.execute(
                                '''INSERT INTO remnants
                                   (batch, rkey, remnant_len, remnant_no, operator, created_at,
                                    material_code, material, d, wall_thk, heat_no, status, reserved_by_job, source_bin)
                                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                                   ON CONFLICT(batch, rkey) DO UPDATE SET
                                    remnant_len=excluded.remnant_len, remnant_no=excluded.remnant_no,
                                    operator=excluded.operator, created_at=excluded.created_at,
                                    material_code=excluded.material_code, material=excluded.material,
                                    d=excluded.d, wall_thk=excluded.wall_thk, heat_no=excluded.heat_no,
                                    source_bin=excluded.source_bin''',
                                (batch, rkey, float(bn['offcut_mm']), rno, who, app_mod.now(),
                                 g_mc, g_mat, g_d, g_wt, str(bn.get('heat_no') or ''),
                                 'available', '', str(bn.get('bin_id') or '')),
                            )
                            added += 1
                # 按本任务当前预占记录幂等核减在库不定尺母料数量（重复点击不会二次扣减）
                if _table_exists(c, 'aps_nesting_stock_reservations'):
                    res_rows = c.execute(
                        'SELECT stock_id, qty FROM aps_nesting_stock_reservations WHERE job_id=?',
                        (jid,),
                    ).fetchall()
                    for sr in res_rows:
                        sid, dq = int(sr[0]), int(sr[1] or 0)
                        if dq > 0:
                            c.execute(
                                '''UPDATE aps_nesting_stock
                                   SET qty = MAX(0, qty - ?),
                                       status = CASE WHEN MAX(0, qty - ?) <= 0 THEN 'consumed' ELSE status END
                                   WHERE id=?''',
                                (dq, dq, sid),
                            )
                            consumed_stock += dq
                    c.execute('DELETE FROM aps_nesting_stock_reservations WHERE job_id=?', (jid,))
                c.commit()
                return self.send_json({
                    'ok': True,
                    'committed_count': added,
                    'skipped_locked': skipped_locked,
                    'consumed_parent_remnants': consumed_parents,
                    'consumed_stock_bars': consumed_stock,
                })

            # 10) 释放套料任务预占的余料与不定尺母料
            if p == '/api/nesting/release-reservations':
                b = self.body_json()
                jid = str(b.get('job_id') or '').strip()
                if not jid:
                    return self.send_json({'ok': False, 'error': '缺少 job_id'}, 400)
                _release_job_inventory(c, jid)
                c.commit()
                return self.send_json({'ok': True, 'job_id': jid})

            return self.send_json({'ok': False, 'error': '未知套料接口: ' + p}, 404)
        finally:
            c.close()


    orig_apply_ws_params = app_mod._apply_workshop_params

    def patched_apply_workshop_params(c, batch, rules, ws_spec):
        eff_rules, eff_ws_spec, ws_obj, snap = orig_apply_ws_params(c, batch, rules, ws_spec)
        ws_id = snap.get('workshop') or 'ws_carbon'
        applied = dict(snap.get('overrides') or {})
        cal = eff_rules['aps']['calendar']

        def _num(v, cast=float):
            try:
                return cast(v)
            except Exception:
                return None

        try:
            tbls = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if 'aps_schedule_config' in tbls:
                cp = sc.get_cutting_params(c) or {}
                if cp.get('updated_by') and cp.get('updated_by') != 'system':
                    for ck, tk, cast in (('daily_hours', 'shift_hours', float), ('overtime_hours', 'overtime_hours', float)):
                        if tk not in applied:
                            v = _num(cp.get(ck), cast)
                            if v is not None and v >= 0:
                                cal[tk] = v
                                applied['cutting_params.' + ck] = v
                    if 'cutting_params.daily_hours' in applied or 'cutting_params.overtime_hours' in applied:
                        cal['daily_window_min'] = int(round((float(cal['shift_hours']) + float(cal['overtime_hours'])) * 60))
                        applied['daily_window_min'] = cal['daily_window_min']
                    if 'crew_total' not in applied:
                        v_crew = _num(cp.get('crew_total'), int)
                        if v_crew is not None and v_crew >= 1:
                            eff_rules['aps']['crew_total'] = v_crew
                            applied['cutting_params.crew_total'] = v_crew
            if 'aps_cutting_device_profiles' in tbls:
                _code_to_dev = {
                    'SAW': 'dev_saw', 'PLASMA_S': 'dev_small',
                    'PLASMA_L': 'dev_big', 'FLAME': 'dev_flame',
                    'NF_SAW': 'dev_nf_saw', 'NF_PLASMA': 'dev_nf_plasma',
                }
                dev_map_pre = {d.get('id'): d for d in ws_obj.get('devices', []) if d.get('id')}
                shift_h_now = float(cal.get('shift_hours') or 8.0)
                prows = c.execute(
                    '''SELECT code, name, d_min, d_max, machine_count, din_per_hour, setup_min, enabled, updated_by
                       FROM aps_cutting_device_profiles WHERE workshop=?''',
                    (ws_id,),
                ).fetchall()
                for pr in prows:
                    code_u = str(pr['code'] or '').strip().upper()
                    did = _code_to_dev.get(code_u)
                    if not did:
                        for d_id, d_obj in dev_map_pre.items():
                            if str(d_obj.get('name') or '').strip() == str(pr['name'] or '').strip():
                                did = d_id
                                break
                    if did and did in dev_map_pre:
                        vals = dev_map_pre[did].get('vals') or {}
                        if code_u == 'PLASMA_S' and float(pr['d_min'] or 0) > 0 and float(vals.get('dmin') or 0) > float(pr['d_min']):
                            vals['dmin'] = float(pr['d_min'])
                        if str(pr['updated_by'] or '') != 'system':
                            vals['count'] = int(pr['machine_count'] or 1) if int(pr['enabled'] or 0) else 0
                            vals['dmin'] = float(pr['d_min'] or 0.0)
                            vals['dmax'] = float(pr['d_max'] or 200.0)
                            dph = float(pr['din_per_hour'] or 0.0)
                            if dph > 0:
                                vals['rate'] = max(1, int(round(dph * shift_h_now)))
                            vals['changeover'] = max(0, int(round(float(pr['setup_min'] or 0.0))))
                            applied['device_profile.' + code_u] = {
                                'target_id': did, 'count': vals['count'], 'rate': vals['rate'],
                                'dmin': vals['dmin'], 'dmax': vals['dmax'], 'changeover': vals['changeover'],
                            }
        except Exception as ex:
            _LOG.warning('patched_apply_workshop_params failed for batch=%s ws=%s: %s', batch, ws_id, ex)
            applied['_warning'] = str(ex)
        return eff_rules, eff_ws_spec, ws_obj, {'workshop': ws_id, 'overrides': applied}

    app_mod._apply_workshop_params = patched_apply_workshop_params
    app_mod.init_db = patched_init_db
    app_mod.Handler.api_get = patched_api_get
    orig_body_json = app_mod.Handler.body_json
    def patched_body_json(self):
        cached = getattr(self, '_cached_body_json', None)
        if cached is not None:
            self._cached_body_json = None
            return cached
        return orig_body_json(self)
    app_mod.Handler.body_json = patched_body_json
    app_mod.Handler.api_post = patched_api_post
