# -*- coding: utf-8 -*-
"""待办工作台 10 项批量操作全链路自动化回归测试（/api/todo & /api/todo/batch）。"""
import json
import os
import shutil
import sys
import tempfile
import threading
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
    req = urllib.request.Request(
        base + path, data=data, headers=headers,
        method='POST' if body is not None else 'GET')
    with opener.open(req, timeout=10) as resp:
        return resp.status, json.loads(resp.read().decode('utf-8'))


def main():
    tmp = tempfile.mkdtemp(prefix='aps_todo_batch_test_')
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

        # 管理员登录
        st, lg = _req(opener, base, '/api/auth/login', {
            'email': auth_mod.ADMIN_EMAIL,
            'password': auth_mod.ADMIN_INIT_PWD,
        })
        assert st == 200 and lg.get('ok'), lg

        # 写入项目规范、分类规范、1条异常 + 2条计划
        c = srv_app.db()
        try:
            exc_mod.set_project_rules(c, [
                {'project_no': 'F502HULL', 'project_type': '海工'},
                {'project_no': 'S416-1', 'project_type': '商船'},
            ])
            exc_mod.set_rules(c, [('法', '图纸错误'), ('法', '升版'), ('料', '缺料')])

            e1 = exc_mod.insert_row(c, {
                '项目': 'F502HULL', '管段号': 'P-E-001', '异常大类': '法', '异常小类': '图纸错误',
                '异常描述': '原异常描述', '提出人': '张三', '解决人': '王腾龙',
                '提出日期': '2026-12-10', '要求完成日期': '2026-12-15',
            }, '测试')
            p1, errs1, _ = plan_mod.create_item(c, {
                '项目号': 'F502HULL', '管段号': 'P-P-001', '主管': '王腾龙',
                '计划完成日期': '2026-12-16', '异常大类': '法', '异常小类': '图纸错误', '异常描述': '原计划描述',
            }, '测试')
            assert not errs1, errs1
            p2, errs2, _ = plan_mod.create_item(c, {
                '项目号': 'F502HULL', '管段号': 'P-P-002', '主管': '王腾龙',
                '计划完成日期': '2026-12-17',
            }, '测试')
            assert not errs2, errs2
            c.commit()
        finally:
            c.close()

        eid = e1['id'] if isinstance(e1, dict) else int(e1)
        pid1 = p1['id']
        pid2 = p2['id']
        both = [{'kind': 'exc', 'id': eid}, {'kind': 'plan', 'id': pid1}]

        # 1. 拉取待办汇总，校验 today 与 due_today 字段
        st, d = _req(opener, base, '/api/todo/list?scope=all')
        assert st == 200 and d['counts']['total'] == 4 and 'due_today' in d['counts'] and d.get('today'), d
        print('PASS 1. /api/todo 汇总与 counts.due_today')

        # 2. due_shift (+3天)
        st, r = _req(opener, base, '/api/todo/batch', {'action': 'due_shift', 'items': both, 'value': 3})
        assert st == 200 and r['ok'] == 2 and not r['failed'], r
        st, d = _req(opener, base, '/api/todo/list?scope=all')
        by_key = {(x['kind'], x['id']): x for x in d['items']}
        assert by_key[('exc', eid)]['due'] == '2026-12-18', by_key[('exc', eid)]
        assert by_key[('plan', pid1)]['due'] == '2026-12-19', by_key[('plan', pid1)]
        print('PASS 2. due_shift (+3天)')

        # 3. due (指定日期)
        st, r = _req(opener, base, '/api/todo/batch', {'action': 'due', 'items': both, 'value': '2026-12-22'})
        assert st == 200 and r['ok'] == 2 and not r['failed'], r
        print('PASS 3. due (指定日期)')

        # 4. project (遵循项目规范：合法项目通过，非法项目拦截)
        st, r = _req(opener, base, '/api/todo/batch', {'action': 'project', 'items': both, 'value': 'S416-1'})
        assert st == 200 and r['ok'] == 2 and not r['failed'], r
        st, r_bad = _req(opener, base, '/api/todo/batch', {'action': 'project', 'items': both, 'value': 'INVALID-999'})
        assert st == 200 and r_bad['ok'] == 0 and len(r_bad['failed']) == 2, r_bad
        print('PASS 4. project (项目规范校验)')

        # 5. cat (级联大类+小类校验)
        st, r = _req(opener, base, '/api/todo/batch', {
            'action': 'cat', 'items': both, 'value': {'cat1': '料', 'cat2': '缺料'}
        })
        assert st == 200 and r['ok'] == 2 and not r['failed'], r
        print('PASS 5. cat (异常分类级联校验)')

        # 6. title / progress / note
        st, r = _req(opener, base, '/api/todo/batch', {'action': 'title', 'items': both, 'value': '统一新描述'})
        assert st == 200 and r['ok'] == 2 and not r['failed'], r
        st, r = _req(opener, base, '/api/todo/batch', {'action': 'progress', 'items': both, 'value': '已协调图纸'})
        assert st == 200 and r['ok'] == 1 and len(r['failed']) == 1, r  # 计划侧不支持 progress
        st, r = _req(opener, base, '/api/todo/batch', {'action': 'note', 'items': both, 'value': '加急跟踪'})
        assert st == 200 and r['ok'] == 1 and len(r['failed']) == 1, r  # 计划侧不支持 note
        print('PASS 6. title / progress / note')

        # 7. owner (转派)
        st, r = _req(opener, base, '/api/todo/batch', {'action': 'owner', 'items': both, 'value': '李四'})
        assert st == 200 and r['ok'] == 2 and not r['failed'], r
        print('PASS 7. owner (转派)')

        # 8. complete (批量完工/关闭)
        st, r = _req(opener, base, '/api/todo/batch', {'action': 'complete', 'items': both, 'value': '2026-12-17'})
        assert st == 200 and r['ok'] == 2 and not r['failed'], r
        st, d = _req(opener, base, '/api/todo/list?scope=all')
        assert d['counts']['total'] == 2 and any(x['kind'] == 'plan' and x['id'] == pid2 for x in d['items']), d
        print('PASS 8. complete (批量完工)')

        # 9. delete (批量删除剩余 1 条计划)
        st, r = _req(opener, base, '/api/todo/batch', {
            'action': 'delete', 'items': [{'kind': 'plan', 'id': pid2}], 'value': ''
        })
        assert st == 200 and r['ok'] == 1 and not r['failed'], r
        st, d = _req(opener, base, '/api/todo/list?scope=all')
        assert d['counts']['total'] == 1 and all(not (x['kind'] == 'plan' and x['id'] == pid2) for x in d['items']), d
        print('PASS 9. delete (批量删除)')

        print('ALL 9/9 TODO BATCH TESTS PASSED!')
    finally:
        if httpd:
            httpd.shutdown()
            httpd.server_close()
        srv_app.STORAGE = orig_storage
        srv_app.DB_PATH = orig_db
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    main()
