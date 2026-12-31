# -*- coding: utf-8 -*-
"""
Phase 2 配料与组对计划 + 后道顺流推演（含 NDT 次日 14:00 闸门）与滞留预警回归测试
覆盖：
  1. 双条件准入 + 人工缺件拦截 + 未闭环异常拦截
  2. 配料波次托盘产能约束 & 车间日历（节假日/检修日跳过）
  3. 组对班组日负荷约束（材质/DN 适配 + 班组级不锁死工人）
  4. 后道顺流推演严格验证：焊接完成日 D -> NDT 次日 (D+1) 14:00 -> 试压 >= D+2 -> 交接 -> 逾期识别
  5. 手工微调（item/move）自动重算后道 NDT/试压/交接并触发超载红线预警
  6. 后道在制滞留预警（组对未焊 / 焊完未试压 / 放行未交接）
  7. 真实 HTTP E2E（登录 Cookie + overview/generate/items/move/publish/wip-stalls/export .xlsx）
"""
import io
import json
import os
import sqlite3
import sys
import tempfile
import threading
import urllib.request
from http.server import ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from server import app as app_mod
from server import auth as auth_mod
from server import project as project_mod
from server import project_demand as demand_mod
from server import schedule_config as sc_mod
from server import stage_planner as sp_mod


def _seed_test_db(conn):
    project_mod.init_project_db(conn)
    demand_mod.init_demand_db(conn)
    sc_mod.init_schedule_config_db(conn)
    sp_mod.ensure_schema(conn)

    # 需求计划安装日：P-01 紧迫（2026-06-05），P-02 宽松（2026-06-25）
    conn.execute(
        'INSERT INTO project_demand_plans(project_no, block_no, fab_pallet, install_req_date, updated_at) '
        'VALUES (?,?,?,?,?)',
        ('S416-1', 'B01', 'PAL-01', '2026-06-05', '2026-06-01'),
    )
    conn.execute(
        'INSERT INTO project_demand_plans(project_no, block_no, fab_pallet, install_req_date, updated_at) '
        'VALUES (?,?,?,?,?)',
        ('S416-1', 'B02', 'PAL-02', '2026-06-25', '2026-06-01'),
    )

    # 车间日历：2026-06-02 设为全局休息日（holiday），验证配料与组对跳过该日
    conn.execute(
        'INSERT INTO aps_sched_calendars(cal_date, scope, day_type, shift_hours, note, updated_at) '
        'VALUES (?,?,?,?,?,?)',
        ('2026-06-02', 'ALL', 'holiday', 0.0, '端午放假', '2026-06-01'),
    )

    # 管段样本
    spools = [
        # 1) 合格碳钢小管（DN50 -> 2寸径），已下料，属 PAL-01（紧迫交期，应触发逾期或紧张）
        ('S416-1', 'SP-CS-SM-01', 'PAL-01', 'B01', 'C.S', 50, 20, '集萃班组', '2026-05-20', '2026-05-25', '', '', '', '', ''),
        # 2) 合格碳钢大管（DN200 -> 8寸径），已下料，属 PAL-01（应分到 FIT-CS-LG）
        ('S416-1', 'SP-CS-LG-01', 'PAL-01', 'B01', 'C.S', 200, 150, '集萃班组', '2026-05-20', '2026-05-25', '', '', '', '', ''),
        # 3) 合格不锈钢管（DN100 -> 4寸径），已下料，属 PAL-02（应分到 FIT-SS-01 惠森班组）
        ('S416-1', 'SP-SS-01', 'PAL-02', 'B02', 'SS316L', 100, 60, '惠森班组', '2026-05-21', '2026-05-26', '', '', '', '', ''),
        # 4) 人工缺件标记（应被拦截，不进入计划）
        ('S416-1', 'SP-SHORT-01', 'PAL-02', 'B02', 'C.S', 80, 30, '集萃班组', '2026-05-20', '2026-05-25', '', '', '', '', ''),
        # 5) 未闭环异常（应被拦截，不进入计划）
        ('S416-1', 'SP-EXC-01', 'PAL-02', 'B02', 'C.S', 80, 30, '集萃班组', '2026-05-20', '2026-05-25', '', '', '', '', ''),
        # 6) 无开料日期（不满足双条件，应被拦截）
        ('S416-1', 'SP-NOOPEN-01', 'PAL-02', 'B02', 'C.S', 80, 30, '集萃班组', '', '', '', '', '', '', ''),
        # 7) 已组对滞留未焊（fit_date=2026-05-25，基准日 2026-06-01 -> 滞留 7 天）
        ('S416-1', 'SP-STALL-FIT', 'PAL-03', 'B03', 'C.S', 100, 40, '集萃班组', '2026-05-10', '2026-05-15', '2026-05-25', '', '', '', ''),
        # 8) 已焊完滞留未试压（weld_date=2026-05-26，基准日 2026-06-01 -> 滞留 6 天，且过 NDT 05-27 14:00）
        ('S416-1', 'SP-STALL-WELD', 'PAL-03', 'B03', 'SS304', 150, 70, '惠森班组', '2026-05-10', '2026-05-15', '2026-05-20', '2026-05-26', '', '', ''),
        # 9) 已放行滞留未交接（release_date=2026-05-28，基准日 2026-06-01 -> 滞留 4 天）
        ('S416-1', 'SP-STALL-REL', 'PAL-03', 'B03', 'C.S', 100, 45, '集萃班组', '2026-05-10', '2026-05-15', '2026-05-18', '2026-05-22', '2026-05-25', '2026-05-28', ''),
    ]
    for s in spools:
        conn.execute(
            'INSERT INTO project_spools('
            ' project_no, spool_no, fab_pallet, block_no, material, dn_mm, weight_kg, assigned_team,'
            ' open_date, cut_date, fit_date, weld_date, test_date, release_date, handover_date, is_active, is_excluded'
            ') VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,0)',
            s,
        )

    # 人工缺件标记
    conn.execute(
        "INSERT INTO aps_kitting_shortages(project_no, spool_no, fab_pallet, is_shortage, shortage_note, marked_at) "
        "VALUES ('S416-1', 'SP-SHORT-01', 'PAL-02', 1, '缺 DN80 法兰', '2026-06-01')"
    )
    # 未闭环异常
    conn.execute(
        "INSERT INTO exceptions(project, pipe_no, descr, status, done_date, updated_at) "
        "VALUES ('S416-1', 'SP-EXC-01', '图纸待澄清', '待处理', '', '2026-06-01')"
    )
    conn.commit()


