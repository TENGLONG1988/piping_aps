# -*- coding: utf-8 -*-
"""下料段套料工作台（Nesting Studio）端到端可证伪回归测试。

验证范围：
1. 1D-CSP 物理长度守恒（used_len + kerf_loss + trim_loss + offcut == stock_len）；
2. 供给优先级：车间余料优先 → 在库不定尺母料次之 → 补领标准新料兜底；
3. 下料设备工艺参数生效（不同切缝 kerf / 前端修口 / 后端夹持余量导致真实差异）；
4. 通用 2A Excel 模板生成与上传解析（含分数 NPS、DN、普通数字）；
5. 导出的标准「套料清单.xlsx」可直接被 engine/column_prep.py 无损读取并生成 O/T/U 列；
6. HTTP API 全链路（设备参数 CRUD、任务创建、导入、求解、导出、一键推送至下料批次、余料回库、未登录 403 拦截）。
"""
import base64
import http.client
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine import column_prep, remnant_nesting as rn
from server import nesting_studio as ns


def test_nps_parser_and_formatter():
    assert ns.parse_nps_value('NPS 6') == 6.0
    assert ns.parse_nps_value('NPS 1 1/2') == 1.5
    assert ns.parse_nps_value('NPS 3/4') == 0.75
    assert ns.parse_nps_value('DN150') == 6.0
    assert ns.parse_nps_value('DN50') == 2.0
    assert ns.parse_nps_value('8"') == 8.0
    assert ns.format_nps_label(6.0) == 'NPS 6'
    assert ns.format_nps_label(1.5) == 'NPS 1 1/2'


def test_1d_csp_conservation_and_variable_length_priority():
    segs = [
        {'id': 'K001-1-P1', 'len_mm': 2400, 'd': 6, 'mat': 'A106B', 'tray': 'K001', 'h': 'BE-BE'},
        {'id': 'K001-1-P2', 'len_mm': 2400, 'd': 6, 'mat': 'A106B', 'tray': 'K001', 'h': 'BE-PE'},
        {'id': 'K002-2-P1', 'len_mm': 1800, 'd': 6, 'mat': 'A106B', 'tray': 'K002', 'h': 'BE-BE'},
    ]
    rems = [{'id': 'REM-01', 'len_mm': 1950, 'd': 6, 'mat': 'A106B'}]
    stocks = [{'id': 'STK-5200', 'len_mm': 5200, 'd': 6, 'mat': 'A106B', 'qty': 1, 'heat_no': 'H88'}]

    res = rn.optimize_batch(
        segs,
        remnants_all=rems,
        stock_items_all=stocks,
        fallback_lengths_mm=[6000, 12000],
        kerf_mm=4,
        trim_head_mm=25,
        trim_tail_mm=40,
        min_reusable_mm=500,
    )
    assert res['ok'] is True, res
    assert res['used_remnants'] == 1, '应优先消化车间余料 REM-01'
    assert res['stock_pool_used'] == 1, '次优应消化在库不定尺 STK-5200'
    assert res['new_stock_used'] == 0, '余料+在库不定尺已足够，不应补领新料'

    for g in res['groups']:
        for bn in g['bins']:
            total = bn['used_len_mm'] + bn['kerf_loss_mm'] + bn['trim_loss_mm'] + bn['offcut_mm']
            assert total == bn['stock_len_mm'], f'长度不守恒: {total} != {bn["stock_len_mm"]}'
            assert bn['offcut_mm'] >= 0


