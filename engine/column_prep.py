# -*- coding: utf-8 -*-
"""从原始套料清单「切割计划」子表准备 O、T、U 三列。

列位、NPS 正则、表头行、托盘号长度等全部从 spec/rules.json 读取，不硬编码。
用法: python -m engine run column-prep --nesting <原始表> --tray <托盘需求计划> --output <输出>
"""
import re
import sys
import openpyxl
from datetime import datetime, timedelta

from . import load_spec, col_of, ROOT


def parse_nps(text, rules):
    s = str(text or '')
    m = re.search(rules['parse']['nps_pattern_fraction'], s)
    if m:
        whole, num, den = m.group(1), m.group(2), m.group(3)
        if num is None:
            return float(whole) / float(den)
        return float(whole) + float(num) / float(den)
    m = re.search(rules['parse']['nps_pattern_integer'], s)
    return float(m.group(1)) if m else None


def tray_rank(path, rules):
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb[rules['columns']['sheet_tray']] if rules['columns']['sheet_tray'] in wb.sheetnames else wb[wb.sheetnames[0]]
    epoch = datetime.strptime(rules['parse']['excel_epoch'], '%Y-%m-%d')
    items = []
    for r in range(2, ws.max_row + 1):
        t = ws.cell(row=r, column=1).value
        v = ws.cell(row=r, column=2).value
        if not t:
            continue
        if isinstance(v, (int, float)):
            d = epoch + timedelta(days=float(v))
        else:
            d = datetime.strptime(str(v)[:10], '%Y-%m-%d')
        items.append((str(t), d))
    items.sort(key=lambda x: (x[1], x[0]))
    return {t: i + 1 for i, (t, d) in enumerate(items)}


def prepare(nesting_path, tray_path, out_path, rules=None):
    rules = rules or load_spec()
    ranks = tray_rank(tray_path, rules)
    cols = rules['columns']
    p = rules['parse']
    cA, cC, cG = col_of(rules, 'A'), col_of(rules, 'C'), col_of(rules, 'G')
    cO, cT, cU = col_of(rules, 'O'), col_of(rules, 'T'), col_of(rules, 'U')
    hdr, drow = cols['header_row'], cols['data_row']

    wb = openpyxl.load_workbook(nesting_path)
    if cols['sheet_cutting'] not in wb.sheetnames:
        sys.exit('缺少子表: ' + cols['sheet_cutting'])
    ws = wb[cols['sheet_cutting']]
    for letter in cols['appended_cols']:
        c = col_of(rules, letter)
        if ws.cell(row=hdr, column=c).value in (None, ''):
            ws.cell(row=hdr, column=c, value=cols['map'][letter]['name'])

    cur_d = None
    n_o = n_t = n_u = 0
    miss_nps, short_g, miss_tray = [], [], []
    for r in range(drow, ws.max_row + 1):
        a = ws.cell(row=r, column=cA).value
        g = ws.cell(row=r, column=cG).value
        c = ws.cell(row=r, column=cC).value
        if a is not None:
            cur_d = parse_nps(c, rules)
            if cur_d is None:
                miss_nps.append(r)
        if g is None or cur_d is None:
            continue
        ws.cell(row=r, column=cO, value=cur_d)
        n_o += 1
        s = str(g)
        existing_t = ws.cell(row=r, column=cT).value
        if existing_t is not None and str(existing_t).strip() != '':
            t = str(existing_t).strip()
        else:
            if len(s) < p['tray_prefix_len']:
                short_g.append((r, s))
                continue
            t = s[:p['tray_prefix_len']]
            ws.cell(row=r, column=cT, value=t)
        n_t += 1
        if t in ranks:
            ws.cell(row=r, column=cU, value=ranks[t])
            n_u += 1
        else:
            miss_tray.append((r, t))
    wb.save(out_path)
    res = {'O': n_o, 'T': n_t, 'U': n_u, 'ranks': ranks,
           'miss_nps': miss_nps, 'short_g': short_g, 'miss_tray': miss_tray}
    print('OUT', out_path)
    print('O写入', n_o, 'T写入', n_t, 'U写入', n_u)
    print('NPS未命中组起始行', miss_nps)
    print('图号不足位', short_g)
    print('托盘未匹配', miss_tray)
    print('托盘排名', ranks)
    return res


def verify(out_path, tray_path, rules=None):
    rules = rules or load_spec()
    ranks = tray_rank(tray_path, rules)
    cols, p = rules['columns'], rules['parse']
    cA, cC, cG = col_of(rules, 'A'), col_of(rules, 'C'), col_of(rules, 'G')
    cO, cT, cU = col_of(rules, 'O'), col_of(rules, 'T'), col_of(rules, 'U')
    wb = openpyxl.load_workbook(out_path, data_only=True)
    ws = wb[cols['sheet_cutting']]
    checks = {'rows': 0, 'o_bad': [], 't_bad': [], 'u_bad': [], 'blank_cols_nonempty': 0}
    cur_d = None
    for r in range(cols['data_row'], ws.max_row + 1):
        a = ws.cell(row=r, column=cA).value
        g = ws.cell(row=r, column=cG).value
        c = ws.cell(row=r, column=cC).value
        if a is not None:
            cur_d = parse_nps(c, rules)
        if g is None:
            continue
        checks['rows'] += 1
        o = ws.cell(row=r, column=cO).value
        t = ws.cell(row=r, column=cT).value
        u = ws.cell(row=r, column=cU).value
        if o != cur_d:
            checks['o_bad'].append((r, o, cur_d))
        if t != str(g)[:p['tray_prefix_len']] and str(t or '') not in ranks:
            checks['t_bad'].append((r, t))
        if t in ranks and u != ranks[t]:
            checks['u_bad'].append((r, u, ranks[t]))
    for letter in p['leave_blank_cols']:
        cc = col_of(rules, letter)
        for r in range(cols['data_row'], ws.max_row + 1):
            if ws.cell(row=r, column=cc).value not in (None, ''):
                checks['blank_cols_nonempty'] += 1
    print('VERIFY', checks)
    return checks


if __name__ == '__main__':
    if len(sys.argv) != 4:
        sys.exit('用法: prepare_columns.py <原始表> <托盘需求计划> <输出>')
    prepare(sys.argv[1], sys.argv[2], sys.argv[3])
    verify(sys.argv[3], sys.argv[2])
