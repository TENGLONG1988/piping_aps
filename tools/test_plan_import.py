#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""计划明细导入语义测试：唯一键=(管段号, 主管)。
覆盖：首导入新增 / 同键再导入更新其余列 / 空单元格保留原值 /
同批次同键重复报错 / 键相同但项目号日期不同仍更新 / 不同主管不同行。
直接调用 plan.bulk_insert，不依赖 HTTP。RESULT OK = 全通过。
"""
import os
import sqlite3
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from server import exc  # noqa: E402
from server import plan  # noqa: E402

fails = []


def check(name, cond, detail=''):
    print(('PASS  ' if cond else 'FAIL  ') + name + (('  ' + str(detail)) if not cond else ''))
    if not cond:
        fails.append(name)


def rec(pipe, sup, proj='P1', pdate='2026-12-20', adate='', cat1='', cat2='', descr=''):
    return {'项目号': proj, '管段号': pipe, '计划完成日期': pdate, '实际完成日期': adate,
            '主管': sup, '异常大类': cat1, '异常小类': cat2, '异常描述': descr}


def main():
    tmp = tempfile.mkdtemp(prefix='aps_plan_import_')
    c = sqlite3.connect(os.path.join(tmp, 't.db'))
    c.row_factory = sqlite3.Row
    exc.init_exc_db(c)
    plan.init_plan_db(c)

    def count():
        return c.execute('SELECT COUNT(*) FROM plan_items').fetchone()[0]

    def row(pipe, sup):
        return c.execute('SELECT project_no,plan_date,actual_date,descr FROM plan_items '
                         'WHERE pipe_no=? AND supervisor=?', (pipe, sup)).fetchone()

    # 1) 首次导入：两条不同键
    r1 = rec('A-001', '张三', adate='2026-12-18')
    r2 = rec('A-002', '李四')
    ok, upd, syn, fail, urows = plan.bulk_insert(c, [r1, r2], 'tester')
    check('首导入新增2条', (ok, upd, len(fail)) == (2, 0, 0), (ok, upd, fail))
    check('库内2条', count() == 2)

    # 2) 同键再导入，更新其余列（项目号/计划日期/异常三项），空单元格保留原值
    cat1a = exc.CAT1[0]
    r1b = rec('A-001', '张三', proj='P9', pdate='2026-12-25',
              cat1=cat1a, cat2='测试小类', descr='改后描述')
    ok, upd, syn, fail, urows = plan.bulk_insert(c, [r1b], 'tester')
    got = row('A-001', '张三')
    check('同键再导入走更新', (ok, upd, len(fail)) == (0, 1, 0), (ok, upd, fail))
    check('仍只有2条(未重复插入)', count() == 2, count())
    check('其余列已更新(项目号/计划日期/描述)', got[0] == 'P9' and got[1] == '2026-12-25' and got[3] == '改后描述', got)
    check('空单元格保留原值(实际完成日期)', got[2] == '2026-12-18', got)

    # 3) 键相同但项目号+计划日期都不同 → 仍是更新，不新增
    r1c = rec('A-001', '张三', proj='PX', pdate='2026-11-01', adate='2026-11-02')
    ok, upd, syn, fail, urows = plan.bulk_insert(c, [r1c], 'tester')
    check('键相同/项目日期不同→更新不新增', (ok, upd, len(fail), count()) == (0, 1, 0, 2), (ok, upd, fail, count()))

    # 4) 同批次内同键重复 → 第二条报错，不允许重复
    d1 = rec('B-001', '王五')
    d2 = rec('B-001', '王五', pdate='2026-12-28')
    ok, upd, syn, fail, urows = plan.bulk_insert(c, [d1, d2], 'tester')
    check('同批次同键报错', len(fail) == 1 and '重复' in ''.join(fail[0]['errs']), fail)
    check('同批次重复时只入1条', ok + upd == 1 and count() == 3, (ok, upd, count()))

    # 5) 同管段号不同主管 → 各自成行
    ok, upd, syn, fail, urows = plan.bulk_insert(c, [rec('C-001', '赵六'), rec('C-001', '孙七')], 'tester')
    check('同管段号不同主管各自成行', (ok, upd, len(fail), count()) == (2, 0, 0, 5), (ok, upd, fail, count()))

    # 6) 报告能区分「导入更新」
    rep = exc.build_report(['项目号', '管段号', '主管'], [['P9', 'A-001', '张三']], [], [1])
    check('报告标记导入更新', rep['rows'][0][-1] == '导入更新', rep['rows'])

    # 7) 单条新建同样查重：同键再建必须报错，不新增行
    before = count()
    _, errs, act = plan.create_item(c, rec('A-001', '张三'), 'tester')
    check('单条新建同键被拒', bool(errs) and '已存在' in ''.join(errs) and count() == before, errs)
    # 同管段号不同主管仍可新建
    _, errs2, _ = plan.create_item(c, rec('A-001', '新主管'), 'tester')
    check('单条新建不同键放行', not errs2 and count() == before + 1, errs2)

    # 8) 单条编辑把键改重必须被拒；改回自己同键不误报
    pid = c.execute('SELECT id FROM plan_items WHERE pipe_no=? AND supervisor=?',
                    ('A-002', '李四')).fetchone()[0]
    _, errs3, _ = plan.update_item(c, pid, {'管段号': 'A-001', '主管': '张三'}, 'tester')
    check('编辑改成他人键被拒', bool(errs3) and '已存在' in ''.join(errs3), errs3)
    _, errs4, _ = plan.update_item(c, pid, {'管段号': 'A-002', '主管': '李四',
                                            '项目号': 'P1'}, 'tester')
    check('编辑保持自身键不误报', not errs4, errs4)
    check('被拒的编辑未落库', c.execute('SELECT supervisor FROM plan_items WHERE id=?',
                                       (pid,)).fetchone()[0] == '李四')

    # 9) 分类校验的边界：只改其他列不该被存量异常组合拦；改到分类时按合并后的组合判规范
    pid2 = c.execute("SELECT id FROM plan_items WHERE pipe_no='A-001' AND supervisor='张三'"
                     ).fetchone()[0]
    _, e9, _ = plan.update_item(c, pid2, {'计划完成日期': '2027-01-05'}, 'tester')
    check('只改日期不触发「异常三项齐全」', not e9, e9)
    exc.set_rules(c, [('料', '缺管材'), ('人', '待图纸升版')])
    _, e9b, _ = plan.update_item(c, pid2, {'异常大类': '料', '异常小类': '缺管材',
                                          '异常描述': '等管材'}, 'tester')
    check('分类改到规范内的组合放行', not e9b, e9b)
    _, e9c, _ = plan.update_item(c, pid2, {'异常大类': '人'}, 'tester')
    check('只改大类致组合不合规被拒', bool(e9c) and '填写规范' in ''.join(e9c), e9c)
    check('被拒的分类未落库',
          c.execute('SELECT cat1 FROM plan_items WHERE id=?', (pid2,)).fetchone()[0] == '料')
    _, e9d, _ = plan.update_item(c, pid2, {'异常大类': '人', '异常小类': '待图纸升版'}, 'tester')
    check('大类小类一起改到合规组合放行', not e9d, e9d)

    c.close()
    print('RESULT OK' if not fails else 'RESULT FAIL %d 项' % len(fails))
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    main()
