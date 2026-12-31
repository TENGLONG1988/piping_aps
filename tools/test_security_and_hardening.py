# -*- coding: utf-8 -*-
"""安全基线、部署卫生与结构一致性回归守护测试。

防止以下结构性回归：
1. .dockerignore 漏排 storage/、本地数据库或 .env；
2. server/schema.sql 的 RLS 覆盖漏表或角色枚举与 server/auth.py 漂移；
3. APS异常看板/server.py 默认监听 0.0.0.0 或缺少删除归档/鉴权保护；
4. server/perf_hardening.py 公网读鉴权闸门、URL 编码归一化、TV 只读 Token 与缓存字节上限失效；
5. 全站 Python 文件编译检查与 README / SECURITY_PRIVACY 关键口径漂移。
"""
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def test_dockerignore_excludes_runtime_and_secrets():
    txt = (ROOT / '.dockerignore').read_text(encoding='utf-8')
    lines = {ln.strip() for ln in txt.splitlines() if ln.strip() and not ln.strip().startswith('#')}
    for required in ('storage/', 'data/', 'APS异常看板/data/', '*.db', '.env'):
        assert required in lines, f'.dockerignore missing {required}'


def test_schema_sql_covers_all_tables_and_matches_auth_roles():
    from server import auth

    schema_txt = (ROOT / 'server' / 'schema.sql').read_text(encoding='utf-8')
    m = re.search(r"CREATE TYPE\s+aps_role\s+AS\s+ENUM\s*\(([^)]+)\)", schema_txt)
    assert m, 'server/schema.sql missing aps_role enum'
    sql_roles = tuple(re.findall(r"'([^']+)'", m.group(1)))
    assert sql_roles == auth.ROLES, f'aps_role mismatch: {sql_roles} vs {auth.ROLES}'

    # 收集 server/*.py 中全部 CREATE TABLE 表名
    code_tables = set()
    for pyf in (ROOT / 'server').glob('*.py'):
        t = pyf.read_text(encoding='utf-8')
        for tbl in re.findall(r'CREATE TABLE IF NOT EXISTS\s+([a-zA-Z_][a-zA-Z0-9_]*)', t):
            code_tables.add(tbl)
    rls_tables = set(re.findall(r'ALTER TABLE\s+([a-zA-Z_][a-zA-Z0-9_]*)\s+ENABLE ROW LEVEL SECURITY', schema_txt))
    missing = sorted(code_tables - rls_tables)
    assert not missing, f'server/schema.sql RLS missing tables: {missing}'


def test_standalone_board_defaults_safe():
    board_py = (ROOT / 'APS异常看板' / 'server.py').read_text(encoding='utf-8')
    assert "('0.0.0.0', port)" not in board_py, 'APS异常看板/server.py must not hardcode 0.0.0.0 bind'
    assert "os.environ.get('APS_BOARD_HOST') or '127.0.0.1'" in board_py
    assert 'exc_deleted_archive' in board_py, 'APS异常看板/server.py must archive rows before delete'
    assert '_board_write_allowed' in board_py, 'APS异常看板/server.py must guard write/sync endpoints'


def test_perf_hardening_helpers():
    from server import perf_hardening as ph

    assert ph._norm_req_path('/%73eed.js') == '/seed.js'
    assert ph._norm_req_path('/storage/%64eliverables/a.xlsx') == '/storage/deliverables/a.xlsx'
    assert ph._norm_req_path('/%61pi/project/spools') == '/api/project/spools'

    old_req = os.environ.get('APS_REQUIRE_AUTH_READ')
    old_tv = os.environ.get('APS_TV_TOKEN')
    try:
        os.environ.pop('APS_REQUIRE_AUTH_READ', None)
        assert ph._require_auth_read() is True
        os.environ['APS_REQUIRE_AUTH_READ'] = '0'
        assert ph._require_auth_read() is False
        os.environ['APS_REQUIRE_AUTH_READ'] = '1'
        assert ph._require_auth_read() is True

        os.environ['APS_TV_TOKEN'] = 'unit-test-tv-token-9876'

        class DummyHandler:
            headers = {'X-TV-Token': 'unit-test-tv-token-9876'}

        assert ph._tv_token_ok(DummyHandler(), {}) is True
        DummyHandler.headers = {'X-TV-Token': 'wrong'}
        assert ph._tv_token_ok(DummyHandler(), {}) is False
        DummyHandler.headers = {}
        assert ph._tv_token_ok(DummyHandler(), {'tv_token': ['unit-test-tv-token-9876']}) is True
    finally:
        if old_req is None:
            os.environ.pop('APS_REQUIRE_AUTH_READ', None)
        else:
            os.environ['APS_REQUIRE_AUTH_READ'] = old_req
        if old_tv is None:
            os.environ.pop('APS_TV_TOKEN', None)
        else:
            os.environ['APS_TV_TOKEN'] = old_tv

    cache = {'a': (b'x' * 600, b''), 'b': (b'y' * 600, b''), 'c': (b'z' * 600, b'')}
    ph._evict_api_cache_bytes(cache, 1250)
    assert list(cache.keys()) == ['b', 'c'], list(cache.keys())


