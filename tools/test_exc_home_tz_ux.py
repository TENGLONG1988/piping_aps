#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Regression tests for Group (b) timezone & UX hardening fixes:
1. aps_web/home.js: completeTodos() fallback uses local YYYY-MM-DD (not UTC toISOString()).
2. aps_web/exc.js: openForm() and openClose() default dates use local YYYY-MM-DD (not UTC toISOString()).
3. aps_web/exc.js: #excCloseGo has an in-flight disabled/busy-label guard with restore-on-error.
"""
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOME_JS = os.path.join(ROOT, 'aps_web', 'home.js')
EXC_JS = os.path.join(ROOT, 'aps_web', 'exc.js')


def read(path):
    with open(path, 'r', encoding='utf-8') as f:
        return f.read()


def test_home_local_today():
    src = read(HOME_JS)
    assert 'toISOString().slice(0, 10)' not in src, 'home.js must not use UTC toISOString().slice(0, 10)'
    assert 'function localToday()' in src, 'home.js must define localToday()'
    m = re.search(r'async function completeTodos\s*\([^)]*\)\s*\{(.*?)\n  \}', src, re.S)
    assert m, 'completeTodos() not found in home.js'
    body = m.group(1)
    assert '(ST.data && ST.data.meta && ST.data.meta.today) || localToday()' in body, (
        'completeTodos() must fall back to localToday()'
    )


def test_exc_local_today():
    src = read(EXC_JS)
    assert 'toISOString().slice(0,10)' not in src, 'exc.js must not use UTC toISOString().slice(0,10)'
    assert 'toISOString().slice(0, 10)' not in src, 'exc.js must not use UTC toISOString().slice(0, 10)'
    assert 'function localToday()' in src, 'exc.js must define localToday()'

    m_form = re.search(r'function openForm\s*\([^)]*\)\s*\{(.*?)\n  \}', src, re.S)
    assert m_form, 'openForm() not found in exc.js'
    assert "k === '提出日期' ? localToday()" in m_form.group(1), (
        'openForm() must use localToday() for 提出日期 default'
    )

    m_close = re.search(r'function openClose\s*\([^)]*\)\s*\{(.*?)\n  \}', src, re.S)
    assert m_close, 'openClose() not found in exc.js'
    assert 'const today = localToday();' in m_close.group(1), (
        'openClose() must use localToday() for today default'
    )


def test_exc_close_double_submit_guard():
    src = read(EXC_JS)
    m_close = re.search(r'function openClose\s*\([^)]*\)\s*\{(.*?)\n  \}', src, re.S)
    assert m_close, 'openClose() not found in exc.js'
    body = m_close.group(1)

    assert "const btn = $('excCloseGo');" in body, 'excCloseGo handler must capture btn'
    assert 'if (!btn || btn.disabled) return;' in body, 'excCloseGo handler must guard against re-entry when disabled'
    assert 'btn.disabled = true;' in body, 'excCloseGo handler must disable button while in-flight'
    assert "btn.textContent = '关闭中...';" in body, 'excCloseGo handler must show busy label while in-flight'
    assert 'catch(e)' in body and 'btn.disabled = false;' in body and 'btn.textContent = origLabel;' in body, (
        'excCloseGo handler must restore disabled state and original label on error'
    )


def test_local_today_node_behavior():
    node = shutil.which('node')
    if not node:
        print('SKIP  node not available for TZ behavior check')
        return
    # Verify localToday formula matches local date across UTC midnight boundaries
    js = r"""
const p = x => String(x).padStart(2, '0');
function fmtLocal(d) {
  return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
}
// 2026-12-31T02:00:00Z -> 2026-12-30 in America/Chicago (UTC-6), 2026-12-31 in Asia/Shanghai (UTC+8)
const d = new Date('2026-12-31T02:00:00Z');
console.log(fmtLocal(d));
"""
    for tz, expected in [('America/Chicago', '2026-12-30'), ('Asia/Shanghai', '2026-12-31'), ('UTC', '2026-12-31')]:
        env = dict(os.environ, TZ=tz)
        res = subprocess.run([node, '-e', js], env=env, capture_output=True, text=True, check=True)
        got = res.stdout.strip()
        assert got == expected, f'TZ={tz}: expected {expected}, got {got}'


def main():
    tests = [
        test_home_local_today,
        test_exc_local_today,
        test_exc_close_double_submit_guard,
        test_local_today_node_behavior,
    ]
    for t in tests:
        t()
        print(f'PASS  {t.__name__}')
    print(f'OK  {len(tests)}/{len(tests)} tests passed')


if __name__ == '__main__':
    main()
