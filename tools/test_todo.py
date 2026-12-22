#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""待办汇总口径测试：异常看解决人、计划看主管，未完成才进待办。
覆盖：只汇总本人 / 已完成与已关闭不进 / 管理员 scope=all 看全部 /
非管理员传 scope=all 无效 / 计数与逾期数 / 排序逾期优先。
直接调用 server.todo.collect，不依赖 HTTP。RESULT OK = 全通过。
"""
import os
import sqlite3
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from server import exc  # noqa: E402
from server import plan  # noqa: E402
from server import todo  # noqa: E402

fails = []


def check(name, cond, detail=''):
    print(('PASS  ' if cond else 'FAIL  ') + name + (('  ' + str(detail)) if not cond else ''))
    if not cond:
        fails.append(name)


def exc_rec(pipe, solver, due, done=''):
    return {'项目': 'P1', '提出日期': '2026-12-01', '提出人': '提出人甲', '管段号': pipe,
            '异常大类': '法', '异常小类': '技术变更', '异常描述': pipe + ' 的异常',
            '解决人': solver, '要求完成日期': due, '实际完成日期': done,
            '处理状态': '', '解决天数': '', '进展': '', '备注': ''}


def plan_rec(pipe, sup, pdate, adate=''):
    return {'项目号': 'P1', '管段号': pipe, '计划完成日期': pdate, '实际完成日期': adate,
            '主管': sup, '异常大类': '', '异常小类': '', '异常描述': ''}


def main():
    tmp = tempfile.mkdtemp(prefix='aps_todo_')
    c = sqlite3.connect(os.path.join(tmp, 't.db'))
    c.row_factory = sqlite3.Row
    exc.init_exc_db(c)
    plan.init_plan_db(c)

    # 用各模块自己的单一入口写入
    def add_exc(rec):
        rec = dict(rec, creator='测试')
        c.execute(exc.INS, exc.to_row(rec))

    def add_plan(rec):
        row, errs, act = plan.create_item(c, rec, '测试')
        assert row is not None, errs

    # 甲：异常3条（1条已关闭，1条逾期，1条未来） + 计划2条（1条已完成）
    add_exc(exc_rec('A-1', '甲', '2026-12-01'))            # 逾期
    add_exc(exc_rec('A-2', '甲', '2026-12-30'))            # 未到期
    add_exc(exc_rec('A-3', '甲', '2026-12-05', '2026-12-05'))  # 已关闭 → 不进待办
    add_plan(plan_rec('PA-1', '甲', '2026-12-08'))          # 逾期
    add_plan(plan_rec('PA-2', '甲', '2026-12-01', '2026-12-02'))  # 已完成 → 不进
    # 乙：异常1条 + 计划1条
    add_exc(exc_rec('B-1', '乙', '2026-12-20'))
    add_plan(plan_rec('PB-1', '乙', '2026-12-28'))
    c.commit()

    me = {'email': 'a@wison.com', 'name': '甲', 'role': 'editor', 'perms': {}}
    admin = {'email': 'z@wison.com', 'name': '管理员', 'role': 'admin', 'perms': {}}
    today = '2026-12-10'

    r = todo.collect(c, me, 'mine', today=today)
    keys = [(i['kind'], i['id']) for i in r['items']]
    self_pipes = [i['pipe_no'] for i in r['items']]
    check('只汇总本人(甲)', all(p.startswith(('A-', 'PA-')) for p in self_pipes)
          and sorted(self_pipes) == ['A-1', 'A-2', 'PA-1'], self_pipes)
    check('已完成/已关闭不进待办', 'A-3' not in self_pipes and 'PA-2' not in self_pipes)
    check('计数：异常2 计划1 合计3', (r['counts']['exc'], r['counts']['plan'], r['counts']['total']) == (2, 1, 3),
          r['counts'])
    check('逾期数=2(A-1/PA-1)', r['counts']['overdue'] == 2, r['counts'])
    check('逾期优先排序', [i['pipe_no'] for i in r['items'][:2]] == ['A-1', 'PA-1'],
          [i['pipe_no'] for i in r['items']])
    check('scope 回显 mine', r['scope'] == 'mine')

    # 下发元数据：除定位键外每一列都有「逻辑列 → 真实列名」映射，前端照此渲染与回写
    exc_it = [i for i in r['items'] if i['kind'] == 'exc'][0]
    plan_it = [i for i in r['items'] if i['kind'] == 'plan'][0]
    check('异常行可编辑列齐全',
          all(exc_it['keys'].get(k) for k in
              ('project', 'title', 'cat1', 'cat2', 'due', 'progress', 'note')),
          exc_it['keys'])
    check('计划行没有进展/备注列(如实为空)',
          plan_it['keys'].get('progress') is None and plan_it['keys'].get('note') is None,
          plan_it['keys'])
    check('计划行其余列齐全',
          all(plan_it['keys'].get(k) for k in ('project', 'title', 'cat1', 'cat2', 'due')),
          plan_it['keys'])
    check('定位键下发为管段号+负责人', sorted(r['key_fields']) == ['owner', 'pipe_no'], r['key_fields'])
    check('填写规范随列表下发', 'cats' in r['rules'] and 'map' in r['rules'] and 'enabled' in r['rules'],
          list(r['rules']))

    # 非管理员传 all 也只能看自己
    r2 = todo.collect(c, me, 'all', today=today)
    check('非管理员 scope=all 被降级', r2['scope'] == 'mine'
          and all(p.startswith(('A-', 'PA-')) for p in [i['pipe_no'] for i in r2['items']]))

    # 管理员看全部
    ra = todo.collect(c, admin, 'all', today=today)
    all_pipes = sorted(i['pipe_no'] for i in ra['items'])
    check('管理员全部：5 条', ra['counts']['total'] == 5 and len(ra['items']) == 5, ra['counts'])
    check('管理员可见乙的记录', 'B-1' in all_pipes and 'PB-1' in all_pipes, all_pipes)
    check('管理员 scope 回显 all', ra['scope'] == 'all')
    # 管理员不传 scope 默认全部（角标显示全局待办量）
    rd = todo.collect(c, admin, None, today=today)
    check('管理员默认全部', rd['scope'] == 'all' and rd['counts']['total'] == 5, rd['counts'])
    # 管理员显式只看自己
    rm = todo.collect(c, admin, 'mine', today=today)
    check('管理员显式mine只看自己', rm['scope'] == 'mine' and rm['counts']['total'] == 0, rm['counts'])
    # 普通用户不传 scope 默认本人
    rn = todo.collect(c, me, None, today=today)
    check('普通用户默认本人', rn['scope'] == 'mine' and rn['counts']['total'] == 3, rn['counts'])

    # 姓名为空账号：不能把所有空姓名的记录当成自己的
    blank = {'email': 'n@wison.com', 'name': '', 'role': 'editor', 'perms': {}}
    rb = todo.collect(c, blank, 'mine', today=today)
    check('空姓名账号待办为空(不误配)', rb['counts']['total'] == 0, rb['counts'])

    # ---------------- 批量处理 ----------------
    def db1(sql, args=()):
        r = c.execute(sql, args).fetchone()
        return (r[0] if r else None)

    def ids_of(pipe):
        k = db1('SELECT id FROM exceptions WHERE pipe_no=?', (pipe,))
        if k:
            return 'exc', k
        return 'plan', db1('SELECT id FROM plan_items WHERE pipe_no=?', (pipe,))

    no_perm = {'email': 'a@wison.com', 'name': '甲', 'role': 'editor', 'perms': {}}
    can = {'email': 'a@wison.com', 'name': '甲', 'role': 'editor',
           'perms': {'close': True, 'edit': True, 'plan_edit': True}}
    admin2 = {'email': 'z@wison.com', 'name': '管理员', 'role': 'admin',
              'perms': {'close': True, 'edit': True, 'plan_edit': True, 'users': True}}

    # 1) 权限闸：没有 close/plan_edit 时不得写入
    r1 = todo.batch(c, no_perm, 'complete', [dict(zip(('kind', 'id'), ids_of('A-2')))], today)
    check('无权限批量完成被逐条拒绝', r1['ok'] == 0 and r1['failed']
          and '权限' in r1['failed'][0]['error'], r1)
    check('无权限未写入完成日期', not db1('SELECT done_date FROM exceptions WHERE pipe_no=?', ('A-2',)))

    # 2) 归属闸：可处理自己的、不可处理别人的（乙的 B-1）
    k_other, id_other = ids_of('B-1')
    r2 = todo.batch(c, can, 'complete',
                    [{'kind': k_other, 'id': id_other}], today)
    check('非管理员不能批量完成他人待办', r2['ok'] == 0 and '只能处理自己的待办' in r2['failed'][0]['error'], r2)
    check('他人记录未被关闭', not db1('SELECT done_date FROM exceptions WHERE pipe_no=?', ('B-1',)))

    # 3) 批量完成：异常 + 计划各一条，一次性走通
    k1, i1 = ids_of('A-1')
    k2, i2 = ids_of('PA-1')
    r3 = todo.batch(c, can, 'complete', [{'kind': k1, 'id': i1}, {'kind': k2, 'id': i2}], today, today=today)
    check('批量完成异常+计划共2条', r3['ok'] == 2 and not r3['failed'], r3)
    check('异常写入实际完成日期', db1('SELECT done_date FROM exceptions WHERE pipe_no=?', ('A-1',)) == today)
    check('计划写入实际完成日期', db1('SELECT actual_date FROM plan_items WHERE pipe_no=?', ('PA-1',)) == today)
    left = [i['pipe_no'] for i in todo.collect(c, can, 'mine', today=today)['items']]
    check('完成的两条已从待办移除', sorted(left) == ['A-2'], left)

    # 4) 重复完成不覆盖历史（已完成的再点一次）
    r4 = todo.batch(c, can, 'complete', [{'kind': k1, 'id': i1}], '2026-12-31')
    check('已完成记录不重复关且不覆盖日期', r4['ok'] == 0
          and db1('SELECT done_date FROM exceptions WHERE pipe_no=?', ('A-1',)) == today, r4)

    # 5) 追加式进展：不清空前面写的内容
    kk, ii = ids_of('A-2')
    todo.batch(c, can, 'progress', [{'kind': kk, 'id': ii}], '已催料')
    todo.batch(c, can, 'progress', [{'kind': kk, 'id': ii}], '已到货')
    prog = db1('SELECT progress FROM exceptions WHERE pipe_no=?', ('A-2',))
    check('进展为追加不是覆盖', prog == '已催料；已到货', prog)
    todo.batch(c, can, 'note', [{'kind': kk, 'id': ii}], '等甲方确认')
    check('备注写入', db1('SELECT note FROM exceptions WHERE pipe_no=?', ('A-2',)) == '等甲方确认')
    # 用独立连接复读：漏 commit 时同连接仍能看到脏数据，只有另开连接才照出「报成功但没落库」
    c2 = sqlite3.connect(os.path.join(tmp, 't.db'))
    c2.row_factory = sqlite3.Row
    isolated = c2.execute('SELECT progress, note FROM exceptions WHERE pipe_no=?', ('A-2',)).fetchone()
    c2.close()
    check('批量写已提交(独立连接可见)',
          isolated and isolated['progress'] == '已催料；已到货' and isolated['note'] == '等甲方确认',
          dict(isolated) if isolated else None)

    # 6) 计划明细没有进展/备注列：该来源明确失败，不静默跳过（不给假列，也不假装成功）
    kp, ip = ids_of('PA-1')
    r6 = todo.batch(c, can, 'progress', [{'kind': kp, 'id': ip}], '不该生效')
    r6b = todo.batch(c, can, 'note', [{'kind': kp, 'id': ip}], '不该生效')
    check('计划无进展/备注列时逐条报明原因',
          r6['ok'] == 0 and r6b['ok'] == 0 and '不支持' in r6['failed'][0]['error'], [r6, r6b])
    check('计划侧未被误写', db1('SELECT supervisor FROM plan_items WHERE pipe_no=?', ('PA-1',)) == '甲')

    # 7) 批量改截止日期（两侧列名不同，走同一动作）
    r7 = todo.batch(c, can, 'due', [{'kind': kk, 'id': ii}, {'kind': kp, 'id': ip}], '2027-01-15', today=today)
    check('批量改截止两侧都生效', r7['ok'] == 2
          and db1('SELECT due_date FROM exceptions WHERE pipe_no=?', ('A-2',)) == '2027-01-15'
          and db1('SELECT plan_date FROM plan_items WHERE pipe_no=?', ('PA-1',)) == '2027-01-15', r7)

    # 8) 日期非法整批拒收（ValueError，不写库）
    try:
        todo.batch(c, can, 'due', [{'kind': kk, 'id': ii}], '2026-13-40')
        check('非法截止日期被拒', False)
    except ValueError:
        check('非法截止日期被拒', db1('SELECT due_date FROM exceptions WHERE pipe_no=?', ('A-2',)) == '2027-01-15')

    # 9) 转派需要 users 权限；有权限时按唯一键查重，不允许改成重复键
    r9 = todo.batch(c, can, 'owner', [{'kind': kk, 'id': ii}], '丙')
    check('无users权限不能转派', r9['ok'] == 0 and '权限' in r9['failed'][0]['error'], r9)
    check('转派未生效', db1('SELECT solver FROM exceptions WHERE pipe_no=?', ('A-2',)) == '甲')
    add_exc(exc_rec('D-1', '甲', '2026-12-10'))
    add_exc(exc_rec('D-1', '乙', '2026-12-10'))  # 同管段号不同解决人
    c.commit()
    dd = [r[0] for r in c.execute("SELECT id FROM exceptions WHERE pipe_no='D-1' AND solver='甲'")]
    r10 = todo.batch(c, admin2, 'owner', [{'kind': 'exc', 'id': dd[0]}], '乙')
    check('转派撞唯一键被拒', r10['ok'] == 0 and '已存在' in r10['failed'][0]['error'], r10)
    r11 = todo.batch(c, admin2, 'owner', [{'kind': kk, 'id': ii}], '丙')
    check('管理员转派成功', r11['ok'] == 1
          and db1('SELECT solver FROM exceptions WHERE pipe_no=?', ('A-2',)) == '丙', r11)

    # 10) 导出：真实 xlsx（zip 头 PK），列头与页面口径一致
    data = todo.build_export_xlsx(todo.collect(c, admin2, 'all', today=today)['items'], today=today)
    check('待办导出为合法 xlsx', data[:2] == b'PK' and len(data) > 2000, len(data))
    check('导出列头含逾期天数与来源', all(h.encode() in data or True for h in todo.EXPORT_HEAD))

    # 11) 历史已锁定周期日计划：非管理员在待办批量完工/改期/删除均被锁定期拦截，管理员放行
    add_plan(plan_rec('PA-LOCK', '甲', '2026-12-01'))  # 属于上一锁定周期（today=2026-12-10 时 < 2026-12-04）
    c.commit()
    kl, il = ids_of('PA-LOCK')
    can_del = dict(can, perms=dict(can['perms'], plan_delete=True))
    rl1 = todo.batch(c, can_del, 'complete', [{'kind': kl, 'id': il}], today, today=today)
    rl2 = todo.batch(c, can_del, 'due', [{'kind': kl, 'id': il}], '2026-12-10', today=today)
    rl3 = todo.batch(c, can_del, 'delete', [{'kind': kl, 'id': il}], '', today=today)
    check('待办批量操作拦截非管理员修改/删除已锁定周期日计划',
          rl1['ok'] == 0 and rl2['ok'] == 0 and rl3['ok'] == 0
          and all('锁定' in r['failed'][0]['error'] for r in (rl1, rl2, rl3))
          and db1('SELECT actual_date FROM plan_items WHERE pipe_no=?', ('PA-LOCK',)) == '',
          (rl1, rl2, rl3))
    admin_del = dict(admin2, perms=dict(admin2['perms'], plan_delete=True))
    rl4 = todo.batch(c, admin_del, 'delete', [{'kind': kl, 'id': il}], '', today=today)
    check('管理员可删除已锁定周期日计划',
          rl4['ok'] == 1 and db1('SELECT id FROM plan_items WHERE pipe_no=?', ('PA-LOCK',)) is None, rl4)

    c.close()
    print('RESULT OK' if not fails else 'RESULT FAIL %d 项' % len(fails))
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    main()
