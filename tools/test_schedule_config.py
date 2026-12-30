# -*- coding: utf-8 -*-
"""计划排程输入设置与双条件准入引擎端到端验证（可证伪）。

验证核心不变量：
1. 权限闸门：未登录/无权限写操作返回 401/403，登录后可读，管理员/计划员可写。
2. 双条件准入（硬不变量）：
   - 条件 A（材料理论齐全）：project_spools.open_date 非空；
   - 条件 B（实际可作业）：exceptions 中对应管段号无未闭环异常；
   - 仅当 A && B 同时满足时 schedulable=True；关闭异常后立即翻转为 True。
3. 配料齐套判定：
   - 满足准入且 cut_date 非空且无人工缺件标记 -> kitting_ready=True；
   - 勾选人工缺件标记 -> kitting_ready=False；取消标记 -> 恢复 True。
4. 策略 / 工作中心 / 例外日历 CRUD 持久化 + 汇总接口整合下料与项目数据源。
"""
import http.cookiejar
import json
import os
import sqlite3
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from datetime import date as _date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

TMP = tempfile.mkdtemp()
os.environ['APS_DATA_DIR'] = TMP
os.environ['APS_REQUIRE_AUTH_READ'] = '1'
PORT = 8779
BASE = f'http://127.0.0.1:{PORT}'


def api(path, body=None, opener=None, method=None):
    data = json.dumps(body).encode('utf-8') if body is not None else None
    headers = {'Content-Type': 'application/json'} if data is not None else {}
    req = urllib.request.Request(
        BASE + path,
        data=data,
        method=method or ('POST' if data is not None else 'GET'),
        headers=headers,
    )
    try:
        with (opener or urllib.request.build_opener()).open(req) as resp:
            return resp.status, json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode('utf-8') or '{}'
        try:
            return exc.code, json.loads(raw)
        except Exception:
            return exc.code, {'raw': raw}


