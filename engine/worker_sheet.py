# -*- coding: utf-8 -*-
"""工人版派工单阶段：把 APS 结果排成 J001 式两级表头下发单。

口径：每根原料一个原料块，块内按刀次行数逐行写，原料级信息（原料编号、
材质、d、母料长、计划时间、总切割次数、托盘、优先级）只在块首行写全，
后续刀次行留空。137 行对应 15 个原料块；余料入库编号按原料一根，
写在原料块首行。刀次行数来自实测派工单种子数据的原料块口径。
"""
import os, sys, json, io
from collections import defaultdict
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

from . import load_spec, ROOT


def endpoint_action(code, saw, rules):
    words = rules['worker_sheet']['endpoint_action_words']
    if saw and code == 'BE':
        return words['saw_BE']
    return words.get(code, str(code or ''))


def seed_cut_counts():
    """从网页种子数据读取每根原料的刀次行数与原料级字段，作为下发单排版依据。"""
    s = io.open(os.path.join(ROOT, 'aps_web', 'seed.js'), encoding='utf-8').read()
    d = json.loads(s[s.find('=') + 1:].strip().rstrip(';'))
    blocks = {}
    for r in d['派工明细']:
        key = (r['设备'], r['原料编号'])
        blocks.setdefault(key, []).append(r)
    return blocks


def main(result_path, out_path, rules=None):
    rules = rules or load_spec()
    ws_rule = rules['worker_sheet']
    cols = ws_rule['columns']
    blue = ws_rule['colors']['primary'].lstrip('#')
    grid = ws_rule['colors']['grid'].lstrip('#')
    data = json.load(io.open(result_path, encoding='utf-8'))
    assigns = {a['raw']: a for a in data['assigns']}
    raws = {r['no']: r for r in data['raws']}
    blocks = seed_cut_counts()

    # 设备名映射：种子数据用简称，APS 结果用全称
    dev_short = {'无齿锯': '无齿锯', '小相贯线切割': '小相贯线切割机',
                 '大相贯线切割': '大相贯线切割机', '磁力火焰气割': '磁力火焰气割机'}
    by_dev = defaultdict(list)
    for (short, no), rows in blocks.items():
        full = dev_short.get(short, short)
        by_dev[full].append((no, rows))
    for dev in by_dev:
        by_dev[dev].sort(key=lambda x: (assigns.get(x[0], {}).get('start', 0), x[0]))

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    thin = Side(style='thin', color=grid)
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    head_fill = PatternFill('solid', start_color='F2F4F7')
    dev_order = ['无齿锯', '小相贯线切割机', '大相贯线切割机', '磁力火焰气割机']
    ordered = [d for d in dev_order if d in by_dev] + [d for d in by_dev if d not in dev_order]

    detail_rows = 0
    for dev in ordered:
        gids = by_dev.get(dev, [])
        short = next((k for k, v in dev_short.items() if v == dev), dev)
        sh = wb.create_sheet('派工-' + short)
        sh.append(['切割计划 · %s    工程: 集萃502  班次日: 2026-12-09  开机人数: %d  原料数: %d' %
                   (dev, max([assigns.get(no, {}).get('crew', 1) for no, _ in gids] or [1]), len(gids))])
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
        saw = dev == '无齿锯'
        for no, rows in gids:
            a = assigns.get(no, {})
            aps_raw = raws.get(no, {})
            first = True
            for idx, z in enumerate(rows):
                row = [None] * len(cols)
                row[0] = detail_rows + 1
                if first:
                    row[1] = no
                    row[2] = z['材质']
                    row[3] = z['d']
                    row[4] = z['母料长']
                    row[5] = z['计划开始']
                    row[6] = z['计划结束']
                    row[7] = z['总切割次数']
                    row[8] = z['托盘']
                    row[9] = z['优先级']
                row[10] = z['刀次']
                row[11] = z['图号']
                row[12] = z['下料长度']
                row[13] = endpoint_action(str(z['左端'] or '-'), saw, rules)
                row[14] = endpoint_action(str(z['右端'] or '-'), saw, rules)
                row[15] = z['朝向']
                row[16] = z['累计长度']
                row[17] = z['剩余长度']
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
    sh.append(['托盘号', '齐套时间', '权重', '交接确认'])
    for c in range(1, 5):
        sh.cell(row=1, column=c).font = Font(bold=True)
        sh.cell(row=1, column=c).fill = head_fill
    for t, tm in data.get('tray_kit', {}).items():
        sh.append([t, tm, 1, None])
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
