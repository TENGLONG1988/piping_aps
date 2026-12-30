# -*- coding: utf-8 -*-
"""Regression tests for core hardening fixes:
1. server/auth.py: bounded _fail_log sweep & hard cap under rotating login keys.
2. server/perf_hardening.py:
   - normalized path matching for POST cache invalidation (trailing/double slashes)
   - page > max_pg clamping on /api/project/anomalies when col_filters is active
"""
import io
import json
import os
import sqlite3
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from server import auth, perf_hardening, project as pj, project_demand as pd


def test_auth_fail_log_bounded():
    with auth._fail_lock:
        auth._fail_log.clear()
    now_ts = time.time()
    with auth._fail_lock:
        for i in range(auth._FAIL_SWEEP_THRESHOLD + 50):
            auth._fail_log[f'10.0.0.{i}|old{i}@wison.com'] = [now_ts - auth._FAIL_WINDOW_SEC - 10]
    auth.record_login_fail('10.0.1.1|active@wison.com')
    with auth._fail_lock:
        assert len(auth._fail_log) == 1, f'expected expired entries swept, got {len(auth._fail_log)}'
        assert '10.0.1.1|active@wison.com' in auth._fail_log

    with auth._fail_lock:
        auth._fail_log.clear()
        for i in range(auth._FAIL_MAX_KEYS + 200):
            auth._fail_log[f'10.1.{i // 256}.{i % 256}|u{i}@wison.com'] = [now_ts - 10 + (i * 0.0001)]
    auth.record_login_fail('10.9.9.9|newest@wison.com')
    with auth._fail_lock:
        assert len(auth._fail_log) <= auth._FAIL_MAX_KEYS, (
            f'_fail_log exceeded hard cap {auth._FAIL_MAX_KEYS}: {len(auth._fail_log)}'
        )
        assert '10.9.9.9|newest@wison.com' in auth._fail_log
        auth._fail_log.clear()
    print('PASS: test_auth_fail_log_bounded')


def test_perf_hardening_norm_path_invalidation():
    bumped = []

    class DummyHandler:
        def __init__(self, path, status):
            self.path = path
            self._last_status = status

        def do_GET(self):
            pass

        def _sec_headers(self):
            pass

        def send_response(self, code, msg=None):
            pass

        def body_json(self):
            return {}

        def send_json(self, *a, **kw):
            pass

        def send_cached_json(self, *a, **kw):
            pass

        def _log_exc(self, *a, **kw):
            pass

        def _do_POST_inner(self):
            pass

    class DummyApp:
        Handler = DummyHandler

        @staticmethod
        def bump_data_version():
            bumped.append(1)

    orig_init_project_db = pj.init_project_db
    try:
        perf_hardening.install_routes(DummyApp)
        # Double-slash & trailing-slash mutating route should invalidate cache
        h1 = DummyHandler('/api//project/import_xlsx/', 200)
        h1._do_POST_inner()
        assert len(bumped) == 1, f'expected normalized /api/project/import_xlsx/ to bump version, got {len(bumped)}'

        # Trailing-slash preview_xlsx should NOT invalidate cache
        h2 = DummyHandler('/api/project/demand/preview_xlsx/', 200)
        h2._do_POST_inner()
        assert len(bumped) == 1, f'expected preview_xlsx/ not to bump version, got {len(bumped)}'

        # Failed 4xx request should NOT invalidate cache
        h3 = DummyHandler('/api/project/import_xlsx', 403)
        h3._do_POST_inner()
        assert len(bumped) == 1, f'expected 403 not to bump version, got {len(bumped)}'
    finally:
        pj.init_project_db = orig_init_project_db
    print('PASS: test_perf_hardening_norm_path_invalidation')


def test_anomalies_col_filters_page_clamp():
    c = sqlite3.connect(':memory:')
    c.row_factory = sqlite3.Row
    pj.init_project_db(c)
    pd.init_demand_db(c)
    c.execute(
        "INSERT INTO project_anomalies "
        "(project_no, spool_no, anomaly_code, category, anomaly_name, severity, status, assigned_team) "
        "VALUES ('S416-1', 'SP-001', 'E01', '技术数据异常', '名1', 'P1', 'open', 'T1')"
    )
    c.execute(
        "INSERT INTO project_anomalies "
        "(project_no, spool_no, anomaly_code, category, anomaly_name, severity, status, assigned_team) "
        "VALUES ('S416-1', 'SP-002', 'E02', '技术数据异常', '名2', 'P2', 'open', 'T1')"
    )
    c.commit()

    src = io.open(os.path.join(ROOT, 'server', 'perf_hardening.py'), encoding='utf-8').read()
    assert "res = _pd.query_anomalies_with_col_filters(c, proj, col_filters=cf_raw, **kw_retry)" in src, (
        'missing page > max_pg clamping retry for col_filters anomalies'
    )

    cf = json.dumps({'anomaly_code': ['E01']}, ensure_ascii=False)
    res_high = pd.query_anomalies_with_col_filters(c, 'S416-1', col_filters=cf, status='active', page='9', page_size='50')
    assert res_high['total_filtered'] == 1, res_high
    assert res_high['page'] == 1
    assert len(res_high['items']) == 1
    c.close()
    print('PASS: test_anomalies_col_filters_page_clamp')


if __name__ == '__main__':
    test_auth_fail_log_bounded()
    test_perf_hardening_norm_path_invalidation()
    test_anomalies_col_filters_page_clamp()
    print('ALL REGRESSION TESTS PASSED')
