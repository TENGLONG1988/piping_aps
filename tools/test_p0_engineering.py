# -*- coding: utf-8 -*-
"""P0 工程化闭环端到端测试：
1. /api/health 存活探针；
2. 非 F502 新批次未上传托盘表时返回 400（不静默回退 F502）；
3. 上传自定义名称托盘表 + 套料单，跑通四阶段后 detail_rows 自动落库，
   /api/dashboard 与 /api/rows 返回真实库数据（source=='db'），不再读 seed.js；
4. /api/params 保存的参数真实生效（ga_generations / crew_total / kit_window_h / 设备产能）
   并记录到 stage_runs.params_snapshot；
5. 同批次并发执行互斥锁返回 409。
"""
import io
import json
import os
import socket
import sys
import tempfile
import threading
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import openpyxl


def _free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _req(base, method, path, body=None, cookie=None, headers=None):
    hdr = {'X-APS-Client': '1'}
    if cookie:
        hdr['Cookie'] = cookie
    data = None
    if body is not None:
        if isinstance(body, (bytes, bytearray)):
            data = bytes(body)
        else:
            data = json.dumps(body, ensure_ascii=False).encode('utf-8')
            hdr['Content-Type'] = 'application/json'
    if headers:
        hdr.update(headers)
    req = urllib.request.Request(base + path, data=data, headers=hdr, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            ck = r.headers.get('Set-Cookie')
            return r.status, json.loads(raw.decode('utf-8')), ck
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            obj = json.loads(raw.decode('utf-8'))
        except Exception:
            obj = {'raw': raw.decode('utf-8', 'replace')}
        return e.code, obj, None


def _multipart(fields, file_field, filename, file_bytes):
    boundary = '----APSTestBoundary7MA4YWxkTrZu0gW'
    parts = []
    for k, v in fields.items():
        parts.append(('--' + boundary + '\r\n').encode())
        parts.append(('Content-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (k, v)).encode('utf-8'))
    parts.append(('--' + boundary + '\r\n').encode())
    parts.append(('Content-Disposition: form-data; name="%s"; filename="%s"\r\n'
                  'Content-Type: application/octet-stream\r\n\r\n' % (file_field, filename)).encode('utf-8'))
    parts.append(file_bytes)
    parts.append(b'\r\n--' + boundary.encode() + b'--\r\n')
    return b''.join(parts), 'multipart/form-data; boundary=' + boundary


def _make_custom_xlsx():
    """构造一个极简自定义工程 G801 的套料清单和托盘需求计划（2 个托盘、2 组原料、共 5 实例）。"""
    wb_t = openpyxl.Workbook()
    ws_t = wb_t.active
    ws_t.title = 'Sheet1'
    ws_t.append(['托盘号', '需求日期'])
    ws_t.append(['T100', '2026-12-20'])
    ws_t.append(['T200', '2026-12-25'])
    bt = io.BytesIO()
    wb_t.save(bt)

    wb_n = openpyxl.Workbook()
    ws_n = wb_n.active
    ws_n.title = '切割计划'
    ws_n.append(['G801 套料清单'])
    ws_n.append([])
    ws_n.append(['序号', '型号', '材质', '批号', '长度', '数量', '图号', '代码', '长度', '数量', '进度', '余料', '利用率', '备注'])
    # 组1：无齿锯 d=2，2 行（第 1 行 J=2）
    ws_n.append([1, 'M-G801-1', 'Pipe ASME B36.10 NPS 2 STD', '', 6000, 1, 'T100-001-P1', 'BE-BE', 1000, 2, '', '', '', ''])
    ws_n.append([None, None, None, '', None, None, 'T100-001-P2', 'PE-BE', 1200, 1, '', '', '', ''])
    # 组2：等离子 d=6，2 行
    ws_n.append([2, 'M-G801-2', 'Pipe ASME B36.10 NPS 6 STD', '', 9000, 1, 'T200-002-P1', 'BE-PE', 1500, 1, '', '', '', ''])
    ws_n.append([None, None, None, '', None, None, 'T200-002-P2', 'PE-BE', 1800, 1, '', '', '', ''])
    bn = io.BytesIO()
    wb_n.save(bn)
    return bn.getvalue(), bt.getvalue()


def main():
    td = tempfile.mkdtemp(prefix='aps_p0_e2e_')
    os.environ['APS_DATA_DIR'] = td

    from server import app as srv_app
    from http.server import ThreadingHTTPServer

    srv_app.init_db()
    port = _free_port()
    httpd = ThreadingHTTPServer(('127.0.0.1', port), srv_app.Handler)
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    base = 'http://127.0.0.1:%d' % port
    passed = 0

    def ok(name, cond, detail=''):
        nonlocal passed
        if not cond:
            raise AssertionError('FAIL %s: %s' % (name, detail))
        passed += 1
        print('PASS', name)

    try:
        # 1. /api/health
        st, j, _ = _req(base, 'GET', '/api/health')
        ok('health 探针正常', st == 200 and j.get('ok') and j.get('db') == 'ok', j)

        # 登录预置管理员
        from server import auth
        st, j, ck = _req(base, 'POST', '/api/auth/login', {
            'email': auth.ADMIN_EMAIL, 'password': auth.ADMIN_INIT_PWD
        })
        ok('管理员登录成功', st == 200 and ck, (st, j))
        cookie = ck.split(';', 1)[0]

        # 2. 新批次 G801-01：空态看板不显示 F502 种子数据
        batch = 'G801-01'
        st, j, _ = _req(base, 'POST', '/api/batches', {'name': batch, 'workshop': 'ws_carbon'}, cookie=cookie)
        ok('创建新批次 G801-01', st == 200 and j.get('id') == batch, (st, j))

        st, d0, _ = _req(base, 'GET', '/api/dashboard?batch=' + batch, cookie=cookie)
        ok('新批次未排程时看板为空态而非 F502', st == 200 and d0.get('source') == 'empty' and d0['kpi']['刀次数'] == 0, d0)

        st, r0, _ = _req(base, 'GET', '/api/rows?batch=' + batch, cookie=cookie)
        ok('新批次未排程时 /api/rows 返回空列表', st == 200 and r0 == [], r0)

        # 3. 仅上传套料单（未上传托盘表）跑 column-prep 应报 400（禁止静默回退 F502 托盘表）
        nest_bytes, tray_bytes = _make_custom_xlsx()
        body, ct = _multipart({'batch': batch, 'source': 'nesting'}, 'file', 'G801套料清单.xlsx', nest_bytes)
        st, j, _ = _req(base, 'POST', '/api/import', body, cookie=cookie, headers={'Content-Type': ct})
        ok('上传新批次套料清单', st == 200, (st, j))

        st, j, _ = _req(base, 'POST', '/api/run', {'batch': batch, 'stage': 'column-prep'}, cookie=cookie)
        ok('新批次缺托盘表时返回 400 不回退 F502', st == 400 and '托盘需求计划' in j.get('error', ''), (st, j))

        # 上传旧版 .xls 托盘表应返回 400
        body, ct = _multipart({'batch': batch, 'source': 'tray'}, 'file', 'G801托盘需求计划.xls', b'fake-xls')
        st, j, _ = _req(base, 'POST', '/api/import', body, cookie=cookie, headers={'Content-Type': ct})
        st, j, _ = _req(base, 'POST', '/api/run', {'batch': batch, 'stage': 'column-prep'}, cookie=cookie)
        ok('上传 .xls 托盘表返回 400', st == 400 and '.xls' in j.get('error', ''), (st, j))

        # 4. 上传自定义名称 .xlsx 托盘表 + 网页保存排程参数
        body, ct = _multipart({'batch': batch, 'source': 'tray'}, 'file', 'G801托盘需求计划.xlsx', tray_bytes)
        st, j, _ = _req(base, 'POST', '/api/import', body, cookie=cookie, headers={'Content-Type': ct})
        ok('上传 G801托盘需求计划.xlsx', st == 200, (st, j))

        st, j, _ = _req(base, 'POST', '/api/params', {
            'batch': batch,
            'workshop': 'ws_carbon',
            'values': {'ga_generations': 12, 'ga_patience': 5, 'crew_total': 6, 'kit_window_h': 6, 'schedule_date': '2026-12-18'},
        }, cookie=cookie)
        ok('保存网页排程参数', st == 200 and j.get('ok'), (st, j))

        # 5. 跑通四阶段
        for stg in ('column-prep', 'din-calc', 'aps-schedule', 'worker-sheet'):
            st, j, _ = _req(base, 'POST', '/api/run', {'batch': batch, 'stage': stg}, cookie=cookie)
            ok('执行阶段 ' + stg, st == 200 and j.get('ok'), (st, j))

        # 验证 detail_rows 已落库，且 /api/dashboard & /api/rows 读取真实 G801 数据（5 个实例，2 根原料）
        st, d1, _ = _req(base, 'GET', '/api/dashboard?batch=' + batch, cookie=cookie)
        ok('排程后看板读 DB 真实数据',
           st == 200 and d1.get('source') == 'db' and d1['kpi']['原料数'] == 2 and d1['kpi']['刀次数'] == 5, d1)

        st, r1, _ = _req(base, 'GET', '/api/rows?batch=' + batch, cookie=cookie)
        ok('/api/rows 返回 G801 全部 5 条刀次明细',
           st == 200 and len(r1) == 5 and all(x['batch'] == batch for x in r1), (st, len(r1)))

        # 验证 params 真实生效并写入 stage_runs.params_snapshot & aps_result.json
        c = srv_app.db()
        try:
            sr = c.execute(
                "SELECT generations, params_snapshot FROM stage_runs WHERE batch=? AND stage='aps-schedule' ORDER BY id DESC LIMIT 1",
                (batch,),
            ).fetchone()
            snap = json.loads(sr['params_snapshot'])
            ok('stage_runs 记录真实 params_snapshot 与代数',
               sr['generations'] <= 12 and snap['overrides'].get('ga_generations') == 12
               and snap['overrides'].get('crew_total') == 6
               and snap['overrides'].get('kit_window_h') == 6, (dict(sr), snap))
        finally:
            c.close()

        # 验证生成的派工单标题含真实批次名与 schedule_date
        ws_path = os.path.join(td, 'deliverables', batch, '工人版派工单.xlsx')
        wb = openpyxl.load_workbook(ws_path)
        title = wb[wb.sheetnames[0]].cell(1, 1).value
        ok('派工单表头含自定义批次与班次日', '工程: G801-01' in title and '班次日: 2026-12-18' in title, title)

        # 6. 同批次并发互斥锁验证
        lk = srv_app._batch_lock(batch)
        lk.acquire()
        try:
            st, j, _ = _req(base, 'POST', '/api/run', {'batch': batch, 'stage': 'worker-sheet'}, cookie=cookie)
            ok('同批次并发执行返回 409', st == 409 and '正在执行' in j.get('error', ''), (st, j))
        finally:
            lk.release()

        print('RESULT OK %d/%d' % (passed, passed))
    finally:
        httpd.shutdown()


if __name__ == '__main__':
    main()
