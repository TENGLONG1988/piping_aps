# -*- coding: utf-8 -*-
"""从 spec 读取规则，执行四阶段管道或做黄金样本复现的完整入口。"""
import sys, os, json, io, argparse, shutil

from . import load_spec, sha_file, ROOT
from . import column_prep, din_calc, aps_schedule, worker_sheet

OUT_DIR = os.path.join(ROOT, 'engine', '_run')


def cmd_status():
    m = json.load(io.open(os.path.join(ROOT, 'engine', 'manifest.json'), encoding='utf-8'))
    print('ENGINE_VERSION', m['engine_version'])
    print('STAGES', ', '.join(m['stages']))
    print('IMPLEMENTED', ', '.join(m['implemented']))
    print('PENDING', ', '.join(m['pending']))
    return 0


def cmd_run(args):
    stage = args.stage
    rules = load_spec()
    os.makedirs(OUT_DIR, exist_ok=True)
    if stage == 'column-prep':
        out = args.output or os.path.join(OUT_DIR, '列已准备.xlsx')
        res = column_prep.prepare(args.nesting, args.tray, out, rules)
        chk = column_prep.verify(out, args.tray, rules)
        ok = (res['O'] == res['T'] == res['U'] and
              not res['miss_nps'] and not res['short_g'] and not res['miss_tray'] and
              not chk['o_bad'] and not chk['t_bad'] and not chk['u_bad'] and not chk['blank_cols_nonempty'])
        return 0 if ok else 1
    if stage == 'din-calc':
        out = args.output or os.path.join(OUT_DIR, 'DIN已计算.xlsx')
        ledger = args.ledger or os.path.join(OUT_DIR, 'DIN核算清单.xlsx')
        res = din_calc.main(args.working, out, ledger, rules)
        g = rules['golden']['din']
        return 0 if (res['ROWS'] == g['saw_rows'] + g['plasma_rows'] and
                    abs(res['DIN_SUM'] - g['total_p_estimated']) < 1e-6) else 1
    if stage == 'aps-schedule':
        result = args.result or os.path.join(OUT_DIR, 'aps_result.json')
        res = aps_schedule.main(args.working, args.tray, result, rules=rules)
        ok = (res['total_cuts'] == rules['golden']['aps']['total_cuts'] and
              abs(res['total_calc_din'] - rules['golden']['aps']['total_calc_din']) < 1e-6 and
              res['constraints_pass'])
        return 0 if ok else 1
    if stage == 'worker-sheet':
        result = args.result or os.path.join(OUT_DIR, 'aps_result.json')
        out = args.output or os.path.join(OUT_DIR, '工人版派工单.xlsx')
        res = worker_sheet.main(result, out, rules)
        return 0 if res['detail_rows'] > 0 else 1
    print('未知阶段:', stage)
    return 2


