# -*- coding: utf-8 -*-
"""工人版派工单阶段：把 APS 结果（aps_result.json）排成 J001 式两级表头下发单。

口径：每根原料一个原料块，块内按实际优化切割段序逐刀次写，原料级信息（原料编号、
材质、d、母料长、计划时间、总切割次数、托盘、优先级）只在块首行写全，
后续刀次行留空。余料入库编号按原料一根，写在原料块首行。
不再依赖 aps_web/seed.js 或硬编码批次名称；支持跨日时间格式（D2 01:30）与同型多机标识（#1/#2）。
"""
import os, sys, json, io
from collections import defaultdict
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

from . import load_spec


def endpoint_action(code, saw, rules):
    words = rules['worker_sheet']['endpoint_action_words']
    if saw and code == 'BE':
        return words['saw_BE']
    return words.get(code, str(code or ''))



_TIER_SHORT = {
    'T1': 'T1-涂塑/FBE',
    'T2': 'T2-内环氧/镀锌/酸洗',
    'T3': 'T3-常规',
}


def _split_composite_tray(val):
    s = str(val or '').strip()
    if '::' in s:
        base, tag = s.rsplit('::', 1)
        tag_u = tag.strip().upper()
        return base.strip(), _TIER_SHORT.get(tag_u, tag_u)
    return s, ''

