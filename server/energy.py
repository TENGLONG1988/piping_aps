# -*- coding: utf-8 -*-
"""能源管理后端模块：不锈钢/碳钢车间电耗与氩气单耗台账导入、看板汇总、模板与导出。

适配模板《机管部管车间能源单耗台账.xlsx》四张工作表：
- 不锈钢车间电耗 / 碳钢车间电耗：月份、耗电量(度)、产能(寸)、电能单耗(度/寸)、单耗目标值(部门)、单耗目标值(公司)
- 不锈钢车间氩气 / 碳钢车间氩气：月份、产能(寸)、抄表用量(立方米)、抄表用量(吨,=C/560)、氩气单耗(立方米/寸)、氩气单耗(寸/立方米)、单耗目标值
"""
import io
import re
import time
from datetime import datetime, date

import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

WORKSHOPS = ('不锈钢车间', '碳钢车间')
ENERGY_TYPES = ('电耗', '氩气')
ARGON_M3_PER_TON = 560.0

SERIES_SPECS = (
    ('不锈钢车间', '电耗', '不锈钢车间电耗'),
    ('碳钢车间', '电耗', '碳钢车间电耗'),
    ('不锈钢车间', '氩气', '不锈钢车间氩气'),
    ('碳钢车间', '氩气', '碳钢车间氩气'),
)

DEFAULT_TARGETS = {
    ('不锈钢车间', '电耗'): {'target_dept': 0.64, 'target_company': 1.751},
    ('碳钢车间', '电耗'): {'target_dept': 0.58, 'target_company': 0.716},
    ('不锈钢车间', '氩气'): {'target_dept': 2.7, 'target_company': None},
    ('碳钢车间', '氩气'): {'target_dept': 0.14, 'target_company': None},
}

_CN_MONTH = {
    '一': 1, '二': 2, '三': 3, '四': 4, '五': 5, '六': 6,
    '七': 7, '八': 8, '九': 9, '十': 10, '十一': 11, '十二': 12,
}
_MONTH_CN_LABEL = {
    1: '一月份', 2: '二月份', 3: '三月份', 4: '四月份', 5: '五月份', 6: '六月份',
    7: '七月份', 8: '八月份', 9: '九月份', 10: '十月份', 11: '十一月份', 12: '十二月份',
}


def now():
    return time.strftime('%Y-%m-%d %H:%M:%S')


def init_energy_db(c):
    c.executescript('''
CREATE TABLE IF NOT EXISTS energy_records(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 workshop TEXT NOT NULL,
 energy_type TEXT NOT NULL,
 ym TEXT NOT NULL,
 month_label TEXT DEFAULT '',
 usage REAL,
 usage_ton REAL,
 output_inch REAL,
 unit_consumption REAL,
 efficiency_inch_per_m3 REAL,
 target_dept REAL,
 target_company REAL,
 remark TEXT DEFAULT '',
 updated_by TEXT DEFAULT '',
 updated_at TEXT DEFAULT '',
 UNIQUE(workshop, energy_type, ym)
);
CREATE INDEX IF NOT EXISTS idx_energy_ws_type_ym ON energy_records(workshop, energy_type, ym);
''')
    c.commit()


