# -*- coding: utf-8 -*-
"""套料下料板块 14 项深度红蓝审计漏洞防回归验证套件。"""
import io
import json
import os
import sqlite3
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from http.server import HTTPServer

import openpyxl

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from engine import remnant_nesting as rn
from engine import worker_sheet
from server import nesting_studio as ns


def test_1_material_code_and_wall_thk_isolation():
    # 同材料编码、材质描述空格不同 -> 必须匹配同一在库母管
    segs = [
        {'id': 'S1', 'len_mm': 2000, 'd': 6, 'mat': 'A106B NPS 6', 'material_code': 'MC-6-SCH80', 'tray': 'E1', 'h': 'PE-PE'},
        {'id': 'S2', 'len_mm': 2000, 'd': 6, 'mat': 'A106B NPS 6', 'material_code': 'MC-6-SCH40', 'tray': 'E1', 'h': 'PE-PE'},
    ]
    stks = [
        {'id': 'STK-80', 'len_mm': 5000, 'd': 6, 'mat': 'NPS 6   A106B', 'material_code': 'MC-6-SCH80', 'qty': 1, 'priority': 1},
    ]
    res = rn.optimize_batch(segs, stock_items_all=stks, fallback_lengths_mm=[6000], kerf_mm=4)
    assert res['ok'] is True
    assert res['group_count'] == 2, f'different material_code must never mix: {res["group_count"]}'
    assert res['stock_pool_used'] == 1, 'identical material_code must match stock despite different mat text'

    # 无材料编码时按壁厚严格隔离
    segs_wt = [
        {'id': 'W1', 'len_mm': 2000, 'd': 6, 'mat': 'A106B', 'wall_thk': 'SCH40', 'tray': 'E1', 'h': 'PE-PE'},
        {'id': 'W2', 'len_mm': 2000, 'd': 6, 'mat': 'A106B', 'wall_thk': 'SCH80', 'tray': 'E1', 'h': 'PE-PE'},
    ]
    res_wt = rn.optimize_batch(segs_wt, fallback_lengths_mm=[6000], kerf_mm=4)
    assert res_wt['group_count'] == 2, 'different wall_thk must never mix on same mother pipe'
    print('[PASS] test_1_material_code_and_wall_thk_isolation')


