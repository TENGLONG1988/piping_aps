# -*- coding: utf-8 -*-
"""从 spec/ 单一事实来源生成网页注册表片段与校验报告。

用法: python tools/build_spec.py [--check]
  --check 只做一致性校验并输出报告，不写文件
"""
import json, os, sys, io, hashlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPEC = os.path.join(ROOT, 'spec')
WEB = os.path.join(ROOT, 'aps_web', 'app.js')


def load(name):
    with io.open(os.path.join(SPEC, name), encoding='utf-8') as f:
        return json.load(f)


def sha(path):
    with open(path, 'rb') as f:
        return hashlib.sha256(f.read()).hexdigest()[:12]


def js_lit(v):
    return json.dumps(v, ensure_ascii=False)


def build_workshops(ws_spec):
    lines = ['const WORKSHOPS = [']
    for w in ws_spec['workshops']:
        lines.append("  { id: %s, name: %s, note: %s, rules: %s }%s" % (
            js_lit(w['id']), js_lit(w['name']), js_lit(w['note']), js_lit(w['rules']),
            ',' if w is not ws_spec['workshops'][-1] else ''))
    lines.append('];')
    rules = ['const LOCKED_RULES_BY_WS = {']
    for i, w in enumerate(ws_spec['workshops']):
        rules.append('  %s: [' % (w['rules'] if w['rules'].isidentifier() else js_lit(w['rules'])))
        for j, r in enumerate(w['locked_rules']):
            rules.append('    %s%s' % (js_lit(r), ',' if j < len(w['locked_rules']) - 1 else ''))
        rules.append('  ]%s' % (',' if i < len(ws_spec['workshops']) - 1 else ''))
    rules.append('};')
    return '\n'.join(lines) + '\n\n/* 工艺硬口径按车间区分：有色金属管车间不完全一致，未确认项明确标注待定 */\n' + '\n'.join(rules)


def build_devices(ws_spec):
    lines = ['const DEVICES = [']
    all_devs = []
    for w in ws_spec['workshops']:
        for d in w['devices']:
            all_devs.append((w['id'], d))
    for i, (wid, d) in enumerate(all_devs):
        vals = ', '.join('%s: %s' % (k, json.dumps(v)) for k, v in d['vals'].items())
        lines.append("  { id: %s, ws: %s, cat: '设备', name: %s," % (js_lit(d['id']), js_lit(wid), js_lit(d['name'])))
        lines.append('    vals: { %s } }%s' % (vals, ',' if i < len(all_devs) - 1 else ''))
    lines.append('];')
    return '\n'.join(lines)


def build_pipeline(pl_spec):
    lines = ['const PIPELINE = [']
    for i, s in enumerate(pl_spec['stages']):
        lines.append('  {')
        lines.append('    id: %s, name: %s, engine: %s, order: %d, ws: %s,' % (
            js_lit(s['id']), js_lit(s['name']), js_lit(s['engine']), s['order'], js_lit(s['ws'])))
        lines.append('    desc: %s,' % js_lit(s['desc']))
        lines.append('    input: %s,' % js_lit(s['input']))
        lines.append('    output: %s,' % js_lit(s['output']))
        lines.append('    deliverables: [')
        for j, d in enumerate(s['deliverables']):
            lines.append('      { name: %s, desc: %s, tag: %s,' % (js_lit(d['name']), js_lit(d['desc']), js_lit(d['tag'])))
            lines.append('        ext: %s }%s' % (js_lit(d['ext']), ',' if j < len(s['deliverables']) - 1 else ''))
        lines.append('    ]')
        lines.append('  }%s' % (',' if i < len(pl_spec['stages']) - 1 else ''))
    lines.append('];')
    return '\n'.join(lines)


