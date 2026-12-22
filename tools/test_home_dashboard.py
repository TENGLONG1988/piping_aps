# -*- coding: utf-8 -*-
"""三层级首页看板（/api/home/overview）全链路自动化回归测试。

验证：
1. 空库安全：零除保护、字段结构完整；
2. 经营驾驶舱（高层）：本周达成率、海工(DI)/商船(t)双指标健康度卡片及风险排序、14天趋势、跨部门超期阻塞；
3. 车间作战室（中层）：4项预警计数、全部项目单指标矩阵 vs 单项目方案A双指标矩阵、周计划漏项、下料设备进度；
4. 我的工作台（基层）：角色默认视角推导、漏项「+ 补入今日」实时闭环、待办批量完工后首页数据同步刷新。
"""
import json
import os
import shutil
import sys
import tempfile
import threading
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar
from http.server import ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from server import app as srv_app
from server import auth as auth_mod
from server import exc as exc_mod
from server import plan as plan_mod


def _req(opener, base, path, body=None):
    headers = {'X-APS-Client': '1'}
    data = None
    if body is not None:
        data = json.dumps(body).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(base + path, data=data, headers=headers, method='POST' if body is not None else 'GET')
    with opener.open(req, timeout=10) as resp:
        return resp.status, json.loads(resp.read().decode('utf-8'))


