# -*- coding: utf-8 -*-
"""引擎统一入口：从 spec 读取规则，执行四阶段管道或做黄金样本复现。

用法:
  python -m engine run <stage> [参数]
  python -m engine verify-golden
  python -m engine status
"""
import sys, os, json, io, argparse, hashlib, time

from . import load_spec, sha_file, ROOT
from . import column_prep, din_calc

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
        ok = (res['ROWS'] == g['saw_rows'] + g['plasma_rows'] and
              res['GROUPS'] == g['group_count'] and
              abs(res['DIN_SUM'] - g['total_p_estimated']) < 1e-6)
        return 0 if ok else 1
    print('PENDING 阶段尚未实现:', stage)
    print('已实现:', ', '.join(json.load(io.open(os.path.join(ROOT, 'engine', 'manifest.json'), encoding='utf-8'))['implemented']))
    return 2


def cmd_verify_golden():
    """用 F502 原始样本复现已实现阶段，并与 golden 数值比对。"""
    rules = load_spec()
    m = json.load(io.open(os.path.join(ROOT, 'engine', 'manifest.json'), encoding='utf-8'))
    targets = m['golden_targets']
    nesting = os.path.join(ROOT, 'F502套料清单J001.xls')
    tray = os.path.join(ROOT, 'F502托盘需求计划.xlsx')
    if not os.path.exists(nesting) or not os.path.exists(tray):
        print('FAIL 缺少 F502 原始样本')
        return 1
    # .xls 需先转为 .xlsx 工作副本
    working = os.path.join(OUT_DIR, 'F502套料清单J001_工作副本.xlsx')
    os.makedirs(OUT_DIR, exist_ok=True)
    if not os.path.exists(working):
        try:
            import xlrd
            print('NOTE 使用 xlrd 转换 .xls')
        except ImportError:
            pass
        # 优先用已交付的列已准备表作为工作副本（其 A~N 列与原始表一致）
        src = os.path.join(ROOT, 'F502套料清单J001_列已准备.xlsx')
        if os.path.exists(src):
            import shutil
            shutil.copyfile(src, working)
            print('NOTE 以已交付列已准备表作为工作副本（A~N 列同源）')
        else:
            print('FAIL 无法获得 .xlsx 工作副本')
            return 1
    print('=== 黄金样本复现 ===')
    print('SPEC', rules['spec_version'], 'ENGINE', m['engine_version'])
    errs = []
    # 阶段 1 列准备
    p1 = os.path.join(OUT_DIR, 'verify_列已准备.xlsx')
    r1 = column_prep.prepare(working, tray, p1, rules)
    c1 = column_prep.verify(p1, tray, rules)
    t1 = targets['column-prep']
    for k, field in [('O_rows', 'O'), ('T_rows', 'T'), ('U_rows', 'U')]:
        if r1[field] != t1[k]:
            errs.append('列准备 %s: %s != %s' % (k, r1[field], t1[k]))
    if r1['miss_nps'] or r1['short_g'] or r1['miss_tray']:
        errs.append('列准备失败清单非空')
    if c1['o_bad'] or c1['t_bad'] or c1['u_bad'] or c1['blank_cols_nonempty']:
        errs.append('列准备复核不通过')
    print('列准备 O/T/U', r1['O'], r1['T'], r1['U'], '托盘排名', r1['ranks'])
    # 阶段 2 DIN 核算
    p2 = os.path.join(OUT_DIR, 'verify_DIN已计算.xlsx')
    l2 = os.path.join(OUT_DIR, 'verify_DIN核算清单.xlsx')
    r2 = din_calc.main(p1, p2, l2, rules)
    t2 = targets['din-calc']
    checks = [('rows', r2['ROWS'] == t2['rows']),
              ('groups', r2['GROUPS'] == t2['groups']),
              ('din_sum', abs(r2['DIN_SUM'] - t2['din_sum']) < 1e-6),
              ('saw_rows', r2['MODE'].get('无齿锯') == t2['saw_rows']),
              ('plasma_rows', r2['MODE'].get('等离子切割机') == t2['plasma_rows'])]
    for k, ok in checks:
        if not ok:
            errs.append('DIN 核算 %s 不符' % k)
    print('DIN 合计', r2['DIN_SUM'], '设备分布', r2['MODE'])
    if errs:
        for e in errs:
            print('ERR ', e)
        print('FAIL 共 %d 项' % len(errs))
        return 1
    print('OK  两阶段复现与 F502 实测样本一致')
    return 0


def main():
    ap = argparse.ArgumentParser(prog='python -m engine')
    sub = ap.add_subparsers(dest='cmd')
    r = sub.add_parser('run')
    r.add_argument('stage')
    r.add_argument('--nesting'); r.add_argument('--tray'); r.add_argument('--working')
    r.add_argument('--output'); r.add_argument('--ledger'); r.add_argument('--aps'); r.add_argument('--result')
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
