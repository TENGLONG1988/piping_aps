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
    add_plan(plan_rec('PA-1', '甲', '2026-12-03'))          # 逾期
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

    c.close()
    print('RESULT OK' if not fails else 'RESULT FAIL %d 项' % len(fails))
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    main()