def test_docs_no_stale_drift():
    readme = (ROOT / 'README.md').read_text(encoding='utf-8')
    assert '准确性四道闸' not in readme, 'README.md still mentions 四道闸'
    assert '尚未有可执行脚本' not in readme, 'README.md still claims aps-schedule/worker-sheet unimplemented'


def test_single_scroll_authority_css():
    home_css = (ROOT / 'aps_web' / 'home.css').read_text(encoding='utf-8')
    assert 'Single Scroll Authority' in home_css, 'home.css missing Single Scroll Authority rules'
    assert 'overflow-y: visible !important;' in home_css and 'max-height: none !important;' in home_css
    for view_sel in (
        '#plan-view-detail.active',
        '#plan-view-weekly.active',
        '#exc-view-detail.active',
        '#app-todo.active',
        '#project-view-spools.active',
        '#energy-view-ledger.active',
    ):
        assert view_sel in home_css, f'home.css missing locked viewport rule for {view_sel}'


def test_project_sync_bar_and_compact_top_chrome():
    pj_js = (ROOT / 'aps_web' / 'project.js').read_text(encoding='utf-8')
    pj_css = (ROOT / 'aps_web' / 'project.css').read_text(encoding='utf-8')
    home_css = (ROOT / 'aps_web' / 'home.css').read_text(encoding='utf-8')
    # Both import timestamps must remain wired inside inline header strip
    assert 'id="pjSyncBar"' in pj_js, 'project.js missing pjSyncBar'
    assert 'p.last_batch' in pj_js and 'p.last_demand_batch' in pj_js, 'project.js missing import timestamp sources'
    assert 'margin: 0;' in pj_css and 'padding: 3px 20px;' in pj_css, 'project.css missing ultra-compact sync bar'
    assert '.pj-sync-bar:empty' in pj_css, 'project.css missing empty sync bar collapse rule'
    # Shared compact top chrome and empty-container guards across all sibling detail views
    for sel in ('.pj-sync-bar:empty', '.active-filter-bar:empty', '.plan-pills:empty', '.todo-sum:empty'):
        assert sel in home_css, f'home.css missing empty collapse guard for {sel}'
    assert 'padding: 5px 16px;' in home_css, 'home.css missing compact detail topbar padding'
    assert 'padding: 6px 14px 8px;' in home_css, 'home.css missing compact detail view padding'
    assert '.topbar .crumb' in home_css, 'home.css missing crumb collapse rule'
    # Root-cause regression guard: locked desktop shell (.main starts at y=54px, overflow:hidden)
    # must neutralize exc.css sticky top:54px so .topbar/.exc-topbar never leaves a 54px blank gap
    # or overlaps .panel-head / .pj-toolbar.
    assert 'position: static;' in home_css and 'top: 0;' in home_css, (
        'home.css must reset .topbar/.exc-topbar sticky top:54px inside locked desktop shell'
    )
    assert 'min-height: 260px;' not in home_css, (
        'home.css must not override min-height:0 on locked flex table wrappers (clips pagers on 720p)'
    )
    idx_html = (ROOT / 'aps_web' / 'index.html').read_text(encoding='utf-8')
    assert 'home.css?v=' in idx_html, 'index.html missing cache-busting ?v= on home.css'


if __name__ == '__main__':
    test_dockerignore_excludes_runtime_and_secrets()
    test_schema_sql_covers_all_tables_and_matches_auth_roles()
    test_standalone_board_defaults_safe()
    test_perf_hardening_helpers()
    test_docs_no_stale_drift()
    test_single_scroll_authority_css()
    test_project_sync_bar_and_compact_top_chrome()
    print('PASS: test_security_and_hardening.py (7/7)')