def build_param_groups(ws_spec):
    lines = ['const PARAM_GROUPS = [']
    groups = ws_spec['param_groups']
    for i, g in enumerate(groups):
        lines.append('  {')
        if g.get('cloudUnified'):
            lines.append('    id: %s, title: %s, cloudUnified: true,' % (js_lit(g['id']), js_lit(g['title'])))
            lines.append('    desc: %s' % js_lit(g['desc']))
        elif g.get('dynamic'):
            lines.append('    id: %s, title: %s, desc: %s,' % (js_lit(g['id']), js_lit(g['title']), js_lit(g['desc'])))
            lines.append('    params: []   // 由 DEVICE_FIELDS 与 DEVICES 动态生成，见 allParams()')
        else:
            lines.append('    id: %s, title: %s, desc: %s,' % (js_lit(g['id']), js_lit(g['title']), js_lit(g['desc'])))
            lines.append('    params: [')
            for j, p in enumerate(g['params']):
                parts = ['key: %s' % js_lit(p['key']), 'label: %s' % js_lit(p['label']),
                         'def: %s' % json.dumps(p['def'], ensure_ascii=False), 'unit: %s' % js_lit(p['unit']),
                         'type: %s' % js_lit(p['type'])]
                for k in ('min', 'max', 'note'):
                    if k in p:
                        parts.append('%s: %s' % (k, json.dumps(p[k], ensure_ascii=False)))
                # 注意：网页现有写法是 options 在 note 之后（select 且带 note 时例外）
                if 'options' in p and 'note' not in p:
                    parts.append('options: %s' % js_lit(p['options']))
                if 'options' in p and 'note' in p:
                    # 网页把 select 带 note 的项写成 options 紧跟 type，note 放最后
                    parts = [x for x in parts if not x.startswith('note:')]
                    parts.insert(5, 'options: %s' % js_lit(p['options']))
                    parts.append('note: %s' % json.dumps(p['note'], ensure_ascii=False))
                lines.append('      { %s }%s' % (', '.join(parts), ',' if j < len(g['params']) - 1 else ''))
            lines.append('    ]')
        lines.append('  }%s' % (',' if i < len(groups) - 1 else ''))
    lines.append('];')
    return '\n'.join(lines)


def build_device_fields(ws_spec):
    lines = ['const DEVICE_FIELDS = [']
    fs = ws_spec['device_fields']
    for i, f in enumerate(fs):
        parts = ['key: %s' % js_lit(f['key']), 'label: %s' % js_lit(f['label']),
                 'def: %s' % json.dumps(f['def']), 'unit: %s' % js_lit(f['unit']),
                 'type: %s' % js_lit(f['type'])]
        for k in ('min', 'max'):
            if k in f:
                parts.append('%s: %s' % (k, json.dumps(f[k])))
        lines.append('  { %s }%s' % (', '.join(parts), ',' if i < len(fs) - 1 else ''))
    lines.append('];')
    return '\n'.join(lines)


def build_import_sources(pl_spec):
    lines = ['const IMPORT_SOURCES = [']
    for i, s in enumerate(pl_spec['import_sources']):
        lines.append('  { id: %s, name: %s, file: %s,' % (js_lit(s['id']), js_lit(s['name']), js_lit(s['file'])))
        lines.append('    desc: %s,' % js_lit(s['desc']))
        lines.append('    meta: %s,' % js_lit(s['meta']))
        lines.append('    accept: %s }%s' % (js_lit(s['accept']), ',' if i < len(pl_spec['import_sources']) - 1 else ''))
    lines.append('];')
    return '\n'.join(lines)


