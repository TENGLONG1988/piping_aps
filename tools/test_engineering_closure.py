# -*- coding: utf-8 -*-
"""工程化闭环回归测试：
1. detail_rows 扩展字段（material/d/mother_len/left_end/right_end/remain_len）与 /api/rows 返回；
2. /api/dashboard 实时 view 视图（汇总/设备负荷/托盘齐套/约束校验）脱离 seed.js；
3. HTTPS 反向代理 X-Forwarded-Proto: https 自动附加 Cookie Secure 标记；
4. 预置管理员默认密码检测（改密前 True，改密后 False）；
5. 班中滚动重排（freeze_completed=True 冻结已全部完工报工的母料）。
"""
import http.client
import json
import os
import shutil
import sys
import tempfile
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from http.server import ThreadingHTTPServer
from server import app as srv_app


def _req(port, method, path, body=None, cookie=None, extra_headers=None):
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=30)
    hdrs = {'X-APS-Client': '1'}
    if cookie:
        hdrs['Cookie'] = cookie
    if extra_headers:
        hdrs.update(extra_headers)
    data = None
    if body is not None:
        hdrs['Content-Type'] = 'application/json'
        data = json.dumps(body).encode('utf-8')
    conn.request(method, path, body=data, headers=hdrs)
    resp = conn.getresponse()
    raw = resp.read().decode('utf-8', 'replace')
    sc = resp.getheader('Set-Cookie') or ''
    conn.close()
    try:
        j = json.loads(raw) if raw else None
    except ValueError:
        j = raw
    return resp.status, j, sc


def _upload(port, batch, source, filepath, cookie):
    boundary = '----APSTestBoundary7MA4YWxkTrZu0gW'
    fn = os.path.basename(filepath)
    raw = open(filepath, 'rb').read()
    parts = [
        ('--%s\r\nContent-Disposition: form-data; name="batch"\r\n\r\n%s\r\n' % (boundary, batch)).encode('utf-8'),
        ('--%s\r\nContent-Disposition: form-data; name="source"\r\n\r\n%s\r\n' % (boundary, source)).encode('utf-8'),
        ('--%s\r\nContent-Disposition: form-data; name="file"; filename="%s"\r\n'
         'Content-Type: application/octet-stream\r\n\r\n' % (boundary, fn)).encode('utf-8') + raw + b'\r\n',
        ('--%s--\r\n' % boundary).encode('utf-8'),
    ]
    body = b''.join(parts)
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=30)
    hdrs = {
        'X-APS-Client': '1',
        'Cookie': cookie,
        'Content-Type': 'multipart/form-data; boundary=' + boundary,
        'Content-Length': str(len(body)),
    }
    conn.request('POST', '/api/import', body=body, headers=hdrs)
    resp = conn.getresponse()
    txt = resp.read().decode('utf-8', 'replace')
    conn.close()
    return resp.status, json.loads(txt)