def main():
    tmp = tempfile.mkdtemp(prefix='aps_home_test_')
    orig_storage = srv_app.STORAGE
    orig_db = srv_app.DB_PATH
    os.environ['APS_ACCESS_LOG'] = 'off'
    httpd = None
    try:
        srv_app.STORAGE = tmp
        srv_app.DB_PATH = os.path.join(tmp, 'aps.db')
        srv_app.init_db()

        httpd = ThreadingHTTPServer(('127.0.0.1', 0), srv_app.Handler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = 'http://127.0.0.1:%d' % port

        cj = CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

        # 1. 空库（未登录游客）访问 /api/home/overview
        st, d0 = _req(opener, base, '/api/home/overview?ref_date=2026-12-16')
        assert st == 200 and d0['ok'], d0
        assert d0['meta']['cycle_start'] == '2026-12-11'
        assert d0['meta']['cycle_end'] == '2026-12-17'
        assert d0['meta']['default_tier'] == 'exec'
        assert len(d0['exec']['trend_14d']) == 14
        print('PASS 1. 空库安全与周周期锚定')

        # 2. 管理员登录
        st, lg = _req(opener, base, '/api/auth/login', {
            'email': auth_mod.ADMIN_EMAIL,
            'password': auth_mod.ADMIN_INIT_PWD,
        })
        assert st == 200 and lg.get('ok'), lg

        # 3. 写入海工/商船项目规则、周计划、日计划、异常与下料明细
        c = srv_app.db()
        try:
            exc_mod.set_project_rules(c, [
                {'project_no': 'F502HULL', 'project_type': '海工'},
                {'project_no': 'S416-1', 'project_type': '商船'},
            ])
            plan_mod.import_weekly_items(c, [
                {
                    'project_no': 'F502HULL', 'pipe_no': 'F502-SP-001', 'prefab_inch': 40.0,
                    'weight_kg': 200.0, 'task_item': '焊前-焊后', 'owner': '王云龙', 'plan_date': '2026-12-15',
                },
                {
                    'project_no': 'F502HULL', 'pipe_no': 'F502-SP-002', 'prefab_inch': 60.0,
                    'weight_kg': 300.0, 'task_item': '焊前-焊后', 'owner': '王云龙', 'plan_date': '2026-12-16',
                },
                {
                    'project_no': 'S416-1', 'pipe_no': 'S416-SP-001', 'prefab_inch': 20.0,
                    'weight_kg': 1500.0, 'task_item': '下料-组对', 'owner': '示例主管A', 'plan_date': '2026-12-15',
                },
                {
                    'project_no': 'S416-1', 'pipe_no': 'S416-SP-002', 'prefab_inch': 25.0,
                    'weight_kg': 2500.0, 'task_item': '下料-组对', 'owner': '示例主管A', 'plan_date': '2026-12-16',
                },
            ], who='测试导入')
            # 日计划：F502 两条都分解且全完（100%受控）；S416 只分解 1 条且未完（0%高风险 + 1条漏分解）
            r1, e1, _ = plan_mod.create_item(c, {
                '项目号': 'F502HULL', '管段号': 'F502-SP-001', '计划完成日期': '2026-12-15',
                '实际完成日期': '2026-12-15', '主管': '王云龙',
            }, who='admin')
            assert r1 and not e1, e1
            r2, e2, _ = plan_mod.create_item(c, {
                '项目号': 'F502HULL', '管段号': 'F502-SP-002', '计划完成日期': '2026-12-16',
                '实际完成日期': '2026-12-16', '主管': '王云龙',
            }, who='admin')
            assert r2 and not e2, e2
            p_s416, e3, _ = plan_mod.create_item(c, {
                '项目号': 'S416-1', '管段号': 'S416-SP-001', '计划完成日期': '2026-12-15',
                '实际完成日期': '', '主管': '示例主管A',
            }, who='admin')
            assert p_s416 and not e3, e3
            # 异常：S416-1 有 1 条超期材料缺料异常
            exc_mod.insert_row(c, {
                '项目': 'S416-1', '提出日期': '2026-12-10', '提出人': '示例主管A',
                '管段号': 'S416-SP-001', '异常大类': '材料缺料', '异常小类': '弯头缺料',
                '异常描述': 'DN200 弯头未到货', '解决人': '示例主管A', '要求完成日期': '2026-12-13',
            }, sync_plan=False)
            # 下料排程明细与 1 条报工
            c.execute(
                'INSERT INTO detail_rows(batch,device,raw_no,cut_no,drawing,seg_len,endpoint,orient,plan_start,plan_end) '
                'VALUES(?,?,?,?,?,?,?,?,?,?)',
                ('F502-J001', '数控等离子-1#', 'RAW-01', 1, 'DWG-1', 1200, 'P-P', '0', '2026-12-16 08:00', '2026-12-16 08:15'),
            )
            c.execute(
                'INSERT INTO detail_rows(batch,device,raw_no,cut_no,drawing,seg_len,endpoint,orient,plan_start,plan_end) '
                'VALUES(?,?,?,?,?,?,?,?,?,?)',
                ('F502-J001', '数控等离子-1#', 'RAW-01', 2, 'DWG-1', 1500, 'P-P', '0', '2026-12-16 08:15', '2026-12-16 08:30'),
            )
            c.execute(
                'INSERT INTO reports(batch,rkey,actual_start,actual_end,sign,exception,operator,created_at) '
                'VALUES(?,?,?,?,?,?,?,?)',
                ('F502-J001', '数控等离子-1#|RAW-01|1', '2026-12-16 08:00', '2026-12-16 08:14', '张伟', '', '张伟', '2026-12-16 08:14:00'),
            )
            c.commit()
        finally:
            c.close()

        # 4. 校验高层经营驾驶舱 + 中层全项目矩阵
        st, d1 = _req(opener, base, '/api/home/overview?ref_date=2026-12-16&who=' + urllib.parse.quote('示例主管A'))
        assert st == 200 and d1['ok'], d1
        kpi = d1['exec']['kpi']
        assert kpi['week_plan_total'] == 3 and kpi['week_plan_done'] == 2, kpi
        assert kpi['overdue_exc_total'] == 1, kpi
        assert kpi['cutting_total_cuts'] == 2 and kpi['cutting_done_cuts'] == 1, kpi

        ph = d1['exec']['project_health']
        assert len(ph) == 2
        # S416-1 高风险排第一，F502HULL 受控排第二
        assert ph[0]['project_no'] == 'S416-1' and ph[0]['risk_level'] == 'red' and ph[0]['unit'] == 't', ph[0]
        assert ph[0]['eng_total'] == 1.5 and ph[0]['eng_done'] == 0.0, ph[0]
        assert ph[1]['project_no'] == 'F502HULL' and ph[1]['risk_level'] == 'green' and ph[1]['unit'] == 'DI', ph[1]
        assert ph[1]['eng_total'] == 100.0 and ph[1]['eng_done'] == 100.0 and ph[1]['eng_rate'] == 100.0, ph[1]
        assert d1['exec']['overdue_blockers'][0]['cat1'] == '材料缺料'
        assert d1['mid']['alerts']['weekly_missing'] == 1
        assert d1['mid']['alerts']['cutting_unreported'] == 1
        print('PASS 2. 高层经营驾驶舱双指标(DI/t)与风险排序准确')

        # 5. 校验中层单项目穿透（商船 S416-1 与 海工 F502HULL）
        st, dm = _req(opener, base, '/api/home/overview?ref_date=2026-12-16&project=F502HULL')
        assert st == 200 and dm['mid']['matrix']['selected_project'] == 'F502HULL'
        assert dm['mid']['matrix']['unit'] == 'DI'
        cell_15 = dm['mid']['matrix']['cells']['王云龙']['2026-12-15']
        assert cell_15['qty_done'] == 1 and cell_15['eng_done'] == 40.0 and cell_15['eng_rate'] == 100.0, cell_15
        print('PASS 3. 中层单项目穿透方案 A 双指标矩阵准确')

        # 6. 校验基层漏项「+ 补入今日」与待办完工闭环
        assert len(d1['front']['missing_weekly']) == 1
        miss0 = d1['front']['missing_weekly'][0]
        assert miss0['pipe_no'] == 'S416-SP-002'
        st, cr = _req(opener, base, '/api/plan/create', {
            'rec': {
                '项目号': miss0['project_no'],
                '管段号': miss0['pipe_no'],
                '计划完成日期': '2026-12-16',
                '主管': '示例主管A',
            }
        })
        assert st == 200 and cr.get('ok'), cr

        # 批量完工原 S416-SP-001 计划
        st, bt = _req(opener, base, '/api/todo/batch', {
            'action': 'complete',
            'items': [{'kind': 'plan', 'id': p_s416['id']}],
            'value': '2026-12-16',
        })
        assert st == 200 and bt.get('ok'), bt

        # 重新拉取首页：漏项归零，本周计划总数 4 根、完成 3 根
        st, d2 = _req(opener, base, '/api/home/overview?ref_date=2026-12-16&who=' + urllib.parse.quote('示例主管A'))
        assert d2['mid']['alerts']['weekly_missing'] == 0, d2['mid']['alerts']
        assert len(d2['front']['missing_weekly']) == 0
        assert d2['exec']['kpi']['week_plan_total'] == 4 and d2['exec']['kpi']['week_plan_done'] == 3, d2['exec']['kpi']
        print('PASS 4. 基层漏项一键补入与待办闭环实时同步')

        # 7. 校验分车间视图下 weekly_audit 的 total_weekly / total_decomposed / overall_rate 同步按车间重算
        import server.home as srv_home
        c_ws = srv_app.db()
        try:
            ov_ws = srv_home.build_overview(
                c_ws, ref_date='2026-12-16',
                workshop_id='ws_test', workshop_name='测试车间',
                workshop_members=['示例主管A'],
            )
            wa = ov_ws['mid']['weekly_audit']
            assert wa['total_weekly'] == 2 and wa['total_decomposed'] == 2 and wa['total_missing'] == 0 and wa['overall_rate'] == 100.0, wa
            print('PASS 5. 分车间视图 weekly_audit 总数/已分解/分解率同步隔离准确')
        finally:
            c_ws.close()
        print('ALL HOME DASHBOARD TESTS PASSED!')
    finally:
        if httpd:
            httpd.shutdown()
        srv_app.STORAGE = orig_storage
        srv_app.DB_PATH = orig_db
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    main()
