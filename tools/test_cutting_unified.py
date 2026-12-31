# -*- coding: utf-8 -*-
"""统一「下料作业」架构（项目需求优先级 SSOT + 3 级内表面处理分级 + 套料排程一键闭环）回归测试。"""
import io
import json
import os
import sqlite3
import sys
import tempfile
import threading
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import openpyxl
from engine import remnant_nesting as rn
from server import app as app_mod
from server import auth as auth_mod
import http.client
from server import nesting_studio as ns
from server import schedule_config as sc
from server import stage_planner as sp


def test_surface_classifier():
    c = sqlite3.connect(':memory:')
    sc.init_schedule_config_db(c)
    rules = sc.get_surface_priority_rules(c)

    # T1: 涂塑/FBE/熔结环氧（关键回归：熔结环氧必须优先命中 T1，不可误判为 T2 内环氧）
    for txt in ('内涂塑', 'FBE', '熔结环氧粉末', '3PE防腐', '衬胶', '衬塑'):
        assert sc.classify_surface_tier(txt, rules)[0] == 1, f'{txt} should be T1'

    # T2: 内环氧/镀锌/酸洗大类（酸洗磷化、酸洗涂油、酸洗钝化）
    for txt in ('内环氧', '环氧漆', '热镀锌', 'HDG', '镀锌', '酸洗', '酸洗磷化', '酸洗涂油', '酸洗钝化'):
        assert sc.classify_surface_tier(txt, rules)[0] == 2, f'{txt} should be T2'

    # T3: 无表面处理/常规
    for txt in ('', None, '无', '喷砂底漆', '常规'):
        assert sc.classify_surface_tier(txt, rules)[0] == 3, f'{txt} should be T3'

    # 持久化保存与读取
    saved = sc.save_surface_priority_rules(c, {
        'tier1_keywords': '涂塑, FBE, 熔结环氧',
        'tier2_keywords': '内环氧, 镀锌, 酸洗磷化, 酸洗涂油',
        'allow_cross_tier_mix': True,
        'due_window_days': 5,
    }, 'tester')
    assert bool(saved['allow_cross_tier_mix']) is True
    assert saved['due_window_days'] == 5
    reloaded = sc.get_surface_priority_rules(c)
    assert bool(reloaded['allow_cross_tier_mix']) is True
    assert '熔结环氧' in reloaded['tier1_keywords']
    c.close()
    print('[PASS] test_surface_classifier')


def test_nesting_tier_isolation_and_inheritance():
    segs = [
        {'id': 'E201-T3-01', 'len_mm': 2000, 'd': 6.0, 'mat': 'ASTM A106B', 'tray': 'E201', 'raw_tray': 'E201',
         'sched_tray': 'E201::T3', 'h': 'BE-BE', 'surface_tier': 3, 'install_req_date': '2026-06-10'},
        {'id': 'E201-T1-01', 'len_mm': 2000, 'd': 6.0, 'mat': 'ASTM A106B', 'tray': 'E201', 'raw_tray': 'E201',
         'sched_tray': 'E201::T1', 'h': 'BE-BE', 'surface_tier': 1, 'install_req_date': '2026-06-10'},
        {'id': 'E201-T2-01', 'len_mm': 2000, 'd': 6.0, 'mat': 'ASTM A106B', 'tray': 'E201', 'raw_tray': 'E201',
         'sched_tray': 'E201::T2', 'h': 'BE-BE', 'surface_tier': 2, 'install_req_date': '2026-06-10'},
    ]
    # 1) 默认禁止跨档混套：T1/T2/T3 各自独立母管，且输出按 T1 -> T2 -> T3 排序
    res_iso = rn.optimize_batch(segs, fallback_lengths_mm=[6000], allow_cross_tier_mix=False)
    assert res_iso['ok'] is True
    bins = [b for g in res_iso['groups'] for b in g['bins']]
    assert len(bins) == 3, f'expected 3 isolated bins, got {len(bins)}'
    tiers = [b['surface_tier'] for b in bins]
    assert tiers == [1, 2, 3], f'expected bin tiers [1, 2, 3], got {tiers}'

    # 2) 允许跨档混套：3 段可合套在 1 根 6000mm(实际 2000*3 + 切缝 > 6000 用 12000mm)，母管继承最高优先级 T1
    res_mix = rn.optimize_batch(segs, fallback_lengths_mm=[12000], allow_cross_tier_mix=True)
    assert res_mix['ok'] is True
    bins_mix = [b for g in res_mix['groups'] for b in g['bins']]
    assert len(bins_mix) == 1
    assert bins_mix[0]['surface_tier'] == 1
    print('[PASS] test_nesting_tier_isolation_and_inheritance')


