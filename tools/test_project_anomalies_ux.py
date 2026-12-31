# -*- coding: utf-8 -*-
"""回归测试：项目看板异常闭环/转发防连点保护、本地日期(非UTC)截止日与柱状图 WIP 文案/单位。"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JS_PATH = ROOT / 'aps_web' / 'project.js'


def run_tests():
    js = JS_PATH.read_text(encoding='utf-8')

    # 1. [data-an-close] 防重复提交与失败恢复
    assert "b.dataset.busy = '1';" in js, 'Missing busy guard on [data-an-close]'
    assert "b.textContent = '闭环中…';" in js, 'Missing busy label on [data-an-close]'
    assert "if (b.disabled || b.dataset.busy === '1') return;" in js, 'Missing early return on [data-an-close]'

    # 2. #pjFwdSubmit 防重复提交与失败恢复
    assert "btn.dataset.busy = '1';" in js, 'Missing busy guard on #pjFwdSubmit'
    assert "btn.textContent = '转发中…';" in js, 'Missing busy label on #pjFwdSubmit'
    assert "if (!btn || btn.disabled || btn.dataset.busy === '1') return;" in js, 'Missing early return on #pjFwdSubmit'

    # 3. openForwardModal 不再使用 toISOString().slice(0, 10)（UTC 偏移）
    fwd_start = js.index('function openForwardModal(')
    fwd_end = js.index('function syncSpoolFilterControls(')
    fwd_block = js[fwd_start:fwd_end]
    assert 'toISOString()' not in fwd_block, 'openForwardModal must not use UTC toISOString()'
    assert 'dueDt.getFullYear()' in fwd_block and 'dueDt.getMonth() + 1' in fwd_block and 'dueDt.getDate()' in fwd_block, \
        'openForwardModal must format defDue using local calendar date'

    # 4. renderProcessBarPanel 工序柱状图文案、单位与海工节点保护
    pbar_start = js.index('function renderProcessBarPanel(')
    pbar_end = js.index('function renderDailyChartSvg(')
    pbar_block = js[pbar_start:pbar_end]
    assert "const PENDING_LBL = { cut: '待组对', fit: '待焊接', weld: '待放行', release: '待交接' };" in pbar_block
    assert "'在制 <b>'" not in pbar_block, 'Misleading 在制 label must not appear under process bars'
    assert 'b.wip_wt_t' in pbar_block, 'Weight view must render wip_wt_t'
    assert "b.key === 'ndt' || b.key === 'test'" in pbar_block
    assert "b.key === 'hoist'" in pbar_block
    assert "b.key === 'install_done'" in pbar_block
    assert "质检节点" in pbar_block
    assert "待吊装" in pbar_block
    assert "待安装" in pbar_block

    # 5. 异常字典规则提示 tooltip
    assert 'x.rule_hint' in js, 'Anomaly dictionary must surface rule_hint tooltip'

    print('PASS: test_project_anomalies_ux.py')


if __name__ == '__main__':
    run_tests()