def test_unit_solver_and_stalls():
    fd, db_path = tempfile.mkstemp(suffix='.db')
    os.close(fd)
    orig_db = app_mod.DB_PATH
    app_mod.DB_PATH = db_path
    try:
        app_mod.init_db()
        conn = app_mod.db()
        _seed_test_db(conn)

        # 1) 生成计划（起始日 2026-06-01，2026-06-02 为假期）
        ov = sp_mod.generate_stage_plan(conn, params={
            'project_no': 'S416-1',
            'start_date': '2026-06-01',
            'horizon_days': 14,
            'kitting_buffer_days': 1,
        }, username='tester')
        assert ov['ok'] is True
        run = ov['active_run']
        assert run is not None
        summ = run['summary']

        # 仅 3 根合格管段应进入计划；缺件/异常/无开料日期应全部被拦截
        assert summ['kitting_spools'] == 3, f"expected 3 kitting spools, got {summ}"
        assert summ['fitup_spools'] == 3, f"expected 3 fitup spools, got {summ}"
        assert summ['blocked_counts']['kitting_shortage'] == 1
        assert summ['blocked_counts']['open_exception'] == 1
        assert summ['blocked_counts']['no_open_date'] == 1

        # 2) 验证配料与组对均跳过 2026-06-02 假期，且工位/班组按材质与口径精准分流
        fit_res = sp_mod.list_plan_items(conn, run_id=run['id'], stage='fitup')
        fit_map = {it['spool_no']: it for it in fit_res['items']}
        assert set(fit_map.keys()) == {'SP-CS-SM-01', 'SP-CS-LG-01', 'SP-SS-01'}

        # 配料在 2026-06-01，buffer=1 工作日，跳过 2026-06-02 假期 -> 组对最早在 2026-06-03
        for sp_no, it in fit_map.items():
            assert it['plan_date'] == '2026-06-03', f"{sp_no} fit date should skip holiday 06-02 -> 06-03, got {it['plan_date']}"
            # 后道顺流推演验证：
            # 组对 06-03 -> 预计焊接 D = 06-04 -> NDT 次日 14:00 = 06-05 14:00 -> 试压 = 06-06 -> 交接 = 06-07
            assert it['est_weld_date'] == '2026-06-04', it
            assert it['est_ndt_ready_at'] == '2026-06-05 14:00', it
            assert it['est_test_date'] == '2026-06-06', it
            assert it['est_handover_date'] == '2026-06-07', it

        # 组对暂不分大小管：碳钢小管/大管统一归集萃班组，不锈钢归惠森班组
        assert fit_map['SP-CS-SM-01']['team_name'] == '集萃班组'
        assert fit_map['SP-CS-LG-01']['team_name'] == '集萃班组'
        assert fit_map['SP-CS-SM-01']['workcenter_code'] == fit_map['SP-CS-LG-01']['workcenter_code']
        assert fit_map['SP-SS-01']['team_name'] == '惠森班组'

        # PAL-01 安装需求日 2026-06-05 < 预计交接 2026-06-07 -> overdue
        assert fit_map['SP-CS-SM-01']['due_status'] == 'overdue'
        # PAL-02 安装需求日 2026-06-25 > 预计交接 2026-06-07 -> on_time
        assert fit_map['SP-SS-01']['due_status'] == 'on_time'

        # 3) 验证手工微调 item/move 自动重算 NDT 次日 14:00 并在挪到假期日时发出红线提醒
        mv = sp_mod.move_plan_item(conn, {
            'item_id': fit_map['SP-SS-01']['id'],
            'plan_date': '2026-06-02',  # 故意移到假期日
            'workcenter_code': fit_map['SP-SS-01']['workcenter_code'],
        })
        assert mv['ok'] is True
        assert '非工作日' in mv['warning'], f"expected holiday warning, got: {mv['warning']}"
        assert mv['item']['est_weld_date'] == '2026-06-03'
        assert mv['item']['est_ndt_ready_at'] == '2026-06-04 14:00'

        # 4) 验证后道滞留预警扫描
        stalls = sp_mod.scan_wip_stalls(conn, project_no='S416-1', ref_date_str='2026-06-01')
        assert stalls['summary']['fit_done_no_weld'] == 1
        assert stalls['summary']['weld_done_no_test'] == 1
        assert stalls['summary']['release_done_no_handover'] == 1
        assert stalls['summary']['total'] == 3
        weld_stall = [x for x in stalls['items'] if x['spool_no'] == 'SP-STALL-WELD'][0]
        assert '2026-05-27 14:00' in weld_stall['ndt_gate_note']

        # 5) 验证 Excel 导出（3 个工作表）
        xlsx_bytes, fname = sp_mod.export_plan_xlsx(conn, run_id=run['id'])
        assert fname.endswith('.xlsx') and len(xlsx_bytes) > 1000
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes))
        assert wb.sheetnames == ['配料波次日计划', '组对班组日计划与后道推演', '后道滞留预警']
        assert wb['配料波次日计划'].max_row == 4  # 1 header + 3 spools
        assert wb['组对班组日计划与后道推演'].max_row == 4
        assert wb['后道滞留预警'].max_row >= 1

        conn.close()
        print('[PASS] test_unit_solver_and_stalls')
    finally:
        app_mod.DB_PATH = orig_db
        if os.path.exists(db_path):
            os.remove(db_path)