def main():
    from server import app as appmod
    from server import auth as auth_mod
    from server import perf_hardening, project, project_demand, schedule_config

    project.install_routes(appmod)
    project_demand.install_routes(appmod)
    schedule_config.install_routes(appmod)
    perf_hardening.install_routes(appmod)
    appmod.init_db()

    srv = appmod.ThreadingHTTPServer(('127.0.0.1', PORT), appmod.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    results = []

    def check(name, ok, detail=''):
        results.append((name, bool(ok)))
        if not ok:
            print(f'FAIL: {name} | {detail}')

    # 1. 未登录读/写闸门
    anon = urllib.request.build_opener()
    st, _ = api('/api/schedule/config', opener=anon)
    check('未登录读取 /api/schedule/config 返回 401', st == 401, f'status={st}')
    st, _ = api('/api/schedule/policy', {'horizon_days': 21}, opener=anon)
    check('未登录写入 /api/schedule/policy 返回 401', st == 401, f'status={st}')

    # 2. 管理员与只读用户登录
    admin_op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    st, j = api('/api/auth/login', {'email': auth_mod.ADMIN_EMAIL, 'password': auth_mod.ADMIN_INIT_PWD}, admin_op)
    check('管理员登录成功', st == 200 and j.get('ok'), j)

    viewer_op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    st, j = api('/api/auth/register', {'email': 'sched_v@wison.com', 'password': 'password1', 'name': '只读测试'}, viewer_op)
    check('只读用户注册成功', st == 200 and j.get('ok'), j)
    st, _ = api('/api/schedule/policy', {'horizon_days': 21}, viewer_op)
    check('无权用户写策略返回 403', st == 403, f'status={st}')

    # 3. 初始配置检查（默认配料/组对工作中心已初始化）
    st, cfg = api('/api/schedule/config', opener=admin_op)
    check('读取 /api/schedule/config 成功', st == 200 and cfg.get('ok'), cfg)
    wcs = cfg.get('workcenters', [])
    stages = {w['stage'] for w in wcs}
    check('默认工作中心覆盖 kitting 与 fitup', 'kitting' in stages and 'fitup' in stages, stages)
    check('返回下料参数与项目数据源整合信息', 'cutting_params' in cfg and 'projects' in cfg, list(cfg.keys()))

    # 4. 策略 / 工作中心 / 例外日历 CRUD
    st, j = api('/api/schedule/policy', {
        'horizon_days': 21,
        'freeze_days': 5,
        'work_hours_per_shift': 9.0,
        'shifts_per_day': 2,
        'kitting_lead_days': 2,
        'fitup_lead_days': 3,
        'priority_rule': 'EDD_BLOCK',
        'require_open_date': 1,
        'require_exc_closed': 1,
    }, admin_op)
    check('更新排程策略成功', st == 200 and j.get('ok'), j)
    check('策略参数已持久化', j.get('policy', {}).get('horizon_days') == 21 and j.get('policy', {}).get('freeze_days') == 5, j)

    st, j = api('/api/schedule/workcenter', {
        'code': 'KIT-TEST-01',
        'name': '配料测试区',
        'stage': 'kitting',
        'workshop': '碳钢车间',
        'daily_capacity': 45,
        'capacity_unit': '根/天',
        'operators': 3,
        'active': 1,
    }, admin_op)
    check('新增配料工作中心成功', st == 200 and j.get('ok'), j)
    st, j = api('/api/schedule/workcenter/delete', {'code': 'KIT-TEST-01'}, admin_op)
    check('删除配料工作中心成功', st == 200 and j.get('ok'), j)

    today = _date.today().isoformat()
    st, j = api('/api/schedule/calendar', {
        'cal_date': today,
        'stage': 'all',
        'day_type': 'overtime',
        'capacity_factor': 1.25,
        'note': '赶工加班测试',
    }, admin_op)
    check('新增例外日历成功', st == 200 and j.get('ok'), j)
    cal_obj = j.get('calendar') or {}
    cal_id = cal_obj.get('id')
    check('例外日历已返回 ID', bool(cal_id), j)
    st, j = api('/api/schedule/calendar', {'action': 'delete', 'id': cal_id}, admin_op)
    check('删除例外日历成功', st == 200 and j.get('ok'), j)

    # 5. 构造 4 根管段测试双条件准入与配料齐套不变量
    db_path = os.path.join(TMP, 'aps.db')
    conn = sqlite3.connect(db_path)
    conn.execute(
        '''INSERT INTO project_configs (project_no, project_name, project_type)
           VALUES ('P-SCHED', '排程测试项目', '商船')'''
    )
    spools = [
        # (project_no, spool_no, fab_pallet, block_no, open_date, cut_date, fit_date)
        ('P-SCHED', 'SP-NO-OPEN', 'PAL-01', 'B01', '', '', ''),                   # A假 B真 -> 不可排
        ('P-SCHED', 'SP-OPEN-EXC', 'PAL-01', 'B01', '2026-12-01', '', ''),        # A真 B假(有未闭环异常) -> 不可排
        ('P-SCHED', 'SP-READY-CUT', 'PAL-01', 'B01', '2026-12-01', '', ''),       # A真 B真(未下料) -> 可排，未到配料
        ('P-SCHED', 'SP-KIT-READY', 'PAL-01', 'B01', '2026-12-01', '2026-12-03', ''),  # A真 B真 已下料 -> 可排且可配料
    ]
    for pno, sno, pal, blk, odt, cdt, fdt in spools:
        conn.execute(
            '''INSERT INTO project_spools
               (project_no, spool_no, fab_pallet, block_no, material, dn_mm, weight_kg,
                open_date, cut_date, fit_date)
               VALUES (?, ?, ?, ?, 'CS', 100, 25.0, ?, ?, ?)''',
            (pno, sno, pal, blk, odt, cdt, fdt),
        )
    conn.commit()
    conn.close()

    # 为 SP-OPEN-EXC 写入一条未闭环异常
    st, j = api('/api/exc/create', {'rec': {
        '提出日期': today,
        '提出人': '测试员',
        '管段号': 'SP-OPEN-EXC',
        '异常大类': '人',
        '异常小类': '待图纸升版',
        '异常描述': '未闭环异常阻断排程',
        '解决人': '测试员',
        '要求完成日期': today,
    }}, admin_op)
    check('为 SP-OPEN-EXC 创建未闭环异常', st == 200 and j.get('ok'), j)
    _, exc_list = api('/api/exc/list', opener=admin_op)
    exc_id = next(r['id'] for r in exc_list.get('rows', []) if (r.get('pipe_no') or r.get('管段号')) == 'SP-OPEN-EXC')

    # 查询准入池
    st, rd = api('/api/schedule/readiness?project_no=P-SCHED&page_size=50', opener=admin_op)
    check('读取准入检查接口成功', st == 200 and rd.get('ok'), rd)
    by_spool = {it['spool_no']: it for it in rd.get('items', [])}
    check('SP-NO-OPEN 无开料日期不可排', by_spool['SP-NO-OPEN']['schedulable'] is False, by_spool.get('SP-NO-OPEN'))
    check('SP-OPEN-EXC 有未闭环异常不可排',
          by_spool['SP-OPEN-EXC']['schedulable'] is False and by_spool['SP-OPEN-EXC']['open_exc_cnt'] == 1,
          by_spool.get('SP-OPEN-EXC'))
    check('SP-READY-CUT 双条件满足可排产且未到配料',
          by_spool['SP-READY-CUT']['schedulable'] is True and by_spool['SP-READY-CUT']['kitting_ready'] is False,
          by_spool.get('SP-READY-CUT'))
    check('SP-KIT-READY 双条件满足且已下料可配料',
          by_spool['SP-KIT-READY']['schedulable'] is True and by_spool['SP-KIT-READY']['kitting_ready'] is True,
          by_spool.get('SP-KIT-READY'))

    # 6. 可证伪翻转验证：关闭 SP-OPEN-EXC 的异常 -> 立即变为可排产
    st, j = api('/api/exc/close', {'ids': [exc_id]}, admin_op)
    check('关闭 SP-OPEN-EXC 异常成功', st == 200 and j.get('ok'), j)
    st, rd2 = api('/api/schedule/readiness?project_no=P-SCHED&page_size=50', opener=admin_op)
    by_spool2 = {it['spool_no']: it for it in rd2.get('items', [])}
    check('关闭异常后 SP-OPEN-EXC 立即翻转为可排产',
          by_spool2['SP-OPEN-EXC']['schedulable'] is True and by_spool2['SP-OPEN-EXC']['open_exc_cnt'] == 0,
          by_spool2.get('SP-OPEN-EXC'))

    # 7. 人工缺件标记翻转验证：标记缺件 -> kitting_ready=False；取消 -> 恢复 True
    st, j = api('/api/schedule/shortage', {
        'project_no': 'P-SCHED',
        'spool_no': 'SP-KIT-READY',
        'is_shortage': True,
        'shortage_note': '缺DN100法兰2片',
    }, admin_op)
    check('标记人工缺件成功', st == 200 and j.get('ok'), j)
    st, rd3 = api('/api/schedule/readiness?project_no=P-SCHED&page_size=50', opener=admin_op)
    item_kit = {it['spool_no']: it for it in rd3['items']}['SP-KIT-READY']
    check('标记缺件后 SP-KIT-READY 退出配料齐套池',
          item_kit['is_shortage'] is True and item_kit['kitting_ready'] is False
          and item_kit['shortage_note'] == '缺DN100法兰2片',
          item_kit)

    st, j = api('/api/schedule/shortage', {
        'project_no': 'P-SCHED',
        'spool_no': 'SP-KIT-READY',
        'is_shortage': False,
        'shortage_note': '',
    }, admin_op)
    check('取消人工缺件成功', st == 200 and j.get('ok'), j)
    st, rd4 = api('/api/schedule/readiness?project_no=P-SCHED&page_size=50', opener=admin_op)
    item_kit2 = {it['spool_no']: it for it in rd4['items']}['SP-KIT-READY']
    check('取消缺件后 SP-KIT-READY 恢复可配料',
          item_kit2['is_shortage'] is False and item_kit2['kitting_ready'] is True,
          item_kit2)

    srv.shutdown()
    passed = sum(1 for _, ok in results if ok)
    total = len(results)
    print(f'[test_schedule_config] {passed}/{total} PASSED')
    if passed != total:
        sys.exit(1)


if __name__ == '__main__':
    main()
