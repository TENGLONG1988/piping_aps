# -*- coding: utf-8 -*-
"""可选精确能力端到端测试：节拍校准 / 余料 1D-CSP / 滚动重排（exact + 回退契约）。"""
import io, json, os, sys, tempfile, threading, urllib.request, urllib.error, http.cookiejar

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TMP = tempfile.mkdtemp()
os.environ['APS_DATA_DIR'] = TMP
PORT = 8767
BASE = 'http://127.0.0.1:%d' % PORT


def api(path, body=None, opener=None, method=None):
    data = json.dumps(body).encode() if body is not None else None
    h = {'Content-Type': 'application/json'} if data else {}
    req = urllib.request.Request(BASE + path, data=data,
                                 method=method or ('POST' if data else 'GET'), headers=h)
    try:
        with (opener or urllib.request.build_opener()).open(req) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or '{}')


def main():
    from server import app as appmod
    from server import auth as auth_mod
    appmod.init_db()
    srv = appmod.ThreadingHTTPServer(('127.0.0.1', PORT), appmod.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    results = []

    def check(name, ok, detail=''):
        results.append((name, bool(ok)))
        print(('PASS ' if ok else 'FAIL ') + name)
        if not ok and detail != '':
            print('  detail:', detail)

    admin = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    st, j = api('/api/auth/login', {'email': auth_mod.ADMIN_EMAIL, 'password': auth_mod.ADMIN_INIT_PWD}, admin)
    check('admin login', st == 200 and j.get('ok'))

    st, j = api('/api/calibration?batch=F502-J001', opener=admin)
    check('calibration 200', st == 200 and j.get('ok') is True, str(j)[:120])
    devs = j.get('devices') if isinstance(j, dict) else []
    check('calibration shape', isinstance(devs, list) and len(devs) == 4
          and all('theoretical_8h_din' in x and 'recommended_8h_din' in x for x in devs), str(devs)[:120])

    segs = [
        {'id': 'E201-01', 'len_mm': 1850, 'd': 3, 'mat': 'Smls', 'tray': 'E201'},
        {'id': 'E201-02', 'len_mm': 1420, 'd': 3, 'mat': 'Smls', 'tray': 'E201'},
        {'id': 'E201-03', 'len_mm': 2100, 'd': 3, 'mat': 'Smls', 'tray': 'E201'},
        {'id': 'L331-01', 'len_mm': 2600, 'd': 3, 'mat': 'Smls', 'tray': 'L331'},
        {'id': 'L331-02', 'len_mm': 1950, 'd': 3, 'mat': 'Smls', 'tray': 'L331'},
        {'id': 'K000-01', 'len_mm': 2800, 'd': 3, 'mat': 'Smls', 'tray': 'K000'},
        {'id': 'K000-02', 'len_mm': 2400, 'd': 3, 'mat': 'Smls', 'tray': 'K000'},
    ]
    rems = [
        {'id': 'REM-01', 'len_mm': 3400, 'd': 3, 'mat': 'Smls'},
        {'id': 'REM-02', 'len_mm': 2200, 'd': 3, 'mat': 'Smls'},
    ]
    st, j = api('/api/nesting/optimize', {'batch': 'F502-J001', 'segments': segs, 'remnants': rems}, admin)
    check('nesting optimize ok', st == 200 and j.get('ok') is True and j.get('used_remnants') == 2
          and j.get('new_steel_saving_pct', 0) >= 30.0, str(j)[:160])
    check('nesting duration_ms', isinstance(j.get('duration_ms'), int))

    st, j = api('/api/reschedule', {'batch': 'F502-J001', 'downtime_windows': [
        {'device': '小相贯线切割机', 'start': 0, 'end': 120}], 'time_limit_sec': 2.0}, admin)
    check('reschedule exact ok', st == 200 and j.get('ok') is True and j.get('constraints_pass') is True
          and j.get('caliber_used') == 'exact', str(j)[:200])
    check('reschedule contract fields', isinstance(j.get('tray_kit'), dict)
          and j.get('max_finish') and j.get('days_used', 0) >= 1
          and j.get('overtime_total_min') is not None and j.get('infeasible_reasons') == [], str(j)[:200])

    pend = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    api('/api/auth/register', {'email': 'pending@wison.com', 'password': 'password1', 'name': '待审'}, pend)
    st1, j1 = api('/api/reschedule', {'batch': 'F502-J001'}, pend)
    st2, j2 = api('/api/nesting/optimize', {'batch': 'F502-J001', 'segments': segs}, pend)
    check('reschedule pending 403', st1 == 403, str(j1)[:100])
    check('nesting pending 403', st2 == 403, str(j2)[:100])

    srv.shutdown()
    bad = [n for n, ok in results if not ok]
    print('RESULT', 'OK' if not bad else 'FAIL', '%d/%d' % (len(results) - len(bad), len(results)))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
