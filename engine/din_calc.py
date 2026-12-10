# -*- coding: utf-8 -*-
"""按切割计划口径计算 P 列 DIN，并生成逐行核算清单与分组汇总。

分流阈值、端面口径、列位、枚举上限全部从 spec/rules.json 读取。
用法: python -m engine run din-calc --working <列已准备> --output <DIN已计算> --ledger <核算清单>
"""
import sys
import itertools
import re
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment
from collections import Counter

from . import load_spec, col_of


def best_plan(segs, limit):
    """返回 (最少切割次数, 各段承担次数列表)；段序与朝向均可对调。"""
    n = len(segs)
    if n <= limit:
        best = None
        for order in itertools.permutations(range(n)):
            for flips in itertools.product([0, 1], repeat=n):
                L, R = [], []
                for i in order:
                    a, b = segs[i]
                    L.append(b if flips[i] else a)
                    R.append(a if flips[i] else b)
                cuts, load = 0, [0] * n
                if L[0] != 'PE':
                    cuts += 1
                    load[0] += 1
                for j in range(n - 1):
                    if R[j] == 'PE' and L[j + 1] == 'PE':
                        cuts += 1
                        load[j] += 1
                    else:
                        cuts += 2
                        load[j] += 1
                        load[j + 1] += 1
                cuts += 1
                load[n - 1] += 1
                if best is None or cuts < best[0]:
                    best = (cuts, load, order, flips)
        return best[0], best[1]

    ends = [e for seg in segs for e in seg]
    k_be = sum(1 for e in ends if e == 'BE')
    k_pe = 2 * n - k_be
    head = 0 if k_pe > 0 else 1
    rem_be = k_be - (1 - head) - (0 if k_pe > 0 else 1)
    pe_pool = k_pe - head - (1 if k_pe > head else 0)
    be_pool = rem_be
    L, R = [], []
    L.append('PE' if head == 0 else 'BE')
    for i in range(n):
        if i == n - 1:
            R.append('PE' if pe_pool > 0 else 'BE')
        elif be_pool >= 2:
            R.append('BE'); be_pool -= 2
            L.append('BE' if i + 1 < n else 'PE')
        elif pe_pool >= 2:
            R.append('PE'); pe_pool -= 2
            L.append('PE' if i + 1 < n else 'PE')
        else:
            R.append('BE' if be_pool > 0 else 'PE')
            be_pool = max(0, be_pool - 1)
            pe_pool = max(0, pe_pool - 1)
            L.append('BE' if be_pool > 0 else 'PE')
    L = L[:n]; R = R[:n]
    while len(L) < n: L.append('PE')
    while len(R) < n: R.append('PE')
    load = [0] * n
    if L[0] != 'PE': load[0] += 1
    for j in range(n - 1):
        if R[j] == 'PE' and L[j + 1] == 'PE': load[j] += 1
        else: load[j] += 1; load[j + 1] += 1
    load[n - 1] += 1
    return sum(load), load


def main(src, out, audit, rules=None):
    rules = rules or load_spec()
    cols, din = rules['columns'], rules['din']
    sheet = cols['sheet_cutting']
    cA = col_of(rules, 'A'); cB = col_of(rules, 'B'); cE = col_of(rules, 'E')
    cG = col_of(rules, 'G'); cH = col_of(rules, 'H'); cI = col_of(rules, 'I')
    cO = col_of(rules, 'O'); cP = col_of(rules, 'P')
    drow, hdr = cols['data_row'], cols['header_row']
    threshold = din['split_threshold_d']
    enum_limit = din['enum_limit']
    sep = rules['parse']['spool_separator']

    wb = openpyxl.load_workbook(src)
    if sheet not in wb.sheetnames:
        sys.exit('缺少子表: ' + sheet)
    wsv = openpyxl.load_workbook(src, data_only=True, read_only=True)[sheet]
    ws = wb[sheet]

    groups, cur = [], None
    for r in range(drow, ws.max_row + 1):
        a = ws.cell(row=r, column=cA).value
        g = ws.cell(row=r, column=cG).value
        h = ws.cell(row=r, column=cH).value
        d = wsv.cell(row=r, column=cO).value
        if a is not None:
            cur = {'r': r, 'mat': ws.cell(row=r, column=cB).value,
                   'len': ws.cell(row=r, column=cE).value, 'rows': []}
            groups.append(cur)
        if g is not None and cur is not None:
            cur['rows'].append({'r': r, 'g': g, 'h': h,
                               'len': ws.cell(row=r, column=cI).value, 'd': d})

    records = []
    for x in groups:
        ds = set(float(z['d']) for z in x['rows'])
        mode = '无齿锯' if max(ds) <= threshold else '等离子切割机'
        n = len(x['rows'])
        segs = [tuple(sorted(str(z['h']).split(sep)[:2])) for z in x['rows']]
        ends = [e for seg in segs for e in seg]
        k_be = sum(1 for e in ends if e == 'BE')
        if mode == '无齿锯':
            cuts, loads = n, [1] * n
            note = din['saw_rule']
        else:
            cuts, loads = best_plan(segs, enum_limit)
            note = '首端 PE 免切 / 尾端必切 1 次 / 内部 PE-PE 连接 1 次算给前一根 / 含 BE 连接 2 次各 1；管材可对调重排取最少切割次数'
        for idx, z in enumerate(x['rows']):
            dval = float(z['d']) * loads[idx]
            ws.cell(row=z['r'], column=cP).value = dval
            ws.cell(row=z['r'], column=cP).alignment = Alignment(horizontal='center')
            records.append({
                '组起始行': x['r'], '型号': x['mat'], '母料长度': x['len'],
                '组段数': n, '组内序号': idx + 1, '行号': z['r'],
                '图号': z['g'], 'H列代码': z['h'], '下料长度': z['len'],
                'd': z['d'], '设备': mode, '组BE端面数': k_be,
                '组切割次数': cuts, 'DIN': dval, '判定说明': note,
            })

    ws.cell(row=hdr, column=cP).font = Font(bold=True)
    wb.save(out)

    aw = openpyxl.Workbook()
    sh = aw.active
    sh.title = 'DIN逐行核算'
    heads = list(records[0].keys())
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
        sh2.append([x['r'], x['mat'], x['len'], len(rs), rs[0]['d'], rs[0]['设备'],
                    rs[0]['组BE端面数'], rs[0]['组切割次数'], sum(r['DIN'] for r in rs)])
    sh2.freeze_panes = 'A2'
    for i, w in enumerate([12, 16, 12, 8, 8, 16, 12, 12, 12], start=1):
        sh2.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w
    aw.save(audit)

    res = {'ROWS': len(records), 'GROUPS': len(groups),
           'DIN_SUM': sum(r['DIN'] for r in records),
           'MODE': dict(Counter(r['设备'] for r in records)),
           'DIN_DIST': dict(Counter(r['DIN'] for r in records))}
    print('ROWS', res['ROWS'])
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
