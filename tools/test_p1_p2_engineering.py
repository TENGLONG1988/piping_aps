# -*- coding: utf-8 -*-
"""P1/P2 工程化端到端回归测试：
1. P1-1: 跨日排程、同型多机并行(count>1)、停机分流(count=0)、换型时间(changeover)、真实加班统计
2. P1-3: 真实旧版 .xls（F502套料清单J001.xls）上传并全链路跑通 4 阶段
3. P2: SQLite 热备份与恢复、结构化访问日志、/api/exc/list 与 /api/plan/list 服务端分页
"""
import copy
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import openpyxl

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from engine import aps_schedule, load_spec, worker_sheet
from tools import db_backup


def _make_tray_xlsx(path, rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'Sheet1'
    ws.append(['托盘号', '需求日期'])
    for t, d in rows:
        ws.append([t, d])
    wb.save(path)


def _make_din_xlsx(path, groups):
    """直接构造已含 O/P/T/U 列的 DIN已计算.xlsx 用于算法单元测试。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = '切割计划'
    ws.append(['测试套料清单'])
    ws.append([])
    ws.append(['序号', '型号', '材质', '批号', '长度', '数量', '图号', '代码', '长度', '数量',
               '进度', '余料', '利用率', '备注', 'd', '工程量（DIN）预估', '正式', '设备', '顺序', '托盘号', '优先级'])
    for idx, g in enumerate(groups, start=1):
        first = True
        for seg in g['segs']:
            ws.append([
                idx if first else None,
                g['model'] if first else None,
                g['mat'] if first else None,
                'B1' if first else None,
                g.get('rawlen', 12000) if first else None,
                1 if first else None,
                seg['g'],
                seg['h'],
                seg['len'],
                seg.get('qty', 1),
                None, None, None, None,
                g['d'],
                seg.get('p', g['d']),
                None, None, None,
                seg['tray'],
                seg.get('seq', 1),
            ])
            first = False
    wb.save(path)


def test_p1_algorithm(tmp):
    rules = copy.deepcopy(load_spec())
    ws_spec = json.load(io.open(os.path.join(ROOT, 'spec', 'workshops.json'), encoding='utf-8'))
    rules['aps']['solver']['max_generations'] = 20
    rules['aps']['solver']['patience'] = 8
    rules['aps']['solver']['population'] = 24
    rules['aps']['schedule_date'] = '2026-12-20'

    tray_path = os.path.join(tmp, 'tray.xlsx')
    _make_tray_xlsx(tray_path, [('T001', '2026-12-20'), ('T002', '2026-12-22')])

    # 1) 跨日排程 + 真实加班统计：单台大相贯 rate=850/8h (~1.77 DIN/min), 每根原料 240 DIN ≈ 136 min
    #    6 根母料总耗时 ≈ 816 min > 660 min（单日窗口），强制跨入第 2 天，且第 1 天产生加班（480..660）
    groups_multi = []
    for i in range(6):
        tray = 'T001' if i < 3 else 'T002'
        groups_multi.append({
            'model': 'RAW-M%d' % (i + 1), 'mat': 'CS NPS 20', 'd': 20, 'rawlen': 12000,
            'segs': [{'g': '%s-S%02d-P%d' % (tray, i + 1, k + 1), 'h': 'BE-BE', 'len': 1500, 'tray': tray, 'seq': 1 if i < 3 else 2}
                     for k in range(6)],
        })
    din_multi = os.path.join(tmp, 'din_multi.xlsx')
    _make_din_xlsx(din_multi, groups_multi)

    # 仅开 1 台小相贯（其余大管设备 count=0）以便确定性触发跨日与加班
    ws_single = copy.deepcopy(ws_spec['workshops'][0])
    for d in ws_single['devices']:
        if d['name'] in ('大相贯线切割机', '磁力火焰气割机'):
            d['vals']['count'] = 0
        elif d['name'] == '小相贯线切割机':
            d['vals']['count'] = 1
            d['vals']['changeover'] = 15

    res_multi_path = os.path.join(tmp, 'res_multi.json')
    out_single = aps_schedule.main(din_multi, tray_path, res_multi_path,
                                   rules=rules, ws_spec=ws_spec, workshop=ws_single, batch_name='MULTI-1')
    assert out_single['constraints_pass'] is True, f"multi-day constraints failed: {out_single['constraint_fails']}"
    assert out_single['days_used'] >= 2, f"expected days_used >= 2, got {out_single['days_used']}"
    assert out_single['overtime_total_min'] > 0, f"expected overtime > 0, got {out_single['overtime_total_min']}"
    assert out_single['overtime_crew_min'] == out_single['overtime_total_min'] * 3, "overtime_crew_min mismatch"
    assert out_single['max_finish'].startswith('D2 '), f"expected D2 prefix, got {out_single['max_finish']}"

    # 检查换型时间 15 分钟在同日连续任务之间生效
    day1_assigns = sorted([a for a in out_single['assigns'] if a['day'] == 1], key=lambda x: x['start'])
    assert len(day1_assigns) >= 2
    for i in range(len(day1_assigns) - 1):
        gap = day1_assigns[i + 1]['start'] - day1_assigns[i]['end']
        assert gap >= 15, f"expected changeover gap >= 15, got {gap}"

    # 派工单 & detail_rows 正确渲染 D2 时间
    drows = worker_sheet.build_detail_rows(out_single, rules)
    assert any(r['plan_start'].startswith('D2 ') for r in drows), "detail_rows missing D2 time"
    ws_xlsx = os.path.join(tmp, 'worker_multi.xlsx')
    worker_sheet.main(res_multi_path, ws_xlsx, rules)
    assert os.path.isfile(ws_xlsx)

    # 2) 同型多机并行（count = 2）：相同 6 根母料，2 台小相贯并行（总定员=7 >= 2*3=6）
    ws_dual = copy.deepcopy(ws_single)
    for d in ws_dual['devices']:
        if d['name'] == '小相贯线切割机':
            d['vals']['count'] = 2
            d['vals']['changeover'] = 0
    res_dual_path = os.path.join(tmp, 'res_dual.json')
    out_dual = aps_schedule.main(din_multi, tray_path, res_dual_path,
                                 rules=rules, ws_spec=ws_spec, workshop=ws_dual, batch_name='DUAL-2')
    assert out_dual['constraints_pass'] is True, f"dual machine failed: {out_dual['constraint_fails']}"
    assert out_dual['max_finish_min'] < out_single['max_finish_min'], "parallel 2 machines should finish faster"
    machines = set(a['machine'] for a in out_dual['assigns'])
    assert '小相贯线切割机#1' in machines and '小相贯线切割机#2' in machines, f"expected #1 & #2, got {machines}"
    assert out_dual['days_used'] == 1, f"expected 1 day with 2 machines, got {out_dual['days_used']}"

    # 3) 停机分流（小相贯 count=0，开大相贯与磁力火焰）
    ws_down = copy.deepcopy(ws_spec['workshops'][0])
    for d in ws_down['devices']:
        if d['name'] == '小相贯线切割机':
            d['vals']['count'] = 0
    res_down_path = os.path.join(tmp, 'res_down.json')
    out_down = aps_schedule.main(din_multi, tray_path, res_down_path,
                                 rules=rules, ws_spec=ws_spec, workshop=ws_down, batch_name='DOWN-0')
    assert out_down['constraints_pass'] is True
    assert '小相贯线切割机' not in out_down['device_assign'], f"disabled machine was assigned: {out_down['device_assign']}"
    print('PASS P1-1 algorithm tests (multi-day, overtime, changeover, dual-machine, downtime)')


def _multipart(fields, files):
    b = '----APSTestBoundary987654'
    buf = io.BytesIO()
    for k, v in fields.items():
        buf.write(('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (b, k, v)).encode('utf-8'))
    for k, (fn, data) in files.items():
        buf.write(('--%s\r\nContent-Disposition: form-data; name="%s"; filename="%s"\r\n'
                   'Content-Type: application/octet-stream\r\n\r\n' % (b, k, fn)).encode('utf-8'))
        buf.write(data)
        buf.write(b'\r\n')
    buf.write(('--%s--\r\n' % b).encode('utf-8'))
    return 'multipart/form-data; boundary=' + b, buf.getvalue()


def test_http_xls_and_p2(tmp):
    data_dir = os.path.join(tmp, 'data')
    os.environ['APS_DATA_DIR'] = data_dir
    os.environ['APS_ACCESS_LOG'] = os.path.join(data_dir, 'logs', 'access.log')

    from server import app as srv_app, auth
    srv_app.DATA_DIR = data_dir
    srv_app.STORAGE = data_dir
    srv_app.DB_PATH = os.path.join(data_dir, 'aps.db')
    srv_app.init_db()

    httpd = ThreadingHTTPServer(('127.0.0.1', 0), srv_app.Handler)
    port = httpd.server_address[1]
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    base = 'http://127.0.0.1:%d' % port
    cookie = ''

    def req(method, path, body=None, headers=None):
        nonlocal cookie
        h = {'X-APS-Client': '1'}
        if cookie:
            h['Cookie'] = cookie
        if headers:
            h.update(headers)
        data = None
        if body is not None:
            if isinstance(body, (dict, list)):
                data = json.dumps(body, ensure_ascii=False).encode('utf-8')
                h['Content-Type'] = 'application/json'
            else:
                data = body
        r = urllib.request.Request(base + path, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(r, timeout=60) as resp:
                sc = resp.headers.get('Set-Cookie')
                if sc:
                    cookie = sc.split(';', 1)[0]
                return resp.status, json.loads(resp.read().decode('utf-8'))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode('utf-8'))

    try:
        st, d = req('POST', '/api/auth/login', {'email': auth.ADMIN_EMAIL, 'password': auth.ADMIN_INIT_PWD})
        assert st == 200 and d.get('ok'), f"login failed: {st} {d}"

        # 1) P1-3: 上传真实旧版 .xls (F502套料清单J001.xls) + 托盘需求计划，跑通 4 阶段
        st, _ = req('POST', '/api/batches', {'name': 'XLS-01', 'workshop': 'ws_carbon'})
        assert st == 200

        xls_bytes = open(os.path.join(ROOT, 'F502套料清单J001.xls'), 'rb').read()
        tray_bytes = open(os.path.join(ROOT, 'F502托盘需求计划.xlsx'), 'rb').read()

        ct, body = _multipart({'batch': 'XLS-01', 'source': 'nesting'}, {'file': ('F502套料清单J001.xls', xls_bytes)})
        st, d = req('POST', '/api/import', body, {'Content-Type': ct})
        assert st == 200, f"xls upload failed: {st} {d}"

        ct, body = _multipart({'batch': 'XLS-01', 'source': 'tray'}, {'file': ('F502托盘需求计划.xlsx', tray_bytes)})
        st, d = req('POST', '/api/import', body, {'Content-Type': ct})
        assert st == 200

        for stage in ('column-prep', 'din-calc', 'aps-schedule', 'worker-sheet'):
            st, d = req('POST', '/api/run', {'batch': 'XLS-01', 'stage': stage})
            assert st == 200 and d.get('ok'), f"stage {stage} on .xls failed: {st} {d}"

        st, dash = req('GET', '/api/dashboard?batch=XLS-01')
        assert st == 200 and dash['source'] == 'db'
        assert dash['kpi']['原料数'] == 21 and dash['kpi']['刀次数'] == 208, f"unexpected KPI: {dash['kpi']}"
        print('PASS P1-3 real .xls upload & full 4-stage pipeline')

        # 2) P2: 服务端分页 (/api/exc/list & /api/plan/list)
        for i in range(5):
            st, r = req('POST', '/api/exc/create', {'rec': {
                '项目': 'P1', '提出日期': '2026-12-16', '提出人': '管理员',
                '管段号': 'PAGE-E-%d' % i, '异常大类': '料', '异常小类': '缺料',
                '异常描述': '分页测试异常 %d' % i, '主管': '管理员', '要求完成日期': '2026-12-20',
            }})
            assert st == 200, f"exc create failed: {st} {r}"
            st, r = req('POST', '/api/plan/create', {'rec': {
                '项目号': 'P1', '管段号': 'PAGE-P-%d' % i, '主管': '管理员', '计划完成日期': '2026-12-20',
            }})
            assert st == 200, f"plan create failed: {st} {r}"

        st, all_e = req('GET', '/api/exc/list')
        assert st == 200 and all_e['total'] >= 5 and len(all_e['rows']) == all_e['total']
        st, p1_e = req('GET', '/api/exc/list?page=1&limit=2')
        assert st == 200 and len(p1_e['rows']) == 2 and p1_e['page'] == 1 and p1_e['limit'] == 2 and p1_e['pages'] >= 3
        st, bad_e = req('GET', '/api/exc/list?page=abc')
        assert st == 400

        st, all_p = req('GET', '/api/plan/list')
        assert st == 200 and all_p['total'] >= 5 and len(all_p['rows']) == all_p['total']
        st, p2_p = req('GET', '/api/plan/list?page=2&limit=2')
        assert st == 200 and len(p2_p['rows']) == 2 and p2_p['page'] == 2 and p2_p['pages'] >= 3
        print('PASS P2 server-side pagination (/api/exc/list, /api/plan/list)')

        # 3) P2: 结构化访问日志检查
        log_file = os.path.join(data_dir, 'logs', 'access.log')
        assert os.path.isfile(log_file), "access.log not created"
        lines = [json.loads(x) for x in open(log_file, encoding='utf-8').read().splitlines() if x.strip()]
        assert len(lines) >= 5
        assert all(k in lines[-1] for k in ('ts', 'ip', 'method', 'path', 'status', 'ms'))
        print('PASS P2 structured JSONL access log (%d entries)' % len(lines))

        # 4) P2: SQLite 在线热备份与恢复 + 保留份数清理
        bak_dir = os.path.join(tmp, 'backups')
        b1 = db_backup.backup_db(srv_app.DB_PATH, bak_dir, keep=2)
        b2 = db_backup.backup_db(srv_app.DB_PATH, bak_dir, keep=2)
        b3 = db_backup.backup_db(srv_app.DB_PATH, bak_dir, keep=2)
        listed = db_backup.list_backups(bak_dir)
        assert len(listed) == 2, f"expected keep=2 backups, got {len(listed)}"
        assert os.path.isfile(b3['backup'] + '.sha256')

        # 模拟原库误删数据后恢复
        conn = sqlite3.connect(srv_app.DB_PATH)
        conn.execute('DELETE FROM plan_items')
        conn.commit()
        conn.close()
        st, empty_p = req('GET', '/api/plan/list')
        assert empty_p['total'] == 0

        res_restore = db_backup.restore_db(b3['backup'], srv_app.DB_PATH)
        assert os.path.isfile(res_restore['pre_restore_backup'])
        st, restored_p = req('GET', '/api/plan/list')
        assert restored_p['total'] >= 5, f"restore failed, got {restored_p['total']}"
        print('PASS P2 SQLite online hot backup, retention pruning, and verified restore')
    finally:
        httpd.shutdown()
        httpd.server_close()


def main():
    tmp = tempfile.mkdtemp(prefix='aps_p1p2_')
    try:
        test_p1_algorithm(tmp)
        test_http_xls_and_p2(tmp)
        print('RESULT OK ALL P1/P2 TESTS PASSED')
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    main()