def _hhmm(minute, daily_win=660):
    m = int(minute or 0)
    dw = int(daily_win or 0)
    if dw > 0 and m >= dw:
        day = m // dw
        tod = m % dw
        return 'D%d %02d:%02d' % (day + 1, tod // 60, tod % 60)
    return '%02d:%02d' % (m // 60, m % 60)


def _split_ends(h_val, sep, orient):
    parts = [p.strip() for p in str(h_val or '').split(sep) if p.strip()]
    if len(parts) >= 2:
        l_code, r_code = parts[0], parts[1]
    elif len(parts) == 1:
        l_code, r_code = parts[0], parts[0]
    else:
        l_code, r_code = '-', '-'
    if orient == '对调':
        return r_code, l_code
    return l_code, r_code


def _order_devices(keys):
    dev_order = ['无齿锯', '小相贯线切割机', '大相贯线切割机', '磁力火焰气割机']
    def _rank(name):
        base = name.split('#', 1)[0]
        idx = dev_order.index(base) if base in dev_order else len(dev_order)
        return (idx, name)
    return sorted(keys, key=_rank)


def build_detail_rows(data, rules=None):
    """从 aps_result.json 字典构建标准派工刀次行列表，供后端落库 detail_rows 与派工单复用。"""
    rules = rules or load_spec()
    sep = rules['parse']['spool_separator']
    daily_win = int(rules.get('aps', {}).get('calendar', {}).get('daily_window_min', 660))
    raws = {r['no']: r for r in (data.get('raws') or [])}
    by_dev = defaultdict(list)
    for a in (data.get('assigns') or []):
        no = a['raw']
        if no in raws:
            label = a.get('machine') or a['device']
            by_dev[label].append((no, a, raws[no]))
    for dev in by_dev:
        by_dev[dev].sort(key=lambda x: (x[1].get('start', 0), x[0]))
    ordered = _order_devices(by_dev.keys())
    out = []
    for dev in ordered:
        saw = dev.split('#', 1)[0] == '无齿锯'
        for no, a, raw in by_dev.get(dev, []):
            rows = raw.get('rows') or []
            cut_order = raw.get('order') or list(range(len(rows)))
            flips = raw.get('flips') or ['原向'] * len(rows)
            p_start = _hhmm(a.get('start', 0), daily_win)
            p_end = _hhmm(a.get('end', 0), daily_win)
            mother_len = float(raw.get('rawlen') or 0)
            remain = mother_len
            mat_str = str(raw.get('mat') or '')
            d_val = float(raw.get('d') or 0)
            for cut_idx, orig_idx in enumerate(cut_order):
                z = rows[orig_idx]
                seg_l = float(z.get('len') or 0)
                remain = max(0.0, round(remain - seg_l, 2))
                orient = flips[cut_idx] if cut_idx < len(flips) else '原向'
                l_code, r_code = _split_ends(z.get('h'), sep, orient)
                l_act = endpoint_action(l_code, saw, rules)
                r_act = endpoint_action(r_code, saw, rules)
                ep = '%s / %s' % (l_act, r_act)
                out.append({
                    'device': dev,
                    'raw_no': no,
                    'cut_no': cut_idx + 1,
                    'drawing': str(z.get('g') or ''),
                    'seg_len': seg_l,
                    'endpoint': ep,
                    'left_end': l_act,
                    'right_end': r_act,
                    'orient': orient,
                    'plan_start': p_start,
                    'plan_end': p_end,
                    'material': mat_str,
                    'd': d_val,
                    'mother_len': mother_len,
                    'remain_len': remain,
                })
    return out


def main(result_path, out_path, rules=None):
    rules = rules or load_spec()
    ws_rule = rules['worker_sheet']
    cols = ws_rule['columns']
    grid = ws_rule['colors']['grid'].lstrip('#')
    sep = rules['parse']['spool_separator']
    daily_win = int(rules.get('aps', {}).get('calendar', {}).get('daily_window_min', 660))

    with io.open(result_path, encoding='utf-8') as _f:
        data = json.load(_f)
    raws = {r['no']: r for r in data['raws']}
    batch_label = data.get('batch') or os.path.splitext(os.path.basename(result_path))[0]
    shift_date = rules.get('aps', {}).get('schedule_date') or '排产基准日'

    dev_short = {
        '无齿锯': '无齿锯',
        '小相贯线切割机': '小相贯线切割',
        '大相贯线切割机': '大相贯线切割',
        '磁力火焰气割机': '磁力火焰气割',
    }
    by_dev = defaultdict(list)
    for a in data['assigns']:
        no = a['raw']
        if no in raws:
            label = a.get('machine') or a['device']
            by_dev[label].append((no, a, raws[no]))
    for dev in by_dev:
        by_dev[dev].sort(key=lambda x: (x[1].get('start', 0), x[0]))

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    thin = Side(style='thin', color=grid)
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    head_fill = PatternFill('solid', start_color='F2F4F7')
    ordered = _order_devices(by_dev.keys())

    detail_rows = 0
    for dev in ordered:
        gids = by_dev.get(dev, [])
        base_dev, _, suffix = dev.partition('#')
        short = dev_short.get(base_dev, base_dev) + (('#' + suffix) if suffix else '')
        sh = wb.create_sheet(('派工-' + short)[:31])
        max_crew = max([a.get('crew', 1) for _, a, _ in gids] or [1])
        sh.append(['切割计划 · %s    工程: %s  班次日: %s  开机人数: %d  原料数: %d' %
                   (dev, batch_label, shift_date, max_crew, len(gids))])
        sh.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(cols))
        sh.cell(row=1, column=1).font = Font(bold=True, size=12)
        groups_head = ['序号'] + ['材料'] + [None] * 8 + ['零件'] + [None] * 7 + ['现场签认'] + [None] * 4
        sh.append(groups_head)
        sh.merge_cells(start_row=2, start_column=2, end_row=2, end_column=10)
        sh.merge_cells(start_row=2, start_column=11, end_row=2, end_column=18)
        sh.merge_cells(start_row=2, start_column=19, end_row=2, end_column=23)
        for c in (1, 2, 11, 19):
            sh.cell(row=2, column=c).font = Font(bold=True)
            sh.cell(row=2, column=c).alignment = Alignment(horizontal='center')
        sh.append(cols)
        for c in range(1, len(cols) + 1):
            cell = sh.cell(row=3, column=c)
            cell.font = Font(bold=True)
            cell.fill = head_fill
            cell.alignment = Alignment(horizontal='center')
            cell.border = border
        r = 4
        saw = base_dev == '无齿锯'
        for no, a, raw in gids:
            rows = raw.get('rows') or []
            cut_order = raw.get('order') or list(range(len(rows)))
            flips = raw.get('flips') or ['原向'] * len(rows)
            rawlen = float(raw.get('rawlen') or 0)
            cum_len = 0.0
            first = True
            for cut_idx, orig_idx in enumerate(cut_order):
                z = rows[orig_idx]
                orient = flips[cut_idx] if cut_idx < len(flips) else '原向'
                seg_len = float(z.get('len') or 0)
                cum_len += seg_len
                rem_len = max(0.0, rawlen - cum_len) if rawlen > 0 else None
                l_code, r_code = _split_ends(z.get('h'), sep, orient)
                row = [None] * len(cols)
                row[0] = detail_rows + 1
                if first:
                    row[1] = raw.get('model') or no
                    row[2] = raw.get('mat')
                    row[3] = raw.get('d')
                    row[4] = raw.get('rawlen')
                    row[5] = _hhmm(a.get('start', 0), daily_win)
                    row[6] = _hhmm(a.get('end', 0), daily_win)
                    row[7] = raw.get('cuts')
                    base_tray, tier_lbl = _split_composite_tray(z.get('tray'))
                    row[8] = base_tray
                    row[9] = ('%s (%s)' % (z.get('seq'), tier_lbl.split('-')[0])) if (tier_lbl and z.get('seq') is not None) else z.get('seq')
                row[10] = cut_idx + 1
                row[11] = z.get('g')
                row[12] = z.get('len')
                row[13] = endpoint_action(l_code, saw, rules)
                row[14] = endpoint_action(r_code, saw, rules)
                row[15] = orient
                row[16] = round(cum_len, 2)
                row[17] = round(rem_len, 2) if rem_len is not None else None
                sh.append(row)
                for c in range(1, len(cols) + 1):
                    sh.cell(row=r, column=c).border = border
                detail_rows += 1
                r += 1
                first = False
        sh.freeze_panes = 'A4'
        sh.auto_filter.ref = 'A3:%s3' % openpyxl.utils.get_column_letter(len(cols))
        for i, w in enumerate([6, 14, 10, 6, 10, 10, 10, 10, 8, 8, 6, 18, 10, 20, 20, 8, 10, 10, 10, 10, 10, 14, 14], start=1):
            sh.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w

    sh = wb.create_sheet('托盘齐套交接单')
    sh.append(['托盘号', '齐套时间', '权重', '交接确认', '内表面处理档位明细'])
    for c in range(1, 6):
        sh.cell(row=1, column=c).font = Font(bold=True)
        sh.cell(row=1, column=c).fill = head_fill
    weights = data.get('tray_weights') or {}
    agg_kit = {}
    for t, tm in data.get('tray_kit', {}).items():
        base_t, tier_lbl = _split_composite_tray(t)
        w = weights.get(str(t), 1)
        rec = agg_kit.setdefault(base_t, {'tm': tm, 'w': w, 'tiers': []})
        if str(tm or '') > str(rec['tm'] or ''):
            rec['tm'] = tm
        if float(w or 0) > float(rec['w'] or 0):
            rec['w'] = w
        if tier_lbl:
            rec['tiers'].append('%s(%s)' % (tier_lbl.split('-')[0], tm))
    for base_t, rec in agg_kit.items():
        sh.append([base_t, rec['tm'], rec['w'], None, ' / '.join(sorted(rec['tiers']))])

    sh = wb.create_sheet('使用说明')
    for line in ['每台设备一张下发单，派工与原料切割卡合并。',
                 '材料信息按原料块首行写全，后续刀次行只写刀次级列。',
                 '每根原料只有一根余料，余料入库编号按原料一个，写在原料块首行。',
                 '无齿锯段坡口由配套坡口机加工，不写斜切。',
                 '口径来源 spec/rules.json，版本 ' + data.get('spec_version', '')]:
        sh.append([line])
    wb.save(out_path)
    print('OUT', out_path)
    print('SHEETS', wb.sheetnames)
    print('DETAIL_ROWS', detail_rows)
    return {'detail_rows': detail_rows, 'sheets': wb.sheetnames}


if __name__ == '__main__':
    if len(sys.argv) != 3:
        sys.exit('用法: worker_sheet.py <aps_result.json> <派工单.xlsx>')
    main(sys.argv[1], sys.argv[2])
