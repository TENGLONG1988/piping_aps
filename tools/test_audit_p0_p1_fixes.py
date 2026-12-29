# -*- coding: utf-8 -*-
"""Regression tests for verified P0/P1 audit fixes:
1. P0 server/perf_hardening.py: calls app_mod.bump_data_version() on 2xx writes
   instead of non-existent bump_data_ver().
2. P1 engine/remnant_nesting.py: optimize_batch() excludes INFEASIBLE groups
   from baseline steel savings.
3. P1 engine/din_calc.py: streaming read_only=True via iter_rows() and explicit wb_val.close().
4. P1 server/app.py: do_POST only calls bump_data_version() on 2xx mutating requests
   (not on failed login / 401 / 403 / 404 or auth endpoints).
5. P1 server/app.py, server/project.py, server/project_demand.py, server/energy.py:
   explicit 401 auth guards on deliverables and export endpoints even when
   APS_REQUIRE_AUTH_READ=0.
"""
import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _req(url, method='GET', body=None, headers=None):
    hdrs = dict(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode('utf-8')
        hdrs.setdefault('Content-Type', 'application/json')
        hdrs.setdefault('X-APS-Client', '1')
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_remnant_nesting_infeasible_no_fake_savings():
    from engine import remnant_nesting as rn

    res = rn.optimize_batch(
        segments_all=[
            {'id': 'OK-1', 'd': 2.0, 'mat': 'CS', 'len_mm': 2000, 'tray': 'T1'},
            {'id': 'BAD-1', 'd': 4.0, 'mat': 'CS', 'len_mm': 7000, 'tray': 'T2'},
        ],
        stock_length_mm=6000,
        kerf_mm=3,
        time_limit_sec=1.0,
    )
    assert res['ok'] is False, res
    assert res['baseline_new_stock_mm'] == 6000, res
    assert res['optimized_new_stock_mm'] == 6000, res
    assert res['new_steel_saved_mm'] == 0, res
    assert res['new_steel_saving_pct'] == 0.0, res
    print('PASS 1. remnant_nesting INFEASIBLE excludes fake savings')


def test_din_calc_streaming_read_and_close():
    import openpyxl
    from engine import din_calc, load_spec

    rules = load_spec()
    with tempfile.TemporaryDirectory() as td:
        out_path = os.path.join(td, 'din_out.xlsx')
        audit_path = os.path.join(td, 'din_audit.xlsx')
        src_path = os.path.join(ROOT, 'F502套料清单J001_列已准备.xlsx')
        if not os.path.isfile(src_path):
            raise AssertionError('Missing fixture: ' + src_path)

        orig_load = openpyxl.load_workbook
        opened_ro = []

        def _spy_load(*args, **kwargs):
            wb = orig_load(*args, **kwargs)
            if kwargs.get('read_only'):
                orig_close = wb.close
                rec = {'closed': False}

                def _wrapped_close():
                    rec['closed'] = True
                    return orig_close()

                wb.close = _wrapped_close
                opened_ro.append(rec)
            return wb

        openpyxl.load_workbook = _spy_load
        try:
            res = din_calc.main(src_path, out_path, audit_path, rules=rules)
        finally:
            openpyxl.load_workbook = orig_load

        assert res['ROWS'] > 0 and res['DIN_SUM'] > 0, res
        assert opened_ro and all(x['closed'] for x in opened_ro), opened_ro
        assert os.path.isfile(out_path) and os.path.isfile(audit_path)
    print('PASS 2. din_calc streaming iter_rows() closes read_only workbook')


def test_server_cache_and_auth_guards():
    with tempfile.TemporaryDirectory() as td:
        os.environ['APS_STORAGE'] = td
        os.environ['APS_DB'] = os.path.join(td, 'aps.db')
        os.environ['APS_REQUIRE_AUTH_READ'] = '0'
        os.environ['APS_ADMIN_EMAIL'] = 'admin@example.com'
        os.environ['APS_ADMIN_PASSWORD'] = 'TestPass123!'

        deliv_dir = os.path.join(td, 'deliverables')
        os.makedirs(deliv_dir, exist_ok=True)
        with open(os.path.join(deliv_dir, 'secret.xlsx'), 'wb') as f:
            f.write(b'PK\x03\x04dummy')

        from server import app as app_mod, project, project_demand, energy, perf_hardening

        app_mod.STORAGE = td
        app_mod.DB_PATH = os.path.join(td, 'aps.db')
        project.install_routes(app_mod)
        project_demand.install_routes(app_mod)
        energy.install_routes(app_mod)
        perf_hardening.install_routes(app_mod)
        app_mod.init_db()

        assert not hasattr(app_mod, 'bump_data_ver')
        assert callable(getattr(app_mod, 'bump_data_version', None))

        srv = ThreadingHTTPServer(('127.0.0.1', 0), app_mod.Handler)
        base = f'http://127.0.0.1:{srv.server_address[1]}'
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            # 5. Unauthenticated GET export/deliverables must return 401 even when APS_REQUIRE_AUTH_READ=0
            for path in (
                '/storage/deliverables/secret.xlsx',
                '/api/project/anomalies/export?project=S416-1',
                '/api/project/spools/export?project=S416-1',
                '/api/project/spools/export?project=S416-1&daily_plan=planned',
                '/api/energy/export?year=2026',
            ):
                st, body = _req(base + path)
                assert st == 401, (path, st, body)
            print('PASS 5. explicit 401 auth guards on deliverables & exports (APS_REQUIRE_AUTH_READ=0)')

            # 4a. Failed login and unauthenticated POST must NOT bump _DATA_VER
            v0 = app_mod._DATA_VER
            st, _ = _req(
                base + '/api/auth/login',
                method='POST',
                body={'email': 'admin@example.com', 'password': 'WrongPassword'},
            )
            assert st == 401, st
            time.sleep(0.05)
            assert app_mod._DATA_VER == v0, (v0, app_mod._DATA_VER)

            st, _ = _req(
                base + '/api/project/config',
                method='POST',
                body={'project_no': 'S416-1', 'default_team': '惠森班组'},
            )
            assert st in (401, 403), st
            time.sleep(0.05)
            assert app_mod._DATA_VER == v0, (v0, app_mod._DATA_VER)

            # 4b. Successful login itself must NOT bump _DATA_VER
            req = urllib.request.Request(
                base + '/api/auth/login',
                data=json.dumps({'email': 'admin@example.com', 'password': 'TestPass123!'}).encode('utf-8'),
                headers={'Content-Type': 'application/json', 'X-APS-Client': '1'},
                method='POST',
            )
            with urllib.request.urlopen(req, timeout=10) as r:
                assert r.status == 200
                cookie = r.headers.get('Set-Cookie', '').split(';', 1)[0]
            time.sleep(0.05)
            assert app_mod._DATA_VER == v0, (v0, app_mod._DATA_VER)
            print('PASS 4. failed POST & auth login do not thrash _DATA_VER')

            # 3. Authenticated 2xx mutating POST MUST bump _DATA_VER
            st, body = _req(
                base + '/api/project/config',
                method='POST',
                body={'project_no': 'S416-1', 'default_team': '惠森班组'},
                headers={'Cookie': cookie},
            )
            assert st == 200, (st, body)
            time.sleep(0.05)
            assert app_mod._DATA_VER > v0, (v0, app_mod._DATA_VER)
            print('PASS 3. perf_hardening POST /api/project/config calls bump_data_version() cleanly')
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == '__main__':
    test_remnant_nesting_infeasible_no_fake_savings()
    test_din_calc_streaming_read_and_close()
    test_server_cache_and_auth_guards()
    print('ALL AUDIT P0/P1 REGRESSION TESTS PASSED!')