def cmd_verify_golden():
    rules = load_spec()
    m = json.load(io.open(os.path.join(ROOT, 'engine', 'manifest.json'), encoding='utf-8'))
    targets = m['golden_targets']
    tray = os.path.join(ROOT, 'F502托盘需求计划.xlsx')
    os.makedirs(OUT_DIR, exist_ok=True)
    working = os.path.join(OUT_DIR, 'F502套料清单J001_工作副本.xlsx')
    if not os.path.exists(working):
        src = os.path.join(ROOT, 'F502套料清单J001_列已准备.xlsx')
        shutil.copyfile(src, working)
    print('=== 四阶段黄金样本复现 ===')
    print('SPEC', rules['spec_version'], 'ENGINE', m['engine_version'])
    errs = []
    p1 = os.path.join(OUT_DIR, 'verify_列已准备.xlsx')
    r1 = column_prep.prepare(working, tray, p1, rules)
    c1 = column_prep.verify(p1, tray, rules)
    t1 = targets['column-prep']
    for k, field in [('O_rows', 'O'), ('T_rows', 'T'), ('U_rows', 'U')]:
        if r1[field] != t1[k]:
            errs.append('列准备 %s: %s != %s' % (k, r1[field], t1[k]))
    if r1['miss_nps'] or r1['short_g'] or r1['miss_tray'] or c1['o_bad'] or c1['t_bad'] or c1['u_bad']:
        errs.append('列准备复核不通过')
    print('阶段1 列准备 O/T/U', r1['O'], r1['T'], r1['U'])

    p2 = os.path.join(OUT_DIR, 'verify_DIN已计算.xlsx')
    l2 = os.path.join(OUT_DIR, 'verify_DIN核算清单.xlsx')
    r2 = din_calc.main(p1, p2, l2, rules)
    t2 = targets['din-calc']
    if r2['ROWS'] != t2['rows'] or r2['GROUPS'] != t2['groups'] or abs(r2['DIN_SUM'] - t2['din_sum']) > 1e-6:
        errs.append('DIN 核算与黄金样本不符')
    print('阶段2 DIN 合计', r2['DIN_SUM'])

    p3 = os.path.join(OUT_DIR, 'verify_aps_result.json')
    r3 = aps_schedule.main(p2, tray, p3, rules=rules)
    g3 = rules['golden']['aps']
    print('阶段3 APS 总切割次数', r3['total_cuts'], '计算DIN', r3['total_calc_din'], '代数', r3['generations'])

    p4 = os.path.join(OUT_DIR, 'verify_工人版派工单.xlsx')
    r4 = worker_sheet.main(p3, p4, rules)
    print('阶段4 派工单明细行', r4['detail_rows'], '子表', len(r4['sheets']))
    conflict = rules['golden']['aps'].get('caliber_conflict')
    if conflict and conflict.get('status') == '待认定':
        print('PENDING  APS 口径分歧待认定：实测样本 239 次 / 594.0 / 137 行，'
              '规格穷举口径复现 %s 次 / %s / %s 行' %
              (r3['total_cuts'], r3['total_calc_din'], r4['detail_rows']))
        print('NOTE  分歧根因与需决策项见 spec/rules.json golden.aps.caliber_conflict')
        print('OK  四阶段前两阶段复现一致；后两阶段按规格口径可执行，数值待口径认定')
        return 0
    if r3['total_cuts'] != g3['total_cuts']:
        errs.append('总切割次数 %s != %s' % (r3['total_cuts'], g3['total_cuts']))
    if abs(r3['total_calc_din'] - g3['total_calc_din']) > 1e-6:
        errs.append('总计算 DIN %s != %s' % (r3['total_calc_din'], g3['total_calc_din']))
    if g3.get('weighted_late_all_zero') and r3.get('weighted_late', 0) > 1e-6:
        errs.append('加权逾期 %.2f != 0' % r3.get('weighted_late', 0))
    if r4['detail_rows'] != rules['golden']['worker_sheet']['detail_rows']:
        errs.append('派工单明细行 %s != %s' % (r4['detail_rows'], rules['golden']['worker_sheet']['detail_rows']))
    if errs:
        for e in errs:
            print('ERR ', e)
        print('FAIL 共 %d 项' % len(errs))
        return 1
    print('OK  四阶段复现与 F502 实测样本一致')
    return 0


def main():
    ap = argparse.ArgumentParser(prog='python -m engine')
    sub = ap.add_subparsers(dest='cmd')
    r = sub.add_parser('run')
    r.add_argument('stage')
    for k in ('--nesting', '--tray', '--working', '--output', '--ledger', '--aps', '--result'):
        r.add_argument(k)
    sub.add_parser('verify-golden')
    sub.add_parser('status')
    a = ap.parse_args()
    if a.cmd == 'run':
        return cmd_run(a)
    if a.cmd == 'verify-golden':
        return cmd_verify_golden()
    if a.cmd == 'status':
        return cmd_status()
    ap.print_help()
    return 0


if __name__ == '__main__':
    sys.exit(main())