def _to_float(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(',', '')
    if not s or s in ('-', '--', '/', 'N/A', '#DIV/0!', '#VALUE!', '#REF!'):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _norm_header(h):
    if h is None:
        return ''
    s = str(h)
    s = re.sub(r'[\s\r\n]+', '', s)
    s = s.replace('（', '(').replace('）', ')')
    return s


def parse_month(raw, fallback_year=None):
    """解析月份字符串或日期，返回 (ym='YYYY-MM', month_label)。"""
    if raw is None:
        return None, ''
    if isinstance(raw, (datetime, date)):
        ym = f'{raw.year:04d}-{raw.month:02d}'
        lbl = f'{raw.year % 100:02d}年{_MONTH_CN_LABEL[raw.month]}'
        return ym, lbl

    s = str(raw).strip()
    if not s:
        return None, ''

    # 2026-01 / 2026/1 / 2026.01
    m = re.match(r'^(\d{4})[-/.](\d{1,2})(?:[-/.]\d{1,2})?$', s)
    if m:
        yr, mo = int(m.group(1)), int(m.group(2))
        if 1 <= mo <= 12:
            return f'{yr:04d}-{mo:02d}', f'{yr % 100:02d}年{_MONTH_CN_LABEL[mo]}'

    # 26年一月份 / 2026年11月 / 26年12月份
    m = re.match(r'^(\d{2,4})年\s*(十二|十一|[一二三四五六七八九十]|\d{1,2})\s*月份?$', s)
    if m:
        yr_raw, mo_raw = m.group(1), m.group(2)
        yr = int(yr_raw)
        if yr < 100:
            yr += 2000
        mo = _CN_MONTH.get(mo_raw) if mo_raw in _CN_MONTH else int(mo_raw)
        if mo and 1 <= mo <= 12:
            return f'{yr:04d}-{mo:02d}', s

    # 仅月份：一月份 / 1月
    m = re.match(r'^(十二|十一|[一二三四五六七八九十]|\d{1,2})\s*月份?$', s)
    if m:
        mo_raw = m.group(1)
        mo = _CN_MONTH.get(mo_raw) if mo_raw in _CN_MONTH else int(mo_raw)
        yr = int(fallback_year or time.strftime('%Y'))
        if mo and 1 <= mo <= 12:
            return f'{yr:04d}-{mo:02d}', f'{yr % 100:02d}年{_MONTH_CN_LABEL[mo]}'

    return None, s


def classify_sheet(sheet_name):
    """根据工作表名识别 (workshop, energy_type)。"""
    name = (sheet_name or '').strip()
    if '不锈钢' in name or '有色' in name:
        ws = '不锈钢车间'
    elif '碳钢' in name:
        ws = '碳钢车间'
    else:
        return None, None

    if '电' in name:
        et = '电耗'
    elif '氩' in name or '气' in name:
        et = '氩气'
    else:
        return None, None

    return ws, et


def _check_unit_warning(usage, output_inch, unit_consumption):
    """检查台账单耗与 耗量/产能 计算值是否偏差超过 15%（例如分子分母倒置）。"""
    if usage is None or output_inch is None or unit_consumption is None:
        return ''
    if usage <= 0 or output_inch <= 0 or unit_consumption <= 0:
        return ''
    calc = usage / output_inch
    rel_diff = abs(unit_consumption - calc) / max(calc, 1e-9)
    if rel_diff > 0.15:
        return f'台账单耗({unit_consumption:.2f})与耗量/产能({calc:.2f})偏差较大，请核对原始数据'
    return ''


def evaluate_status(energy_type, usage, output_inch, unit_consumption, target_dept, target_company):
    """计算达标状态码与中文标签。"""
    if (usage is None or usage <= 0) and (output_inch is None or output_inch <= 0) and unit_consumption is None:
        return 'pending', '待填报'
    if unit_consumption is None:
        return 'pending', '待填报'
    if energy_type == '电耗':
        if target_company is not None and unit_consumption > target_company:
            return 'bad', '超公司目标'
        if target_dept is not None and unit_consumption > target_dept:
            return 'warn', '超部门目标'
        if target_dept is not None or target_company is not None:
            return 'ok', '达标'
        return 'ok', '已填报'
    else:
        if target_dept is not None and unit_consumption > target_dept:
            return 'bad', '超标'
        if target_dept is not None:
            return 'ok', '达标'
        return 'ok', '已填报'


def _enrich_row(row):
    """为单条数据库记录补充状态、计算单耗与校验提示。"""
    r = dict(row)
    usage = r.get('usage')
    output = r.get('output_inch')
    unit = r.get('unit_consumption')
    if unit is None and usage is not None and output is not None and output > 0:
        unit = round(usage / output, 4)
        r['unit_consumption'] = unit
    if r.get('energy_type') == '氩气':
        if r.get('usage_ton') is None and usage is not None:
            r['usage_ton'] = round(usage / ARGON_M3_PER_TON, 4)
        if r.get('efficiency_inch_per_m3') is None and usage is not None and usage > 0 and output is not None:
            r['efficiency_inch_per_m3'] = round(output / usage, 4)
    st_code, st_label = evaluate_status(
        r.get('energy_type'), usage, output, unit,
        r.get('target_dept'), r.get('target_company'),
    )
    r['status_code'] = st_code
    r['status_label'] = st_label
    r['calc_unit'] = round(usage / output, 4) if (usage is not None and output is not None and output > 0) else None
    r['data_warning'] = _check_unit_warning(usage, output, unit)
    return r


def parse_xlsx(data):
    """解析能源单耗台账 Excel（支持 4 张标准表），返回 (recs, sheet_summary, warnings)。"""
    wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    recs = []
    sheet_summary = []
    warnings = []
    matched_sheets = 0

    for sname in wb.sheetnames:
        ws_name, et_name = classify_sheet(sname)
        if not ws_name or not et_name:
            continue
        matched_sheets += 1
        ws = wb[sname]
        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            continue

        # 定位表头行（前 5 行内包含“月份”）
        header_idx = 0
        for i in range(min(5, len(rows))):
            norms = [_norm_header(x) for x in rows[i]]
            if any('月份' in h or h == '月' for h in norms):
                header_idx = i
                break

        headers = [_norm_header(x) for x in rows[header_idx]]
        col_map = {}
        for idx, h in enumerate(headers):
            if not h:
                continue
            if '月份' in h or h == '月':
                col_map['month'] = idx
            elif '耗电量' in h:
                col_map['usage'] = idx
            elif '抄表用量' in h and '吨' in h:
                col_map['usage_ton'] = idx
            elif '抄表用量' in h:
                col_map['usage'] = idx
            elif '产能' in h:
                col_map['output_inch'] = idx
            elif '电能单耗' in h:
                col_map['unit_consumption'] = idx
            elif '氩气单耗' in h and ('立方米/寸' in h or 'm3/寸' in h.lower()):
                col_map['unit_consumption'] = idx
            elif '氩气单耗' in h and ('寸/立方米' in h or '寸/m3' in h.lower()):
                col_map['efficiency_inch_per_m3'] = idx
            elif '目标' in h and '公司' in h:
                col_map['target_company'] = idx
            elif '目标' in h and '部门' in h:
                col_map['target_dept'] = idx
            elif '目标' in h and 'target_dept' not in col_map:
                col_map['target_dept'] = idx
            elif '备注' in h:
                col_map['remark'] = idx

        if 'month' not in col_map:
            warnings.append(f'工作表「{sname}」未找到“月份”列，已跳过')
            continue

        sheet_count = 0
        for r_idx, row in enumerate(rows[header_idx + 1:], start=header_idx + 2):
            if not row or all(v is None or str(v).strip() == '' for v in row):
                continue
            raw_mo = row[col_map['month']] if col_map['month'] < len(row) else None
            ym, month_label = parse_month(raw_mo)
            if not ym:
                # 跳过合计行或空行
                s_mo = str(raw_mo or '').strip()
                if s_mo and not any(k in s_mo for k in ('合计', '总计', '平均')):
                    warnings.append(f'工作表「{sname}」第 {r_idx} 行月份「{s_mo}」无法识别，已跳过')
                continue

            def _val(key):
                ci = col_map.get(key)
                if ci is None or ci >= len(row):
                    return None
                return _to_float(row[ci])

            usage = _val('usage')
            usage_ton = _val('usage_ton')
            output_inch = _val('output_inch')
            unit_consumption = _val('unit_consumption')
            eff = _val('efficiency_inch_per_m3')
            target_dept = _val('target_dept')
            target_company = _val('target_company')
            remark = ''
            if 'remark' in col_map and col_map['remark'] < len(row) and row[col_map['remark']] is not None:
                remark = str(row[col_map['remark']]).strip()

            # 自动补算缺失衍生指标
            if et_name == '氩气':
                if usage_ton is None and usage is not None:
                    usage_ton = round(usage / ARGON_M3_PER_TON, 4)
                if eff is None and usage is not None and usage > 0 and output_inch is not None:
                    eff = round(output_inch / usage, 4)
            if unit_consumption is None and usage is not None and output_inch is not None and output_inch > 0:
                unit_consumption = round(usage / output_inch, 4)

            warn = _check_unit_warning(usage, output_inch, unit_consumption)
            if warn:
                warnings.append(f'「{sname}」{month_label}：{warn}')

            recs.append({
                'workshop': ws_name,
                'energy_type': et_name,
                'ym': ym,
                'month_label': month_label,
                'usage': usage,
                'usage_ton': usage_ton,
                'output_inch': output_inch,
                'unit_consumption': unit_consumption,
                'efficiency_inch_per_m3': eff,
                'target_dept': target_dept,
                'target_company': target_company,
                'remark': remark,
            })
            sheet_count += 1

        sheet_summary.append({
            'sheet': sname,
            'workshop': ws_name,
            'energy_type': et_name,
            'rows': sheet_count,
        })

    if matched_sheets == 0:
        raise ValueError('未识别到能源台账工作表，请确保工作表名称包含车间（不锈钢/碳钢）及能源类型（电耗/氩气）')
    if not recs:
        raise ValueError('工作表中未解析到有效的月度记录')

    return recs, sheet_summary, warnings


def bulk_upsert(c, recs, who=''):
    ts = now()
    added = 0
    updated = 0
    for r in recs:
        exists = c.execute(
            'SELECT id FROM energy_records WHERE workshop=? AND energy_type=? AND ym=?',
            (r['workshop'], r['energy_type'], r['ym']),
        ).fetchone()
        if exists:
            c.execute('''
UPDATE energy_records SET
 month_label=?, usage=?, usage_ton=?, output_inch=?, unit_consumption=?,
 efficiency_inch_per_m3=?, target_dept=?, target_company=?, remark=?,
 updated_by=?, updated_at=?
WHERE id=?
''', (
                r.get('month_label') or '', r.get('usage'), r.get('usage_ton'),
                r.get('output_inch'), r.get('unit_consumption'),
                r.get('efficiency_inch_per_m3'), r.get('target_dept'),
                r.get('target_company'), r.get('remark') or '',
                who, ts, exists[0],
            ))
            updated += 1
        else:
            c.execute('''
INSERT INTO energy_records(
 workshop, energy_type, ym, month_label, usage, usage_ton, output_inch,
 unit_consumption, efficiency_inch_per_m3, target_dept, target_company,
 remark, updated_by, updated_at
) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
''', (
                r['workshop'], r['energy_type'], r['ym'], r.get('month_label') or '',
                r.get('usage'), r.get('usage_ton'), r.get('output_inch'),
                r.get('unit_consumption'), r.get('efficiency_inch_per_m3'),
                r.get('target_dept'), r.get('target_company'),
                r.get('remark') or '', who, ts,
            ))
            added += 1
    c.commit()
    return {'added': added, 'updated': updated, 'total': added + updated}


def save_record(c, payload, who=''):
    ws = (payload.get('workshop') or '').strip()
    et = (payload.get('energy_type') or '').strip()
    if ws not in WORKSHOPS:
        raise ValueError('车间必须为「不锈钢车间」或「碳钢车间」')
    if et not in ENERGY_TYPES:
        raise ValueError('能源类型必须为「电耗」或「氩气」')
    ym, lbl = parse_month(payload.get('ym') or payload.get('month_label'))
    if not ym:
        raise ValueError('请提供有效的月份（如 2026-01 或 26年一月份）')
    month_label = (payload.get('month_label') or '').strip() or lbl

    usage = _to_float(payload.get('usage'))
    output_inch = _to_float(payload.get('output_inch'))
    unit_consumption = _to_float(payload.get('unit_consumption'))
    usage_ton = _to_float(payload.get('usage_ton'))
    eff = _to_float(payload.get('efficiency_inch_per_m3'))
    target_dept = _to_float(payload.get('target_dept'))
    target_company = _to_float(payload.get('target_company'))
    remark = str(payload.get('remark') or '').strip()

    if unit_consumption is None and usage is not None and output_inch is not None and output_inch > 0:
        unit_consumption = round(usage / output_inch, 4)
    if et == '氩气':
        if usage_ton is None and usage is not None:
            usage_ton = round(usage / ARGON_M3_PER_TON, 4)
        if eff is None and usage is not None and usage > 0 and output_inch is not None:
            eff = round(output_inch / usage, 4)
        target_company = None
    else:
        usage_ton = None
        eff = None

    rec = {
        'workshop': ws, 'energy_type': et, 'ym': ym, 'month_label': month_label,
        'usage': usage, 'usage_ton': usage_ton, 'output_inch': output_inch,
        'unit_consumption': unit_consumption, 'efficiency_inch_per_m3': eff,
        'target_dept': target_dept, 'target_company': target_company, 'remark': remark,
    }
    res = bulk_upsert(c, [rec], who=who)
    row = c.execute(
        'SELECT * FROM energy_records WHERE workshop=? AND energy_type=? AND ym=?',
        (ws, et, ym),
    ).fetchone()
    cols = [d[0] for d in c.execute('SELECT * FROM energy_records LIMIT 0').description]
    return {'saved': _enrich_row(dict(zip(cols, row))), **res}


def delete_records(c, ids):
    if not ids:
        return 0
    q = ','.join('?' for _ in ids)
    cur = c.execute(f'DELETE FROM energy_records WHERE id IN ({q})', ids)
    c.commit()
    return cur.rowcount


def list_records(c, year=None, workshop=None, energy_type=None):
    sql = 'SELECT * FROM energy_records WHERE 1=1'
    params = []
    if year:
        sql += ' AND ym LIKE ?'
        params.append(f'{str(year).strip()}-%')
    if workshop and workshop != 'all':
        sql += ' AND workshop=?'
        params.append(workshop)
    if energy_type and energy_type != 'all':
        sql += ' AND energy_type=?'
        params.append(energy_type)
    sql += ' ORDER BY ym ASC, workshop ASC, energy_type ASC'
    cur = c.execute(sql, params)
    cols = [d[0] for d in cur.description]
    return [_enrich_row(dict(zip(cols, row))) for row in cur.fetchall()]


def list_years(c):
    rows = c.execute('SELECT DISTINCT substr(ym, 1, 4) FROM energy_records ORDER BY 1 DESC').fetchall()
    yrs = [r[0] for r in rows if r[0]]
    return yrs


def build_dashboard(c, year=None, workshop='all'):
    years = list_years(c)
    cur_year = time.strftime('%Y')
    sel_year = str(year).strip() if year else (years[0] if years else cur_year)
    if years and sel_year not in years and not year:
        sel_year = years[0]

    records = list_records(c, year=sel_year)
    by_key = {}
    for r in records:
        by_key[(r['workshop'], r['energy_type'], r['ym'])] = r

    series = []
    for ws, et, sheet_title in SERIES_SPECS:
        if workshop and workshop != 'all' and ws != workshop:
            continue
        months = []
        filled_rows = []
        total_usage = 0.0
        total_usage_ton = 0.0
        total_output = 0.0
        ok_cnt = 0
        warn_cnt = 0
        bad_cnt = 0
        pending_cnt = 0
        latest_target_dept = DEFAULT_TARGETS[(ws, et)]['target_dept']
        latest_target_company = DEFAULT_TARGETS[(ws, et)]['target_company']
        warning_count = 0

        for m in range(1, 13):
            ym = f'{sel_year}-{m:02d}'
            rec = by_key.get((ws, et, ym))
            if rec:
                if rec.get('target_dept') is not None:
                    latest_target_dept = rec['target_dept']
                if rec.get('target_company') is not None:
                    latest_target_company = rec['target_company']
                st = rec['status_code']
                if st == 'pending':
                    pending_cnt += 1
                else:
                    filled_rows.append(rec)
                    if st == 'ok':
                        ok_cnt += 1
                    elif st == 'warn':
                        warn_cnt += 1
                    elif st == 'bad':
                        bad_cnt += 1
                    if rec.get('usage') is not None:
                        total_usage += rec['usage']
                    if rec.get('usage_ton') is not None:
                        total_usage_ton += rec['usage_ton']
                    if rec.get('output_inch') is not None:
                        total_output += rec['output_inch']
                    if rec.get('data_warning'):
                        warning_count += 1
                months.append({
                    'month': m,
                    'ym': ym,
                    'label': f'{m}月',
                    'month_label': rec.get('month_label') or f'{int(sel_year)%100:02d}年{_MONTH_CN_LABEL[m]}',
                    'id': rec['id'],
                    'usage': rec.get('usage'),
                    'usage_ton': rec.get('usage_ton'),
                    'output_inch': rec.get('output_inch'),
                    'unit_consumption': rec.get('unit_consumption'),
                    'calc_unit': rec.get('calc_unit'),
                    'efficiency_inch_per_m3': rec.get('efficiency_inch_per_m3'),
                    'target_dept': rec.get('target_dept'),
                    'target_company': rec.get('target_company'),
                    'status_code': st,
                    'status_label': rec['status_label'],
                    'data_warning': rec.get('data_warning') or '',
                    'remark': rec.get('remark') or '',
                })
            else:
                months.append({
                    'month': m,
                    'ym': ym,
                    'label': f'{m}月',
                    'month_label': f'{int(sel_year)%100:02d}年{_MONTH_CN_LABEL[m]}',
                    'id': None,
                    'usage': None,
                    'usage_ton': None,
                    'output_inch': None,
                    'unit_consumption': None,
                    'calc_unit': None,
                    'efficiency_inch_per_m3': None,
                    'target_dept': latest_target_dept,
                    'target_company': latest_target_company,
                    'status_code': 'empty',
                    'status_label': '未录入',
                    'data_warning': '',
                    'remark': '',
                })

        weighted_unit = round(total_usage / total_output, 3) if total_output > 0 else None
        weighted_eff = round(total_output / total_usage, 3) if (et == '氩气' and total_usage > 0) else None
        latest = filled_rows[-1] if filled_rows else None
        prev = filled_rows[-2] if len(filled_rows) >= 2 else None
        mom_delta = None
        if latest and prev and latest.get('unit_consumption') is not None and prev.get('unit_consumption') is not None:
            mom_delta = round(latest['unit_consumption'] - prev['unit_consumption'], 3)

        filled_cnt = len(filled_rows)
        attainment_rate = round(ok_cnt * 100.0 / filled_cnt, 1) if filled_cnt > 0 else None

        series.append({
            'key': f'{ws}_{et}',
            'workshop': ws,
            'energy_type': et,
            'title': sheet_title,
            'unit_usage': '度' if et == '电耗' else '立方米',
            'unit_ratio': '度/寸' if et == '电耗' else '立方米/寸',
            'target_dept': latest_target_dept,
            'target_company': latest_target_company,
            'latest': latest,
            'mom_delta': mom_delta,
            'totals': {
                'usage': round(total_usage, 2),
                'usage_ton': round(total_usage_ton, 2) if et == '氩气' else None,
                'output_inch': round(total_output, 2),
                'weighted_unit': weighted_unit,
                'weighted_eff': weighted_eff,
                'filled_months': filled_cnt,
                'ok_months': ok_cnt,
                'warn_months': warn_cnt,
                'bad_months': bad_cnt,
                'pending_months': pending_cnt,
                'attainment_rate': attainment_rate,
                'warning_count': warning_count,
            },
            'months': months,
        })

    return {
        'year': sel_year,
        'years': years or [sel_year],
        'workshop': workshop or 'all',
        'series': series,
        'records': [r for r in records if not workshop or workshop == 'all' or r['workshop'] == workshop],
    }


def _style_sheet(ws, headers, col_widths):
    fill = PatternFill('solid', fgColor='1E3A5F')
    font = Font(name='Microsoft YaHei', size=10, bold=True, color='FFFFFF')
    body_font = Font(name='Microsoft YaHei', size=10)
    thin = Side(style='thin', color='CBD5E1')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    ws.append(headers)
    ws.row_dimensions[1].height = 30
    for c_idx in range(1, len(headers) + 1):
        cell = ws.cell(1, c_idx)
        cell.fill = fill
        cell.font = font
        cell.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
        cell.border = border
        ws.column_dimensions[openpyxl.utils.get_column_letter(c_idx)].width = col_widths[c_idx - 1]
    return body_font, border


def build_template_xlsx():
    """生成与《机管部管车间能源单耗台账.xlsx》完全一致的四表导入模板。"""
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    yr_short = int(time.strftime('%Y')) % 100

    for ws_name, et_name, sheet_title in SERIES_SPECS:
        ws = wb.create_sheet(sheet_title)
        t = DEFAULT_TARGETS[(ws_name, et_name)]
        if et_name == '电耗':
            headers = [
                '月份', '耗电量\n(度)', '产能\n（寸）', '电能单耗\n（度/寸）',
                '单耗目标值\n（部门）', '单耗目标值\n（公司）',
            ]
            body_font, border = _style_sheet(ws, headers, [14, 14, 14, 15, 15, 15])
            for m in range(1, 13):
                r = m + 1
                ws.append([
                    f'{yr_short:02d}年{_MONTH_CN_LABEL[m]}',
                    None, None, f'=IF(C{r}>0,ROUND(B{r}/C{r},2),"")',
                    t['target_dept'], t['target_company'],
                ])
                for c_idx in range(1, 7):
                    cell = ws.cell(r, c_idx)
                    cell.font = body_font
                    cell.border = border
                    cell.alignment = Alignment(horizontal='center' if c_idx == 1 else 'right', vertical='center')
        else:
            headers = [
                '月份', '产能\n（寸）', '抄表用量\n（立方米）', '抄表用量\n（吨）',
                '氩气单耗\n（立方米/寸）', '氩气单耗\n（寸/立方米）', '单耗目标值',
            ]
            body_font, border = _style_sheet(ws, headers, [14, 14, 16, 14, 16, 16, 14])
            for m in range(1, 13):
                r = m + 1
                ws.append([
                    f'{yr_short:02d}年{_MONTH_CN_LABEL[m]}',
                    None, None, f'=IF(C{r}>0,ROUND(C{r}/560,2),"")',
                    f'=IF(B{r}>0,ROUND(C{r}/B{r},2),"")',
                    f'=IF(C{r}>0,ROUND(B{r}/C{r},2),"")',
                    t['target_dept'],
                ])
                for c_idx in range(1, 8):
                    cell = ws.cell(r, c_idx)
                    cell.font = body_font
                    cell.border = border
                    cell.alignment = Alignment(horizontal='center' if c_idx == 1 else 'right', vertical='center')

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_export_xlsx(c, year=None):
    """按四表结构导出当前能源台账。"""
    records = list_records(c, year=year)
    grouped = {(ws, et): [] for ws, et, _ in SERIES_SPECS}
    for r in records:
        grouped.setdefault((r['workshop'], r['energy_type']), []).append(r)

    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    for ws_name, et_name, sheet_title in SERIES_SPECS:
        ws = wb.create_sheet(sheet_title)
        rows = grouped.get((ws_name, et_name), [])
        if et_name == '电耗':
            headers = [
                '月份', '耗电量\n(度)', '产能\n（寸）', '电能单耗\n（度/寸）',
                '单耗目标值\n（部门）', '单耗目标值\n（公司）',
            ]
            body_font, border = _style_sheet(ws, headers, [14, 14, 14, 15, 15, 15])
            for idx, r in enumerate(rows, start=2):
                ws.append([
                    r.get('month_label') or r.get('ym'),
                    r.get('usage'), r.get('output_inch'), r.get('unit_consumption'),
                    r.get('target_dept'), r.get('target_company'),
                ])
                for c_idx in range(1, 7):
                    cell = ws.cell(idx, c_idx)
                    cell.font = body_font
                    cell.border = border
                    cell.alignment = Alignment(horizontal='center' if c_idx == 1 else 'right', vertical='center')
        else:
            headers = [
                '月份', '产能\n（寸）', '抄表用量\n（立方米）', '抄表用量\n（吨）',
                '氩气单耗\n（立方米/寸）', '氩气单耗\n（寸/立方米）', '单耗目标值',
            ]
            body_font, border = _style_sheet(ws, headers, [14, 14, 16, 14, 16, 16, 14])
            for idx, r in enumerate(rows, start=2):
                ws.append([
                    r.get('month_label') or r.get('ym'),
                    r.get('output_inch'), r.get('usage'),
                    r.get('usage_ton') if r.get('usage_ton') is not None else (
                        round(r['usage'] / ARGON_M3_PER_TON, 4) if r.get('usage') is not None else None
                    ),
                    r.get('unit_consumption'), r.get('efficiency_inch_per_m3'),
                    r.get('target_dept'),
                ])
                for c_idx in range(1, 8):
                    cell = ws.cell(idx, c_idx)
                    cell.font = body_font
                    cell.border = border
                    cell.alignment = Alignment(horizontal='center' if c_idx == 1 else 'right', vertical='center')

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def install_routes(app_mod):
    """以模块化方式将能源管理数据库初始化与 /api/energy/* 路由挂载到 server.app。"""
    if getattr(app_mod, '_energy_routes_installed', False):
        return
    app_mod._energy_routes_installed = True

    import os
    import traceback
    from urllib.parse import urlparse, parse_qs
    from server import auth as _auth

    orig_init_db = app_mod.init_db

    def _wrapped_init_db():
        orig_init_db()
        c = app_mod.db()
        try:
            init_energy_db(c)
        finally:
            c.close()

    app_mod.init_db = _wrapped_init_db

    Handler = app_mod.Handler
    orig_do_get = Handler.do_GET
    orig_post_inner = Handler._do_POST_inner

    def _energy_do_get(self):
        u = urlparse(self.path)
        p, q = u.path, parse_qs(u.query)
        if not p.startswith('/api/energy/'):
            return orig_do_get(self)
        c = app_mod.db()
        try:
            init_energy_db(c)
            if p == '/api/energy/dashboard':
                year = (q.get('year') or [''])[0].strip() or None
                ws = (q.get('workshop') or ['all'])[0].strip() or 'all'
                ck = ('/api/energy/dashboard', year, ws, app_mod._db_cache_token(c))
                return self.send_cached_json(ck, lambda: {
                    'ok': True, **build_dashboard(c, year=year, workshop=ws),
                })
            if p == '/api/energy/list':
                year = (q.get('year') or [''])[0].strip() or None
                ws = (q.get('workshop') or ['all'])[0].strip() or 'all'
                et = (q.get('energy_type') or ['all'])[0].strip() or 'all'
                return self.send_json({
                    'ok': True,
                    'rows': list_records(c, year=year, workshop=ws, energy_type=et),
                    'years': list_years(c),
                })
            if p == '/api/energy/template':
                return self.send_xlsx(build_template_xlsx(), '机管部管车间能源单耗台账_模板.xlsx')
            if p == '/api/energy/export':
                year = (q.get('year') or [''])[0].strip() or None
                fname = f'机管部管车间能源单耗台账_{year}.xlsx' if year else '机管部管车间能源单耗台账.xlsx'
                return self.send_xlsx(build_export_xlsx(c, year=year), fname)
            return self.send_json({'error': '未知接口 ' + p}, 404)
        finally:
            c.close()

    def _energy_post_inner(self):
        u = urlparse(self.path)
        if not u.path.startswith('/api/energy/'):
            return orig_post_inner(self)
        if not self._same_origin_ok():
            return self.send_json({'error': '跨站请求被拒绝'}, 403)
        c = app_mod.db()
        try:
            init_energy_db(c)
            user = self.sess_user(c)
            if not self.user_can(user, 'energy_edit'):
                return self.send_json(
                    {'error': '无「%s」权限，请联系管理员开通' % _auth.PERM_NAMES.get('energy_edit', '能源管理')},
                    403,
                )
            who = user['name'] if user else self.who()
            if u.path == '/api/energy/import_xlsx':
                parsed = self.parse_multipart()
                if parsed is None:
                    return self.send_json({'error': '需要 multipart/form-data'}, 400)
                _, files = parsed
                if 'file' not in files:
                    return self.send_json({'error': '缺少 file 字段'}, 400)
                fn, data = files['file']
                try:
                    recs, sheets, warnings = parse_xlsx(data)
                except Exception as e:
                    return self.send_json({'ok': False, 'error': '能源台账解析失败：' + str(e)}, 400)
                res = bulk_upsert(c, recs, who=who)
                app_mod.log_event(
                    c, '', '导入',
                    '能源单耗台账 xlsx：' + os.path.basename(fn) +
                    '（新增 %d / 更新 %d / 工作表 %d）' % (res['added'], res['updated'], len(sheets)),
                    who,
                )
                return self.send_json({'ok': True, **res, 'sheets': sheets, 'warnings': warnings})
            if u.path == '/api/energy/save':
                res = save_record(c, self.body_json() or {}, who=who)
                app_mod.log_event(
                    c, '', '能源',
                    '保存能源台账：%s %s %s' % (
                        res['saved']['workshop'], res['saved']['energy_type'], res['saved']['ym']),
                    who,
                )
                return self.send_json({'ok': True, **res})
            if u.path == '/api/energy/delete':
                ids = app_mod._safe_int_ids((self.body_json() or {}).get('ids'))
                deleted = delete_records(c, ids)
                app_mod.log_event(c, '', '能源', '删除能源台账 %d 条' % deleted, who)
                return self.send_json({'ok': True, 'deleted': deleted})
            return self.send_json({'error': '未知接口 ' + u.path}, 404)
        except ValueError as e:
            return self.send_json({'ok': False, 'error': str(e)}, 400)
        except Exception as e:
            traceback.print_exc()
            return self.send_json({'ok': False, 'error': str(e)}, 500)
        finally:
            c.close()

    Handler.do_GET = _energy_do_get
    Handler._do_POST_inner = _energy_post_inner