def test_4_stock_priority_and_9_concentrated_offcut_and_10_small_remnant():
    # #4 原材料优先级生效（优先用 priority=1 而非 priority=5）
    segs = [{'id': 'P1', 'len_mm': 2000, 'd': 6, 'mat': 'A106B', 'material_code': 'M1', 'tray': 'E1', 'h': 'PE-PE'}]
    stks = [
        {'id': 'STK-LOW', 'len_mm': 5500, 'd': 6, 'mat': 'A106B', 'material_code': 'M1', 'qty': 1, 'priority': 5},
        {'id': 'STK-HIGH', 'len_mm': 5500, 'd': 6, 'mat': 'A106B', 'material_code': 'M1', 'qty': 1, 'priority': 1},
    ]
    r_prio = rn.optimize_batch(segs, stock_items_all=stks, fallback_lengths_mm=[6000], kerf_mm=4)
    assert r_prio['groups'][0]['bins'][0]['bin_id'] == 'STK-HIGH', r_prio['groups'][0]['bins']

    # #10 小余料优先（1200mm 段优先用 1500mm 余料，保护 5500mm 长余料）
    segs_r = [{'id': 'R1', 'len_mm': 1200, 'd': 6, 'mat': 'A106B', 'material_code': 'M2', 'tray': 'E1', 'h': 'PE-PE'}]
    rems = [
        {'id': 'REM-BIG', 'len_mm': 5500, 'd': 6, 'mat': 'A106B', 'material_code': 'M2'},
        {'id': 'REM-SMALL', 'len_mm': 1500, 'd': 6, 'mat': 'A106B', 'material_code': 'M2'},
    ]
    r_rem = rn.optimize_batch(segs_r, remnants_all=rems, fallback_lengths_mm=[6000], kerf_mm=4)
    assert r_rem['groups'][0]['bins'][0]['bin_id'] == 'REM-SMALL', r_rem['groups'][0]['bins']

    # #9 集中余料：2 根 6000mm 母管切 4 段（总长 11200mm），应把余料集中留出 >= 500mm 可回库余料
    segs_c = [
        {'id': 'C1', 'len_mm': 2950, 'd': 2, 'mat': 'CS', 'tray': 'E1', 'h': 'PE-PE'},
        {'id': 'C2', 'len_mm': 2950, 'd': 2, 'mat': 'CS', 'tray': 'E1', 'h': 'PE-PE'},
        {'id': 'C3', 'len_mm': 2600, 'd': 2, 'mat': 'CS', 'tray': 'E1', 'h': 'PE-PE'},
        {'id': 'C4', 'len_mm': 2600, 'd': 2, 'mat': 'CS', 'tray': 'E1', 'h': 'PE-PE'},
    ]
    r_conc = rn.optimize_group(segs_c, stock_length_mm=6000, kerf_mm=3, min_reusable_mm=500, d_val=2)
    assert r_conc['status'] in ('OPTIMAL', 'FEASIBLE')
    assert len(r_conc['new_reusable_remnants']) >= 1, f'expected concentrated reusable remnant: {r_conc["bins"]}'

    # #10B 超 90 段分窗 CP-SAT
    segs_big = [
        {'id': f'B{i}', 'len_mm': 1400 + (i % 5) * 100, 'd': 6, 'mat': 'A106B', 'tray': 'E1', 'h': 'PE-PE'}
        for i in range(105)
    ]
    r_big = rn.optimize_group(segs_big, stock_length_mm=6000, kerf_mm=4, d_val=6, time_limit_sec=2.0)
    assert r_big['status'] in ('OPTIMAL', 'FEASIBLE')
    assert r_big['solver'] in ('CP-SAT-WINDOWED', 'BFD')
    assert sum(len(b['segments']) for b in r_big['bins']) == 105
    print('[PASS] test_4_stock_priority_and_9_concentrated_offcut_and_10_small_remnant')


def test_11_bevel_and_12_od_wt_and_13_date_gap_and_oversize():
    # #11 坡口代码识别 + 双刀切缝守恒
    assert ns.norm_bevel_code('BW-BW') == 'BE-BE'
    assert ns.norm_bevel_code('BW/PE') == 'BE-PE'
    assert ns.norm_bevel_code('坡口-平口') == 'BE-PE'
    assert ns.norm_bevel_code('SW-SW') == 'PE-PE'
    assert ns.norm_bevel_code('V-V') == 'BE-BE'

    r_bev = rn.optimize_group(
        [{'id': 'V1', 'len_mm': 2000, 'd': 6, 'h': 'BE-BE', 'tray': 'E1'}],
        stock_length_mm=6000, kerf_mm=4, trim_head_mm=25, trim_tail_mm=40, d_val=6,
    )
    bn = r_bev['bins'][0]
    assert bn['kerf_loss_mm'] == 8, f'DN>2 BE-BE should deduct 2*kerf=8, got {bn["kerf_loss_mm"]}'
    assert bn['used_len_mm'] + bn['kerf_loss_mm'] + bn['trim_loss_mm'] + bn['offcut_mm'] == bn['stock_len_mm']

    # #12 国产外径×壁厚解析
    assert ns._extract_nps_from_desc('无缝钢管 Φ168×7 20#') == 6.0
    assert ns._extract_wt_from_desc('无缝钢管 Φ168×7 20#') == '7mm'
    assert ns._extract_nps_from_desc('PIPE 219.1*8.18 A106B') == 8.0
    assert ns._extract_wt_from_desc('PIPE 219.1*8.18 A106B') == '8.18mm'

    # #13A 跨交期硬护栏（相差 30 天严禁混套于同一母管）
    segs_dt = [
        {'id': 'D1', 'len_mm': 2000, 'd': 6, 'mat': 'A106B', 'tray': 'E1', 'h': 'PE-PE', 'install_req_date': '2026-06-01'},
        {'id': 'D2', 'len_mm': 2000, 'd': 6, 'mat': 'A106B', 'tray': 'E2', 'h': 'PE-PE', 'install_req_date': '2026-07-01'},
    ]
    r_dt = rn.optimize_group(segs_dt, stock_length_mm=6000, kerf_mm=4, max_mix_date_gap_days=7, d_val=6)
    assert len(r_dt['bins']) == 2, f'30-day gap must isolate into 2 bins, got {len(r_dt["bins"])}'

    # #13B 超长段隔离不炸全组
    segs_ov = [
        {'id': 'OK1', 'len_mm': 2000, 'd': 6, 'mat': 'A106B', 'tray': 'E1', 'h': 'PE-PE'},
        {'id': 'OV1', 'len_mm': 7500, 'd': 6, 'mat': 'A106B', 'tray': 'E1', 'h': 'PE-PE'},
    ]
    r_ov = rn.optimize_group(segs_ov, stock_length_mm=6000, kerf_mm=4, isolate_oversize=True, d_val=6)
    assert r_ov['status'] in ('OPTIMAL', 'FEASIBLE')
    assert len(r_ov['oversize_segments']) == 1 and r_ov['oversize_segments'][0]['id'] == 'OV1'
    print('[PASS] test_11_bevel_and_12_od_wt_and_13_date_gap_and_oversize')