def check(rules, ws_spec, pl_spec):
    """校验 spec 内部一致性以及与网页 app.js 的数值一致性。"""
    errs = []
    # spec 版本一致
    vs = {rules['spec_version'], ws_spec['spec_version'], pl_spec['spec_version']}
    if len(vs) != 1:
        errs.append('spec 版本不一致: %s' % vs)
    # 列位表与解析规则一致
    cm = rules['columns']['map']
    for col in rules['columns']['appended_cols']:
        if col not in cm:
            errs.append('追加列 %s 不在列位表' % col)
    # 参数默认值与 rules 口径一致
    flat = {}
    for g in ws_spec['param_groups']:
        for p in g.get('params', []):
            flat[p['key']] = p['def']
    expect = {
        'shift_hours': rules['aps']['calendar']['shift_hours'],
        'shift_overtime': rules['aps']['calendar']['overtime_hours'],
        'crew_total': rules['aps']['crew_total'],
        'kit_window_h': 8,
        'weight_formula': rules['parse']['weight_formula'],
        'header_row': rules['columns']['header_row'],
        'data_row': rules['columns']['data_row'],
        'sheet_cutting': rules['columns']['sheet_cutting'],
        'sheet_tray': rules['columns']['sheet_tray'],
        'tray_prefix_len': rules['parse']['tray_prefix_len'],
        'spool_separator': rules['parse']['spool_separator'],
        'spool_segment': rules['parse']['spool_segment'],
        'excel_epoch': rules['parse']['excel_epoch'],
        'ga_patience': rules['aps']['solver']['patience'],
        'ga_population': rules['aps']['solver']['population'],
        'ga_generations': rules['aps']['solver']['max_generations'],
        'solver_engine': rules['aps']['solver']['engine'],
    }
    for k, v in expect.items():
        if k not in flat:
            errs.append('参数 %s 缺失' % k)
        elif flat[k] != v:
            errs.append('参数 %s 默认值 %s 与 rules 口径 %s 不一致' % (k, flat[k], v))
    # 每日可用窗口不再单独设参：必须由每班时长 + 可加班时长推导
    cal = rules['aps']['calendar']
    win = (cal['shift_hours'] + cal['overtime_hours']) * 60
    if win != cal['daily_window_min']:
        errs.append('每日窗口 %s 分钟与班次推导值 %s 分钟不一致'
                    % (cal['daily_window_min'], win))
    # 设备字段模板与设备 vals 键一致
    keys = {f['key'] for f in ws_spec['device_fields']}
    for w in ws_spec['workshops']:
        for d in w['devices']:
            if set(d['vals'].keys()) != keys:
                errs.append('设备 %s 的 vals 键与字段模板不一致' % d['name'])
    # 车间口径与 rules 硬约束条目数
    if len(rules['aps']['hard_constraints']) != 9:
        errs.append('硬约束应为 9 条')
    if len(rules['aps']['soft_goals']) != 5:
        errs.append('软目标应为 5 条')
    # 工序阶段与 workshop 适用车间
    wids = {w['id'] for w in ws_spec['workshops']}
    for s in pl_spec['stages']:
        for wid in s['ws']:
            if wid not in wids:
                errs.append('阶段 %s 引用了不存在的车间 %s' % (s['name'], wid))
    if [s['order'] for s in pl_spec['stages']] != list(range(1, len(pl_spec['stages']) + 1)):
        errs.append('工序 order 不连续')
    # 与网页 app.js 比对关键数字；窗口由班次推导，不允许重新注册为独立设置项
    a = io.open(WEB, encoding='utf-8').read()
    for token in ["def: 7,", "def: 'K-r_p+1'", "def: 25,", "def: 100,", "def: '1899-12-30'", "def: 4,"]:
        if token not in a:
            errs.append('网页 app.js 缺少预期默认值片段 %s' % token)
    if "key: 'shift_window'" in a:
        errs.append('网页 app.js 仍注册 shift_window；每日窗口须由班次与加班推导')
    return errs


def main():
    rules, ws_spec, pl_spec = load('rules.json'), load('workshops.json'), load('pipeline.json')
    errs = check(rules, ws_spec, pl_spec)
    print('=== spec 一致性校验 ===')
    for n in ('rules.json', 'workshops.json', 'pipeline.json'):
        print('%s  sha256:%s' % (n, sha(os.path.join(SPEC, n))))
    if errs:
        for e in errs:
            print('ERR ', e)
        print('FAIL 共 %d 项' % len(errs))
        return 1
    print('OK  spec 内部一致，且与网页注册表默认值一致')
    if '--check' in sys.argv:
        return 0
    out = os.path.join(ROOT, 'tools', 'generated')
    os.makedirs(out, exist_ok=True)
    for name, text in [('WORKSHOPS.js', build_workshops(ws_spec)),
                       ('DEVICES.js', build_devices(ws_spec)),
                       ('PIPELINE.js', build_pipeline(pl_spec)),
                       ('PARAM_GROUPS.js', build_param_groups(ws_spec)),
                       ('DEVICE_FIELDS.js', build_device_fields(ws_spec)),
                       ('IMPORT_SOURCES.js', build_import_sources(pl_spec))]:
        io.open(os.path.join(out, name), 'w', encoding='utf-8').write(text + '\n')
        print('GEN ', 'tools/generated/' + name)
    return 0


if __name__ == '__main__':
    sys.exit(main())
