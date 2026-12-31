# -*- coding: utf-8 -*-
"""回归测试：使用帮助（帮助菜单）资源、挂载与核心口径完整性校验。"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HELP_JS = os.path.join(ROOT, 'aps_web', 'help.js')
HELP_CSS = os.path.join(ROOT, 'aps_web', 'help.css')
CLOUD_JS = os.path.join(ROOT, 'aps_web', 'cloud.js')


def read(path):
    with open(path, 'r', encoding='utf-8') as f:
        return f.read()


def test_assets_and_loader():
    assert os.path.isfile(HELP_JS), '缺少 aps_web/help.js'
    assert os.path.isfile(HELP_CSS), '缺少 aps_web/help.css'
    cloud = read(CLOUD_JS)
    assert 'help.css' in cloud and 'help.js' in cloud, 'cloud.js 未挂载 help.css/help.js'
    assert 'apsHelpCss' in cloud and 'apsHelpJs' in cloud, 'cloud.js 缺少幂等 id 守卫'


def test_js_syntax():
    res = subprocess.run(['node', '--check', HELP_JS], capture_output=True, text=True)
    assert res.returncode == 0, f'help.js 语法错误: {res.stderr}'
    res2 = subprocess.run(['node', '--check', CLOUD_JS], capture_output=True, text=True)
    assert res2.returncode == 0, f'cloud.js 语法错误: {res2.stderr}'


def test_content_ground_truth():
    js = read(HELP_JS)
    required_terms = [
        # 导航与核心模块
        '首页看板', '经营总览', '车间调度', '我的工作台',
        '项目看板', '项目总览', '项目特征', '数据异常', '管段台账',
        '全量导入更新', '需求计划导入更新',
        'F502HULL', 'DCR', '分段聚合', 'block',
        '计划管理', '配料与组对计划', 'NDT', '14:00', '双条件准入',
        '排程输入设置', '工厂日历',
        '异常管理', '异常删除规则', 'delete', 'solver', 'raiser', '403',
        '单向解耦', 'actual_date',
        '下料作业', '套料工作台',
        '能源管理',
        '我的待办', '批量完成', '批量编辑',
        '车间与班长', '电视大屏安全 Token', 'APS_TV_TOKEN', '/tv.html',
        'X-APS-Client', 'APS_REQUIRE_AUTH_READ', '401',
        # 搜索与交互
        'helpSearchInput', 'helpSearchClear', 'helpMatchStat', 'helpChips',
        'helpEmptyReset', '未找到匹配的帮助条目',
        # 全员开放无额外权限门控
        'data-page="help"', 'window.APS_HELP',
    ]
    missing = [t for t in required_terms if t not in js]
    assert not missing, f'help.js 缺少关键真实口径/交互标记: {missing}'
    # 确保未给帮助菜单添加权限门控
    assert "perm('help')" not in js and 'perm("help")' not in js, '帮助菜单不应设额外权限门控'


def test_css_theme_and_mobile():
    css = read(HELP_CSS)
    for tok in ['var(--surface)', 'var(--ink)', 'var(--line)', 'var(--blue)', 'var(--orange-soft)', 'var(--red-soft)']:
        assert tok in css, f'help.css 缺少主题变量 {tok}'
    assert '@media (max-width: 768px)' in css, 'help.css 缺少移动端响应式规则'
    assert 'min-width: 0' in css, 'help.css 缺少 flex/grid 溢出保护 min-width: 0'
    assert 'overflow-wrap: anywhere' in css, 'help.css 缺少长词换行保护'


def main():
    tests = [
        test_assets_and_loader,
        test_js_syntax,
        test_content_ground_truth,
        test_css_theme_and_mobile,
    ]
    for fn in tests:
        fn()
        print('PASS', fn.__name__)
    print(f'OK  {len(tests)}/{len(tests)} passed')
    return 0


if __name__ == '__main__':
    sys.exit(main())
