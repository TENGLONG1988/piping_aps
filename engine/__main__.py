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
        return 0 if (res['ROWS'] > 0 and res['DIN_SUM'] > 0) else 1
    if stage == 'aps-schedule':
        result = args.result or os.path.join(OUT_DIR, 'aps_result.json')
        res = aps_schedule.main(
            args.working, args.tray, result, rules=rules,
            workshop_id=args.workshop or 'ws_carbon',
            caliber=args.caliber or 'exact',
        )
        return 0 if res['constraints_pass'] else 1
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
    print('=== 四阶段黄金样本复现（第一性原理 CP-SAT 精确口径）===')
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
    r3 = aps_schedule.main(p2, tray, p3, rules=rules, caliber='exact')
    print('阶段3 APS CP-SAT 总切割次数', r3['total_cuts'], '计算DIN', r3['total_calc_din'],
          '状态', r3['solver_status'], '耗时ms', r3['solve_time_ms'],
          '管段总等待min', r3['spool_total_wait_min'])

    p4 = os.path.join(OUT_DIR, 'verify_工人版派工单.xlsx')
    r4 = worker_sheet.main(p3, p4, rules, project_name='F502-C-J001')
    print('阶段4 派工单明细行', r4['detail_rows'], '子表', len(r4['sheets']))

    # 第一性原理严格断言：物理精确口径 247 次 / 620.0 DIN / 208 真实明细行 / 硬约束全通过
    if not r3['constraints_pass']:
        errs.append('APS 硬约束未通过: %s' % r3.get('infeasible_reasons'))
    if r3['total_cuts'] != 247:
        errs.append('物理精确总切割次数 %s != 247' % r3['total_cuts'])
    if abs(r3['total_calc_din'] - 620.0) > 1e-6:
        errs.append('物理精确总计算 DIN %s != 620.0' % r3['total_calc_din'])
    if r4['detail_rows'] != t2['rows']:
        errs.append('动态派工单明细行 %s != %s' % (r4['detail_rows'], t2['rows']))
    if errs:
        for e in errs:
            print('ERR ', e)
        print('FAIL 共 %d 项' % len(errs))
        return 1
    print('OK  四阶段 CP-SAT 精确口径复现与 F502 物理守恒完全一致（247 刀 / 620.0 DIN / 208 行 / %d ms）' % r3['solve_time_ms'])
    return 0


def main():
    ap = argparse.ArgumentParser(prog='python -m engine')
    sub = ap.add_subparsers(dest='cmd')
    r = sub.add_parser('run')
    r.add_argument('stage')
    for k in ('--nesting', '--tray', '--working', '--output', '--ledger', '--aps', '--result', '--workshop', '--caliber'):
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