def test_http_e2e_remnant_loop_param_bridge_reports_guard_and_picking():
    tmp_dir = tempfile.mkdtemp(prefix='aps_h14_')
    os.environ['APS_DATA_DIR'] = tmp_dir
    os.environ['APS_STORAGE'] = tmp_dir
    os.environ['APS_ADMIN_PASSWORD'] = 'Admin@123456'

    import importlib
    from server import app as app_mod
    from server import project as proj_mod
    from server import project_demand as dem_mod
    from server import nesting_studio as ns_mod
    importlib.reload(app_mod)
    proj_mod.install_routes(app_mod)
    dem_mod.install_routes(app_mod)
    ns_mod.install_routes(app_mod)
    app_mod.init_db()

    # 准备项目台账 + 需求计划
    c = app_mod.db()
    c.execute(
        '''INSERT OR REPLACE INTO project_spools
           (project_no, spool_no, fab_pallet, block_no, in_surface, is_active, is_excluded)
           VALUES (?,?,?,?,?,1,0)''',
        ('P-H14', 'E101-SP1', 'E101', 'B1', ''),
    )
    c.execute(
        '''INSERT OR REPLACE INTO project_demand_plans
           (project_no, fab_pallet, block_no, install_req_date, cut_start)
           VALUES (?,?,?,?,?)''',
        ('P-H14', 'E101', 'B1', '2026-06-10', '2026-06-01'),
    )
    c.commit()
    c.close()

    server = HTTPServer(('127.0.0.1', 0), app_mod.Handler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    base = f'http://127.0.0.1:{port}'
    cookie_kv = ''

    def req(method, path, body=None, raw=False):
        data = json.dumps(body).encode('utf-8') if body is not None else None
        headers = {'Content-Type': 'application/json'} if data is not None else {}
        if cookie_kv:
            headers['Cookie'] = cookie_kv
        r = urllib.request.Request(base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(r, timeout=15) as resp:
                b = resp.read()
                return resp.status, (b if raw else json.loads(b.decode('utf-8')))
        except urllib.error.HTTPError as e:
            b = e.read()
            return e.code, (b if raw else json.loads(b.decode('utf-8')))

    try:
        # 登录
        rl = urllib.request.urlopen(urllib.request.Request(
            base + '/api/auth/login',
            data=json.dumps({'email': 'admin@example.com', 'password': 'Admin@123456'}).encode(),
            headers={'Content-Type': 'application/json'},
            method='POST',
        ))
        for k, v in rl.headers.items():
            if k.lower() == 'set-cookie':
                cookie_kv = v.split(';', 1)[0]

        # #3/#5 参数中心修改 PLASMA_S 产能/台数 -> 验证 _apply_workshop_params 立即生效
        code, r_dev = req('POST', '/api/nesting/devices/save', {
            'code': 'PLASMA_S', 'name': '小相贯', 'workshop': 'ws_carbon',
            'd_min': 2.5, 'd_max': 12.0, 'kerf_mm': 4.0, 'trim_head_mm': 25.0, 'trim_tail_mm': 40.0,
            'min_reusable_mm': 600.0, 'tray_mix_penalty': 500, 'default_stock_lengths': [6000],
            'machine_count': 3, 'din_per_hour': 150.0, 'setup_min': 12.0, 'enabled': 1,
        })
        assert code == 200 and r_dev['ok'], r_dev
        c = app_mod.db()
        base_rules = app_mod.load_spec()
        base_ws = json.load(open(os.path.join(ROOT, 'spec', 'workshops.json'), encoding='utf-8'))
        _, _, ws_obj, snap = app_mod._apply_workshop_params(c, 'NONEXISTENT', base_rules, base_ws)
        dev_small = next(d for d in ws_obj['devices'] if d['id'] == 'dev_small')
        assert dev_small['vals']['count'] == 3, dev_small['vals']
        assert dev_small['vals']['rate'] == 1200, dev_small['vals']
        assert dev_small['vals']['changeover'] == 12, dev_small['vals']
        assert dev_small['vals']['dmin'] == 2.5, dev_small['vals']
        c.close()

        # 创建 Job 1，验证 #6 工程变更刷新 in_surface
        code, j1 = req('POST', '/api/nesting/jobs/create', {'name': 'J1', 'project_no': 'P-H14', 'fallback_lengths': [6000]})
        jid1 = j1['id']
        c = app_mod.db()
        c.execute(
            '''INSERT INTO aps_nesting_segments
               (job_id, drawing_no, spool_no, material_code, material, nps_raw, d, wall_thk, len_mm, qty, bevel_code, tray, in_surface, manual_in_surface)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
            (jid1, 'E101-SP1-P1', 'E101-SP1', 'MC-6-80', 'A106B NPS 6', 'NPS 6', 6.0, 'SCH80', 3000, 1, 'PE-PE', 'E101', '', ''),
        )
        c.commit()
        c.close()

        code, e1 = req('POST', '/api/nesting/enrich', {'job_id': jid1, 'project_no': 'P-H14'})
        assert e1['tier_counts']['T3'] == 1, e1
        # 模拟工程变更：项目台账改为涂塑 FBE
        c = app_mod.db()
        c.execute("UPDATE project_spools SET in_surface='涂塑 FBE' WHERE project_no='P-H14' AND spool_no='E101-SP1'")
        c.commit()
        c.close()
        code, e2 = req('POST', '/api/nesting/enrich', {'job_id': jid1, 'project_no': 'P-H14'})
        assert e2['tier_counts']['T1'] == 1, f'engineering change must refresh surface tier to T1: {e2}'

        # Job 1 执行一键套料排程（3000mm 切完 6000mm 母管，产生约 2931mm 可回库余料）
        code, s1 = req('POST', '/api/nesting/solve-and-schedule', {'job_id': jid1, 'batch': 'B-H14-1', 'project_no': 'P-H14'})
        assert code == 200 and s1['ok'], (code, s1)

        # #14 验证领料单与余料回库标签单导出 + 派工单物理托盘聚合
        code, pick_bytes = req('GET', f'/api/nesting/export-picking?job_id={jid1}', raw=True)
        assert code == 200
        wb_pick = openpyxl.load_workbook(io.BytesIO(pick_bytes), data_only=True)
        assert wb_pick.sheetnames == ['母管领料汇总单', '余料回库标签单'], wb_pick.sheetnames
        assert wb_pick['余料回库标签单'].max_row >= 2

        ws_path = os.path.join(app_mod.STORAGE, 'deliverables', 'B-H14-1', '工人版派工单.xlsx')
        wb_ws = openpyxl.load_workbook(ws_path, data_only=True)
        kit_vals = [wb_ws['托盘齐套交接单'].cell(row=r, column=1).value for r in range(2, wb_ws['托盘齐套交接单'].max_row + 1)]
        assert kit_vals == ['E101'], f'worker_sheet kitting should aggregate physical tray E101, got {kit_vals}'

        # #2 余料一键回库 -> Job 2 立刻查到并消化，且 Job 3 无法重复领用！
        code, cr = req('POST', '/api/nesting/commit-remnants', {'job_id': jid1, 'batch': 'B-H14-1'})
        assert code == 200 and cr['committed_count'] == 1, cr

        code, j2 = req('POST', '/api/nesting/jobs/create', {'name': 'J2', 'project_no': 'P-H14', 'fallback_lengths': [6000]})
        jid2 = j2['id']
        c = app_mod.db()
        c.execute(
            '''INSERT INTO aps_nesting_segments
               (job_id, drawing_no, spool_no, material_code, material, nps_raw, d, wall_thk, len_mm, qty, bevel_code, tray)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''',
            (jid2, 'E101-SP1-P2', 'E101-SP1', 'MC-6-80', 'A106B NPS 6', 'NPS 6', 6.0, 'SCH80', 2200, 1, 'PE-PE', 'E101'),
        )
        c.commit()
        c.close()

        code, s2 = req('POST', '/api/nesting/solve-and-schedule', {'job_id': jid2, 'batch': 'B-H14-2', 'project_no': 'P-H14'})
        assert code == 200 and s2['ok'], (code, s2)
        assert s2['summary']['used_remnants'] == 1, f'Job 2 must reuse Job 1 committed remnant: {s2["summary"]}'
        assert s2['reservations']['remnants_reserved'] == 1, s2['reservations']

        # Job 3 同样规格，不得重复领用 Job 2 已预占的同一根余料！
        code, j3 = req('POST', '/api/nesting/jobs/create', {'name': 'J3', 'project_no': 'P-H14', 'fallback_lengths': [6000]})
        jid3 = j3['id']
        c = app_mod.db()
        c.execute(
            '''INSERT INTO aps_nesting_segments
               (job_id, drawing_no, spool_no, material_code, material, nps_raw, d, wall_thk, len_mm, qty, bevel_code, tray)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''',
            (jid3, 'E101-SP1-P3', 'E101-SP1', 'MC-6-80', 'A106B NPS 6', 'NPS 6', 6.0, 'SCH80', 2200, 1, 'PE-PE', 'E101'),
        )
        c.commit()
        c.close()
        code, s3 = req('POST', '/api/nesting/solve', {'job_id': jid3, 'project_no': 'P-H14'})
        assert code == 200 and s3['summary']['used_remnants'] == 0, f'Job 3 must NOT double-claim reserved remnant: {s3["summary"]}'

        # #7 报工防呆：批次 B-H14-1 写入报工后，无保护重跑必须返回 409
        c = app_mod.db()
        c.execute(
            "INSERT INTO reports(batch, rkey, operator, created_at) VALUES (?,?,?,?)",
            ('B-H14-1', 'dev_small|1|1', 'worker1', '2026-06-01 09:00:00'),
        )
        c.commit()
        c.close()
        code, s_blk = req('POST', '/api/nesting/solve-and-schedule', {'job_id': jid1, 'batch': 'B-H14-1', 'project_no': 'P-H14'})
        assert code == 409, f'expected 409 report guard, got {code}: {s_blk}'

        print('[PASS] test_http_e2e_remnant_loop_param_bridge_reports_guard_and_picking')
    finally:
        server.shutdown()


if __name__ == '__main__':
    test_1_material_code_and_wall_thk_isolation()
    test_4_stock_priority_and_9_concentrated_offcut_and_10_small_remnant()
    test_11_bevel_and_12_od_wt_and_13_date_gap_and_oversize()
    test_http_e2e_remnant_loop_param_bridge_reports_guard_and_picking()
    print('ALL 14-VULNERABILITY HARDENING TESTS PASSED!')
