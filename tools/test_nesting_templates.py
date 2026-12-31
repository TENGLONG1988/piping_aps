# -*- coding: utf-8 -*-
"""Regression tests for exact nesting import templates (1、下料段模板.xlsx & 2、原材料模板.xlsx).

Verifies:
1. Both template builders produce valid .xlsx with exact sheet names, headers, styling, and no sample PII.
2. parse_segments_excel and parse_stock_excel accept exact uploaded template formats (including
   whitespace/newlines in headers, DN/NPS/inch extraction from 材料描述 without mis-parsing ASME B36.10,
   empty trailing rows, and missing-diameter warning handling).
3. Existing generic templates (/api/nesting/template and /api/nesting/stock-template) remain unchanged.
4. Full HTTP E2E: download templates -> upload populated exact templates -> solve.
"""
import base64
import http.client
import io
import json
import os
import sys
import tempfile
import threading
import uuid
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server import nesting_studio as ns


def _build_multipart(fields, file_field, filename, file_bytes):
    boundary = '----aps-' + uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(f'--{boundary}\r\n'.encode('utf-8'))
        parts.append(f'Content-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode('utf-8'))
    parts.append(f'--{boundary}\r\n'.encode('utf-8'))
    parts.append(
        f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
        f'Content-Type: application/vnd.openxmlformats-officedocument.spreadsheetml.sheet\r\n\r\n'.encode('utf-8')
    )
    parts.append(file_bytes)
    parts.append(f'\r\n--{boundary}--\r\n'.encode('utf-8'))
    return boundary, b''.join(parts)


def test_exact_template_generation():
    seg_bytes = ns.build_cut_segments_template_xlsx()
    wb1 = openpyxl.load_workbook(io.BytesIO(seg_bytes), data_only=False)
    assert wb1.sheetnames == ['1、下料段'], wb1.sheetnames
    ws1 = wb1['1、下料段']
    assert ws1.max_row == 1 and ws1.max_column == 6, (ws1.max_row, ws1.max_column)
    assert [ws1.cell(1, c).value for c in range(1, 7)] == [
        '材料编码', '材料描述', '管段号', '下料段号', '坡口形式', '长度'
    ]
    assert ws1.cell(1, 3).comment is not None
    assert not ws1.merged_cells.ranges
    assert ws1.cell(1, 1).font.name == '宋体' and ws1.cell(1, 1).font.size == 11

    stk_bytes = ns.build_raw_materials_template_xlsx()
    wb2 = openpyxl.load_workbook(io.BytesIO(stk_bytes), data_only=False)
    assert wb2.sheetnames == ['2、原材料'], wb2.sheetnames
    ws2 = wb2['2、原材料']
    assert ws2.max_row == 1 and ws2.max_column == 6, (ws2.max_row, ws2.max_column)
    assert [ws2.cell(1, c).value for c in range(1, 7)] == [
        '材料编码', '材料描述', '原材料编号', '长度', '根数', '优先顺序'
    ]
    assert not ws2.merged_cells.ranges
    assert ws2.cell(1, 1).font.name == '宋体' and ws2.cell(1, 1).font.size == 11


def test_nps_extraction_from_desc_avoids_standard_numbers():
    assert ns._extract_nps_from_desc('Pipe, ASME B36.10, BE, Smls, A106 Gr.B, NPS 6, SCH40') == 6.0
    assert ns._extract_nps_from_desc('无缝钢管 DN150 SCH40 A106B') == 6.0
    assert ns._extract_nps_from_desc('Pipe 1 1/2" SCH40 Smls') == 1.5
    assert ns._extract_nps_from_desc('Pipe, ASME B36.10, BE, A106 Gr.B') is None


def test_parse_exact_segments_and_stock_templates():
    # 1、下料段模板 with header whitespace, empty trailing row, and one row without diameter
    wb1 = openpyxl.Workbook()
    ws1 = wb1.active
    ws1.title = '1、下料段'
    ws1.append([' 材料编码 ', '材料描述\n', '下料段号', '坡口形式', '长度'])
    ws1.append(['M-106-6', 'Pipe, ASME B36.10, BE, A106B, NPS 6, SCH40', 'K001-01-P1', 'BE-BE', 2400])
    ws1.append(['M-106-6', '无缝钢管 DN150 SCH40 A106B', 'K001-01-P2', 'BE-PE', 1800])
    ws1.append(['M-NO-SIZE', '碳钢管 A106B', 'K001-01-P3', 'PE', 1200])
    ws1.append([None, None, None, None, None])
    b1 = io.BytesIO()
    wb1.save(b1)
    seg_rows, seg_warns = ns.parse_segments_excel(b1.getvalue())
    assert len(seg_rows) == 2, (seg_rows, seg_warns)
    assert len(seg_warns) == 1, seg_warns
    assert seg_rows[0]['material_code'] == 'M-106-6'
    assert seg_rows[0]['drawing_no'] == 'K001-01-P1'
    assert seg_rows[0]['d'] == 6.0
    assert seg_rows[0]['bevel_code'] == 'BE-BE'
    assert seg_rows[0]['len_mm'] == 2400.0
    assert seg_rows[1]['d'] == 6.0
    assert seg_rows[1]['bevel_code'] == 'BE-PE'

    # 1b、下料段模板 WITH 管段号 column
    wb1s = openpyxl.Workbook()
    ws1s = wb1s.active
    ws1s.title = '1、下料段'
    ws1s.append(['材料编码', '材料描述', '管段号', '下料段号', '坡口形式', '长度'])
    ws1s.append(['M-106-6', 'Pipe, ASME B36.10, BE, A106B, NPS 6, SCH40', 'SP-K001-01', 'K001-01-P1', 'BE-BE', 2400])
    b1s = io.BytesIO()
    wb1s.save(b1s)
    rows_sp, warns_sp = ns.parse_segments_excel(b1s.getvalue())
    assert len(rows_sp) == 1 and not warns_sp, (rows_sp, warns_sp)
    assert rows_sp[0]['spool_no'] == 'SP-K001-01'
    assert rows_sp[0]['drawing_no'] == 'K001-01-P1'

    # 1c、Legacy file with ONLY 管段号 (no 下料段号)
    wb1l = openpyxl.Workbook()
    ws1l = wb1l.active
    ws1l.append(['管段号', '材料描述', '长度'])
    ws1l.append(['SP-LEGACY-01', '无缝钢管 DN150 SCH40', 1500])
    b1l = io.BytesIO()
    wb1l.save(b1l)
    rows_leg, warns_leg = ns.parse_segments_excel(b1l.getvalue())
    assert len(rows_leg) == 1 and not warns_leg, (rows_leg, warns_leg)
    assert rows_leg[0]['spool_no'] == 'SP-LEGACY-01'
    assert rows_leg[0]['drawing_no'] == 'SP-LEGACY-01'

    # 2、原材料模板 with priority ordering
    wb2 = openpyxl.Workbook()
    ws2 = wb2.active
    ws2.title = '2、原材料'
    ws2.append(['材料编码', '材料描述', '原材料编号', '长度', '根数', '优先顺序'])
    ws2.append(['M-106-6', 'Pipe, ASME B36.10, BE, A106B, NPS 6, SCH40', 'RAW-02', 6000, 2, 2])
    ws2.append(['M-106-6', 'Pipe, ASME B36.10, BE, A106B, NPS 6, SCH40', 'RAW-01', 5200, 1, 1])
    ws2.append([None, None, None, None, None, None])
    b2 = io.BytesIO()
    wb2.save(b2)
    stk_rows, stk_warns = ns.parse_stock_excel(b2.getvalue())
    assert len(stk_rows) == 2 and not stk_warns, (stk_rows, stk_warns)
    assert stk_rows[0]['material_code'] == 'M-106-6'
    assert stk_rows[0]['stock_no'] == 'RAW-02'
    assert stk_rows[0]['priority'] == 2
    assert stk_rows[1]['stock_no'] == 'RAW-01'
    assert stk_rows[1]['priority'] == 1
    assert stk_rows[1]['d'] == 6.0
    assert stk_rows[1]['qty'] == 1


def test_http_e2e_templates_and_import():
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

        try:
            # 1. Login
            c_login = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
            c_login.request(
                'POST', '/api/auth/login',
                body=json.dumps({'email': auth.ADMIN_EMAIL, 'password': auth.ADMIN_INIT_PWD}).encode('utf-8'),
                headers={'Content-Type': 'application/json', 'X-APS-Client': '1'},
            )
            r_login = c_login.getresponse()
            r_login.read()
            cookie_kv = (r_login.getheader('Set-Cookie') or '').split(';', 1)[0]
            c_login.close()
            assert cookie_kv

            def req(method, path, body=None, headers=None):
                conn = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
                hdrs = {'X-APS-Client': '1', 'Cookie': cookie_kv}
                if headers:
                    hdrs.update(headers)
                conn.request(method, path, body=body, headers=hdrs)
                resp = conn.getresponse()
                raw = resp.read()
                conn.close()
                return resp.status, raw

            # 2. Download all 4 templates (2 existing + 2 new)
            for path, expected_sheet in (
                ('/api/nesting/template', '下料段明细'),
                ('/api/nesting/stock-template', '不定尺母料池'),
                ('/api/nesting/template-cut-segments', '1、下料段'),
                ('/api/nesting/template-raw-materials', '2、原材料'),
            ):
                st, raw = req('GET', path)
                assert st == 200, (path, st)
                wb = openpyxl.load_workbook(io.BytesIO(raw))
                assert wb.sheetnames == [expected_sheet], (path, wb.sheetnames)

            # 3. Create job
            st, raw = req(
                'POST', '/api/nesting/jobs/create',
                body=json.dumps({'name': '模板回归测试'}).encode('utf-8'),
                headers={'Content-Type': 'application/json'},
            )
            assert st == 200, raw
            jid = json.loads(raw)['id']

            # 4. Upload populated 1、下料段模板.xlsx
            wb_s = openpyxl.load_workbook(io.BytesIO(ns.build_cut_segments_template_xlsx()))
            ws_s = wb_s['1、下料段']
            ws_s.append(['M-A106-6', 'Pipe, ASME B36.10, A106B, NPS 6', 'SP-T001-01', 'T001-01-P1', 'BE-BE', 2100])
            ws_s.append(['M-A106-6', 'Pipe, ASME B36.10, A106B, NPS 6', 'SP-T001-01', 'T001-01-P2', 'BE-PE', 1900])
            buf_s = io.BytesIO()
            wb_s.save(buf_s)
            st, raw = req(
                'POST', '/api/nesting/segments/import',
                body=json.dumps({
                    'job_id': jid, 'replace': '1', 'filename': '1、下料段模板.xlsx',
                    'content_b64': base64.b64encode(buf_s.getvalue()).decode('ascii'),
                }).encode('utf-8'),
                headers={'Content-Type': 'application/json'},
            )
            assert st == 200, raw
            assert json.loads(raw)['imported'] == 2, raw

            # 5. Upload populated 2、原材料模板.xlsx
            wb_k = openpyxl.load_workbook(io.BytesIO(ns.build_raw_materials_template_xlsx()))
            ws_k = wb_k['2、原材料']
            ws_k.append(['M-A106-6', 'Pipe, ASME B36.10, A106B, NPS 6', 'RAW-A1', 5000, 1, 1])
            buf_k = io.BytesIO()
            wb_k.save(buf_k)
            st, raw = req(
                'POST', '/api/nesting/stock/import',
                body=json.dumps({
                    'job_id': jid, 'replace': '1', 'filename': '2、原材料模板.xlsx',
                    'content_b64': base64.b64encode(buf_k.getvalue()).decode('ascii'),
                }).encode('utf-8'),
                headers={'Content-Type': 'application/json'},
            )
            assert st == 200, raw
            assert json.loads(raw)['imported'] == 1, raw

            # 6. Solve end-to-end
            st, raw = req(
                'POST', '/api/nesting/solve',
                body=json.dumps({'job_id': jid, 'use_remnants': 0}).encode('utf-8'),
                headers={'Content-Type': 'application/json'},
            )
            assert st == 200, raw
            sbody = json.loads(raw)
            assert sbody['ok'] is True, sbody
            assert sbody['summary']['stock_pool_used'] == 1, sbody
            assert sbody['summary']['new_stock_used'] == 0, sbody
        finally:
            srv.shutdown()
            srv.server_close()
            app_mod.DB_PATH = orig_db
            app_mod.STORAGE = orig_storage


if __name__ == '__main__':
    test_exact_template_generation()
    test_nps_extraction_from_desc_avoids_standard_numbers()
    test_parse_exact_segments_and_stock_templates()
    test_http_e2e_templates_and_import()
    print('OK test_nesting_templates (4/4 passed)')
