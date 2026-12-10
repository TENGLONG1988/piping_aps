# -*- coding: utf-8 -*-
"""口径一致性检查：网页 app.js 的注册表必须与 spec 生成的片段一致。

用法: python tools/check_web_spec.py
"""
import io, os, sys, re, json

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.join(ROOT, 'aps_web', 'app.js')
GEN = os.path.join(ROOT, 'tools', 'generated')


def extract(src, start_marker, end_marker):
    i = src.find(start_marker)
    if i < 0:
        return None
    j = src.find(end_marker, i)
    return src[i:j if j > 0 else len(src)].strip()


def norm(s):
    """把 JS 片段归一化成可比较的 token 序列：忽略引号样式、空白、注释、尾逗号。"""
    if s is None:
        return ''
    s = re.sub(r'/\*.*?\*/', '', s, flags=re.S)
    s = re.sub(r'//[^\n]*', '', s)
    s = re.sub(r'["\']', '"', s)
    s = re.sub(r'\s+', '', s)
    s = s.replace(',}', '}').replace(',]', ']')
    return s


def main():
    a = io.open(APP, encoding='utf-8').read()
    markers = {
        'WORKSHOPS.js': ('const WORKSHOPS = [', 'function activeRules'),
        'DEVICES.js': ('const DEVICES = [', 'function devKey'),
        'DEVICE_FIELDS.js': ('const DEVICE_FIELDS = [', '/* 现有设备'),
        'PARAM_GROUPS.js': ('const PARAM_GROUPS = [', '/* 全部参数项'),
        'PIPELINE.js': ('const PIPELINE = [', 'const IMPORT_SOURCES'),
        'IMPORT_SOURCES.js': ('const IMPORT_SOURCES = [', '/* ---------- 状态'),
    }
    errs = []
    print('=== 网页注册表与 spec 生成片段比对 ===')
    for fname, (start, end) in markers.items():
        gen = io.open(os.path.join(GEN, fname), encoding='utf-8').read().strip()
        cur = extract(a, start, end)
        # end_marker 可能截断到下一个声明前，取到该标记为止即可
        ok = norm(cur) == norm(gen)
        print(('OK  ' if ok else 'DIFF'), fname)
        if not ok:
            errs.append(fname)
    if errs:
        print('ERR  以下注册表与 spec 不一致:', ', '.join(errs))
        print('FAIL 请运行 python tools/build_spec.py 后同步 app.js')
        return 1
    print('OK  六处注册表全部与 spec 单一来源一致')
    return 0


if __name__ == '__main__':
    sys.exit(main())
