# -*- coding: utf-8 -*-
"""Regression test for web-based TV dashboard security token management.

Covers:
1. Unauthenticated GET/POST /api/tv/token -> 401
2. Non-admin (editor / viewer / pending) GET/POST /api/tv/token -> 403
3. TV-token-only request cannot access /api/tv/token -> 401
4. CSRF protection: foreign Origin without X-APS-Client: 1 -> 403
5. Admin GET when unconfigured -> configured=False, source='none'
6. Env-var fallback (APS_TV_TOKEN) -> source='env', TV route accepts env token, rejects wrong token
7. Admin POST generate -> source='web', overrides env var (old env token rejected),
   accepts new web token via ?tv_token=, X-TV-Token, and Authorization: Bearer
8. Admin POST rotate (generate again) -> old web token rejected, new web token accepted
9. Admin POST set (custom token) -> validates length/chars (400), accepts valid custom token
10. Admin POST clear -> falls back to env var (source='env'), old web token rejected, env token accepted again
11. No raw token leak in events log table, /api/health, or /api/auth/me; Cache-Control: no-store on /api/tv/token
"""
import http.cookiejar
import json
import os
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _req(base, path, method='GET', body=None, headers=None, opener=None):
    data = None
    hdrs = dict(headers or {})
    if body is not None:
        data = json.dumps(body).encode('utf-8')
        hdrs.setdefault('Content-Type', 'application/json')
    req = urllib.request.Request(base + path, data=data, headers=hdrs, method=method)
    fn = opener.open if opener else urllib.request.urlopen
    try:
        with fn(req, timeout=10) as resp:
            raw = resp.read().decode('utf-8', errors='replace')
            return resp.status, json.loads(raw) if raw.startswith('{') else raw, dict(resp.headers)
    except urllib.error.HTTPError as e:
        raw = e.read().decode('utf-8', errors='replace')
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = raw
        return e.code, parsed, dict(e.headers)


def _new_opener():
    cj = http.cookiejar.CookieJar()
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))


