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
    hdr = {'Content-Type': 'application/json'} if data else {}
    if headers:
        hdr.update(headers)
    req = urllib.request.Request(BASE + path, data=data, method=method or ('POST' if data else 'GET'),
                                 headers=hdr)
    try:
        with (opener or urllib.request.build_opener()).open(req) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or '{}')

def main():
    from server import app as appmod
    import threading
    appmod.init_db()  # 与 main() 同链路: 建表+迁移
    srv = appmod.ThreadingHTTPServer(('127.0.0.1', PORT), appmod.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    results = []
    def check(name, ok):
        results.append((name, ok))

    # 管理员登录
    admin_op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    st, j = api('/api/auth/login', {'email': 'wangtenglong@wison.com', 'password': '12345678'}, admin_op)
    check('管理员登录', st == 200 and j['ok'])
    st, j = api('/api/auth/me', opener=admin_op)
    perms = j['user']['perms']
    check('管理员12类全站权限齐全', all(perms.values()) and len(perms) == 12)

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
    st, j = api('/api/exc/create', {'rec': {'提出日期': '2026-12-11', '提出人': '测试', '管段号': 'T0-01',
                 '异常大类': '人', '异常小类': '待图纸升版', '异常描述': '权限测试行',
                 '解决人': '测试', '要求完成日期': '2026-12-20'}}, admin_op)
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
    st, j = api('/api/auth/role', {'email': 'wangtenglong@wison.com', 'role': 'viewer'}, admin_op)
    check('预置管理员降级被拒', st == 400)
    st, j = api('/api/auth/perms', {'email': 'wangtenglong@wison.com', 'perms': ['add']}, admin_op)
    check('管理员失去users被拒', st == 400)

    # 角色切换套用预设: t1 设为 editor → 自动带常规5项
    st, j = api('/api/auth/role', {'email': 't1@wison.com', 'role': 'editor'}, admin_op)
    st, j = api('/api/auth/me', opener=u1_op)
    p = j['user']['perms']
    check('editor预设9项(含下料4项+异常5项)', p['cut_import'] and p['cut_run'] and p['cut_report'] and p['cut_params'] and p['add'] and p['import'] and p['edit'] and p['close'] and p['revert'] and not p['delete'] and not p['users'])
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
    P = '/api/auth/perms'
    st, j = api(P, {'email': 't1@wison.com', 'perms': ['edit']}, admin_op,
                headers={'Origin': 'https://evil.example.com'})
    check('跨站Origin被拒403', st == 403)
    st, j = api(P, {'email': 't1@wison.com', 'perms': ['edit']}, admin_op,
                headers={'Origin': 'https://brand-new-domain.example', 'X-APS-Client': '1'})
    check('任意新域名+客户端头通过', st == 200 and j['ok'])
    st, j = api(P, {'email': 't1@wison.com', 'perms': ['edit']}, admin_op,
                headers={'Origin': 'https://brand-new-domain.example'})
    check('未声明域名且无客户端头被拒403', st == 403)
    st, j = api(P, {'email': 't1@wison.com', 'perms': ['edit']}, admin_op,
                headers={'Origin': 'http://127.0.0.1:%d' % PORT})
    check('本机Origin通过', st == 200 and j['ok'])
    st, j = api(P, {'email': 't1@wison.com', 'perms': ['edit']}, admin_op,
                headers={'Origin': 'https://aps.example.net', 'X-Forwarded-Host': 'aps.example.net'})
    check('反代头Origin通过', st == 200 and j['ok'])

    srv.shutdown()
    bad = [n for n, ok in results if not ok]
    for n, ok in results:
        print(('PASS ' if ok else 'FAIL ') + n)
    print('RESULT ' + ('OK %d/%d' % (len(results) - len(bad), len(results)) if not bad else 'FAIL %d' % len(bad)))
    sys.exit(1 if bad else 0)

if __name__ == '__main__':
    main()