def test_http_e2e():
    fd, db_path = tempfile.mkstemp(suffix='.db')
    os.close(fd)
    orig_db = app_mod.DB_PATH
    app_mod.DB_PATH = db_path
    try:
        app_mod.init_db()
        conn = app_mod.db()
        _seed_test_db(conn)
        conn.close()

        project_mod.install_routes(app_mod)
        demand_mod.install_routes(app_mod)
        sc_mod.install_routes(app_mod)
        sp_mod.install_routes(app_mod)

        srv = ThreadingHTTPServer(('127.0.0.1', 0), app_mod.Handler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        base = f'http://127.0.0.1:{port}'

        try:
            # 1) 真实管理员登录获取 Session Cookie
            login_req = urllib.request.Request(
                f'{base}/api/auth/login',
                data=json.dumps({'email': auth_mod.ADMIN_EMAIL, 'password': auth_mod.ADMIN_INIT_PWD}).encode('utf-8'),
                headers={'Content-Type': 'application/json', 'X-APS-Client': '1'},
                method='POST',
            )
            with urllib.request.urlopen(login_req) as resp:
                cookie = resp.headers.get('Set-Cookie', '').split(';')[0]
            assert cookie, 'expected session cookie from login'

            def _req(path, body=None, binary=False):
                headers = {'Cookie': cookie, 'X-APS-Client': '1'}
                data = None
                method = 'GET'
                if body is not None:
                    headers['Content-Type'] = 'application/json'
                    data = json.dumps(body).encode('utf-8')
                    method = 'POST'
                req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
                with urllib.request.urlopen(req) as r:
                    raw = r.read()
                    return raw if binary else json.loads(raw.decode('utf-8'))

            # 2) POST /api/stage-plan/generate
            gen = _req('/api/stage-plan/generate', {'project_no': 'S416-1', 'start_date': '2026-06-01', 'horizon_days': 10})
            assert gen['ok'] is True
            run_id = gen['active_run']['id']
            assert gen['active_run']['summary']['fitup_spools'] == 3

            # 3) GET /api/stage-plan/overview & items & wip-stalls
            ov = _req(f'/api/stage-plan/overview?run_id={run_id}')
            assert ov['ok'] is True and len(ov['load_matrix']['matrix']['fitup']) >= 2

            items = _req(f'/api/stage-plan/items?run_id={run_id}&stage=fitup')
            assert items['total'] == 3

            stalls = _req('/api/stage-plan/wip-stalls?project_no=S416-1&ref_date=2026-06-01')
            assert stalls['summary']['total'] == 3

            # 4) POST /api/stage-plan/publish
            pub = _req('/api/stage-plan/publish', {'run_id': run_id})
            assert pub['ok'] is True and pub['status'] == 'published'

            # 5) GET /api/stage-plan/export
            raw_xlsx = _req(f'/api/stage-plan/export?run_id={run_id}', binary=True)
            assert raw_xlsx[:2] == b'PK', 'expected valid xlsx zip header'
            # 6) 组对配置 CRUD (管工项目分配 / 加班计划 / 定额导入设置)
            fa = _req('/api/schedule/fitup-allocation', {
                'project_no': 'S416-1',
                'team_name': '集萃班组',
                'workshop': '碳钢车间',
                'material_scope': 'C.S',
                'fitter_count': 8,
                'daily_hours': 8.0,
                'quota_per_person_day': 25.0,
                'quota_unit': '寸径/人·天',
            })
            assert fa['ok'] is True and fa['allocation']['project_no'] == 'S416-1'
            fa_id = fa['allocation']['id']

            ot = _req('/api/schedule/fitup-overtime', {
                'plan_date': '2026-06-03',
                'project_no': 'S416-1',
                'team_name': '集萃班组',
                'extra_fitters': 2,
                'overtime_hours': 2.0,
                'note': '抢节点加班',
            })
            assert ot['ok'] is True and ot['overtime']['extra_fitters'] == 2
            ot_id = ot['overtime']['id']

            fq = _req('/api/schedule/fitup-quota-config', {
                'quota_mode': 'labor_hour',
                'sheet_name': '组对定额表',
                'header_row': 2,
                'default_inch_per_hour': 3.5,
                'col_mapping': {'dn_col': '公称通径', 'quota_val_col': '定额工时'},
                'status_note': '测试表头映射',
            })
            assert fq['ok'] is True and fq['fitup_quota_config']['col_mapping']['dn_col'] == '公称通径'

            cfg = _req('/api/schedule/config')
            assert any(a['id'] == fa_id for a in cfg['fitup_allocations'])
            assert any(o['id'] == ot_id for o in cfg['fitup_overtime'])

            assert _req('/api/schedule/fitup-overtime/delete', {'id': ot_id})['ok'] is True
            assert _req('/api/schedule/fitup-allocation/delete', {'id': fa_id})['ok'] is True
            print('[PASS] test_http_e2e')
        finally:
            srv.shutdown()
            srv.server_close()
    finally:
        app_mod.DB_PATH = orig_db
        if os.path.exists(db_path):
            os.remove(db_path)




def test_kitting_first_principles_carriers_and_labor():
    """验证配料第一性原理：可定义口径分级 + 大管不进铁托盘 + 技术托盘按载具红线拆包 + 工时当量核算。"""
    fd, db_path = tempfile.mkstemp(suffix='.db')
    os.close(fd)
    orig_db = app_mod.DB_PATH
    app_mod.DB_PATH = db_path
    try:
        app_mod.init_db()
        conn = app_mod.db()
        project_mod.init_project_db(conn)
        demand_mod.init_demand_db(conn)
        sc_mod.init_schedule_config_db(conn)
        sp_mod.ensure_schema(conn)

        # 自定义口径分级：小管 <= 65，中管 <= 150，大管 > 150；工时定额：小5分 / 中10分 / 大30分 + 单载具固定10分
        ok, err, kcfg = sc_mod.update_kitting_config(conn, {
            'small_max_dn': 65,
            'medium_max_dn': 150,
            'small_min_per_spool': 5.0,
            'medium_min_per_spool': 10.0,
            'large_min_per_spool': 30.0,
            'carrier_setup_min': 10.0,
            'default_shift_hours': 8.0,
            'split_by_dn_band': 1,
        }, 'tester')
        assert ok is True, err
        assert kcfg['small_max_dn'] == 65 and kcfg['medium_max_dn'] == 150

        # 强约束验证：就算前端误传大管 carrier_type='steel_pallet'，后端强制纠正为 'ground_slot'
        ok, err, car_lg = sc_mod.upsert_kitting_carrier(conn, {
            'code': 'CAR-CS-LG',
            'name': '碳钢大管地面托位(不进铁托盘)',
            'dn_band': 'large',
            'carrier_type': 'steel_pallet',
            'material_scope': 'C.S',
            'max_spools': 2,
            'max_weight_kg': 4000,
            'max_inch_dia': 80,
            'total_pool_qty': 10,
            'buffer_slot_cap': 8,
        }, 'tester')
        assert ok is True and car_lg['carrier_type'] == 'ground_slot', car_lg

        # 将碳钢小管铁托盘上限设为 2 根，验证同一个技术托盘 PAL-BIG 里的 3 根小管自动拆成 2 个实体铁托盘
        ok, err, _ = sc_mod.upsert_kitting_carrier(conn, {
            'code': 'CAR-CS-SM',
            'name': '碳钢小管实体铁托盘',
            'dn_band': 'small',
            'carrier_type': 'steel_pallet',
            'material_scope': 'C.S',
            'max_spools': 2,
            'max_weight_kg': 1200,
            'max_inch_dia': 50,
            'total_pool_qty': 30,
            'buffer_slot_cap': 20,
        }, 'tester')
        assert ok is True, err

        # 同一个技术托盘 PAL-BIG 包含：3 根小管(DN50) + 1 根大管(DN300)
        spools = [
            ('S416-1', 'BIG-SM-1', 'PAL-BIG', 'B01', 'C.S', 50, 20, '集萃班组', '2026-05-20', '2026-05-25'),
            ('S416-1', 'BIG-SM-2', 'PAL-BIG', 'B01', 'C.S', 50, 20, '集萃班组', '2026-05-20', '2026-05-25'),
            ('S416-1', 'BIG-SM-3', 'PAL-BIG', 'B01', 'C.S', 50, 20, '集萃班组', '2026-05-20', '2026-05-25'),
            ('S416-1', 'BIG-LG-1', 'PAL-BIG', 'B01', 'C.S', 300, 650, '集萃班组', '2026-05-20', '2026-05-25'),
        ]
        for s in spools:
            conn.execute(
                'INSERT INTO project_spools('
                ' project_no, spool_no, fab_pallet, block_no, material, dn_mm, weight_kg, assigned_team,'
                ' open_date, cut_date, is_active, is_excluded'
                ') VALUES (?,?,?,?,?,?,?,?,?,?,1,0)',
                s,
            )
        conn.commit()

        ov = sp_mod.generate_stage_plan(conn, params={'project_no': 'S416-1', 'start_date': '2026-06-01'}, username='tester')
        summ = ov['active_run']['summary']
        # 1 个技术托盘 -> 自动拆为 3 个物理载具（2 个小管实体铁托盘 + 1 个大管地面托位）
        assert summ['kitting_tech_pallets'] == 1, summ
        assert summ['kitting_carriers'] == 3, summ
        assert summ['kitting_large_ground_slots'] == 1, summ

        # 总标准工时守恒校验：
        # 3 个载具准备 = 3 * 10 = 30 分；3 根小管 = 3 * 5 = 15 分；1 根大管 = 30 分；合计 75 分 = 1.25 小时
        assert summ['kitting_total_hours'] == 1.25, f"expected 1.25h, got {summ}"

        kit_items = sp_mod.list_plan_items(conn, run_id=ov['active_run']['id'], stage='kitting')['items']
        by_sp = {it['spool_no']: it for it in kit_items}
        assert by_sp['BIG-LG-1']['dn_band'] == 'large'
        assert by_sp['BIG-LG-1']['carrier_type'] == 'ground_slot'
        assert '地面位' in by_sp['BIG-LG-1']['pack_label']
        assert by_sp['BIG-SM-1']['dn_band'] == 'small'
        assert by_sp['BIG-SM-1']['carrier_type'] == 'steel_pallet'
        # 热力图配料单位应为 小时/天
        kit_hm = ov['load_matrix']['matrix']['kitting']
        assert kit_hm and kit_hm[0]['cap_unit'] == '小时/天', kit_hm[0]

        conn.close()
        print('[PASS] test_kitting_first_principles_carriers_and_labor')
    finally:
        app_mod.DB_PATH = orig_db
        if os.path.exists(db_path):
            os.remove(db_path)


def test_fitup_pull_kitting_allocations_and_overtime():
    """验证「组对拉动配料(Pull)」+ 管工项目分配(不分大小管) + 加班计划扩容。"""
    fd, db_path = tempfile.mkstemp(suffix='.db')
    os.close(fd)
    orig_db = app_mod.DB_PATH
    app_mod.DB_PATH = db_path
    try:
        app_mod.init_db()
        conn = app_mod.db()
        project_mod.init_project_db(conn)
        demand_mod.init_demand_db(conn)
        sc_mod.init_schedule_config_db(conn)
        sp_mod.ensure_schema(conn)

        # 配料提前期窗口设为 [1, 2] 天
        sc_mod.update_kitting_config(conn, {'min_lead_days': 1, 'max_lead_days': 2}, 'tester')

        # 为 S416-1 配置专属管工分配：2 名管工 × 10 寸径/人·天 = 20 寸径/天（不分大小管）
        ok, err, _ = sc_mod.upsert_fitup_allocation(conn, {
            'project_no': 'S416-1',
            'team_name': 'S416专属管工组',
            'workshop': '碳钢车间',
            'material_scope': 'C.S',
            'fitter_count': 2,
            'daily_hours': 8.0,
            'quota_per_person_day': 10.0,
            'quota_unit': '寸径/人·天',
        }, 'tester')
        assert ok is True, err

        # 在 2026-06-02 安排加班：+2 名管工，+2h 加班 => (2+2)*10*(10/8) = 50 寸径/天
        ok, err, _ = sc_mod.upsert_fitup_overtime(conn, {
            'plan_date': '2026-06-02',
            'project_no': 'S416-1',
            'team_name': 'S416专属管工组',
            'extra_fitters': 2,
            'overtime_hours': 2.0,
            'note': '抢节点',
        }, 'tester')
        assert ok is True, err

        # 插入 6 根碳钢管段（含小管 DN50 和大管 DN500，每根 DN500=20寸径，填满多天以触发拉动窗口）
        # 2026-06-01 是 start_date，min_lead=1 => earliest_fit_d = 2026-06-02
        # 2026-06-02 有加班（50寸径）可吃下 2 根 DN500 (40寸径) + 1 根 DN50 (2寸径) = 42寸径
        # 2026-06-03 (20寸径) 吃 1 根 DN500
        # 2026-06-04 (20寸径) 吃 1 根 DN500
        # 2026-06-05 (20寸径) 吃 1 根 DN500 => 这根在 06-05 组对的管段，配料应被拉动到 06-04 (06-05 - 1天)，绝不是 06-01！
        rows = [
            ('S416-1', 'PL-1', 'PAL-P1', 'B01', 'C.S', 500, 900, '', '2026-05-20', '2026-05-25'),
            ('S416-1', 'PL-2', 'PAL-P2', 'B01', 'C.S', 500, 900, '', '2026-05-20', '2026-05-25'),
            ('S416-1', 'PL-3', 'PAL-P3', 'B01', 'C.S', 500, 900, '', '2026-05-20', '2026-05-25'),
            ('S416-1', 'PL-4', 'PAL-P4', 'B01', 'C.S', 500, 900, '', '2026-05-20', '2026-05-25'),
            ('S416-1', 'PL-5', 'PAL-P5', 'B01', 'C.S', 500, 900, '', '2026-05-20', '2026-05-25'),
            ('S416-1', 'PS-1', 'PAL-S1', 'B01', 'C.S', 50, 20, '', '2026-05-20', '2026-05-25'),
        ]
        for s in rows:
            conn.execute(
                'INSERT INTO project_spools('
                ' project_no, spool_no, fab_pallet, block_no, material, dn_mm, weight_kg, assigned_team,'
                ' open_date, cut_date, is_active, is_excluded'
                ') VALUES (?,?,?,?,?,?,?,?,?,?,1,0)',
                s,
            )
        conn.commit()

        ov = sp_mod.generate_stage_plan(conn, params={'project_no': 'S416-1', 'start_date': '2026-06-01'}, username='tester')
        assert ov['active_run']['summary']['plan_mode'] == 'pull_from_fitup'

        run_id = ov['active_run']['id']
        fit_items = sp_mod.list_plan_items(conn, run_id=run_id, stage='fitup')['items']
        kit_items = sp_mod.list_plan_items(conn, run_id=run_id, stage='kitting')['items']

        # 1) 不分大小管：小管 PS-1 和大管 PL-1 都应分配到 S416 专属管工组
        assert all(it['team_name'] == 'S416专属管工组' for it in fit_items), fit_items

        # 2) 加班扩容生效：2026-06-02 在热力图上 cap=50.0 且 has_overtime=True，当日排下 42 寸径（3 根）
        fit_hm = [r for r in ov['load_matrix']['matrix']['fitup'] if r['team_name'] == 'S416专属管工组'][0]
        c02 = [c for c in fit_hm['cells'] if c['date'] == '2026-06-02'][0]
        assert c02['has_overtime'] is True and c02['cap'] == 50.0, c02
        assert c02['spools'] == 3, c02

        # 3) 组对拉动配料验证：最晚组对的管段（2026-06-05），其配料日应在 [06-03, 06-04] 拉动窗口内（而非 06-01）
        fit_by_sp = {it['spool_no']: it['plan_date'] for it in fit_items}
        kit_by_sp = {it['spool_no']: it['plan_date'] for it in kit_items}
        late_sp = max(fit_by_sp.keys(), key=lambda k: fit_by_sp[k])
        assert fit_by_sp[late_sp] == '2026-06-05', fit_by_sp
        assert kit_by_sp[late_sp] in ('2026-06-03', '2026-06-04'), (
            f"Pull failed: {late_sp} fit={fit_by_sp[late_sp]}, kit={kit_by_sp[late_sp]}"
        )
        assert kit_by_sp[late_sp] < fit_by_sp[late_sp]

        conn.close()
        print('[PASS] test_fitup_pull_kitting_allocations_and_overtime')
    finally:
        app_mod.DB_PATH = orig_db
        if os.path.exists(db_path):
            os.remove(db_path)


if __name__ == '__main__':
    test_unit_solver_and_stalls()
    test_kitting_first_principles_carriers_and_labor()
    test_fitup_pull_kitting_allocations_and_overtime()
    test_http_e2e()
    print('ALL STAGE PLANNER TESTS PASSED')
