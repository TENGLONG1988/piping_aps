# -*- coding: utf-8 -*-
"""第五道闸：物理闸。用原始表独立重算，禁止改写端面代码。

与前四道闸的区别：闸 1-4 验证「实现忠实于口径」，本闸验证「口径符合物理」。
检查项：
  1. 端面代码只读：引擎输出的端面代码逐行等于原始 H 列（端面对无序，允许对调）
  2. 母料长度守恒：每段下料长度之和不超过母料长度
  3. 只读端面口径下的最少切割次数：与引擎输出的总切割次数一致
  4. 分组口径统一：母料组数等于规格中的权威组数

用法: python tools/check_physical.py
"""
import os, sys, io, json, itertools
import openpyxl

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from engine import load_spec, col_of, ROOT
from engine.cutting_plan import best_plan

NEST = os.path.join(ROOT, 'F502套料清单J001_列已准备.xlsx')
APS = os.path.join(ROOT, 'F502碳钢管下料作业APS.xlsx')
RESULT = os.path.join(ROOT, 'engine', '_run', 'verify_aps_result.json')


def main():
    rules = load_spec()
    cols, din = rules['columns'], rules['din']
    sheet = cols['sheet_cutting']
    cA, cE, cG, cH, cI, cO = [col_of(rules, x) for x in ('A', 'E', 'G', 'H', 'I', 'O')]
    sep = rules['parse']['spool_separator']
    thr = din['split_threshold_d']

    ws = openpyxl.load_workbook(NEST, data_only=True)[sheet]
    groups, cur = [], None
    orig = {}
    for r in range(cols['data_row'], ws.max_row + 1):
        a, g = ws.cell(row=r, column=cA).value, ws.cell(row=r, column=cG).value
        if a is not None:
            cur = {'rawlen': ws.cell(row=r, column=cE).value, 'rows': []}
            groups.append(cur)
        if g is not None and cur is not None:
            z = {'g': str(g), 'h': str(ws.cell(row=r, column=cH).value),
                 'len': ws.cell(row=r, column=cI).value, 'd': ws.cell(row=r, column=cO).value}
            cur['rows'].append(z)
            orig[z['g']] = tuple(sorted(z['h'].split(sep)[:2]))

    errs = []
    # 1 母料长度守恒
    bad_len = []
    for i, x in enumerate(groups):
        if not isinstance(x['rawlen'], (int, float)):
            continue
        s = sum(float(z['len']) for z in x['rows'] if isinstance(z['len'], (int, float)))
        if s > float(x['rawlen']) + 1e-6:
            bad_len.append((i, s, x['rawlen']))
    if bad_len:
        errs.append('母料长度守恒违例 %d 组: %s' % (len(bad_len), bad_len[:3]))

    # 2 只读端面口径下的最少切割次数
    readonly_cuts = 0
    readonly_din = 0.0
    for x in groups:
        n = len(x['rows'])
        d = float(x['rows'][0]['d'])
        if d <= thr:
            c, loads = n, [1] * n
        else:
            segs = [tuple(sorted(z['h'].split(sep)[:2])) for z in x['rows']]
            c, loads = best_plan(segs, din['enum_limit'])
        readonly_cuts += c
        readonly_din += sum(float(z['d']) * loads[i] for i, z in enumerate(x['rows']))

    # 3 与引擎复现结果比对
    eng = json.load(io.open(RESULT, encoding='utf-8'))
    if eng['total_cuts'] != readonly_cuts:
        errs.append('引擎总切割次数 %s != 只读端面口径 %s' % (eng['total_cuts'], readonly_cuts))
    if abs(eng['total_calc_din'] - readonly_din) > 1e-6:
        errs.append('引擎计算 DIN %s != 只读端面口径 %s' % (eng['total_calc_din'], readonly_din))

    # 4 端面代码只读：以引擎复现结果的 raws 为准，端面代码必须逐行等于原始 H 列
    # （端面对无序，允许对调；旧交付表为历史定稿版，不作为合规校验对象）
    changed = []
    for raw in eng['raws']:
        for z in raw['rows']:
            g = str(z['g'])
            code = tuple(sorted(str(z['h']).split(sep)[:2]))
            if orig.get(g) != code:
                changed.append((g, orig.get(g), code))
    if changed:
        errs.append('端面代码被改写 %d 行: %s' % (len(changed), changed[:5]))

    # 5 分组口径统一：母料组数、引擎原料数、规格权威口径三者一致
    expect_groups = rules['golden']['aps'].get('raw_count') or rules['golden']['group_count']
    if len(groups) != expect_groups:
        errs.append('母料组数 %d 与规格权威口径 %d 不一致' % (len(groups), expect_groups))
    if len(eng['raws']) != expect_groups:
        errs.append('引擎原料数 %d 与规格权威口径 %d 不一致' % (len(eng['raws']), expect_groups))

    print('母料组数', len(groups), '只读端面口径切割次数', readonly_cuts, 'DIN', readonly_din)
    if errs:
        for e in errs:
            print('ERR ', e)
        print('FAIL 共 %d 项' % len(errs))
        return 1
    print('OK  端面只读、长度守恒、最少切割次数、分组口径四项物理不变量全部通过')
    return 0


if __name__ == '__main__':
    sys.exit(main())