def test_stage_planner_surface_sorting():
    # 同交期下，下游组对排序必须满足 T1 < T2 < T3
    items = [
        {'spool_no': 'SP-T3', 'install_req_date': '2026-06-10', 'surface_tier': 3, 'inch_dia': 20.0},
        {'spool_no': 'SP-T2', 'install_req_date': '2026-06-10', 'surface_tier': 2, 'inch_dia': 10.0},
        {'spool_no': 'SP-T1', 'install_req_date': '2026-06-10', 'surface_tier': 1, 'inch_dia': 5.0},
        {'spool_no': 'SP-EARLY', 'install_req_date': '2026-06-05', 'surface_tier': 3, 'inch_dia': 4.0},
    ]
    items.sort(key=sp._fit_sort_key)
    got = [x['spool_no'] for x in items]
    assert got == ['SP-EARLY', 'SP-T1', 'SP-T2', 'SP-T3'], f'unexpected fit sort order: {got}'
    print('[PASS] test_stage_planner_surface_sorting')


def _http_req(base, path, body=None, headers=None):
    hdrs = {'X-APS-Client': '1'}
    if headers:
        hdrs.update(headers)
    data = None
    if body is not None:
        data = json.dumps(body).encode('utf-8')
        hdrs['Content-Type'] = 'application/json'
    req = urllib.request.Request(base + path, data=data, headers=hdrs, method='POST' if body is not None else 'GET')
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode('utf-8'))


