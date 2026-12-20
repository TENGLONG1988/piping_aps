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
from server import auth as auth_mod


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
                         {'email': auth_mod.ADMIN_EMAIL, 'password': auth_mod.ADMIN_INIT_PWD})
        assert st == 200 and j['ok'], (st, j)
        assert 'HttpOnly' in sc and 'Secure' not in sc, sc
        assert j['user'].get('using_default_password') is True, j
        cookie = sc.split(';', 1)[0]

        st, me, _ = _req(port, 'GET', '/api/auth/me', cookie=cookie)
        assert st == 200 and me['user'].get('using_default_password') is True, me

        # 2. HTTPS forwarded login: Secure flag present
        st, j2, sc2 = _req(port, 'POST', '/api/auth/login',
                           {'email': auth_mod.ADMIN_EMAIL, 'password': auth_mod.ADMIN_INIT_PWD},
                           extra_headers={'X-Forwarded-Proto': 'https'})
        assert st == 200 and 'Secure' in sc2, sc2

        # 3. Change admin password -> using_default_password becomes False
        st, jp, scp = _req(port, 'POST', '/api/auth/password',
                           {'old_password': auth_mod.ADMIN_INIT_PWD, 'new_password': 'NewStrongPwd!2026'},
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
        # 6. Verify 原料级排程 for Gantt chart & Cmd+K
        raw_sched = d2['view'].get('原料级排程') or []
        assert len(raw_sched) == 20, len(raw_sched)
        for col in ('原料编号', '设备', '托盘号', '开始', '结束', '总计算DIN', '优化后段序'):
            assert col in raw_sched[0], (col, raw_sched[0])

        # 7. Verify frontend pipe-format device param override (dev_small|count=0) + reroute + reset
        st, jp, _ = _req(port, 'POST', '/api/params', {
            'batch': batch, 'workshop': 'ws_carbon', 'values': {'dev_small|count': 0}
        }, cookie=cookie)
        assert st == 200 and jp['ok'], (st, jp)
        # With dev_small disabled and dev_flame dmin=4, d=3 raw must be rejected by C3
        st_err, j_err, _ = _req(port, 'POST', '/api/run', {'batch': batch, 'stage': 'aps-schedule'}, cookie=cookie)
        assert st_err in (400, 500) and '无可用适配设备' in str(j_err.get('error') or ''), (st_err, j_err)
        # Lower dev_flame dmin to 3 so all plasma/flame raws reroute away from disabled dev_small
        st, jp2, _ = _req(port, 'POST', '/api/params', {
            'batch': batch, 'workshop': 'ws_carbon', 'values': {'dev_small|count': 0, 'dev_flame|dmin': 3}
        }, cookie=cookie)
        assert st == 200 and jp2['ok'], (st, jp2)
        st, jr2, _ = _req(port, 'POST', '/api/run', {'batch': batch, 'stage': 'aps-schedule'}, cookie=cookie)
        assert st == 200 and jr2['ok'], (st, jr2)
        st, d3, _ = _req(port, 'GET', '/api/dashboard?batch=' + batch, cookie=cookie)
        devs_used = {x['设备'] for x in d3['view']['设备负荷']}
        assert '小相贯线切割机' not in devs_used, devs_used
        st, jrst, _ = _req(port, 'POST', '/api/params', {
            'batch': batch, 'workshop': 'ws_carbon', 'reset': True
        }, cookie=cookie)
        assert st == 200 and jrst.get('reset') is True, (st, jrst)
        st, p_after, _ = _req(port, 'GET', '/api/params?workshop=ws_carbon', cookie=cookie)
        assert st == 200 and p_after == {}, (st, p_after)

        # 8. Verify ZIP deliverables bundle download
        import io, zipfile, urllib.request
        req = urllib.request.Request(
            'http://127.0.0.1:%d/api/deliverables/zip?batch=%s' % (port, batch),
            headers={'Cookie': cookie},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            assert resp.status == 200
            assert 'application/zip' in (resp.headers.get('Content-Type') or '')
            zdata = resp.read()
        with zipfile.ZipFile(io.BytesIO(zdata), 'r') as zf:
            names = zf.namelist()
            assert 'aps_result.json' in names and '工人版派工单.xlsx' in names and 'APS排程复核底稿.xlsx' in names, names
            import openpyxl
            wb_aps = openpyxl.load_workbook(io.BytesIO(zf.read('APS排程复核底稿.xlsx')))
            assert wb_aps.sheetnames == ['汇总', '排产明细', '设备负荷', '托盘齐套', '约束校验', '原料级排程', '不可行清单'], wb_aps.sheetnames
            ws_tray = wb_aps['托盘齐套']
            due_vals = [ws_tray.cell(row=r, column=3).value for r in range(2, ws_tray.max_row + 1)]
            assert any(str(v).startswith('2026-12-') for v in due_vals), due_vals

        # 9. Verify real 托盘齐套 due dates in /api/dashboard
        trays_view = d1['view']['托盘齐套']
        assert any(str(x.get('需求时间', '')).startswith('2026-12-') for x in trays_view), trays_view

        # 10. Verify reports/remnants Excel export (2 sheets)
        st_r2, cur_rows, _ = _req(port, 'GET', '/api/rows?batch=%s' % batch, cookie=cookie)
        assert st_r2 == 200 and cur_rows
        st, jrem, _ = _req(port, 'POST', '/api/remnants', {
            'batch': batch, 'key': '%s|%s' % (cur_rows[0]['device'], cur_rows[0]['raw_no']),
            '余料入库编号': 'REM-TEST-001', '余料长度': 1200
        }, cookie=cookie)
        assert st == 200 and jrem['ok'], (st, jrem)
        req_exp = urllib.request.Request(
            'http://127.0.0.1:%d/api/reports/export?batch=%s' % (port, batch),
            headers={'Cookie': cookie},
        )
        with urllib.request.urlopen(req_exp, timeout=15) as resp:
            assert resp.status == 200
            wb_rep = openpyxl.load_workbook(io.BytesIO(resp.read()))
        assert wb_rep.sheetnames == ['刀次报工明细', '余料入库清单'], wb_rep.sheetnames
        rem_sheet = wb_rep['余料入库清单']
        rem_nos = [rem_sheet.cell(row=r, column=8).value for r in range(2, rem_sheet.max_row + 1)]
        assert 'REM-TEST-001' in rem_nos, rem_nos

        # 11. Duplicate batch returns 409; POST /api/run-all on new batch; archive & delete batch
        st_dup, j_dup, _ = _req(port, 'POST', '/api/batches', {'name': batch, 'workshop': 'ws_carbon'}, cookie=cookie)
        assert st_dup == 409, (st_dup, j_dup)

        batch2 = 'CLOS-RUNALL-02'
        st, jb2, _ = _req(port, 'POST', '/api/batches', {'name': batch2, 'workshop': 'ws_carbon'}, cookie=cookie)
        assert st == 200 and jb2['id'] == batch2
        st, _ = _upload(port, batch2, 'nesting', nest_fp, cookie)
        assert st == 200
        st, _ = _upload(port, batch2, 'tray', tray_fp, cookie)
        assert st == 200
        st, jall, _ = _req(port, 'POST', '/api/run-all', {'batch': batch2}, cookie=cookie)
        assert st == 200 and jall['ok'] and len(jall['stages']) == 4, (st, jall)

        # Default batch cannot be archived
        st_f, _, _ = _req(port, 'POST', '/api/batches/archive', {'batch': 'F502-J001', 'action': 'archive'}, cookie=cookie)
        assert st_f == 400
        # Archive batch2 -> hidden from default /api/batches
        st_a, ja, _ = _req(port, 'POST', '/api/batches/archive', {'batch': batch2, 'action': 'archive'}, cookie=cookie)
        assert st_a == 200 and ja['action'] == 'archive'
        st_l, blist, _ = _req(port, 'GET', '/api/batches', cookie=cookie)
        assert st_l == 200 and all(x['id'] != batch2 for x in blist), blist
        # Delete batch2 permanently
        st_d, jd, _ = _req(port, 'POST', '/api/batches/archive', {'batch': batch2, 'action': 'delete'}, cookie=cookie)
        assert st_d == 200 and jd['action'] == 'delete'

        httpd.shutdown()
        print('ALL ENGINEERING CLOSURE TESTS PASSED!')
    finally:
        srv_app.STORAGE = orig_storage
        srv_app.DB_PATH = orig_db
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    main()
