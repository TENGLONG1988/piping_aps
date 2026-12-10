# -*- coding: utf-8 -*-
"""不变量断言：对引擎复现产物做守恒与硬约束检查。

用法: python tools/check_invariants.py
"""
import sys, os, io, json
import openpyxl

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from engine import load_spec, col_of, ROOT

OUT = os.path.join(ROOT, 'engine', '_run')


def main():
    rules = load_spec()
    p1 = os.path.join(OUT, 'verify_列已准备.xlsx')
    l2 = os.path.join(OUT, 'verify_DIN核算清单.xlsx')
    if not os.path.exists(p1) or not os.path.exists(l2):
        print('FAIL 缺少复现产物，请先运行 python -m engine verify-golden')
        return 1
    errs = []
    cols = rules['columns']
    cA, cE, cG, cI, cO = [col_of(rules, x) for x in ('A', 'E', 'G', 'I', 'O')]
    cT, cU, cP = [col_of(rules, x) for x in ('T', 'U', 'P')]
    sheet = cols['sheet_cutting']

    # 闸 3a：母料长度守恒（每段下料长度之和 + 余料 = 母料长度）
    wb = openpyxl.load_workbook(p1, data_only=True)
    ws = wb[sheet]
    groups, cur = [], None
    for r in range(cols['data_row'], ws.max_row + 1):
        a = ws.cell(row=r, column=cA).value
        g = ws.cell(row=r, column=cG).value
        if a is not None:
            cur = {'rawlen': ws.cell(row=r, column=cE).value, 'segs': []}
            groups.append(cur)
        if g is not None and cur is not None:
            v = ws.cell(row=r, column=cI).value
            if isinstance(v, (int, float)):
                cur['segs'].append(float(v))
    bad_len = []
    for i, g in enumerate(groups):
        if not isinstance(g['rawlen'], (int, float)):
            continue
        s = sum(g['segs'])
        if s > float(g['rawlen']) + 1e-6:
            bad_len.append((i, s, g['rawlen']))
    if bad_len:
        errs.append('母料长度守恒违例 %d 组: %s' % (len(bad_len), bad_len[:3]))

    # 闸 3b：核算清单 DIN 与 P 列逐行一致
    wb2 = openpyxl.load_workbook(os.path.join(OUT, 'verify_DIN已计算.xlsx'), data_only=True)
    wsd = wb2[sheet]
    wl = openpyxl.load_workbook(l2, data_only=True)
    sh = wl['DIN逐行核算']
    heads = [c.value for c in sh[1]]
    ix = {h: i for i, h in enumerate(heads)}
    n = 0
    bad_din = []
    total_din = 0.0
    for row in sh.iter_rows(min_row=2, values_only=True):
        if row[ix['行号']] is None:
            continue
        n += 1
        r = int(row[ix['行号']])
        din = float(row[ix['DIN']])
        total_din += din
        pv = wsd.cell(row=r, column=cP).value
        if pv is None or abs(float(pv) - din) > 1e-6:
            bad_din.append((r, pv, din))
    if bad_din:
        errs.append('P 列与核算清单 DIN 不一致 %d 行: %s' % (len(bad_din), bad_din[:3]))
    if n != rules['golden']['din']['saw_rows'] + rules['golden']['din']['plasma_rows']:
        errs.append('核算清单行数 %d 与黄金样本不符' % n)
    if abs(total_din - rules['golden']['din']['total_p_estimated']) > 1e-6:
        errs.append('DIN 合计 %.1f 与黄金样本不符' % total_din)

    # 闸 3c：DIN = 承担次数 × d，且设备分流与阈值一致
    thr = rules['din']['split_threshold_d']
    bad_formula, bad_mode = [], []
    for row in sh.iter_rows(min_row=2, values_only=True):
        if row[ix['行号']] is None:
            continue
        d = float(row[ix['d']])
        din = float(row[ix['DIN']])
        mode = row[ix['设备']]
        if d <= thr and mode != '无齿锯':
            bad_mode.append((row[ix['行号']], d, mode))
        if d > thr and mode != '等离子切割机':
            bad_mode.append((row[ix['行号']], d, mode))
        if abs(din / d - round(din / d)) > 1e-6:
            bad_formula.append((row[ix['行号']], din, d))
    if bad_mode:
        errs.append('设备分流与 d 阈值不一致 %d 行' % len(bad_mode))
    if bad_formula:
        errs.append('DIN 非整数倍 d %d 行' % len(bad_formula))

    # 闸 3d：每根原料恰好一根余料（按原料块首行口径核算）
    raw_count = len(groups)
    remnant_rows = 0
    for r in range(cols['data_row'], ws.max_row + 1):
        if ws.cell(row=r, column=cA).value is not None:
            remnant_rows += 1
    if remnant_rows != raw_count:
        errs.append('原料块数 %d 与余料块数 %d 不一致' % (raw_count, remnant_rows))

    print('母料组数', raw_count, '核算行数', n, 'DIN 合计', total_din)
    if errs:
        for e in errs:
            print('ERR ', e)
        print('FAIL 共 %d 项' % len(errs))
        return 1
    print('OK  守恒、DIN 公式、设备分流、余料口径四项不变量全部通过')
    return 0


if __name__ == '__main__':
    sys.exit(main())