def main():
    tmp_dir = tempfile.mkdtemp(prefix='aps_tv_tok_test_')
    old_env = {k: os.environ.get(k) for k in (
        'APS_DATA_DIR', 'APS_REQUIRE_AUTH_READ', 'APS_TV_TOKEN',
        'APS_ADMIN_EMAIL', 'APS_ADMIN_PASSWORD',
    )}
    srv = None
    th = None
    try:
        os.environ['APS_DATA_DIR'] = tmp_dir
        os.environ['APS_REQUIRE_AUTH_READ'] = '1'
        os.environ.pop('APS_TV_TOKEN', None)
        os.environ['APS_ADMIN_EMAIL'] = 'admin-test@wison.com'
        os.environ['APS_ADMIN_PASSWORD'] = 'AdminPass!2026'

        sys.path.insert(0, str(ROOT))
        from server import app as app_mod
        from server import auth as auth_mod
        from server import perf_hardening as ph

        # Re-point app_mod DB to isolated temp dir
        app_mod.DATA_DIR = tmp_dir
        app_mod.STORAGE = tmp_dir
        app_mod.DB_PATH = os.path.join(tmp_dir, 'aps.db')
        app_mod.init_db()
        ph.install_routes(app_mod)

        # Create editor, viewer, pending users
        c = app_mod.db()
        try:
            for email, role in (
                ('editor@wison.com', 'editor'),
                ('viewer@wison.com', 'viewer'),
                ('pending@wison.com', 'pending'),
            ):
                auth_mod.register(c, email, 'UserPass!2026', name=role)
                if role != 'pending':
                    auth_mod.set_role(c, email, role)
        finally:
            c.close()

        srv = ThreadingHTTPServer(('127.0.0.1', 0), app_mod.Handler)
        port = srv.server_address[1]
        base = f'http://127.0.0.1:{port}'
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()

        # 1. Unauthenticated blocked (401)
        st, _, _ = _req(base, '/api/tv/token')
        assert st == 401, f'Expected 401 unauth GET, got {st}'
        st, _, _ = _req(base, '/api/tv/token', method='POST', body={'action': 'generate'},
                        headers={'X-APS-Client': '1'})
        assert st == 401, f'Expected 401 unauth POST, got {st}'

        # 2. Non-admin users blocked (403)
        for email in ('editor@wison.com', 'viewer@wison.com', 'pending@wison.com'):
            op = _new_opener()
            st, _, _ = _req(base, '/api/auth/login', method='POST',
                            body={'email': email, 'password': 'UserPass!2026'},
                            headers={'X-APS-Client': '1'}, opener=op)
            assert st == 200, f'Login failed for {email}: {st}'
            st, _, _ = _req(base, '/api/tv/token', opener=op)
            assert st == 403, f'Expected 403 GET for {email}, got {st}'
            st, _, _ = _req(base, '/api/tv/token', method='POST', body={'action': 'generate'},
                            headers={'X-APS-Client': '1'}, opener=op)
            assert st == 403, f'Expected 403 POST for {email}, got {st}'

        # 3. Admin login
        admin_op = _new_opener()
        st, j, _ = _req(base, '/api/auth/login', method='POST',
                        body={'email': 'admin-test@wison.com', 'password': 'AdminPass!2026'},
                        headers={'X-APS-Client': '1'}, opener=admin_op)
        assert st == 200 and j.get('ok'), f'Admin login failed: {st} {j}'

        # 4. CSRF check: foreign Origin without X-APS-Client: 1 -> 403
        st, _, _ = _req(base, '/api/tv/token', method='POST',
                        body={'action': 'generate'},
                        headers={'Origin': 'https://evil.example.com'},
                        opener=admin_op)
        assert st == 403, f'Expected 403 CSRF rejection, got {st}'

        # 5. Unconfigured initially
        st, j, hdrs = _req(base, '/api/tv/token', opener=admin_op)
        assert st == 200 and j['configured'] is False and j['source'] == 'none', j
        assert 'no-store' in (hdrs.get('Cache-Control') or '').lower(), hdrs

        # 6. Env-var fallback preserved
        env_tok = 'EnvFallbackToken_1234567890'
        os.environ['APS_TV_TOKEN'] = env_tok
        st, j, _ = _req(base, '/api/tv/token', opener=admin_op)
        assert st == 200 and j['configured'] is True and j['source'] == 'env' and j['has_env_fallback'] is True, j
        assert env_tok not in j['masked'], f'Masked token leaked raw value: {j["masked"]}'

        st, _, _ = _req(base, f'/api/tv/workshops?tv_token={env_tok}')
        assert st == 200, f'Env token should work on /api/tv/workshops, got {st}'
        st, _, _ = _req(base, '/api/tv/workshops?tv_token=WrongTokenValue_0000')
        assert st == 401, f'Wrong token should be rejected, got {st}'

        # TV token must NOT grant access to /api/tv/token itself
        st, _, _ = _req(base, f'/api/tv/token?tv_token={env_tok}')
        assert st == 401, f'TV token must not access /api/tv/token, got {st}'
        st, _, _ = _req(base, '/api/tv/token', headers={'X-TV-Token': env_tok})
        assert st == 401, f'X-TV-Token must not access /api/tv/token, got {st}'

        # 7. Admin generates web token -> overrides env var
        st, j, _ = _req(base, '/api/tv/token', method='POST',
                        body={'action': 'generate'},
                        headers={'X-APS-Client': '1'}, opener=admin_op)
        assert st == 200 and j['configured'] is True and j['source'] == 'web', j
        web_tok_1 = j['token']
        assert len(web_tok_1) >= 32 and j['entry_path'].startswith('/tv.html?tv_token='), j

        # Old env token MUST be rejected while web override is active
        st, _, _ = _req(base, f'/api/tv/workshops?tv_token={env_tok}')
        assert st == 401, f'Env token should be rejected when web override is active, got {st}'

        # New web token accepted via query param, X-TV-Token, Authorization: Bearer
        st, _, _ = _req(base, f'/api/tv/workshops?tv_token={web_tok_1}')
        assert st == 200, f'web_tok_1 query rejected: {st}'
        st, _, _ = _req(base, '/api/tv/workshops', headers={'X-TV-Token': web_tok_1})
        assert st == 200, f'web_tok_1 X-TV-Token rejected: {st}'
        st, _, _ = _req(base, '/api/home/overview', headers={'Authorization': f'Bearer {web_tok_1}'})
        assert st == 200, f'web_tok_1 Bearer rejected: {st}'

        # 8. Rotate web token -> web_tok_1 rejected immediately
        st, j, _ = _req(base, '/api/tv/token', method='POST',
                        body={'action': 'rotate'},
                        headers={'X-APS-Client': '1'}, opener=admin_op)
        assert st == 200 and j['source'] == 'web', j
        web_tok_2 = j['token']
        assert web_tok_2 != web_tok_1
        st, _, _ = _req(base, f'/api/tv/workshops?tv_token={web_tok_1}')
        assert st == 401, f'Old rotated token should be rejected, got {st}'
        st, _, _ = _req(base, f'/api/tv/workshops?tv_token={web_tok_2}')
        assert st == 200, f'New rotated token should be accepted, got {st}'

        # 9. Custom token validation & save
        st, _, _ = _req(base, '/api/tv/token', method='POST',
                        body={'action': 'set', 'token': 'short'},
                        headers={'X-APS-Client': '1'}, opener=admin_op)
        assert st == 400, f'Short token should be 400, got {st}'
        st, _, _ = _req(base, '/api/tv/token', method='POST',
                        body={'action': 'set', 'token': 'bad token with spaces!@#$'},
                        headers={'X-APS-Client': '1'}, opener=admin_op)
        assert st == 400, f'Invalid chars token should be 400, got {st}'

        custom_tok = 'CustomTvToken_2026.Ok-Val'
        st, j, _ = _req(base, '/api/tv/token', method='POST',
                        body={'action': 'set', 'token': custom_tok},
                        headers={'X-APS-Client': '1'}, opener=admin_op)
        assert st == 200 and j['source'] == 'web' and j['token'] == custom_tok, j
        st, _, _ = _req(base, f'/api/tv/workshops?tv_token={web_tok_2}')
        assert st == 401, f'Previous token should be rejected after custom set, got {st}'
        st, _, _ = _req(base, f'/api/tv/workshops?tv_token={custom_tok}')
        assert st == 200, f'Custom token should be accepted, got {st}'

        # 10. Clear web override -> falls back to env var
        st, j, _ = _req(base, '/api/tv/token', method='POST',
                        body={'action': 'clear'},
                        headers={'X-APS-Client': '1'}, opener=admin_op)
        assert st == 200 and j['source'] == 'env' and j['configured'] is True, j
        st, _, _ = _req(base, f'/api/tv/workshops?tv_token={custom_tok}')
        assert st == 401, f'Cleared web token should be rejected, got {st}'
        st, _, _ = _req(base, f'/api/tv/workshops?tv_token={env_tok}')
        assert st == 200, f'Env token should work again after clear, got {st}'

        # 11. No raw token leak in events log or public endpoints
        c = app_mod.db()
        try:
            all_events = json.dumps([dict(r) for r in c.execute('SELECT * FROM events').fetchall()], ensure_ascii=False)
        finally:
            c.close()
        for secret in (env_tok, web_tok_1, web_tok_2, custom_tok):
            assert secret not in all_events, f'Raw token leaked in events log!'

        st, health_j, _ = _req(base, '/api/health')
        st2, me_j, _ = _req(base, '/api/auth/me')
        pub_dump = json.dumps({'h': health_j, 'm': me_j}, ensure_ascii=False)
        for secret in (env_tok, web_tok_1, web_tok_2, custom_tok):
            assert secret not in pub_dump, f'Raw token leaked in public response!'

        print('PASS: test_tv_token_admin.py (11/11)')
    finally:
        if srv is not None:
            srv.shutdown()
            srv.server_close()
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


if __name__ == '__main__':
    main()