def test_device_trim_kerf_sensitivity():
    # 两段 2980mm：若 kerf=3, trim=0 -> 2*(2980+3)=5966 <= 6000 (1根)；
    # 若某设备 trim_head+trim_tail=60, kerf=5 -> usable=5940 < 2*(2980+5)=5970 (必须 2 根)
    segs = [
        {'id': 'S1', 'len_mm': 2980, 'tray': 'T1', 'h': 'PE-PE'},
        {'id': 'S2', 'len_mm': 2980, 'tray': 'T1', 'h': 'PE-PE'},
    ]
    r_tight = rn.optimize_group(segs, stock_length_mm=6000, kerf_mm=3, trim_head_mm=0, trim_tail_mm=0)
    r_wide = rn.optimize_group(segs, stock_length_mm=6000, kerf_mm=5, trim_head_mm=25, trim_tail_mm=35)
    assert r_tight['new_stock_used'] == 1, r_tight
    assert r_wide['new_stock_used'] == 2, r_wide


def test_excel_roundtrip_and_column_prep_compatibility():
    tpl_bytes = ns.build_segments_template_xlsx()
    rows, warns = ns.parse_segments_excel(tpl_bytes)
    assert len(rows) == 4 and not warns, (rows, warns)

    # 展开求解并导出标准「切割计划」
    segs = []
    for r in rows:
        for i in range(r['qty']):
            segs.append({
                'id': r['drawing_no'] if r['qty'] == 1 else f"{r['drawing_no']}#{i+1}",
                'len_mm': r['len_mm'], 'd': r['d'], 'mat': r['material'],
                'tray': r['tray'], 'h': r['bevel_code'],
            })
    res = rn.optimize_batch(segs, fallback_lengths_mm=[6000, 12000], kerf_mm=4, trim_head_mm=20, trim_tail_mm=30)
    xlsx_bytes = ns.build_cutting_plan_xlsx({'id': 'NEST-TEST', 'name': '测试任务'}, res)

    with tempfile.TemporaryDirectory() as td:
        nest_path = os.path.join(td, 'nest.xlsx')
        tray_path = os.path.join(td, 'tray.xlsx')
        out_path = os.path.join(td, 'out.xlsx')
        with open(nest_path, 'wb') as f:
            f.write(xlsx_bytes)
        # 构造最小托盘需求表供 column_prep.prepare 消费
        wb_t = openpyxl.Workbook()
        ws_t = wb_t.active
        ws_t.title = 'Sheet1'
        ws_t.append(['托盘号', '需求日期'])
        ws_t.append(['K001', '2026-12-30'])
        ws_t.append(['K002', '2026-12-31'])
        wb_t.save(tray_path)

        rep = column_prep.prepare(nest_path, tray_path, out_path)
        assert rep['O'] == len(segs), f'column_prep 应填满 O 列: {rep}'
        assert rep['T'] == len(segs), f'column_prep 应填满 T 列: {rep}'
        assert rep['U'] == len(segs), f'column_prep 应填满 U 列: {rep}'
        assert not rep['miss_nps'], f'不应存在无法解析的 NPS: {rep}'


