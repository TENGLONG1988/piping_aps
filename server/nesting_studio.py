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

from engine import remnant_nesting as rn
from server import schedule_config as sc

# 常见 DN (mm) -> NPS (inch) 对照表，便于通用 Excel 既支持 NPS 也支持 DN
DN_TO_NPS = {
    15: 0.5, 20: 0.75, 25: 1.0, 32: 1.25, 40: 1.5, 50: 2.0, 65: 2.5,
    80: 3.0, 100: 4.0, 125: 5.0, 150: 6.0, 200: 8.0, 250: 10.0,
    300: 12.0, 350: 14.0, 400: 16.0, 450: 18.0, 500: 20.0, 550: 22.0,
    600: 24.0, 650: 26.0, 700: 28.0, 750: 30.0, 800: 32.0, 850: 34.0,
    900: 36.0, 1000: 40.0, 1050: 42.0, 1100: 44.0, 1200: 48.0, 1400: 56.0,
}

# 默认下料设备工艺参数（与 spec/rules.json 四台标准设备对齐，可按车间实际自由增改）
DEFAULT_CUTTING_DEVICES = [
    ('SAW', '无齿锯', 'ws_carbon', 0.5, 2.0, 3.0, 15.0, 20.0, 500.0, 500, '[6000]', 1, '小径直切设备，切缝 3mm，夹持端头余量小'),
    ('PLASMA_S', '小相贯', 'ws_carbon', 2.5, 12.0, 4.0, 25.0, 40.0, 600.0, 500, '[6000, 12000]', 1, '中小径相贯线等离子切割，含卡盘夹持尾料'),
    ('PLASMA_L', '大相贯', 'ws_carbon', 14.0, 36.0, 5.0, 30.0, 50.0, 800.0, 500, '[6000, 12000]', 1, '大径厚壁相贯线等离子切割'),
    ('FLAME', '磁力火焰', 'ws_carbon', 14.0, 60.0, 6.0, 30.0, 50.0, 800.0, 500, '[6000, 12000]', 1, '特大径/超厚壁火焰切割，切缝较宽'),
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
    'in_surface': ('内表面处理', '表面处理', '内防腐', '防腐', '涂层', 'in_surface', 'surface'),
    'note': ('备注', '说明', 'note', 'remark'),
}