def main():
    tmp = tempfile.mkdtemp(prefix='aps_closure_test_')
    orig_storage = srv_app.STORAGE
    orig_db = srv_app.DB_PATH
    os.environ['APS_ACCESS_LOG'] = 'off'
    try:
        srv_app.STORAGE = tmp
        srv_app.DB_PATH = os.path.join(tmp, 'aps.db')
        srv_app.init_db()

        httpd = ThreadingHTTPServer(('127.0.0.1', 0), srv_app.Handler)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()

        # 1. Plain HTTP login: no Secure flag, using_default_password == True
        st, j, sc = _req(port, 'POST', '/api/auth/login',
                         {'email': 'wangtenglong@wison.com', 'password': '12345678'})
        assert st == 200 and j['ok'], (st, j)
        assert 'HttpOnly' in sc and 'Secure' not in sc, sc
        assert j['user'].get('using_default_password') is True, j
        cookie = sc.split(';', 1)[0]

        st, me, _ = _req(port, 'GET', '/api/auth/me', cookie=cookie)
        assert st == 200 and me['user'].get('using_default_password') is True, me

        # 2. HTTPS forwarded login: Secure flag present
        st, j2, sc2 = _req(port, 'POST', '/api/auth/login',
                           {'email': 'wangtenglong@wison.com', 'password': '12345678'},
                           extra_headers={'X-Forwarded-Proto': 'https'})
        assert st == 200 and 'Secure' in sc2, sc2

        # 3. Change admin password -> using_default_password becomes False
        st, jp, scp = _req(port, 'POST', '/api/auth/password',
                           {'old_password': '12345678', 'new_password': 'NewStrongPwd!2026'},
                           cookie=cookie)
        assert st == 200 and jp['ok'], (st, jp)
        cookie = scp.split(';', 1)[0]
        st, me2, _ = _req(port, 'GET', '/api/auth/me', cookie=cookie)
        assert st == 200 and me2['user'].get('using_default_password') is False, me2

        # 4. Create new batch, upload F502 xls + tray, run full pipeline
        batch = 'CLOS-2026-01'
        st, jb, _ = _req(port, 'POST', '/api/batches', {'name': batch, 'workshop': 'ws_carbon'}, cookie=cookie)
        assert st == 200 and jb['id'] == batch, (st, jb)

        # Before run: source == 'empty'
        st, d0, _ = _req(port, 'GET', '/api/dashboard?batch=' + batch, cookie=cookie)
        assert st == 200 and d0['source'] == 'empty' and d0['view'] is None, d0

        nest_fp = os.path.join(ROOT, 'F502套料清单J001.xls')
        tray_fp = os.path.join(ROOT, 'F502托盘需求计划.xlsx')
        st, _ = _upload(port, batch, 'nesting', nest_fp, cookie)
        assert st == 200
        st, _ = _upload(port, batch, 'tray', tray_fp, cookie)
        assert st == 200

        for stage in ('column-prep', 'din-calc', 'aps-schedule', 'worker-sheet'):
            st, jr, _ = _req(port, 'POST', '/api/run', {'batch': batch, 'stage': stage}, cookie=cookie)
            assert st == 200 and jr['ok'], (stage, st, jr)

        # Verify enriched /api/rows
        st, rows, _ = _req(port, 'GET', '/api/rows?batch=' + batch, cookie=cookie)
        assert st == 200 and len(rows) > 0
        r0 = rows[0]
        for col in ('device', 'raw_no', 'cut_no', 'drawing', 'seg_len', 'left_end', 'right_end',
                    'material', 'd', 'mother_len', 'remain_len', 'plan_start', 'plan_end'):
            assert col in r0, 'missing col %s in %s' % (col, r0)
        assert r0['mother_len'] > 0 and r0['d'] > 0, r0

        # Verify live /api/dashboard view
        st, d1, _ = _req(port, 'GET', '/api/dashboard?batch=' + batch, cookie=cookie)
        assert st == 200 and d1['source'] == 'db' and d1['view'] is not None, d1
        v = d1['view']
        assert v['has_schedule'] is True
        assert v['汇总']['原料数'] == 21, v['汇总']
        assert v['汇总']['下料段实例数'] == 208 and v['汇总']['总切割次数'] == 247, v['汇总']
        assert len(v['设备负荷']) >= 1 and len(v['托盘齐套']) >= 1 and len(v['约束校验']) == 9

        # 5. Mid-shift rolling reschedule: report all cuts of first raw, re-run with freeze_completed=True
        first_raw = rows[0]['raw_no']
        raw_cuts = [r for r in rows if r['raw_no'] == first_raw]
        assert len(raw_cuts) >= 1
        for rc in raw_cuts:
            rkey = '%s|%s|%s' % (rc['device'], rc['raw_no'], rc['cut_no'])
            st, jrep, _ = _req(port, 'POST', '/api/reports', {
                'batch': batch, 'key': rkey,
                '实际开始': '08:05', '实际结束': '08:20', '完工签字': '张三', '异常记录': ''
            }, cookie=cookie)
            assert st == 200 and jrep['ok'], (st, jrep)

        st, jfz, _ = _req(port, 'POST', '/api/run', {
            'batch': batch, 'stage': 'aps-schedule', 'freeze_completed': True
        }, cookie=cookie)
        assert st == 200 and jfz['ok'], (st, jfz)
        assert jfz['frozen_count'] == 1 and first_raw in jfz['frozen_raws'], jfz

        st, d2, _ = _req(port, 'GET', '/api/dashboard?batch=' + batch, cookie=cookie)
        assert d2['view']['汇总']['原料数'] == 20, d2['view']['汇总']
        assert d2['view']['汇总']['已冻结母料数'] == 1, d2['view']['汇总']

        httpd.shutdown()
        print('ALL ENGINEERING CLOSURE TESTS PASSED!')
    finally:
        srv_app.STORAGE = orig_storage
        srv_app.DB_PATH = orig_db
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    main()
