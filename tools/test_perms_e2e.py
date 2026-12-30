# -*- coding: utf-8 -*-
"""权限分类管理端到端验证(可证伪): 移除被授权对象必须变红。

跑法: APS_DATA_DIR=<tmp> python3 tools/test_perms_e2e.py
"""
import io, json, os, sys, tempfile, urllib.request, http.cookiejar

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

TMP = tempfile.mkdtemp()
os.environ['APS_DATA_DIR'] = TMP
PORT = 8765
BASE = 'http://127.0.0.1:%d' % PORT

def api(path, body=None, opener=None, method=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    h = dict(headers or {})
    if data:
        h.setdefault('Content-Type', 'application/json')
    req = urllib.request.Request(BASE + path, data=data, method=method or ('POST' if data else 'GET'),
                                 headers=h)
    try:
        with (opener or urllib.request.build_opener()).open(req) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or '{}')

def main():
    from server import app as appmod
    from server import auth as auth_mod
    from server import project as pj_mod
    from server import project_demand as pdm_mod
    from datetime import date as _date
    import re, sqlite3, threading
    _TODAY = _date.today().isoformat()  # 用当日日期，避免夹具落入已锁定的历史周期
    pj_mod.install_routes(appmod)
    pdm_mod.install_routes(appmod)
    appmod.init_db()  # 与 main() 同链路: 建表+迁移
    srv = appmod.ThreadingHTTPServer(('127.0.0.1', PORT), appmod.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    results = []
    def check(name, ok, detail=''):
        results.append((name, bool(ok)))
        if not ok and detail != '':
            print('  detail:', detail)

    # 管理员登录
    admin_op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    st, j = api('/api/auth/login', {'email': auth_mod.ADMIN_EMAIL, 'password': auth_mod.ADMIN_INIT_PWD}, admin_op)
    check('管理员登录', st == 200 and j['ok'])
    st, j = api('/api/auth/me', opener=admin_op)
    perms = j['user']['perms']
    check('管理员全站权限齐全', all(perms.values()) and len(perms) == len(auth_mod.PERMS))

    # 注册一个新用户(默认 pending, 无任何权限)
    u1_op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    st, j = api('/api/auth/register', {'email': 't1@wison.com', 'password': 'password1', 'name': '测试一'}, u1_op)
    check('注册成功且pending', st == 200 and j['user']['role'] == 'pending' and not any(j['user']['perms'].values()))
    st, j = api('/api/exc/create', {'rec': {}}, u1_op)
    check('pending异常写接口403', st == 403)
    st, j = api('/api/reports', {'key': 'k1'}, u1_op)
    check('pending报工写接口403', st == 403)
    st, j = api('/api/params', {'workshop': 'ws_carbon', 'values': {}}, u1_op)
    check('pending参数写接口403', st == 403)
    st, j = api('/api/run', {'stage': 'column-prep'}, u1_op)
    check('pending排程执行403', st == 403)

    # 管理员把 t1 设为 viewer 再逐项只给 edit + delete
    st, j = api('/api/auth/perms', {'email': 't1@wison.com', 'perms': ['edit', 'delete']}, admin_op)
    check('set_perms保存', st == 200 and j['ok'])
    st, j = api('/api/auth/me', opener=u1_op)
    p = j['user']['perms']
    check('t1仅edit/delete生效', p['edit'] and p['delete'] and not p['add'] and not p['import'] and not p['users'])

    # 逐接口验证: edit 允许, 其余 403 (先造一条明细)
    st, j = api('/api/exc/create', {'rec': {'提出日期': '2026-12-11', '提出人': '测试一', '管段号': 'T0-01',
                 '异常大类': '人', '异常小类': '待图纸升版', '异常描述': '权限测试行',
                 '解决人': '测试一', '要求完成日期': '2026-12-20'}}, admin_op)
    check('管理员造测试行', st == 200 and j['ok'])
    st, j = api('/api/exc/list')
    row0 = j['rows'][0]
    st, j = api('/api/exc/update', {'id': row0['id'], 'patch': {'备注': '权限测试'}}, u1_op)
    check('有edit权限可update', st == 200 and j['ok'])
    st, j = api('/api/exc/create', {'rec': {}}, u1_op)
    check('无add权限create 403', st == 403 and '登记异常' in j['error'])
    st, j = api('/api/exc/rules', {'rules': []}, u1_op)
    check('无rules权限rules 403', st == 403 and '修改规范' in j['error'])
    st, j = api('/api/exc/close', {'ids': [row0['id']]}, u1_op)
    check('无close权限close 403', st == 403 and '关闭异常' in j['error'])
    st, j = api('/api/exc/revert', {'batch': 'x'}, u1_op)
    check('无revert权限revert 403', st == 403 and '改动回退' in j['error'])
    st, j = api('/api/exc/import', {'recs': []}, u1_op)
    check('无import权限import 403', st == 403 and '导入Excel' in j['error'])
    st, j = api('/api/auth/users', opener=u1_op)
    check('无users权限users 403', st == 403)

    # delete 放在最后(删掉测试行)
    st, j = api('/api/exc/delete', {'ids': [row0['id']]}, u1_op)
    check('有delete权限可delete', st == 200 and j['ok'])

    # 未知权限键拒绝; 预置管理员不可降级/不可失去 users
    st, j = api('/api/auth/perms', {'email': 't1@wison.com', 'perms': ['nope']}, admin_op)
    check('未知权限键400', st == 400)
    st, j = api('/api/auth/role', {'email': auth_mod.ADMIN_EMAIL, 'role': 'viewer'}, admin_op)
    check('预置管理员降级被拒', st == 400)
    st, j = api('/api/auth/perms', {'email': auth_mod.ADMIN_EMAIL, 'perms': ['add']}, admin_op)
    check('管理员失去users被拒', st == 400)

    # 角色切换套用预设: t1 设为 editor → 自动带常规5项
    st, j = api('/api/auth/role', {'email': 't1@wison.com', 'role': 'editor'}, admin_op)
    st, j = api('/api/auth/me', opener=u1_op)
    p = j['user']['perms']
    check('editor预设10项(含下料4+计划1+异常5)', p['cut_import'] and p['cut_run'] and p['cut_report'] and p['cut_params'] and p['plan_edit'] and not p['plan_delete'] and p['add'] and p['import'] and p['edit'] and p['close'] and p['revert'] and not p['delete'] and not p['users'])
    st, j = api('/api/reports', {'key': 'test|R01|1', '实际开始': '08:00', '实际结束': '08:15', '完工签字': '测试一'}, u1_op)
    check('editor可提交工人报工', st == 200 and j['ok'])
    st, j = api('/api/remnants', {'key': 'test|R01', '余料入库编号': 'YL-001'}, u1_op)
    check('editor可登记余料', st == 200 and j['ok'])
    st, j = api('/api/params', {'workshop': 'ws_carbon', 'values': {'test_k': 1}}, u1_op)
    check('editor可保存排程参数', st == 200 and j['ok'])

    # 红蓝对抗安全回归测试
    st, j = api('/api/deliverables?batch=../etc')
    check('目录穿越batch参数400', st == 400)
    st, j = api('/api/exc/delete', {'ids': '123'}, admin_op)
    check('非列表ids被拒400', st == 400)
    st, j = api('/api/exc/report_xlsx', {'report': {}})
    check('未授权report_xlsx被拒403', st == 403)
    st, j = api('/api/auth/password', {'old_password': 'password1', 'new_password': 'password2'}, u1_op)
    check('修改密码成功', st == 200 and j['ok'])
    st, j = api('/api/auth/login', {'email': 't1@wison.com', 'password': 'password1'})
    check('旧密码登录失败401', st == 401)
    st, j = api('/api/auth/login', {'email': 't1@wison.com', 'password': 'password2'})
    check('新密码登录成功', st == 200 and j['ok'])

    # CSRF 校验回归（两次线上事故）：网关把 Host 改写为回环地址、且部署域名会变更，
    # 所以判定不能依赖任何固定域名。真实浏览器路径 = 前端 fetch 统一注入 X-APS-Client。
    # 用独立账号 t2 做靶子，避免污染 t1（后续计划测试依赖 t1 的 editor 预设权限）。
    t2_op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    api('/api/auth/register', {'email': 't2@wison.com', 'password': 'pw12345678', 'name': 'CSRF测试'}, t2_op)
    P = '/api/auth/perms'
    st, j = api(P, {'email': 't2@wison.com', 'perms': ['edit']}, admin_op,
                headers={'Origin': 'https://evil.example.com'})
    check('跨站Origin被拒403', st == 403)
    st, j = api(P, {'email': 't2@wison.com', 'perms': ['edit']}, admin_op,
                headers={'Origin': 'https://brand-new-domain.example', 'X-APS-Client': '1'})
    check('任意新域名+客户端头通过', st == 200 and j['ok'])
    st, j = api(P, {'email': 't2@wison.com', 'perms': ['edit']}, admin_op,
                headers={'Origin': 'https://brand-new-domain.example'})
    check('未声明域名且无客户端头被拒403', st == 403)
    st, j = api(P, {'email': 't2@wison.com', 'perms': ['edit']}, admin_op,
                headers={'Origin': 'http://127.0.0.1:%d' % PORT})
    check('本机Origin通过', st == 200 and j['ok'])
    st, j = api(P, {'email': 't2@wison.com', 'perms': ['edit']}, admin_op,
                headers={'Origin': 'https://aps.example.net', 'X-Forwarded-Host': 'aps.example.net'})
    check('反代头Origin通过', st == 200 and j['ok'])

    # 计划管理端到端与异常联动测试
    # 规范同时覆盖后续用例会用到的组合（'人'/'待图纸升版'），否则登记被规范拦是预期行为
    st, j = api('/api/exc/rules', {'rules': [['料', '缺管材'], ['机', '设备故障'],
                                             ['人', '待图纸升版']]}, admin_op)
    check('设置异常填写规范', st == 200 and j['enabled'])
    st, j = api('/api/plan/create', {'rec': {
        '项目号': 'F502', '管段号': 'P-001', '计划完成日期': _TODAY, '主管': '测试一'
    }}, u1_op)
    check('editor可新增普通日计划', st == 200 and j['ok'] and j['exc_sync'] == 'none' and not j['row']['exc_id'])
    pid_norm = j['row']['id']

    st, j = api('/api/plan/create', {'rec': {
        '项目号': 'F502', '管段号': 'P-002', '计划完成日期': _TODAY, '主管': '测试一',
        '异常大类': '料', '异常小类': '未授权小类', '异常描述': '违反规范测试'
    }}, u1_op)
    check('计划异常小类受exc_rules规范拦截', st == 400 and '管理员' in j.get('error', ''))

    # 异常侧：登记与编辑同样受填写规范约束（原先只有导入校验，手工建/改能绕过）
    st, j = api('/api/exc/create', {'rec': {
        '提出日期': '2026-12-01', '提出人': '测试一', '管段号': 'E-RULE',
        '异常大类': '料', '异常小类': '未授权小类', '异常描述': '登记违反规范',
        '解决人': '测试一', '要求完成日期': '2026-12-20'}}, admin_op)
    check('单条登记违反规范被拒',
          st == 400 and '管理员' in ''.join(j.get('errs') or []), j)
    st, j = api('/api/exc/create', {'rec': {
        '提出日期': '2026-12-01', '提出人': '测试一', '管段号': 'E-RULE',
        '异常大类': '料', '异常小类': '缺管材', '异常描述': '登记合规',
        '解决人': '测试一', '要求完成日期': '2026-12-20'}}, admin_op)
    check('单条登记合规放行', st == 200 and j['ok'])
    st, j = api('/api/exc/list?q=E-RULE')
    eid = (j.get('rows') or [{}])[0].get('id')
    st, j = api('/api/exc/update', {'id': eid, 'patch': {'异常大类': '机'}}, u1_op)
    check('编辑只改大类致组合不合规被拒',
          st == 400 and '管理员' in ''.join(j.get('errs') or []), j)
    st, j = api('/api/exc/update', {'id': eid, 'patch': {'异常大类': '机', '异常小类': '设备故障'}}, u1_op)
    check('大类小类一起改到合规组合放行', st == 200 and j['ok'])
    st, j = api('/api/exc/list?q=E-RULE')
    check('合规编辑已落库', (j.get('rows') or [{}])[0].get('cat1') == '机'
          and (j.get('rows') or [{}])[0].get('cat2') == '设备故障', j.get('rows'))

    st, j = api('/api/plan/create', {'rec': {
        '项目号': 'F502', '管段号': 'P-002', '计划完成日期': _TODAY, '主管': '测试一',
        '异常大类': '料', '异常小类': '缺管材', '异常描述': 'DN100无缝管未到货'
    }}, u1_op)
    check('计划填齐异常自动转入异常明细', st == 200 and j['exc_sync'] == 'created' and bool(j['row']['exc_id']))
    pid_exc = j['row']['id']
    linked_eid = j['row']['exc_id']

    st, j = api('/api/exc/list?q=P-002')
    check('异常明细中可查到自动转入记录', st == 200 and len(j['rows']) == 1 and j['rows'][0]['id'] == linked_eid and j['rows'][0]['solver'] == '测试一')

    st, j = api('/api/plan/update', {'id': pid_exc, 'patch': {'异常描述': 'DN100无缝管延期至周三'}, 'inline': False}, u1_op)
    check('更新计划异常幂等同步不重复建单', st == 200 and j['exc_sync'] == 'updated' and j['row']['exc_id'] == linked_eid)
    st, j = api('/api/exc/list?q=P-002')
    check('异常明细仅1条且描述已同步', st == 200 and len(j['rows']) == 1 and '周三' in j['rows'][0]['descr'])

    st, j = api('/api/plan/complete', {'ids': [pid_norm], 'actual_date': _TODAY}, u1_op)
    check('计划批量标记完工', st == 200 and j['completed'] == 1)
    st, j = api('/api/plan/delete', {'ids': [pid_norm]}, u1_op)
    check('editor无plan_delete权限403', st == 403)
    st, j = api('/api/plan/delete', {'ids': [pid_norm, pid_exc]}, admin_op)
    check('admin可删除计划明细', st == 200 and j['deleted'] == 2)

    # 校验模板与导出 xlsx 可正常下载
    with urllib.request.urlopen(BASE + '/api/plan/template') as r:
        check('计划模板xlsx下载正常', r.status == 200 and r.read(2) == b'PK')
    try:
        urllib.request.urlopen(BASE + '/api/plan/export')
        check('计划导出未登录401', False)
    except urllib.error.HTTPError as e:
        check('计划导出未登录401', e.code == 401)
    for exp_ep in ('/api/exc/export', '/api/plan/weekly_export', '/api/reports/export', '/api/deliverables/zip'):
        try:
            urllib.request.urlopen(BASE + exp_ep)
            check(f'{exp_ep}未登录401', False)
        except urllib.error.HTTPError as e:
            check(f'{exp_ep}未登录401', e.code == 401)
    with admin_op.open(BASE + '/api/plan/export') as r:
        check('登录后计划导出xlsx下载正常', r.status == 200 and r.read(2) == b'PK')

    # 概览卡片布局：全站共享，仅管理员可写
    L = '/api/layout'
    layout = {'order': ['kpi','solver','todo','trend','front','cat1','cat2','descr'],
              'sizes': {'kpi':'full','solver':'half','todo':'full','trend':'half',
                        'front':'full','cat1':'half','cat2':'half','descr':'full'},
              'heights': {'kpi':'normal','solver':'short','todo':'tall','trend':'normal',
                          'front':'normal','cat1':'normal','cat2':'normal','descr':'normal'}}
    st, j = api(L)  # 游客可读
    check('游客可读布局(未设置返回null)', st == 200 and j['ok'] and j['layout'] is None)
    st, j = api(L, {'layout': layout}, u1_op)  # editor 非管理员
    check('editor写布局403', st == 403)
    st, j = api(L, {'layout': layout}, admin_op)
    check('管理员写布局200', st == 200 and j['ok'] and j['layout']['order'][0] == 'kpi')
    st, j = api(L)
    check('布局已落库可读回', st == 200 and j['layout']['order'][2] == 'todo' and j['layout']['sizes']['solver'] == 'half'
          and j['layout']['heights']['solver'] == 'short' and j['layout']['heights']['todo'] == 'tall')
    st, j = api(L, {'layout': {'order': ['kpi','hack'], 'sizes': {}}}, admin_op)
    check('未知卡片被拒400', st == 400)
    st, j = api(L, {'layout': {'order': ['kpi','kpi'], 'sizes': {}}}, admin_op)
    check('重复卡片被拒400', st == 400)
    st, j = api(L, {'layout': {'order': [], 'sizes': {'kpi':'huge'}}}, admin_op)
    check('非法尺寸档被拒400', st == 400)
    st, j = api(L, {'layout': {'order': ['kpi'], 'sizes': {}, 'heights': {'kpi':'huge'}}}, admin_op)
    check('非法高度档被拒400', st == 400)
    st, j = api(L)
    check('非法写入未污染已存布局', st == 200 and len(j['layout']['order']) == 8)

    # Excel 日期序列号：46366 = 2026-12-10（1900 日期系统，基准 1899-12-30）
    from server import exc as excmod
    check('Excel序列号识别且范围外不误转',
          excmod.date10('46366') == '2026-12-10'
          and excmod.date10('46366.0') == '2026-12-10'
          and excmod.date10('123') == ''
          and excmod.date10('2026-12-10') == '2026-12-10')
    c = appmod.db()
    try:
        rec = {'项目':'', '提出日期':'2026-12-01', '提出人':'测试', '管段号':'DATE-SERIAL-TEST',
               '异常大类':'机械', '异常小类':'', '异常描述':'日期迁移测试', '解决人':'测试员',
               '要求完成日期':'', '处理状态':'', '实际完成日期':'46366',
               '解决天数':'', '进展':'', '备注':''}
        c.execute(excmod.INS, excmod.to_row(rec))
        c.commit()
        rid = c.execute('SELECT id FROM exceptions WHERE pipe_no=?', ('DATE-SERIAL-TEST',)).fetchone()[0]
        v = c.execute('SELECT done_date FROM exceptions WHERE id=?', (rid,)).fetchone()[0]
        check('入库即转换Excel序列号', v == '2026-12-10')
        # 模拟历史脏数据，验证迁移可用且幂等
        c.execute('UPDATE exceptions SET done_date=? WHERE id=?', ('46366', rid))
        c.commit()
        n1 = excmod.migrate_serial_dates(c)
        v2 = c.execute('SELECT done_date FROM exceptions WHERE id=?', (rid,)).fetchone()[0]
        n2 = excmod.migrate_serial_dates(c)
        check('存量序列号迁移且幂等', v2 == '2026-12-10' and n1 >= 1 and n2 == 0)
        # 导入更新分支：非法日期必须被拒且不污染原值，序列号日期必须被接受
        bad = {'管段号':'DATE-SERIAL-TEST', '解决人':'测试员', '实际完成日期':'乱写'}
        _, upd_bad, fail_bad, _ = excmod.bulk_insert(c, [bad], '测试', upsert=True, batch='test-bad-date')
        kept = c.execute('SELECT done_date FROM exceptions WHERE id=?', (rid,)).fetchone()[0]
        check('导入更新拒绝非法日期且不污染', upd_bad == 0 and len(fail_bad) == 1 and kept == '2026-12-10')
        good = {'管段号':'DATE-SERIAL-TEST', '解决人':'测试员', '实际完成日期':'46366'}
        _, upd_ok, fail_ok, _ = excmod.bulk_insert(c, [good], '测试', upsert=True, batch='test-serial-date')
        after = c.execute('SELECT done_date FROM exceptions WHERE id=?', (rid,)).fetchone()[0]
        check('导入更新正确识别序列号日期', upd_ok == 1 and not fail_ok and after == '2026-12-10')
    finally:
        c.close()

    # 待办：未登录 401；登录后只汇总自己的；非管理员只能处理自己的记录
    st, j = api('/api/todo/list')
    check('游客看待办401', st == 401)
    st, j = api('/api/auth/perms', {'email': 't1@wison.com',
                                   'perms': ['edit', 'delete', 'close', 'plan_edit']}, admin_op)
    check('给t1补close/plan_edit', st == 200 and j['ok'])
    own = {'提出日期': '2026-12-01', '提出人': '管理员', '管段号': 'TODO-MINE',
           '异常大类': '人', '异常小类': '待图纸升版', '异常描述': '甲的待办',
           '解决人': '测试一', '要求完成日期': '2026-12-05'}
    other = dict(own, 管段号='TODO-OTHER', 异常描述='别人的待办', 解决人='别人')
    for rec in (own, other):
        st, j = api('/api/exc/create', {'rec': rec}, admin_op)
        check('管理员造待办行 ' + rec['管段号'], st == 200 and j['ok'])
    st, j = api('/api/todo/list', opener=u1_op)
    items = (j or {}).get('items') or []
    check('待办只含本人记录', st == 200 and items and all(i['owner'] == '测试一' for i in items), items[:3])
    check('待办口径含异常与计划字段', all('kind' in i and 'due' in i for i in items))
    st, j = api('/api/exc/list')
    rid_mine = [r['id'] for r in j['rows'] if r.get('pipe_no') == 'TODO-MINE'][0]
    rid_other = [r['id'] for r in j['rows'] if r.get('pipe_no') == 'TODO-OTHER'][0]
    st, j = api('/api/exc/close', {'ids': [rid_other]}, u1_op)
    check('非管理员关他人待办403', st == 403 and '自己的待办' in j.get('error', ''), j)
    st, j = api('/api/exc/update', {'id': rid_other, 'patch': {'备注': '编辑权限内可改'}}, u1_op)
    check('非管理员编辑他人异常403', st == 403 and '无权修改他人异常' in j.get('error', ''), j)
    st, j = api('/api/exc/update', {'id': rid_mine, 'patch': {'主管': '别人'}}, u1_op)
    check('非提出人主管不可改派处理主管403', st == 403 and '仅提出人或管理员' in j.get('error', ''), j)
    st, j = api('/api/auth/perms', {'email': 't1@wison.com', 'perms': ['add', 'edit', 'close', 'plan_edit']}, admin_op)
    own_raised = {k: v for k, v in own.items() if k != '解决人'}
    own_raised.update({'管段号': 'RAISE-SELF', '提出人': '测试一', '主管': '别人'})
    st, j = api('/api/exc/create', {'rec': own_raised}, u1_op)
    check('提出人可任命他人为处理主管200', st == 200 and j['ok'], j)
    rid_raised = [r['id'] for r in (api('/api/exc/list?q=RAISE-SELF')[1] or {}).get('rows', [])][0]
    st, j = api('/api/exc/update', {'id': rid_raised, 'patch': {'主管': '王五'}}, u1_op)
    check('提出人可修改自提异常的处理主管200', st == 200 and j['ok'], j)
    api('/api/exc/delete', {'ids': [rid_raised]}, admin_op)
    st, j = api('/api/exc/close', {'ids': [rid_mine]}, u1_op)
    check('非管理员关自己待办200', st == 200 and j['ok'])

    # 计划侧：主管归本人
    st, j = api('/api/plan/create', {'rec': {'项目号': 'P1', '管段号': 'TODO-P-MINE',
                 '计划完成日期': _TODAY, '实际完成日期': '', '主管': '测试一',
                 '异常大类': '', '异常小类': '', '异常描述': ''}}, admin_op)
    pid_mine = (j.get('row') or {}).get('id')
    check('管理员造计划待办', st == 200 and pid_mine)
    st, j = api('/api/plan/create', {'rec': {'项目号': 'P1', '管段号': 'TODO-P-OTHER',
                 '计划完成日期': _TODAY, '实际完成日期': '', '主管': '别人',
                 '异常大类': '', '异常小类': '', '异常描述': ''}}, admin_op)
    pid_other = (j.get('row') or {}).get('id')
    st, j = api('/api/todo/list', opener=u1_op)
    p_items = [i for i in ((j or {}).get('items') or []) if i['kind'] == 'plan']
    check('待办含本人计划', st == 200 and any(i['id'] == pid_mine for i in p_items)
          and all(i['owner'] == '测试一' for i in p_items), p_items)
    st, j = api('/api/plan/complete', {'ids': [pid_other]}, u1_op)
    check('非管理员完成他人计划403', st == 403 and '自己的待办' in j.get('error', ''), j)
    st, j = api('/api/plan/complete', {'ids': [pid_mine]}, u1_op)
    check('非管理员完成自己计划200', st == 200 and j.get('completed') == 1)
    st, j = api('/api/exc/close', {'ids': [rid_other]}, admin_op)
    check('管理员可关闭他人记录', st == 200 and j['ok'])
    st, j = api('/api/exc/delete', {'ids': [rid_mine, rid_other]}, admin_op)
    check('管理员可删他人记录(清理)', st == 200 and j.get('deleted') == 2)
    st, j = api('/api/plan/delete', {'ids': [pid_other, pid_mine]}, admin_op)
    check('管理员可清理计划待办', st == 200 and j.get('deleted') == 2)

    # 单条登记/编辑的唯一键查重（口径同导入：管段号+解决人）
    base_rec = {'提出日期': '2026-12-01', '提出人': '查重测试', '管段号': 'DUP-01',
                '异常大类': '人', '异常小类': '待图纸升版', '异常描述': '唯一键查重',
                '解决人': '甲', '要求完成日期': '2026-12-20'}
    st, j = api('/api/exc/create', {'rec': dict(base_rec)}, admin_op)
    check('单条登记首次成功', st == 200 and j['ok'])
    st, j = api('/api/exc/create', {'rec': dict(base_rec)}, admin_op)
    check('单条登记同键被拒400', st == 400 and '已存在' in ''.join(j.get('errs', [])))
    st, j = api('/api/exc/list')
    dup_rows = [r for r in j['rows'] if r.get('pipe_no') == 'DUP-01']
    check('同键被拒后库内仍只1条', len(dup_rows) == 1)
    st, j = api('/api/exc/create', {'rec': dict(base_rec, 解决人='乙')}, admin_op)
    check('同管段号不同解决人可登记', st == 200 and j['ok'])
    st, j = api('/api/exc/list')
    rows2 = [r for r in j['rows'] if r.get('pipe_no') == 'DUP-01']
    id_a = [r for r in rows2 if r.get('solver') == '甲'][0]['id']
    id_b = [r for r in rows2 if r.get('solver') == '乙'][0]['id']
    st, j = api('/api/exc/update', {'id': id_b, 'patch': {'解决人': '甲'}}, admin_op)
    check('编辑改成他人键被拒400', st == 400 and '已存在' in ''.join(j.get('errs', [])))
    st, j = api('/api/exc/update', {'id': id_a, 'patch': {'解决人': '甲', '备注': '自身同键'}}, admin_op)
    check('编辑保持自身键不误报', st == 200 and j['ok'])
    st, j = api('/api/exc/delete', {'ids': [id_a, id_b]}, admin_op)
    check('查重测试数据清理', st == 200 and j.get('deleted') == 2)

    # 用户姓名可改（姓名是跨模块身份键：异常解决人 / 计划主管）
    st, j = api('/api/auth/name', {'email': 't1@wison.com', 'name': '偷偷改名'}, u1_op)
    check('无users权限改名403', st == 403)
    st, j = api('/api/auth/name', {'email': 't1@wison.com', 'name': '   '}, admin_op)
    check('空姓名被拒400', st == 400)
    st, j = api('/api/auth/name', {'email': 't2@wison.com', 'name': '测试一'}, admin_op)
    check('与他人重名被拒400', st == 400 and '重名' in j.get('error', ''))
    # 造一条 t1 名下待办（异常+计划），改名后归属必须跟着走
    st, j = api('/api/exc/create', {'rec': {'提出日期': '2026-12-01', '提出人': '管理员',
                 '管段号': 'RENAME-01', '异常大类': '人', '异常小类': '待图纸升版',
                 '异常描述': '改名迁移测试', '解决人': '测试一', '要求完成日期': '2026-12-30'}}, admin_op)
    rid_rn = [r['id'] for r in (api('/api/exc/list?q=RENAME-01')[1] or {}).get('rows', [])
              if r.get('pipe_no') == 'RENAME-01'][0]
    check('改名测试造异常待办', st == 200 and rid_rn)
    st, j = api('/api/plan/create', {'rec': {'项目号': 'P1', '管段号': 'RENAME-P01',
                 '计划完成日期': _TODAY, '实际完成日期': '', '主管': '测试一',
                 '异常大类': '', '异常小类': '', '异常描述': ''}}, admin_op)
    pid_rn = (j.get('row') or {}).get('id')
    check('改名测试造计划待办', st == 200 and pid_rn)
    st, j = api('/api/auth/name', {'email': 't1@wison.com', 'name': '测试一甲'}, admin_op)
    check('管理员改名成功', st == 200 and j['ok'] and j['name'] == '测试一甲'
          and j['exc'] >= 1 and j['plan'] >= 1, j)
    st, j = api('/api/auth/me', opener=u1_op)
    check('改名后会话姓名即时生效', st == 200 and j['user']['name'] == '测试一甲')
    st, j = api('/api/todo/list', opener=u1_op)
    rn_items = (j or {}).get('items') or []
    check('改名后待办跟随新姓名', st == 200 and rn_items
          and all(i['owner'] == '测试一甲' for i in rn_items)
          and any(i['id'] == rid_rn for i in rn_items if i['kind'] == 'exc'), rn_items[:3])
    st, j = api('/api/exc/close', {'ids': [rid_rn]}, u1_op)
    check('改名后仍能处理自己待办', st == 200 and j['ok'])
    st, j = api('/api/exc/list?q=RENAME-01')
    check('非本人提出人记录不随改名变动',
          st == 200 and j['rows'] and j['rows'][0]['raiser'] == '管理员'
          and j['rows'][0]['solver'] == '测试一甲')
    # 改名迁移提出人：t1 自提且主管为他人的记录，改名后应保持提出人删除权
    st, j = api('/api/exc/create', {'rec': {'提出日期': '2026-12-01', '提出人': '测试一甲',
                 '管段号': 'RENAME-RAISER-01', '异常大类': '人', '异常小类': '待图纸升版',
                 '异常描述': '改名提出人迁移测试', '主管': '别人', '要求完成日期': '2026-12-30'}}, admin_op)
    rid_rr = [r['id'] for r in (api('/api/exc/list?q=RENAME-RAISER-01')[1] or {}).get('rows', [])
              if r.get('pipe_no') == 'RENAME-RAISER-01'][0]
    check('改名测试造自提他人主管异常', st == 200 and rid_rr)
    api('/api/auth/perms', {'email': 't1@wison.com', 'perms': ['add', 'edit', 'close', 'delete', 'plan_edit']}, admin_op)
    st, j = api('/api/auth/name', {'email': 't1@wison.com', 'name': '测试一乙'}, admin_op)
    check('二次改名迁移提出人成功', st == 200 and j['ok'] and j['name'] == '测试一乙', j)
    st, j = api('/api/exc/list?q=RENAME-RAISER-01')
    check('提出人随改名同步迁移',
          st == 200 and j['rows'] and j['rows'][0]['raiser'] == '测试一乙'
          and j['rows'][0]['solver'] == '别人')
    # 拥有 delete 权限的 t1 可删自己作为提出人的记录，且混合不存在 ID 时返回实际 rowcount
    st, j = api('/api/exc/delete', {'ids': [rid_rr, 99999999]}, u1_op)
    check('改名后提出人仍可删除且deleted返回实际行数', st == 200 and j.get('deleted') == 1, j)
    # 仅含不存在 ID 时返回 deleted=0
    st, j = api('/api/exc/delete', {'ids': [99999999]}, admin_op)
    check('删除不存在ID返回actual rowcount=0', st == 200 and j.get('deleted') == 0, j)
    api('/api/auth/name', {'email': 't1@wison.com', 'name': '测试一甲'}, admin_op)
    api('/api/auth/perms', {'email': 't1@wison.com', 'perms': ['add', 'edit', 'close', 'plan_edit']}, admin_op)
    api('/api/plan/complete', {'ids': [pid_rn]}, admin_op)
    api('/api/exc/delete', {'ids': [rid_rn]}, admin_op)
    api('/api/plan/delete', {'ids': [pid_rn]}, admin_op)

    # 待办批量接口：路由生效、未登录 401、逐条裁决（权限/归属）、导出可下载
    st, j = api('/api/todo/batch', {'action': 'complete', 'items': [{'kind': 'exc', 'id': 1}],
                                   'value': '2026-12-12'})
    check('批量接口未登录401', st == 401)
    st, j = api('/api/todo/batch', {'action': 'nope', 'items': [], 'value': '2026-12-12'}, admin_op)
    check('未知批量动作400', st == 400)
    st, j = api('/api/todo/batch', {'action': 'due', 'items': [{'kind': 'exc', 'id': 1}],
                                   'value': '2026-13-40'}, admin_op)
    check('批量非法日期400', st == 400)
    # 无 close/plan_edit 权限：接口本身 200（逐条裁决），但一条都不该成功
    st, j = api('/api/auth/perms', {'email': 't2@wison.com', 'perms': []}, admin_op)
    t2_in = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    api('/api/auth/login', {'email': 't2@wison.com', 'password': 'pw12345678'}, t2_in)
    st, j = api('/api/todo/batch', {'action': 'complete', 'items': [{'kind': 'exc', 'id': 1}],
                                   'value': '2026-12-12'}, t2_in)
    check('无权限时批量逐条拒绝', st == 200 and j['ok'] == 0 and j['failed'], j)
    st, j = api('/api/todo/export')
    check('导出未登录401', st == 401)
    with admin_op.open(BASE + '/api/todo/export') as r:
        check('登录后导出xlsx正常', r.status == 200 and r.read(2) == b'PK')

    # 项目看板三项细粒度权限隔离验证（禁止 role 硬放行、禁止误用异常 import 权限）
    # 将 t2 设为 editor，再收回全部 project_* 但保留异常 import 权限
    api('/api/auth/role', {'email': 't2@wison.com', 'role': 'editor'}, admin_op)
    st, j = api('/api/auth/perms', {'email': 't2@wison.com', 'perms': ['import', 'edit']}, admin_op)
    check('t2仅留异常import无项目权限', st == 200 and j['ok'])
    st, j = api('/api/project/preview_xlsx', {}, t2_in)
    check('无project_import预览管段403', st == 403 and '管段状态导入' in j.get('error', ''), j)
    st, j = api('/api/project/demand/preview_xlsx', {}, t2_in)
    check('无project_demand_import预览需求403', st == 403 and '需求计划导入' in j.get('error', ''), j)
    st, j = api('/api/project/config', {'project_no': 'S416-1'}, t2_in)
    check('无project_manage改配置403', st == 403 and '项目规则与异常' in j.get('error', ''), j)
    st, j = api('/api/project/anomalies/forward', {'project_no': 'S416-1', 'ids': []}, t2_in)
    check('无project_manage转发异常403', st == 403 and '项目规则与异常' in j.get('error', ''), j)
    st, j = api('/api/project/anomalies/status', {'ids': [], 'status': 'closed'}, t2_in)
    check('无project_manage闭环异常403', st == 403 and '项目规则与异常' in j.get('error', ''), j)

    # 仅授 project_demand_import：需求计划接口过鉴权(返回400缺multipart)，管段导入与项目配置仍 403
    api('/api/auth/perms', {'email': 't2@wison.com', 'perms': ['project_demand_import']}, admin_op)
    st, j = api('/api/project/demand/preview_xlsx', {}, t2_in)
    check('仅project_demand_import放行需求计划(非403)', st == 400, (st, j))
    st, j = api('/api/project/preview_xlsx', {}, t2_in)
    check('仅project_demand_import拒管段导入403', st == 403, (st, j))
    st, j = api('/api/project/config', {'project_no': 'S416-1'}, t2_in)
    check('仅project_demand_import拒项目配置403', st == 403, (st, j))

    # 仅授 project_import：管段导入过鉴权(400)，需求计划与项目配置仍 403
    api('/api/auth/perms', {'email': 't2@wison.com', 'perms': ['project_import']}, admin_op)
    st, j = api('/api/project/preview_xlsx', {}, t2_in)
    check('仅project_import放行管段导入(非403)', st == 400, (st, j))
    st, j = api('/api/project/demand/preview_xlsx', {}, t2_in)
    check('仅project_import拒需求计划403', st == 403, (st, j))
    st, j = api('/api/project/config', {'project_no': 'S416-1'}, t2_in)
    check('仅project_import拒项目配置403', st == 403, (st, j))

    # 仅授 project_manage：项目配置 200，管段导入与需求计划仍 403
    api('/api/auth/perms', {'email': 't2@wison.com', 'perms': ['project_manage']}, admin_op)
    st, j = api('/api/project/config', {'project_no': 'S416-1', 'project_type': '商船'}, t2_in)
    check('仅project_manage放行项目配置200', st == 200 and j.get('ok'), (st, j))
    st, j = api('/api/project/preview_xlsx', {}, t2_in)
    check('仅project_manage拒管段导入403', st == 403, (st, j))
    st, j = api('/api/project/demand/preview_xlsx', {}, t2_in)
    check('仅project_manage拒需求计划403', st == 403, (st, j))

    # 前后端权限清单一致性校验（防止前端漏项导致保存权限时静默清空）
    root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    exc_js = open(os.path.join(root_dir, 'aps_web', 'exc.js'), encoding='utf-8').read()
    ui_js = open(os.path.join(root_dir, 'aps_web', 'ui_pro.js'), encoding='utf-8').read()
    m_list = re.search(r'const PERM_LIST = \[(.*?)\];', exc_js, re.S)
    exc_list = re.findall(r"'([a-z0-9_]+)'", m_list.group(1)) if m_list else []
    m_grp = re.search(r'const PERM_GROUPS = \[(.*?)\];', exc_js, re.S)
    exc_grp = re.findall(r"'([a-z0-9_]+)'", m_grp.group(1)) if m_grp else []
    m_ui = re.search(r'const PERM_NAMES = \{(.*?)\};', ui_js, re.S)
    ui_keys = re.findall(r'^\s*([a-z0-9_]+)\s*:', m_ui.group(1), re.M) if m_ui else []
    check('exc.js PERM_LIST与后端PERMS完全一致', set(exc_list) == set(auth_mod.PERMS), (exc_list, auth_mod.PERMS))
    check('exc.js PERM_GROUPS与后端PERMS完全一致', set(exc_grp) == set(auth_mod.PERMS), (exc_grp, auth_mod.PERMS))
    check('ui_pro.js PERM_NAMES与后端PERMS完全一致', set(ui_keys) == set(auth_mod.PERMS), (ui_keys, auth_mod.PERMS))

    # 存量老库 15/16 项 admin 与 11/12 项 editor 平滑升级迁移校验
    mc = sqlite3.connect(':memory:')
    mc.row_factory = sqlite3.Row
    auth_mod.init_auth_db(mc)
    mc.execute("INSERT INTO auth_users(email,name,pwd_hash,salt,role,perms,created_at) VALUES(?,?,?,?,?,?,?)",
               ('a16@wison.com', '老管', 'x', '00', 'admin', json.dumps(list(auth_mod._LEGACY_16_PERMS)), '2026-01-01'))
    mc.execute("INSERT INTO auth_users(email,name,pwd_hash,salt,role,perms,created_at) VALUES(?,?,?,?,?,?,?)",
               ('e12@wison.com', '老编', 'x', '00', 'editor', json.dumps(list(auth_mod._LEGACY_12_EDITOR_PERMS)), '2026-01-01'))
    mc.execute("INSERT INTO auth_users(email,name,pwd_hash,salt,role,perms,created_at) VALUES(?,?,?,?,?,?,?)",
               ('c1@wison.com', '定制', 'x', '00', 'editor', json.dumps(['edit']), '2026-01-01'))
    mc.commit()
    auth_mod.init_auth_db(mc)
    a16 = json.loads(mc.execute("SELECT perms FROM auth_users WHERE email='a16@wison.com'").fetchone()[0])
    e12 = json.loads(mc.execute("SELECT perms FROM auth_users WHERE email='e12@wison.com'").fetchone()[0])
    c1 = json.loads(mc.execute("SELECT perms FROM auth_users WHERE email='c1@wison.com'").fetchone()[0])
    check('老库16项admin自动补齐至最新全集', set(a16) == set(auth_mod.ROLE_PERMS['admin']), a16)
    check('老库12项editor自动补齐至最新预设', set(e12) == set(auth_mod.ROLE_PERMS['editor']), e12)
    check('自定义权限账号迁移不受污染', c1 == ['edit'], c1)
    mc.close()

    srv.shutdown()
    bad = [n for n, ok in results if not ok]
    for n, ok in results:
        print(('PASS ' if ok else 'FAIL ') + n)
    print('RESULT ' + ('OK %d/%d' % (len(results) - len(bad), len(results)) if not bad else 'FAIL %d' % len(bad)))
    sys.exit(1 if bad else 0)

if __name__ == '__main__':
    main()
