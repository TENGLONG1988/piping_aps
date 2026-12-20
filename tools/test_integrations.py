# -*- coding: utf-8 -*-
"""开放集成 API（Bearer Token）、告警扫描与企业微信/钉钉/飞书 Webhook 推送回归测试。"""
import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from server import app as srv_app
from server import auth as auth_mod


def _req(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=30)
    hdrs = dict(headers or {})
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


def main():
    tmp = tempfile.mkdtemp(prefix='aps_integ_test_')
    orig_storage = srv_app.STORAGE
    orig_db = srv_app.DB_PATH
    orig_token = os.environ.get('APS_API_TOKEN')
    os.environ['APS_ACCESS_LOG'] = 'off'
    os.environ.pop('APS_API_TOKEN', None)

    received_webhooks = []

    class MockWebhook(BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get('Content-Length') or 0)
            body = json.loads(self.rfile.read(n).decode('utf-8'))
            received_webhooks.append((self.path, body))
            b = json.dumps({'errcode': 0, 'errmsg': 'ok'}).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def log_message(self, *a):
            pass

    try:
        srv_app.STORAGE = tmp
        srv_app.DB_PATH = os.path.join(tmp, 'aps.db')
        srv_app.init_db()

        httpd = ThreadingHTTPServer(('127.0.0.1', 0), srv_app.Handler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()

        wh_srv = ThreadingHTTPServer(('127.0.0.1', 0), MockWebhook)
        wh_port = wh_srv.server_address[1]
        threading.Thread(target=wh_srv.serve_forever, daemon=True).start()

        # 1. Open API returns 503 when APS_API_TOKEN is not configured
        st, j, _ = _req(port, 'GET', '/api/open/batches')
        assert st == 503, (st, j)

        # 2. Configure APS_API_TOKEN -> 401 missing, 403 wrong, 200 valid
        os.environ['APS_API_TOKEN'] = 'secret-mes-token-2026'
        st, _, _ = _req(port, 'GET', '/api/open/batches')
        assert st == 401
        st, _, _ = _req(port, 'GET', '/api/open/batches', headers={'Authorization': 'Bearer wrong'})
        assert st == 403
        auth_h = {'Authorization': 'Bearer secret-mes-token-2026'}
        st, j, _ = _req(port, 'GET', '/api/open/batches', headers=auth_h)
        assert st == 200 and j['ok'] and len(j['batches']) >= 1, (st, j)

        # 3. Push cut report & remnant via Open API (no browser CSRF header needed)
        st, j, _ = _req(port, 'POST', '/api/open/reports', {
            'batch': 'F502-J001', 'device': '无齿锯', 'raw_no': 'RAW-001', 'cut_no': 1,
            'actual_start': '08:10', 'actual_end': '08:18', 'sign': 'MES扫码终端',
        }, headers=auth_h)
        assert st == 200 and j['ok'] and j['key'] == '无齿锯|RAW-001|1', (st, j)

        st, j, _ = _req(port, 'POST', '/api/open/reports', {
            'batch': 'F502-J001', 'kind': 'remnant', 'device': '无齿锯', 'raw_no': 'RAW-001',
            'remnant_no': 'REM-MES-001', 'remnant_len': 850,
        }, headers=auth_h)
        assert st == 200 and j['ok'] and j['kind'] == 'remnant', (st, j)

        st, j, _ = _req(port, 'GET', '/api/open/reports?batch=F502-J001', headers=auth_h)
        assert st == 200 and j['reported_cuts'] == 1 and len(j['remnants']) == 1, (st, j)

        # 4. Alerts endpoint & Webhook dispatch (WeCom / DingTalk / Feishu / JSON)
        st, _, sc = _req(port, 'POST', '/api/auth/login',
                         {'email': auth_mod.ADMIN_EMAIL, 'password': auth_mod.ADMIN_INIT_PWD},
                         headers={'X-APS-Client': '1'})
        assert st == 200
        cookie = sc.split(';', 1)[0]
        admin_h = {'Cookie': cookie, 'X-APS-Client': '1'}

        # Insert an overdue exception & overdue plan directly in DB
        c = srv_app.db()
        c.execute("INSERT INTO exceptions(project,pipe_no,solver,cat1,cat2,descr,due_date,status) VALUES(?,?,?,?,?,?,?,?)",
                  ('F502', 'SP-OVERDUE-1', '王工', '材料', '缺料', '测试超期异常', '2026-01-01', '处理中'))
        c.execute("INSERT INTO plan_items(project_no,pipe_no,supervisor,plan_date,actual_date) VALUES(?,?,?,?,?)",
                  ('F502', 'SP-PLAN-1', '李工', '2026-01-02', ''))
        c.commit()
        c.close()

        st, al, _ = _req(port, 'GET', '/api/alerts?today=2026-12-16', headers=admin_h)
        assert st == 200 and al['ok'] and al['total_alerts'] >= 2, (st, al)
        assert any(x['pipe_no'] == 'SP-OVERDUE-1' for x in al['overdue_exc'])
        assert any(x['pipe_no'] == 'SP-PLAN-1' for x in al['overdue_plan'])

        # Dry run
        st, dr, _ = _req(port, 'POST', '/api/alerts/push', {'dry_run': True, 'today': '2026-12-16'}, headers=admin_h)
        assert st == 200 and dr['dry_run'] is True and len(received_webhooks) == 0

        # Real dispatch for all 4 webhook formats
        for kind in ('wecom', 'dingtalk', 'feishu', 'json'):
            st, dp, _ = _req(port, 'POST', '/api/alerts/push', {
                'webhook_url': 'http://127.0.0.1:%d/%s' % (wh_port, kind),
                'webhook_type': kind,
                'today': '2026-12-16',
            }, headers=admin_h)
            assert st == 200 and dp['dispatch']['ok'] and dp['dispatch']['kind'] == kind, (kind, st, dp)

        assert len(received_webhooks) == 4
        assert received_webhooks[0][1]['msgtype'] == 'markdown'  # wecom
        assert received_webhooks[1][1]['msgtype'] == 'markdown' and 'title' in received_webhooks[1][1]['markdown']  # dingtalk
        assert received_webhooks[2][1]['msg_type'] == 'text'  # feishu
        assert received_webhooks[3][1]['event'] == 'aps_alert'  # json

        httpd.shutdown()
        wh_srv.shutdown()
        print('ALL INTEGRATION & ALERT TESTS PASSED!')
    finally:
        if orig_token is None:
            os.environ.pop('APS_API_TOKEN', None)
        else:
            os.environ['APS_API_TOKEN'] = orig_token
        srv_app.STORAGE = orig_storage
        srv_app.DB_PATH = orig_db
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    main()
