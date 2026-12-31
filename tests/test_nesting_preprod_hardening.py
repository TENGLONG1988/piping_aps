# -*- coding: utf-8 -*-
"""上线前两轮红蓝深挖 12 项 P0/P1/P2 加固回归测试。"""
import io
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.request import Request, urlopen
from urllib.error import HTTPError

import openpyxl

from engine import column_prep as cp
from engine import remnant_nesting as rn
from server import app as app_mod
from server import nesting_studio as ns


class TestNestingPreprodHardening(unittest.TestCase):
    def test_01_full_length_straight_pipe_zero_kerf(self):
        """6000mm 整尺直管装入 6000mm 定尺母管（0 刀切缝）必须可行而非 INFEASIBLE。"""
        res = rn.optimize_group(
            [{'id': 'S-6M', 'len_mm': 6000, 'h': 'PE-PE', 'tray': 'E201'}],
            stock_length_mm=6000, kerf_mm=3, trim_head_mm=0, trim_tail_mm=0, d_val=6.0,
        )
        self.assertIn(res['status'], ('OPTIMAL', 'FEASIBLE'))
        self.assertEqual(len(res['bins']), 1)
        self.assertEqual(res['bins'][0]['kerf_loss_mm'], 0)
        self.assertEqual(res['bins'][0]['offcut_mm'], 0)
        self.assertEqual(res['bins'][0]['utilization_pct'], 100.0)

    def test_02_shop_floor_remnant_matching_and_nps_strip(self):
        """车间报工余料（无 material_code 且材质含 NPS 后缀）必须能匹配带 material_code 与不带 material_code 的下料段。"""
        rem = {'id': 'REM-SHOP-1', 'len_mm': 3500, 'd': 6.0, 'mat': 'A106B NPS 6', 'material_code': ''}
        r_mc = rn.optimize_batch(
            [{'id': 'S1', 'len_mm': 2000, 'd': 6.0, 'mat': 'A106B', 'material_code': 'PIPE-001', 'tray': 'E201'}],
            remnants_all=[rem], stock_length_mm=6000, kerf_mm=3,
        )
        self.assertEqual(r_mc['used_remnants'], 1)

        r_nomc = rn.optimize_batch(
            [{'id': 'S1', 'len_mm': 2000, 'd': 6.0, 'mat': 'A106B', 'material_code': '', 'tray': 'E201'}],
            remnants_all=[rem], stock_length_mm=6000, kerf_mm=3,
        )
        self.assertEqual(r_nomc['used_remnants'], 1)

    def test_03_windowed_cpsat_unique_bin_ids_and_large_stock_pool(self):
        """大批量（>90 段）分窗求解母管编号必须全局唯一，且 >120 根在库母料不得被截断。"""
        segs = [{'id': 'S%03d' % i, 'len_mm': 4500, 'h': 'PE-PE', 'tray': 'E201'} for i in range(1, 151)]
        stks = [{'id': 'STK-BIG', 'source_stock_id': '99', 'len_mm': 6500, 'qty': 160, 'priority': 1}]
        res = rn.optimize_group(segs, stock_items=stks, stock_length_mm=4000, kerf_mm=3, d_val=6.0)
        self.assertIn(res['status'], ('OPTIMAL', 'FEASIBLE'))
        bids = [b['bin_id'] for b in res['bins']]
        self.assertEqual(len(bids), 150)
        self.assertEqual(len(set(bids)), 150, '分窗求解出现重复母管编号: %r' % (bids[:10],))
        # 150 根需求应全部由 160 根在库母料满足，不得静默截断为 120 根而开新料
        self.assertEqual(res['stock_pool_used'], 150)
        self.assertEqual(res['new_stock_used'], 0)

    def test_04_canonical_nps_and_excel_formula_injection_guard(self):
        """小写 nps 6 与连字符分数 NPS 2-1/2 必须被规范化并通过 column_prep.parse_nps 精确还原；公式字符须防注入。"""
        rules = cp.load_spec()
        c1 = ns._canonical_mat_with_nps('A106B nps 6', 6.0, rules)
        self.assertAlmostEqual(cp.parse_nps(c1, rules), 6.0, places=3)

        c2 = ns._canonical_mat_with_nps('A106B NPS 2-1/2', 2.5, rules)
        self.assertAlmostEqual(cp.parse_nps(c2, rules), 2.5, places=3)

        # 公式注入防护
        self.assertEqual(ns._excel_safe('=CMD|calc'), "'=CMD|calc")
        self.assertEqual(ns._excel_safe('+SUM(A1)'), "'+SUM(A1)")
        self.assertEqual(ns._excel_safe(123.45), 123.45)

        fake_job = {'id': 'J-TEST', 'name': '测试任务'}
        fake_res = {
            'overall_utilization_pct': 85.0,
            'groups': [{
                'd': 2.5, 'mat': 'A106B NPS 2-1/2', 'material_code': '=MC01', 'wall_thk': 'SCH40',
                'device_name': '等离子',
                'bins': [{
                    'bin_id': 'NEW-01', 'type': 'new_stock', 'heat_no': '+H01',
                    'stock_len_mm': 6000, 'offcut_mm': 1000, 'reusable': True, 'utilization_pct': 83.3,
                    'surface_tier': 1,
                    'segments': [{'id': '=S1', 'h': 'PE-PE', 'len_mm': 4990, 'raw_tray': 'E201', 'surface_tier': 1}],
                }],
            }],
        }
        xlsx_bytes = ns.build_cutting_plan_xlsx(fake_job, fake_res, use_composite_tray=True)
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=True)
        ws = wb.active
        self.assertAlmostEqual(cp.parse_nps(ws.cell(4, 3).value, rules), 2.5, places=3)
        self.assertTrue(str(ws.cell(4, 7).value).startswith("'="))
        self.assertTrue(str(ws.cell(4, 4).value).startswith("'+"))

    def test_05_workshop_device_isolation(self):
        """有色车间任务必须匹配 NF_SAW / NF_PLASMA，不得被碳钢车间窄区间设备截胡。"""
        c = sqlite3.connect(':memory:')
        c.row_factory = sqlite3.Row
        ns.init_nesting_db(c)
        nf_devs = ns.list_devices(c, workshop='ws_nonferrous')
        self.assertTrue(all(d['workshop'] == 'ws_nonferrous' for d in nf_devs))
        dv = ns.match_device_for_d(nf_devs, 6.0, device_mode='auto')
        self.assertEqual(dv['workshop'], 'ws_nonferrous')
        c.close()

    def test_06_atomic_reservation_conflict_and_consumed_no_resurrect(self):
        """并发争抢同一余料/库存时必须抛出 InventoryConflictError；已核销 consumed 父余料不得被 release 复活。"""
        c = sqlite3.connect(':memory:')
        c.row_factory = sqlite3.Row
        c.execute('''CREATE TABLE remnants(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch TEXT, rkey TEXT, remnant_len REAL, remnant_no TEXT,
            operator TEXT, created_at TEXT, UNIQUE(batch, rkey))''')
        ns.init_nesting_db(c)
        c.execute(
            "INSERT INTO remnants(batch,rkey,remnant_len,remnant_no,material_code,material,d,status,reserved_by_job) VALUES (?,?,?,?,?,?,?,?,?)",
            ('B0', 'K1', 4000, 'REM-001', 'MC1', 'A106B', 6.0, 'available', ''),
        )
        c.execute(
            "INSERT INTO aps_nesting_stock(job_id,stock_no,material,d,len_mm,qty,status) VALUES (?,?,?,?,?,?,?)",
            ('', 'STK-1', 'A106B', 6.0, 6000, 1, 'available'),
        )
        sid = c.execute('SELECT id FROM aps_nesting_stock WHERE stock_no=?', ('STK-1',)).fetchone()[0]
        c.commit()

        res_payload = {
            'groups': [{
                'd': 6.0, 'mat': 'A106B', 'material_code': 'MC1', 'wall_thk': '',
                'bins': [
                    {'bin_id': 'REM-001', 'source_remnant_id': 'REM-001', 'type': 'remnant', 'offcut_mm': 1200, 'reusable': True},
                    {'bin_id': 'STK-1', 'source_stock_id': str(sid), 'type': 'stock_pool', 'offcut_mm': 0, 'reusable': False},
                ],
            }],
        }
        # Job 1 预占成功
        r1 = ns._reserve_job_inventory(c, 'JOB-1', res_payload)
        c.commit()
        self.assertEqual(r1['remnants_reserved'], 1)
        self.assertEqual(r1['stock_bars_reserved'], 1)

        # Job 2 并发争抢同一余料和库存 -> 必须抛 InventoryConflictError（防超卖）
        with self.assertRaises(ns.InventoryConflictError):
            ns._reserve_job_inventory(c, 'JOB-2', res_payload)

        # 模拟核销父余料为 consumed 后，调用 _release_job_inventory 不得复活父余料
        c.execute("UPDATE remnants SET status='consumed', consumed_by_job='JOB-1', reserved_by_job='' WHERE remnant_no='REM-001'")
        c.commit()
        ns._release_job_inventory(c, 'JOB-1')
        c.commit()
        st_after = c.execute("SELECT status FROM remnants WHERE remnant_no='REM-001'").fetchone()[0]
        self.assertEqual(st_after, 'consumed')
        c.close()

    def test_07_http_auth_read_guard_and_reports_409_and_commit_idempotent(self):
        """端到端 HTTP 校验：GET 鉴权拦截 401、push-to-batch/solve-and-schedule 报工 409 禁覆盖、commit-remnants 幂等护锁。"""
        tmp = tempfile.mkdtemp(prefix='aps_preprod_')
        orig_storage = app_mod.STORAGE
        orig_db = app_mod.DB_PATH
        orig_auth_read = os.environ.get('APS_REQUIRE_AUTH_READ')
        orig_admin_pw = os.environ.get('APS_ADMIN_PASSWORD')
        try:
            app_mod.STORAGE = tmp
            app_mod.DB_PATH = os.path.join(tmp, 'aps.db')
            os.environ['APS_ADMIN_PASSWORD'] = 'TestPass123!'
            app_mod.init_db()
            ns.install_routes(app_mod)

            srv = ThreadingHTTPServer(('127.0.0.1', 0), app_mod.Handler)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()

            def _req(path, method='GET', body=None, cookie=None):
                data = json.dumps(body).encode('utf-8') if body is not None else None
                headers = {'X-APS-Client': '1'}
                if data is not None:
                    headers['Content-Type'] = 'application/json'
                if cookie:
                    headers['Cookie'] = cookie
                req = Request('http://127.0.0.1:%d%s' % (port, path), data=data, headers=headers, method=method)
                try:
                    with urlopen(req, timeout=5) as resp:
                        return resp.status, json.loads(resp.read().decode('utf-8'))
                except HTTPError as he:
                    raw = he.read().decode('utf-8', errors='ignore')
                    try:
                        return he.code, json.loads(raw)
                    except Exception:
                        return he.code, {'raw': raw}

            # 1) 开启 APS_REQUIRE_AUTH_READ=1 后，未登录访问 /api/nesting/jobs 与 /api/nesting/export-picking 必须返 401
            os.environ['APS_REQUIRE_AUTH_READ'] = '1'
            code_jobs, _ = _req('/api/nesting/jobs')
            self.assertEqual(code_jobs, 401)
            code_exp, _ = _req('/api/nesting/export-picking?job_id=X')
            self.assertEqual(code_exp, 401)

            # 2) 直接为管理员签发有效会话 Cookie
            os.environ['APS_REQUIRE_AUTH_READ'] = '0'
            c_s = app_mod.db()
            adm = c_s.execute("SELECT email FROM auth_users WHERE role='admin' LIMIT 1").fetchone()
            tok = 'tok_preprod_test_001'
            c_s.execute(
                "INSERT OR REPLACE INTO auth_sessions(token, email, expires_at) VALUES (?,?,?)",
                (tok, adm['email'], '2099-12-31 23:59:59'),
            )
            c_s.commit()
            c_s.close()
            set_cookie = 'aps_session=' + tok

            # 3) 创建任务 + 写入一段下料段 + 求解
            st, r_create = _req('/api/nesting/jobs/create', 'POST', {'name': 'PreProdJob'}, cookie=set_cookie)
            self.assertEqual(st, 200)
            jid = r_create['id']
            _req('/api/nesting/segments/save', 'POST', {
                'job_id': jid, 'action': 'upsert',
                'drawing_no': 'D-01', 'material': 'A106B', 'nps_raw': 'NPS 6', 'len_mm': 2000, 'qty': 1, 'tray': 'E201',
            }, cookie=set_cookie)
            st_s, _ = _req('/api/nesting/solve', 'POST', {'job_id': jid}, cookie=set_cookie)
            self.assertEqual(st_s, 200)

            # 4) 在批次 B-REP 中插入一条车间报工记录，验证 solve-and-schedule(即使传 freeze_completed=True) 与 push-to-batch 均返 409 + suggested_batch
            c = app_mod.db()
            c.execute("INSERT OR IGNORE INTO batches(id,name,workshop,status,creator,created_at,spec_version) VALUES('B-REP','B-REP','ws_carbon','active','admin','2026-01-01','v2')")
            c.execute("INSERT INTO reports(batch,rkey,actual_start,actual_end,sign,exception,operator,created_at) VALUES('B-REP','SAW|1|1','08:00','08:10','w','','w','2026-01-01')")
            c.commit()
            c.close()

            st_409_sas, body_sas = _req('/api/nesting/solve-and-schedule', 'POST', {
                'job_id': jid, 'batch': 'B-REP', 'freeze_completed': True,
            }, cookie=set_cookie)
            self.assertEqual(st_409_sas, 409)
            self.assertEqual(body_sas.get('suggested_batch'), 'B-REP-R2')

            st_409_ptb, body_ptb = _req('/api/nesting/push-to-batch', 'POST', {
                'job_id': jid, 'batch': 'B-REP',
            }, cookie=set_cookie)
            self.assertEqual(st_409_ptb, 409)
            self.assertEqual(body_ptb.get('suggested_batch'), 'B-REP-R2')

            # 5) 首次 commit-remnants 入库子余料 -> 被 JOB-OTHER 预占 -> 第二次 commit-remnants 不得洗白占用状态
            st_c1, body_c1 = _req('/api/nesting/commit-remnants', 'POST', {'job_id': jid, 'batch': 'B-NEW'}, cookie=set_cookie)
            self.assertEqual(st_c1, 200)
            self.assertGreaterEqual(body_c1['committed_count'], 1)

            c = app_mod.db()
            c.execute("INSERT OR IGNORE INTO batches(id,name,workshop,status,creator,created_at,spec_version) VALUES('B-NEW','B-NEW','ws_carbon','active','admin','2026-01-01','v2')")
            c.execute("UPDATE remnants SET status='reserved', reserved_by_job='JOB-OTHER' WHERE batch='B-NEW'")
            c.commit()
            c.close()

            st_c2, body_c2 = _req('/api/nesting/commit-remnants', 'POST', {'job_id': jid, 'batch': 'B-NEW'}, cookie=set_cookie)
            self.assertEqual(st_c2, 200)
            self.assertGreaterEqual(body_c2['skipped_locked'], 1)

            c = app_mod.db()
            row_check = c.execute("SELECT status, reserved_by_job FROM remnants WHERE batch='B-NEW' LIMIT 1").fetchone()
            c.close()
            self.assertEqual(row_check['status'], 'reserved')
            self.assertEqual(row_check['reserved_by_job'], 'JOB-OTHER')

            # 6) 删除 B-NEW 批次必须因余料被 JOB-OTHER 预占而返 409
            st_del, _ = _req('/api/batches/archive', 'POST', {'batch': 'B-NEW', 'action': 'delete'}, cookie=set_cookie)
            self.assertEqual(st_del, 409)

            srv.shutdown()
            srv.server_close()
        finally:
            app_mod.STORAGE = orig_storage
            app_mod.DB_PATH = orig_db
            if orig_auth_read is None:
                os.environ.pop('APS_REQUIRE_AUTH_READ', None)
            else:
                os.environ['APS_REQUIRE_AUTH_READ'] = orig_auth_read
            if orig_admin_pw is None:
                os.environ.pop('APS_ADMIN_PASSWORD', None)
            else:
                os.environ['APS_ADMIN_PASSWORD'] = orig_admin_pw


    def test_08_finished_pipe_penetration_tier1_priority(self):
        """管段类型为成品管（穿舱件）的管段，即使无内表面处理，在同分段/同托盘内也必须归为 T1 优先级。"""
        from server import schedule_config as sc
        t_pen, _, kw_pen = sc.classify_surface_tier('', spool_type='成品管（穿舱件）')
        self.assertEqual(t_pen, 1)
        self.assertIn('管段类型:', kw_pen)
        t_norm, _, _ = sc.classify_surface_tier('', spool_type='常规预制管')
        self.assertEqual(t_norm, 3)

        c = sqlite3.connect(':memory:')
        c.row_factory = sqlite3.Row
        ns.init_nesting_db(c)
        c.execute('''CREATE TABLE project_spools (
            project_no TEXT, spool_no TEXT, fab_pallet TEXT, block_no TEXT,
            in_surface TEXT, spool_type TEXT, is_active INTEGER DEFAULT 1, is_excluded INTEGER DEFAULT 0
        )''')
        c.execute('''CREATE TABLE project_demand_plans (
            project_no TEXT, fab_pallet TEXT, block_no TEXT, install_req_date TEXT, cut_start TEXT
        )''')
        c.execute("INSERT INTO project_spools VALUES ('P502','SP-PEN-01','PAL-A','BLK-1','','成品管（穿舱件）',1,0)")
        c.execute("INSERT INTO project_spools VALUES ('P502','SP-ZN-02','PAL-A','BLK-1','热镀锌','常规预制管',1,0)")
        c.execute("INSERT INTO project_spools VALUES ('P502','SP-STD-03','PAL-A','BLK-1','','常规预制管',1,0)")
        c.execute("INSERT INTO project_demand_plans VALUES ('P502','PAL-A','BLK-1','2026-08-01','2026-07-20')")
        c.execute("INSERT INTO aps_nesting_jobs (id, name, project_no) VALUES ('J-PEN', 'pen-test', 'P502')")
        c.execute("INSERT INTO aps_nesting_segments (job_id, drawing_no, spool_no, material, nps_raw, d, len_mm, qty, bevel_code, tray) VALUES ('J-PEN','SP-PEN-01-P1','SP-PEN-01','A106B','NPS 6',6.0,1500,1,'BE-BE','PAL-A')")
        c.execute("INSERT INTO aps_nesting_segments (job_id, drawing_no, spool_no, material, nps_raw, d, len_mm, qty, bevel_code, tray) VALUES ('J-PEN','SP-ZN-02-P1','SP-ZN-02','A106B','NPS 6',6.0,1500,1,'BE-BE','PAL-A')")
        c.execute("INSERT INTO aps_nesting_segments (job_id, drawing_no, spool_no, material, nps_raw, d, len_mm, qty, bevel_code, tray) VALUES ('J-PEN','SP-STD-03-P1','SP-STD-03','A106B','NPS 6',6.0,1500,1,'BE-BE','PAL-A')")
        c.commit()

        info = ns.enrich_job_segments(c, 'J-PEN', project_no='P502')
        self.assertTrue(info['ok'])
        self.assertEqual(info['tier_counts'], {'T1': 1, 'T2': 1, 'T3': 1})
        rows = {r['drawing_no']: dict(r) for r in c.execute("SELECT * FROM aps_nesting_segments WHERE job_id='J-PEN'").fetchall()}
        self.assertEqual(rows['SP-PEN-01-P1']['surface_tier'], 1)
        self.assertEqual(rows['SP-PEN-01-P1']['spool_type'], '成品管（穿舱件）')
        self.assertEqual(rows['SP-ZN-02-P1']['surface_tier'], 2)
        self.assertEqual(rows['SP-STD-03-P1']['surface_tier'], 3)
        c.close()

if __name__ == '__main__':
    unittest.main()