def test_http_e2e_solve_and_schedule():
    tmp_dir = tempfile.mkdtemp(prefix='aps_unified_cut_')
    orig_storage = app_mod.STORAGE
    orig_db = app_mod.DB_PATH
    app_mod.STORAGE = tmp_dir
    app_mod.DB_PATH = os.path.join(tmp_dir, 'aps.db')
    try:
        ns.install_routes(app_mod)
        app_mod.init_db()
        # 写入测试项目台账(project_spools)与项目需求计划(project_demand_plans)
        c = app_mod.db()
        c.execute('''CREATE TABLE IF NOT EXISTS project_spools (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_no TEXT, spool_no TEXT, fab_pallet TEXT, block_no TEXT,
            in_surface TEXT, is_active INTEGER DEFAULT 1, is_excluded INTEGER DEFAULT 0
        )''')
        c.execute('''CREATE TABLE IF NOT EXISTS project_demand_plans (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_no TEXT, fab_pallet TEXT, block_no TEXT,
            install_req_date TEXT, cut_start TEXT
        )''')
        c.executemany(
            'INSERT INTO project_spools(project_no, spool_no, fab_pallet, block_no, in_surface) VALUES (?,?,?,?,?)',
            [
                ('P-TEST', 'E201-SP01', 'E201', 'B01', '熔结环氧(FBE)'),
                ('P-TEST', 'E201-SP02', 'E201', 'B01', '酸洗磷化'),
                ('P-TEST', 'E201-SP03', 'E201', 'B01', ''),
                ('P-TEST', 'E202-SP01', 'E202', 'B02', '内涂塑'),
            ],
        )
        c.executemany(
            'INSERT INTO project_demand_plans(project_no, fab_pallet, block_no, install_req_date, cut_start) VALUES (?,?,?,?,?)',
            [
                ('P-TEST', 'E201', 'B01', '2026-06-10', '2026-06-01'),
                ('P-TEST', 'E202', 'B02', '2026-06-05', '2026-05-28'),
            ],
        )
        c.commit()
        c.close()

        srv = app_mod.ThreadingHTTPServer(('127.0.0.1', 0), app_mod.Handler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        base = f'http://127.0.0.1:{port}'
        try:
            # 登录获取管理员会话 Cookie
            cl = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
            cl.request(
                'POST', '/api/auth/login',
                body=json.dumps({'email': auth_mod.ADMIN_EMAIL, 'password': auth_mod.ADMIN_INIT_PWD}).encode('utf-8'),
                headers={'Content-Type': 'application/json', 'X-APS-Client': '1'},
            )
            rl = cl.getresponse()
            rl.read()
            cookie_kv = (rl.getheader('Set-Cookie') or '').split(';', 1)[0]
            cl.close()
            assert cookie_kv, f'login failed: {rl.status}'
            auth_hdr = {'Cookie': cookie_kv}

            # 1) 项目列表接口
            code, res = _http_req(base, '/api/nesting/projects', headers=auth_hdr)
            assert code == 200 and res['ok'], (code, res)
            assert any(p['project_no'] == 'P-TEST' for p in res['projects'])

            # 2) 创建套料任务（绑定项目 P-TEST）
            code, jr = _http_req(base, '/api/nesting/jobs/create', {
                'name': '统一排产测试任务', 'project_no': 'P-TEST', 'batch': 'B-UNIFIED-01',
            }, headers=auth_hdr)
            assert code == 200 and jr['ok']
            jid = jr['id']

            # 3) 导入 1、下料段模板格式 Excel（含匹配段 + 1 条未匹配台账且缺交期的 E999 段）
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = '1、下料段'
            ws.append(['材料编码', '材料描述', '管段号', '下料段号', '坡口形式', '长度'])
            ws.append(['M01', 'ASTM A106B NPS 6', 'E201-SP01', 'E201-SP01-P1', 'BE-BE', 2200])
            ws.append(['M01', 'ASTM A106B NPS 6', 'E201-SP02', 'E201-SP02-P1', 'BE-PE', 2100])
            ws.append(['M01', 'ASTM A106B NPS 6', 'E201-SP03', 'E201-SP03-P1', 'PE-PE', 1900])
            ws.append(['M01', 'ASTM A106B NPS 6', 'E202-SP01', 'E202-SP01-P1', 'BE-BE', 2300])
            ws.append(['M01', 'ASTM A106B NPS 6', 'E999-UNM', 'E999-UNM-P1', 'PE-PE', 1800])
            buf = io.BytesIO()
            wb.save(buf)
            import base64
            code, imp_r = _http_req(base, '/api/nesting/segments/import', {
                'job_id': jid,
                'replace': '1',
                'filename': '1、下料段模板.xlsx',
                'content_b64': base64.b64encode(buf.getvalue()).decode('ascii'),
            }, headers=auth_hdr)
            assert code == 200 and imp_r['ok'] and imp_r['imported'] == 5
            enr = imp_r['enrichment']
            assert enr['matched_count'] == 4, enr
            assert enr['unmatched_count'] == 1, enr
            assert enr['unmatched_segments'][0]['drawing_no'] == 'E999-UNM-P1'
            assert 'E999' in enr['missing_demand_trays']
            assert enr['tier_counts'] == {'T1': 2, 'T2': 1, 'T3': 2}, enr['tier_counts']

            # 4) 零手工上传套料清单/托盘需求计划，直接一键套料并运行四阶段排程！
            code, ss = _http_req(base, '/api/nesting/solve-and-schedule', {
                'job_id': jid,
                'batch': 'B-UNIFIED-01',
                'project_no': 'P-TEST',
                'fallback_lengths': '6000',
            }, headers=auth_hdr)
            assert code == 200 and ss['ok'], f'solve-and-schedule failed ({code}): {ss}'
            stages_done = [s['stage'] for s in ss['stages']]
            assert stages_done == ['column-prep', 'din-calc', 'aps-schedule', 'worker-sheet'], stages_done
            assert all(s['code'] == 200 for s in ss['stages'])

            # 5) 核验 aps_result.json 中复合托盘权重顺序：
            #    E202::T1 (06-05) > E201::T1 (06-10) > E201::T2 (06-10) > E201::T3 (06-10) > E999::T3 (2099-12-31)
            aps_json_path = os.path.join(tmp_dir, 'work', 'B-UNIFIED-01', 'aps_result.json')
            assert os.path.isfile(aps_json_path)
            with open(aps_json_path, 'r', encoding='utf-8') as f:
                aps_res = json.load(f)
            weights = aps_res['tray_weights']
            assert weights['E202::T1'] > weights['E201::T1'] > weights['E201::T2'] > weights['E201::T3'] > weights['E999::T3'], weights
            print('[PASS] test_http_e2e_solve_and_schedule (weights=%s)' % weights)
        finally:
            srv.shutdown()
            srv.server_close()
    finally:
        app_mod.STORAGE = orig_storage
        app_mod.DB_PATH = orig_db


if __name__ == '__main__':
    test_surface_classifier()
    test_nesting_tier_isolation_and_inheritance()
    test_stage_planner_surface_sorting()
    test_http_e2e_solve_and_schedule()
    print('ALL UNIFIED CUTTING TESTS PASSED!')