STOCK_HEADER_ALIASES = {
    'stock_no': ('原材料编号', '母料编号', '原料编号', '管号', '编号', 'stock_no', 'id'),
    'material_code': ('材料编码', '物料编码', '料号', 'material_code', 'mat_code'),
    'material': ('材料描述', '材质', '材料', '钢种', 'material', 'mat'),
    'nps_raw': ('管径', 'nps', '公称直径', 'dn', '口径', '规格', 'size', 'd'),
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


def _extract_nps_from_desc(raw):
    """从材料描述/编码中保守提取管径（仅匹配 DN/NPS/英寸标记，避免误匹配 ASME B36.10 等标准号）。"""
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
    return None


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


def norm_bevel_code(raw):
    s = str(raw or '').strip().upper().replace('/', '-').replace('_', '-')
    if s in ('BE-BE', 'BE-PE', 'PE-BE', 'PE-PE'):
        return s
    if s == 'BE':
        return 'BE-BE'
    if s == 'PE':
        return 'PE-PE'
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
    for tbl, col, ddl in (
        ('aps_nesting_jobs', 'project_no', "TEXT DEFAULT ''"),
        ('aps_nesting_segments', 'material_code', "TEXT DEFAULT ''"),
        ('aps_nesting_segments', 'spool_no', "TEXT DEFAULT ''"),
        ('aps_nesting_segments', 'block_no', "TEXT DEFAULT ''"),
        ('aps_nesting_segments', 'in_surface', "TEXT DEFAULT ''"),
        ('aps_nesting_segments', 'surface_tier', 'INTEGER NOT NULL DEFAULT 3'),
        ('aps_nesting_segments', 'match_status', "TEXT DEFAULT 'pending'"),
        ('aps_nesting_segments', 'install_req_date', "TEXT DEFAULT ''"),
        ('aps_nesting_stock', 'material_code', "TEXT DEFAULT ''"),
        ('aps_nesting_stock', 'priority', 'INTEGER NOT NULL DEFAULT 0'),
        ('aps_cutting_device_profiles', 'machine_count', 'INTEGER NOT NULL DEFAULT 1'),
        ('aps_cutting_device_profiles', 'din_per_hour', 'REAL NOT NULL DEFAULT 15.0'),
        ('aps_cutting_device_profiles', 'setup_min', 'REAL NOT NULL DEFAULT 8.0'),
    ):
        cols = {r[1] for r in c.execute(f'PRAGMA table_info({tbl})').fetchall()}
        if col not in cols:
            c.execute(f'ALTER TABLE {tbl} ADD COLUMN {col} {ddl}')

    cnt = c.execute('SELECT COUNT(*) FROM aps_cutting_device_profiles').fetchone()[0]
    if cnt == 0:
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


def list_devices(c):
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
        wall_thk = str(_g('wall_thk', '')).strip()
        block_no = str(_g('block_no', '')).strip()
        in_surface = str(_g('in_surface', '')).strip()
        note = str(_g('note', '')).strip()
        rows.append({
            'drawing_no': drawing_no,
            'spool_no': spool_no,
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
        heat_no = str(_g('heat_no', '')).strip()
        note = str(_g('note', '')).strip()
        rows.append({
            'stock_no': stock_no,
            'material_code': material_code,
            'material': material,
            'nps_raw': nps_raw or format_nps_label(d_val),
            'd': d_val,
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

    # 1) 加载 project_spools 映射
    spool_map = {}
    if _table_exists(c, 'project_spools'):
        if pno:
            rows_sp = c.execute(
                '''SELECT spool_no, fab_pallet, block_no, COALESCE(in_surface, '') AS in_surface
                   FROM project_spools
                   WHERE project_no=? AND COALESCE(is_active,1)=1 AND COALESCE(is_excluded,0)=0''',
                (pno,),
            ).fetchall()
        else:
            rows_sp = c.execute(
                '''SELECT spool_no, fab_pallet, block_no, COALESCE(in_surface, '') AS in_surface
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

        explicit_surf = str(seg.get('in_surface') or '').strip()
        tray_val = str(seg.get('tray') or '').strip()
        block_val = str(seg.get('block_no') or '').strip()
        spool_val = str(seg.get('spool_no') or '').strip()

        if sp_rec:
            matched_cnt += 1
            match_status = 'matched'
            if not spool_val:
                spool_val = sp_rec['spool_no']
            if sp_rec['fab_pallet']:
                tray_val = sp_rec['fab_pallet']
            if sp_rec['block_no']:
                block_val = sp_rec['block_no']
            in_surf = explicit_surf or sp_rec['in_surface']
        elif explicit_surf:
            manual_cnt += 1
            match_status = 'manual_surface'
            in_surf = explicit_surf
        else:
            match_status = 'unmatched'
            in_surf = ''
            unmatched_segs.append({
                'id': seg['id'],
                'drawing_no': seg['drawing_no'],
                'spool_no': spool_val,
                'tray': tray_val,
            })

        tier = sc.classify_surface_tier(in_surf, rules)[0]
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
               SET spool_no=?, tray=?, block_no=?, in_surface=?,
                   surface_tier=?, match_status=?, install_req_date=?
               WHERE id=?''',
            (spool_val, tray_val, block_val, in_surf, tier, match_status, due_date, seg['id']),
        )

    c.execute(
        'UPDATE aps_nesting_jobs SET project_no=?, updated_at=? WHERE id=?',
        (pno, _now_str(), job_id),
    )
    c.commit()
    return {
        'ok': True,
        'project_no': pno,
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
        nps_tag = format_nps_label(d_val)
        # 确保 C 列材质串必然包含 NPS <d>，供 engine/column_prep.py 无损解析 d
        mat_col_c = mat if re.search(r'NPS\s+\d', mat, re.I) else ('%s %s' % (mat, nps_tag)).strip()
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
                    ws.cell(row=cur_row, column=2, value=b.get('bin_id', ''))
                    ws.cell(row=cur_row, column=3, value=mat_col_c)
                    ws.cell(row=cur_row, column=4, value=b.get('heat_no', ''))
                    ws.cell(row=cur_row, column=5, value=b.get('stock_len_mm', 0))
                    ws.cell(row=cur_row, column=6, value=1)
                    ws.cell(row=cur_row, column=12, value=b.get('offcut_mm', 0))
                    ws.cell(row=cur_row, column=13, value='%.2f%%' % float(b.get('utilization_pct') or 0))
                    ws.cell(row=cur_row, column=14, value=remark)
                ws.cell(row=cur_row, column=7, value=seg.get('id', ''))
                ws.cell(row=cur_row, column=8, value=seg.get('h', 'PE-PE'))
                ws.cell(row=cur_row, column=9, value=seg.get('len_mm', 0))
                ws.cell(row=cur_row, column=10, value=1)
                if use_composite_tray:
                    raw_tr = str(seg.get('raw_tray') or seg.get('tray') or 'DEFAULT').strip() or 'DEFAULT'
                    stier = int(seg.get('surface_tier') or 3)
                    sched_tr = str(seg.get('sched_tray') or ('%s::T%d' % (raw_tr, stier)))
                    ws.cell(row=cur_row, column=20, value=sched_tr)
                cur_row += 1

    widths = [7, 14, 24, 12, 10, 7, 18, 10, 10, 7, 8, 10, 10, 26]
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w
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
                rem_cnt = c.execute('SELECT COUNT(*) FROM remnants WHERE remnant_len > 0').fetchone()[0]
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

                # 查询车间余料库（结合 detail_rows 获取 d / material）
                cur_r = c.execute(
                    '''SELECT r.id, r.batch, r.rkey, r.remnant_len, r.remnant_no,
                              COALESCE(dr.d, 0) AS d, COALESCE(dr.material, '') AS material
                       FROM remnants r
                       LEFT JOIN detail_rows dr ON dr.batch = r.batch
                         AND (dr.device || '|' || dr.raw_no || '|' || dr.cut_no) = r.rkey
                       WHERE r.remnant_len > 0
                       ORDER BY r.remnant_len DESC LIMIT 200'''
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

        return orig_api_get(self, p, q)

    def patched_api_post(self, p):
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
                        material_code, spool_no, block_no, in_surface, surface_tier, match_status)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    [(jid, r['drawing_no'], r['material'], r['nps_raw'], r['d'], r['wall_thk'],
                      r['len_mm'], r['qty'], r['bevel_code'], r['tray'], r['note'],
                      r.get('material_code', ''), r.get('spool_no', ''),
                      r.get('block_no', ''), r.get('in_surface', ''),
                      sc.classify_surface_tier(r.get('in_surface', ''), rules)[0],
                      'manual_surface' if r.get('in_surface') else 'pending') for r in rows],
                )
                c.execute('UPDATE aps_nesting_jobs SET updated_at=?, status=? WHERE id=?', (_now_str(), 'draft', jid))
                c.commit()
                job_row = c.execute('SELECT project_no FROM aps_nesting_jobs WHERE id=?', (jid,)).fetchone()
                enr = None
                if job_row and str(job_row[0] or '').strip():
                    enr = enrich_job_segments(c, jid, project_no=str(job_row[0]).strip())
                return self.send_json({'ok': True, 'imported': len(rows), 'warnings': warnings[:20], 'enrichment': enr})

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
                note = str(b.get('note') or '').strip()[:200]
                sid = _safe_int(b.get('id'), 0, 0, 10**9)
                if sid > 0:
                    c.execute(
                        '''UPDATE aps_nesting_segments SET
                           drawing_no=?, material=?, nps_raw=?, d=?, wall_thk=?,
                           len_mm=?, qty=?, bevel_code=?, tray=?, note=?
                           WHERE id=? AND job_id=?''',
                        (drawing_no, material, nps_raw or format_nps_label(d_val), d_val, wall_thk,
                         len_mm, qty, bevel_code, tray, note, sid, jid),
                    )
                else:
                    c.execute(
                        '''INSERT INTO aps_nesting_segments
                           (job_id, drawing_no, material, nps_raw, d, wall_thk, len_mm, qty, bevel_code, tray, note)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?)''',
                        (jid, drawing_no, material, nps_raw or format_nps_label(d_val), d_val, wall_thk,
                         len_mm, qty, bevel_code, tray, note),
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
                       (job_id, stock_no, material, nps_raw, d, len_mm, qty, heat_no, source_type, status, note, material_code, priority)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    [(jid, r['stock_no'], r['material'], r['nps_raw'], r['d'], r['len_mm'],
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
                    stier = int(s.get('surface_tier') or sc.classify_surface_tier(s.get('in_surface', ''), surf_rules)[0])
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
                            'material_code': str(s.get('material_code') or ''),
                            'in_surface': str(s.get('in_surface') or ''),
                            'surface_tier': stier,
                            'install_req_date': str(s.get('install_req_date') or ''),
                            'note': str(s.get('note') or ''),
                        })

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
                    stock_items.append({
                        'id': rd['stock_no'],
                        'len_mm': float(rd['len_mm']),
                        'd': float(rd['d']),
                        'mat': str(rd['material'] or ''),
                        'qty': int(rd['qty'] or 1),
                        'heat_no': str(rd.get('heat_no') or ''),
                    })

                remnants_list = []
                if use_rem:
                    cur_r = c.execute(
                        '''SELECT r.remnant_no, r.rkey, r.remnant_len,
                                  COALESCE(dr.d, 0) AS d, COALESCE(dr.material, '') AS material
                           FROM remnants r
                           LEFT JOIN detail_rows dr ON dr.batch = r.batch
                             AND (dr.device || '|' || dr.raw_no || '|' || dr.cut_no) = r.rkey
                           WHERE r.remnant_len > 0'''
                    )
                    for r in cur_r.fetchall():
                        rd = _row_to_dict(cur_r, r)
                        if float(rd['d'] or 0) > 0:
                            remnants_list.append({
                                'id': rd['remnant_no'] or rd['rkey'],
                                'len_mm': float(rd['remnant_len']),
                                'd': float(rd['d']),
                                'mat': str(rd['material'] or ''),
                            })

                devices = list_devices(c)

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

                res = rn.optimize_batch(
                    segs_expanded,
                    remnants_all=remnants_list,
                    stock_items_all=stock_items,
                    fallback_lengths_mm=fallbacks,
                    time_limit_sec=time_limit,
                    device_resolver=_dev_resolver,
                    allow_cross_tier_mix=allow_cross_tier,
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

                # 确保批次存在
                ws_id = str(b.get('workshop') or (job.get('workshop') if job else '') or 'ws_carbon').strip()
                c.execute(
                    '''INSERT OR IGNORE INTO batches(id, name, workshop, status, creator, created_at, spec_version)
                       VALUES (?,?,?,?,?,?,?)''',
                    (batch, (job.get('name') or batch), ws_id, 'draft', who, app_mod.now(), 'v2'),
                )

                # 生成并落盘：1) 复合托盘键套料清单  2) 项目需求+表面处理优先级计划
                d_dir = os.path.join(app_mod.STORAGE, 'imports', batch)
                os.makedirs(d_dir, exist_ok=True)
                safe_jid = re.sub(r'[^A-Za-z0-9_\-]', '_', jid)

                cut_bytes = build_cutting_plan_xlsx(job, res, use_composite_tray=True)
                cut_fname = '套料清单_%s.xlsx' % safe_jid
                cut_path = os.path.join(d_dir, cut_fname)
                with open(cut_path, 'wb') as f:
                    f.write(cut_bytes)
                c.execute(
                    'INSERT INTO imports(batch,source,filename,size,path,operator,created_at) VALUES(?,?,?,?,?,?,?)',
                    (batch, 'nesting', cut_fname, len(cut_bytes), cut_path, who, app_mod.now()),
                )

                tray_bytes = build_demand_tray_xlsx(segs_expanded, use_composite_key=True)
                tray_fname = '托盘需求优先级_%s.xlsx' % safe_jid
                tray_path = os.path.join(d_dir, tray_fname)
                with open(tray_path, 'wb') as f:
                    f.write(tray_bytes)
                c.execute(
                    'INSERT INTO imports(batch,source,filename,size,path,operator,created_at) VALUES(?,?,?,?,?,?,?)',
                    (batch, 'tray', tray_fname, len(tray_bytes), tray_path, who, app_mod.now()),
                )
                c.execute('UPDATE aps_nesting_jobs SET batch=?, updated_at=? WHERE id=?', (batch, _now_str(), jid))
                app_mod.log_event(
                    c, batch, '一键套料排程',
                    '任务 %s 绑定项目 %s（直通项目需求+3级表面处理优先级）' % (jid, job.get('project_no') or '未绑定'),
                    who,
                )
                c.commit()

                # 顺序执行 4 阶段下料排程管道
                stage_results = []
                with app_mod._batch_lock(batch):
                    for stg in app_mod.STAGES:
                        st_code, st_payload = self._execute_stage(c, batch, stg, who, opts=b)
                        stage_results.append({'stage': stg, 'code': st_code, 'result': st_payload})
                        if st_code != 200:
                            return self.send_json({
                                'ok': False,
                                'error': '排程阶段 [%s] 失败：%s' % (stg, st_payload.get('error') or '未知错误'),
                                'batch': batch,
                                'job_id': jid,
                                'summary': payload.get('summary'),
                                'enrichment': payload.get('enrichment'),
                                'stages': stage_results,
                            }, st_code)

                return self.send_json({
                    'ok': True,
                    'batch': batch,
                    'job_id': jid,
                    'project_no': job.get('project_no') or '',
                    'summary': payload.get('summary'),
                    'enrichment': payload.get('enrichment'),
                    'stages': stage_results,
                    'result': res,
                })

            # 8) 一键推送套料清单至下料批次（打通 column_prep -> din -> aps -> worker_sheet）
            if p == '/api/nesting/push-to-batch':
                b = self.body_json()
                jid = str(b.get('job_id') or '').strip()
                batch = app_mod._safe_batch(b.get('batch') or '')
                cur = c.execute('SELECT * FROM aps_nesting_jobs WHERE id=?', (jid,))
                job = _row_to_dict(cur, cur.fetchone())
                if not job:
                    return self.send_json({'ok': False, 'error': '套料任务不存在'}, 404)
                res = json.loads(job.get('result_json') or '{}')
                if not res.get('groups'):
                    return self.send_json({'ok': False, 'error': '请先执行套料求解再推送'}, 400)
                data = build_cutting_plan_xlsx(job, res)
                d_dir = os.path.join(app_mod.STORAGE, 'imports', batch)
                os.makedirs(d_dir, exist_ok=True)
                fname = '套料清单_%s.xlsx' % re.sub(r'[^A-Za-z0-9_\-]', '_', jid)
                fpath = os.path.join(d_dir, fname)
                with open(fpath, 'wb') as f:
                    f.write(data)
                c.execute(
                    'INSERT INTO imports(batch,source,filename,size,path,operator,created_at) VALUES(?,?,?,?,?,?,?)',
                    (batch, 'nesting', fname, len(data), fpath, who, app_mod.now()),
                )
                c.execute('UPDATE aps_nesting_jobs SET batch=?, updated_at=? WHERE id=?', (batch, _now_str(), jid))
                app_mod.log_event(c, batch, '套料推送', '从下料段套料推送 ' + fname, who)
                c.commit()
                return self.send_json({'ok': True, 'batch': batch, 'filename': fname, 'size': len(data)})

            # 9) 将产生的可复用余料一键回库到车间 remnants 表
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
                for g_idx, grp in enumerate(res.get('groups') or [], 1):
                    for b_idx, bn in enumerate(grp.get('bins') or [], 1):
                        if bn.get('reusable') and float(bn.get('offcut_mm') or 0) > 0:
                            rkey = 'NEST|%s|G%d-B%d' % (jid, g_idx, b_idx)
                            rno = 'REM-%s-%d-%d' % (jid[-4:], g_idx, b_idx)
                            c.execute(
                                '''INSERT OR REPLACE INTO remnants
                                   (batch, rkey, remnant_len, remnant_no, operator, created_at)
                                   VALUES (?,?,?,?,?,?)''',
                                (batch, rkey, float(bn['offcut_mm']), rno, who, app_mod.now()),
                            )
                            added += 1
                c.commit()
                return self.send_json({'ok': True, 'committed_count': added})

            return self.send_json({'ok': False, 'error': '未知套料接口: ' + p}, 404)
        finally:
            c.close()

    app_mod.init_db = patched_init_db
    app_mod.Handler.api_get = patched_api_get
    app_mod.Handler.api_post = patched_api_post