def test_http_api_e2e():
    from server import app as app_mod, auth

    with tempfile.TemporaryDirectory() as td:
        orig_db = app_mod.DB_PATH
        orig_storage = app_mod.STORAGE
        app_mod.DB_PATH = os.path.join(td, 'test.db')
        app_mod.STORAGE = os.path.join(td, 'storage')
        os.makedirs(app_mod.STORAGE, exist_ok=True)
        ns.install_routes(app_mod)
        app_mod.init_db()

        srv = app_mod.ThreadingHTTPServer(('127.0.0.1', 0), app_mod.Handler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()

        # 通过真实 /api/auth/login 获取管理员会话 Cookie
        c_login = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
        c_login.request(
            'POST', '/api/auth/login',
            body=json.dumps({'email': auth.ADMIN_EMAIL, 'password': auth.ADMIN_INIT_PWD}).encode('utf-8'),
            headers={'Content-Type': 'application/json', 'X-APS-Client': '1'},
        )
        r_login = c_login.getresponse()
        r_login.read()
        set_cookie = r_login.getheader('Set-Cookie') or ''
        c_login.close()
        cookie_kv = set_cookie.split(';', 1)[0]
        assert cookie_kv, f'管理员登录未返回 Cookie: {r_login.status}'

        def req(method, path, body=None, authed=True):
            conn = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
            hdrs = {'X-APS-Client': '1'}
            if authed:
                hdrs['Cookie'] = cookie_kv
            payload = None
            if body is not None:
                hdrs['Content-Type'] = 'application/json'
                payload = json.dumps(body).encode('utf-8')
            conn.request(method, path, body=payload, headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read()
            conn.close()
            return resp.status, raw

        try:
            # 1. 未登录写接口必须 403
            st, _ = req('POST', '/api/nesting/jobs/create', {'name': 'unauth'}, authed=False)
            assert st == 403, f'未登录应返回 403，实际 {st}'

            # 2. 获取默认 4 台下料设备工艺参数 + 新增自定义设备
            st, raw = req('GET', '/api/nesting/devices')
            assert st == 200
            devs = json.loads(raw)['devices']
            assert len(devs) >= 4

            st, raw = req('POST', '/api/nesting/devices/save', {
                'code': 'LASER_1', 'name': '激光切管机', 'd_min': 0.5, 'd_max': 8.0,
                'kerf_mm': 1.5, 'trim_head_mm': 10, 'trim_tail_mm': 15, 'min_reusable_mm': 400,
                'default_stock_lengths': '6000,9000',
            })
            assert st == 200 and any(d['code'] == 'LASER_1' for d in json.loads(raw)['devices'])

            # 3. 新建任务 + base64 导入通用 2A 模板 + 添加不定尺母料 + 求解
            st, raw = req('POST', '/api/nesting/jobs/create', {'name': 'E2E套料验证'})
            assert st == 200
            jid = json.loads(raw)['id']

            tpl_b64 = base64.b64encode(ns.build_segments_template_xlsx()).decode('ascii')
            st, raw = req('POST', '/api/nesting/segments/import', {
                'job_id': jid, 'filename': 'demo.xlsx', 'content_b64': tpl_b64,
            })
            assert st == 200 and json.loads(raw)['imported'] == 4

            st, raw = req('POST', '/api/nesting/stock/save', {
                'job_id': jid, 'stock_no': 'STK-RAND-1', 'material': 'ASTM A106B',
                'nps_raw': 'NPS 6', 'len_mm': 5800, 'qty': 2, 'heat_no': 'H-RAND',
            })
            assert st == 200

            st, raw = req('POST', '/api/nesting/solve', {
                'job_id': jid, 'device_mode': 'auto', 'fallback_lengths': '6000,12000', 'use_remnants': 1,
            })
            assert st == 200
            sres = json.loads(raw)
            assert sres['ok'] is True and sres['summary']['overall_utilization_pct'] > 50

            # 4. 导出套料清单 .xlsx + 一键推送至下料批次 + 可复用余料回库
            st, raw = req('GET', '/api/nesting/export?job_id=' + jid)
            assert st == 200 and raw[:2] == b'PK', '导出应为合法 xlsx'

            st, raw = req('POST', '/api/nesting/push-to-batch', {'job_id': jid, 'batch': 'F502-J001'})
            assert st == 200 and json.loads(raw)['batch'] == 'F502-J001'

            st, raw = req('POST', '/api/nesting/commit-remnants', {'job_id': jid, 'batch': 'F502-J001'})
            assert st == 200 and 'committed_count' in json.loads(raw)
        finally:
            srv.shutdown()
            srv.server_close()
            app_mod.DB_PATH = orig_db
            app_mod.STORAGE = orig_storage


if __name__ == '__main__':
    test_nps_parser_and_formatter()
    test_1d_csp_conservation_and_variable_length_priority()
    test_device_trim_kerf_sensitivity()
    test_excel_roundtrip_and_column_prep_compatibility()
    test_http_api_e2e()
    print('ALL NESTING STUDIO TESTS PASSED')
