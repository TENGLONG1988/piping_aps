# -*- coding: utf-8 -*-
"""工人版派工单阶段（全动态生成，彻底解耦 aps_web/seed.js）。

口径：
- 每台物理设备一张下发单，派工与原料切割卡合并；
- 每根原料一个原料块，块内按 CP-SAT 与 O(n) 段序优化后的真实刀次/段序逐行输出；
- 原料级信息（原料编号、材质、d、母料长、计划开始/结束、总切割次数、托盘、优先级）
  仅在原料块首行写全，后续段行留空；
- 余料入库编号按原料一根，留在原料块首行供现场回填，末行剩余长度即该原料余料长度。
"""
import os, sys, json, io
from collections import defaultdict
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

from . import load_spec


def endpoint_action(code, saw, rules):
    words = rules['worker_sheet']['endpoint_action_words']
    c = str(code or '').strip().upper()
    if saw and c == 'BE':
        return words['saw_BE']
    return words.get(c, str(code or '-'))


def build_detail_rows(data, rules=None):
    """从 aps_result.json 动态构造所有排程明细行，供派工单导出与后端入库共用。"""
    rules = rules or load_spec()
    assigns = data.get('assigns') or []
    raws = {r['no']: r for r in (data.get('raws') or [])}
    out = []

    for a in sorted(assigns, key=lambda x: (x.get('machine_unit', x['device']), x['start'], x['raw'])):
        no = a['raw']
        raw = raws.get(no)
        if not raw:
            continue
        rows = raw.get('rows') or []
        order = raw.get('order') or list(range(len(rows)))
        flips = raw.get('flips') or ['原向'] * len(order)
        oriented = raw.get('oriented_codes') or [
            tuple((str(z.get('h', '')).split('-') + ['BE', 'BE'])[:2]) for z in rows
        ]
        rawlen = float(raw.get('rawlen') or 0)
        trays = sorted({str(z.get('tray') or '') for z in rows if z.get('tray')})
        seqs = [z.get('seq') for z in rows if z.get('seq') is not None]
        prio = min(seqs) if seqs else ''
        dev_name = a.get('machine_unit') or a['device']
        saw = ('锯' in dev_name)
        acc = 0.0

        for cut_idx, orig_idx in enumerate(order, start=1):
            z = rows[orig_idx]
            seg_len = float(z.get('len') or 0)
            acc = round(acc + seg_len, 3)
            rem = max(0.0, round(rawlen - acc, 3))
            left_c, right_c = oriented[cut_idx - 1]
            out.append({
                '设备': dev_name,
                '设备类型': a['device'],
                '原料编号': no,
                '材质': str(raw.get('mat') or ''),
                'd': raw.get('d'),
                '母料长': rawlen,
                '计划开始': a.get('start_hhmm') or '',
                '计划结束': a.get('end_hhmm') or '',
                '总切割次数': raw.get('cuts', len(order)),
                '托盘': '/'.join(trays),
                '优先级': prio,
                '刀次': cut_idx,
                '图号': str(z.get('g') or ''),
                '下料长度': seg_len,
                '左端': left_c,
                '右端': right_c,
                '左端动作': endpoint_action(left_c, saw, rules),
                '右端动作': endpoint_action(right_c, saw, rules),
                '朝向': flips[cut_idx - 1],
                '累计长度': acc,
                '剩余长度': rem,
                '块首行': cut_idx == 1,
                '原料余料长': raw.get('remnant_len', rem),
                '开机人数': a.get('crew', 1),
            })
    return out


def main(result_path, out_path, rules=None, project_name=None):
    rules = rules or load_spec()
    ws_rule = rules['worker_sheet']
    cols = ws_rule['columns']
    grid = ws_rule['colors']['grid'].lstrip('#')
    data = json.load(io.open(result_path, encoding='utf-8'))
    detail_list = build_detail_rows(data, rules)

    by_dev = defaultdict(list)
    for item in detail_list:
        by_dev[item['设备']].append(item)

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    thin = Side(style='thin', color=grid)
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    head_fill = PatternFill('solid', start_color='F2F4F7')

    plan_date = data.get('plan_date') or '未指定'
    proj = project_name or data.get('workshop') or '管道预制'
    detail_rows = 0

    for dev, rows in by_dev.items():
        # Excel 子表名最长 31 字符
        sheet_title = ('派工-' + dev)[:31]
        sh = wb.create_sheet(sheet_title)
        raw_cnt = len({r['原料编号'] for r in rows})
        crew_max = max([r['开机人数'] for r in rows] or [1])
        sh.append(['切割计划 · %s    工程/车间: %s  班次日: %s  开机人数: %d  原料数: %d' %
                   (dev, proj, plan_date, crew_max, raw_cnt)])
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

        r_idx = 4
        for z in rows:
            row = [None] * len(cols)
            row[0] = detail_rows + 1
            if z['块首行']:
                row[1] = z['原料编号']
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
            row[13] = z['左端动作']
            row[14] = z['右端动作']
            row[15] = z['朝向']
            row[16] = z['累计长度']
            row[17] = z['剩余长度']
            sh.append(row)
            for c in range(1, len(cols) + 1):
                sh.cell(row=r_idx, column=c).border = border
            detail_rows += 1
            r_idx += 1

        sh.freeze_panes = 'A4'
        sh.auto_filter.ref = 'A3:%s3' % openpyxl.utils.get_column_letter(len(cols))
        for i, w in enumerate([6, 14, 14, 6, 10, 10, 10, 10, 10, 8, 6, 18, 10, 20, 20, 8, 10, 10, 10, 10, 10, 14, 14], start=1):
            sh.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w

    # 托盘齐套交接单（带真实权重与逾期分钟）
    sh = wb.create_sheet('托盘齐套交接单')
    sh.append(['托盘号', '齐套时间', '需求日期', '权重', '逾期分钟', '交接确认'])
    for c in range(1, 7):
        sh.cell(row=1, column=c).font = Font(bold=True)
        sh.cell(row=1, column=c).fill = head_fill
    demands = data.get('tray_demands') or {}
    lates = data.get('tray_late_min') or {}
    for t, tm in data.get('tray_kit', {}).items():
        info = demands.get(t) or {}
        sh.append([t, tm, info.get('date') or '', info.get('weight', 1), lates.get(t, 0), None])

    # 使用说明
    sh = wb.create_sheet('使用说明')
    for line in [
        '每台物理设备一张下发单，派工与原料切割卡合并（由 APS 结果动态生成，无静态种子依赖）。',
        '材料信息按原料块首行写全，后续刀次行只写刀次级列。',
        '每根原料只有一根余料，余料入库编号按原料一个，写在原料块首行。',
        '无齿锯段坡口由配套坡口机加工，不写斜切。',
        '求解引擎：' + str(data.get('engine', '')) + '，状态：' + str(data.get('solver_status', '')),
        '口径来源 spec/rules.json，版本 ' + str(data.get('spec_version', '')),
    ]:
        sh.append([line])

    os.makedirs(os.path.dirname(out_path) or '.', exist_ok=True)
    wb.save(out_path)
    print('OUT', out_path)
    print('SHEETS', wb.sheetnames)
    print('DETAIL_ROWS', detail_rows)
    return {'detail_rows': detail_rows, 'sheets': wb.sheetnames, 'raw_count': len(data.get('assigns') or [])}


if __name__ == '__main__':
    if len(sys.argv) != 3:
        sys.exit('用法: worker_sheet.py <aps_result.json> <派工单.xlsx>')
    main(sys.argv[1], sys.argv[2])
