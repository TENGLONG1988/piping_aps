# -*- coding: utf-8 -*-
"""按切割计划口径计算 P 列 DIN，并生成逐行核算清单与分组汇总。

分流阈值、端面口径、列位、枚举上限全部从 spec/rules.json 读取。
支持 J 列数量展开（instance_expand_by_quantity）。
用法: python -m engine run din-calc --working <列已准备> --output <DIN已计算> --ledger <核算清单>
"""
import sys
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment
from collections import Counter

from . import load_spec, col_of


def best_plan(segs, limit):
    """返回 (最少切割次数, 各段承担次数列表)；端面代码只读，只调段序与朝向。"""
    from .cutting_plan import best_plan as _readonly_best_plan
    return _readonly_best_plan(segs, limit)


def _parse_qty(val):
    if val in (None, ''):
        return 1
    q = int(float(val))
    if q < 1:
        raise ValueError('J 列数量必须 >= 1，实际为 %r' % (val,))
    return q


def _parse_endpoints(h_val, sep):
    parts = [p.strip() for p in str(h_val or '').split(sep) if p.strip()]
    if len(parts) < 2:
        raise ValueError('H 列端面代码格式非法: %r' % (h_val,))
    return tuple(sorted(parts[:2]))


def main(src, out, audit, rules=None):
    rules = rules or load_spec()
    cols, din = rules['columns'], rules['din']
    sheet = cols['sheet_cutting']
    cA = col_of(rules, 'A'); cB = col_of(rules, 'B'); cE = col_of(rules, 'E')
    cG = col_of(rules, 'G'); cH = col_of(rules, 'H'); cI = col_of(rules, 'I')
    cJ = col_of(rules, 'J'); cO = col_of(rules, 'O'); cP = col_of(rules, 'P')
    drow, hdr = cols['data_row'], cols['header_row']
    threshold = din['split_threshold_d']
    enum_limit = din['enum_limit']
    sep = rules['parse']['spool_separator']
    expand_qty = bool(rules.get('aps', {}).get('instance_expand_by_quantity', True))

    wb = openpyxl.load_workbook(src)
    if sheet not in wb.sheetnames:
        sys.exit('缺少子表: ' + sheet)
    ws = wb[sheet]
    wb_val = openpyxl.load_workbook(src, data_only=True, read_only=True)
    try:
        wsv = wb_val[sheet]
        val_rows = {}
        max_col = max(cO, cJ)
        for r_idx, row_vals in enumerate(
            wsv.iter_rows(min_row=drow, max_row=ws.max_row, max_col=max_col, values_only=True),
            start=drow,
        ):
            d_val = row_vals[cO - 1] if len(row_vals) >= cO else None
            j_val = row_vals[cJ - 1] if len(row_vals) >= cJ else None
            val_rows[r_idx] = (d_val, j_val)
    finally:
        wb_val.close()

    groups, cur = [], None
    for r in range(drow, ws.max_row + 1):
        a = ws.cell(row=r, column=cA).value
        g = ws.cell(row=r, column=cG).value
        h = ws.cell(row=r, column=cH).value
        d, j_raw = val_rows.get(r, (None, None))
        qty = _parse_qty(j_raw) if expand_qty else 1
        if a is not None:
            cur = {'r': r, 'mat': ws.cell(row=r, column=cB).value,
                   'len': ws.cell(row=r, column=cE).value, 'rows': [], 'instances': []}
            groups.append(cur)
        if g is not None and cur is not None:
            row_item = {'r': r, 'g': g, 'h': h,
                        'len': ws.cell(row=r, column=cI).value, 'd': d, 'qty': qty}
            row_idx = len(cur['rows'])
            cur['rows'].append(row_item)
            for _ in range(qty):
                cur['instances'].append((row_idx, row_item))

    records = []
    for x in groups:
        if not x['instances']:
            continue
        ds = set(float(z['d']) for z in x['rows'])
        mode = '无齿锯' if max(ds) <= threshold else '等离子切割机'
        n_inst = len(x['instances'])
        segs = [_parse_endpoints(inst['h'], sep) for _, inst in x['instances']]
        ends = [e for seg in segs for e in seg]
        k_be = sum(1 for e in ends if e == 'BE')
        if mode == '无齿锯':
            cuts, loads = n_inst, [1] * n_inst
            note = din['saw_rule']
        else:
            cuts, loads = best_plan(segs, enum_limit)
            note = '首端 PE 免切 / 尾端必切 1 次 / 内部 PE-PE 连接 1 次算给前一根 / 含 BE 连接 2 次各 1；管材可对调重排取最少切割次数'

        row_din = [0.0] * len(x['rows'])
        for inst_i, (row_idx, inst) in enumerate(x['instances']):
            row_din[row_idx] += float(inst['d']) * loads[inst_i]

        for idx, z in enumerate(x['rows']):
            dval = row_din[idx]
            ws.cell(row=z['r'], column=cP).value = dval
            ws.cell(row=z['r'], column=cP).alignment = Alignment(horizontal='center')
            records.append({
                '组起始行': x['r'], '型号': x['mat'], '母料长度': x['len'],
                '组段数': n_inst, '组内序号': idx + 1, '行号': z['r'],
                '图号': z['g'], 'H列代码': z['h'], '下料长度': z['len'],
                'd': z['d'], '设备': mode, '组BE端面数': k_be,
                '组切割次数': cuts, 'DIN': dval, '判定说明': note,
            })

    ws.cell(row=hdr, column=cP).font = Font(bold=True)
    wb.save(out)

    aw = openpyxl.Workbook()
    sh = aw.active
    sh.title = 'DIN逐行核算'
    heads = list(records[0].keys()) if records else [
        '组起始行', '型号', '母料长度', '组段数', '组内序号', '行号', '图号',
        'H列代码', '下料长度', 'd', '设备', '组BE端面数', '组切割次数', 'DIN', '判定说明'
    ]
    sh.append(heads)
    blue = rules['worker_sheet']['colors']['primary'].lstrip('#')
    for c in range(1, len(heads) + 1):
        sh.cell(row=1, column=c).font = Font(bold=True, color='FFFFFF')
        sh.cell(row=1, column=c).fill = PatternFill('solid', start_color=blue)
        sh.cell(row=1, column=c).alignment = Alignment(horizontal='center')
    for rec in records:
        sh.append([rec[h] for h in heads])
    sh.freeze_panes = 'A2'
    sh.auto_filter.ref = 'A1:%s%d' % (openpyxl.utils.get_column_letter(len(heads)), len(records) + 1)
    for i, w in enumerate([12, 16, 12, 10, 10, 8, 18, 12, 12, 8, 16, 12, 12, 8, 70], start=1):
        sh.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w

    sh2 = aw.create_sheet('分组汇总')
    sh2.append(['组起始行', '型号', '母料长度', '段数', 'd', '设备', 'BE端面数', '组切割次数', '组DIN合计'])
    for c in range(1, 10):
        sh2.cell(row=1, column=c).font = Font(bold=True, color='FFFFFF')
        sh2.cell(row=1, column=c).fill = PatternFill('solid', start_color=blue)
        sh2.cell(row=1, column=c).alignment = Alignment(horizontal='center')
    for x in groups:
        rs = [r for r in records if r['组起始行'] == x['r']]
        if not rs:
            continue
        sh2.append([x['r'], x['mat'], x['len'], sum(z['qty'] for z in x['rows']), rs[0]['d'], rs[0]['设备'],
                    rs[0]['组BE端面数'], rs[0]['组切割次数'], sum(r['DIN'] for r in rs)])
    sh2.freeze_panes = 'A2'
    for i, w in enumerate([12, 16, 12, 8, 8, 16, 12, 12, 12], start=1):
        sh2.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w
    aw.save(audit)

    res = {'ROWS': len(records), 'INSTANCES': sum(len(x['instances']) for x in groups),
           'GROUPS': len([x for x in groups if x['instances']]),
           'DIN_SUM': sum(r['DIN'] for r in records),
           'MODE': dict(Counter(r['设备'] for r in records)),
           'DIN_DIST': dict(Counter(r['DIN'] for r in records))}
    print('ROWS', res['ROWS'], 'INSTANCES', res['INSTANCES'])
    print('GROUPS', res['GROUPS'])
    print('DIN_SUM', res['DIN_SUM'])
    print('DIN_DIST', res['DIN_DIST'])
    print('MODE', res['MODE'])
    print('OUT', out)
    print('AUDIT', audit)
    return res


if __name__ == '__main__':
    if len(sys.argv) != 4:
        sys.exit('用法: calc_din.py <列已准备> <DIN已计算> <核算清单>')
    main(sys.argv[1], sys.argv[2], sys.argv[3])
