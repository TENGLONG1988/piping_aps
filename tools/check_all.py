# -*- coding: utf-8 -*-
"""准确性保障体系：六道闸一次性跑完。

用法: python tools/check_all.py
  1 spec 一致性校验
  2 引擎黄金样本复现
  3 不变量断言（对复现产物）
  4 口径一致性检查（网页注册表与生成片段）
  5 物理闸（端面只读、长度守恒、最少切割次数、分组口径）
  6 数学性质闸（段序穷举最优性 + 余料 1D-CSP 守恒与回流性质）
"""
import sys, os, io, json, subprocess, re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable


def run(cmd, label):
    p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding='utf-8', errors='replace')
    out = (p.stdout or '') + (p.stderr or '')
    return p.returncode, out


def main():
    results = []

    # 闸 1：spec 一致性校验
    rc, out = run([PY, 'tools/build_spec.py', '--check'], 'spec 一致性')
    results.append(('闸1 spec 一致性', rc, out.strip().splitlines()[-1] if out.strip() else ''))

    # 闸 2：黄金样本复现
    rc, out = run([PY, '-m', 'engine', 'verify-golden'], '黄金样本复现')
    last = [l for l in out.strip().splitlines() if l.startswith(('OK', 'FAIL', 'ERR'))]
    results.append(('闸2 黄金样本复现', rc, last[-1] if last else '无输出'))

    # 闸 3：不变量断言
    rc, out = run([PY, 'tools/check_invariants.py'], '不变量断言')
    last = [l for l in out.strip().splitlines() if l.startswith(('OK', 'FAIL', 'ERR'))]
    results.append(('闸3 不变量断言', rc, last[-1] if last else '无输出'))

    # 闸 4：口径一致性（网页注册表必须与生成片段一致）
    rc, out = run([PY, 'tools/check_web_spec.py'], '口径一致性')
    last = [l for l in out.strip().splitlines() if l.startswith(('OK', 'FAIL', 'ERR'))]
    results.append(('闸4 口径一致性', rc, last[-1] if last else '无输出'))

    # 闸 5：物理闸（端面只读、长度守恒、最少切割次数、分组口径）
    rc, out = run([PY, 'tools/check_physical.py'], '物理闸')
    last = [l for l in out.strip().splitlines() if l.startswith(('OK', 'FAIL', 'ERR'))]
    results.append(('闸5 物理闸', rc, last[-1] if last else '无输出'))

    # 闸 6：数学性质闸（段序穷举最优性 + 余料 1D-CSP 守恒与回流性质）
    rc, out = run([PY, 'tools/check_properties.py'], '数学性质闸')
    last = [l for l in out.strip().splitlines() if l.startswith(('OK', 'FAIL', 'ERR'))]
    results.append(('闸6 数学性质闸', rc, last[-1] if last else '无输出'))

    print('=== 准确性六道闸 ===')
    for name, rc, line in results:
        print('%s  %s  %s' % ('PASS' if rc == 0 else 'FAIL', name, line))
    bad = [r for r in results if r[1] != 0]
    print('RESULT %s，%d/%d 通过' % ('OK' if not bad else 'FAIL', len(results) - len(bad), len(results)))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
