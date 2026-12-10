# -*- coding: utf-8 -*-
"""引擎包：从 spec 单一事实来源读取规则，执行四阶段管道。

用法:
  python -m engine run column-prep --nesting <原始表> --tray <托盘需求计划> --output <输出>
  python -m engine run din-calc --working <列已准备> --output <DIN已计算> --ledger <核算清单>
  python -m engine verify-golden   # 用 F502 样本复现已实现阶段
"""
import os, sys, json, io, hashlib, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPEC_DIR = os.path.join(ROOT, 'spec')


def load_spec(name='rules.json'):
    with io.open(os.path.join(SPEC_DIR, name), encoding='utf-8') as f:
        return json.load(f)


def col_of(rules, letter):
    return rules['columns']['map'][letter]['index']


def sha_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()
