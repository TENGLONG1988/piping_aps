#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""计划明细导入语义测试：同周期（周五~下周四）内 (管段号, 工程师) 仅允许排一个日期。
覆盖：首导入新增 / 同日期再导入更新其余列 / 空单元格保留原值 /
同周期不同日期被拒（单条/批量/同批次）/ 跨周期不同日期允许共存 / 自身同周期改期放行 / 不同工程师不同行。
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

    def row(pipe, sup, pdate='2026-12-20'):
        return c.execute('SELECT project_no,plan_date,actual_date,descr FROM plan_items '
                         'WHERE pipe_no=? AND supervisor=? AND plan_date=?', (pipe, sup, pdate)).fetchone()

    # 1) 首次导入：两条不同键
    r1 = rec('A-001', '张三', adate='2026-12-18')
    r2 = rec('A-002', '李四')
    ok, upd, syn, fail, urows = plan.bulk_insert(c, [r1, r2], 'tester')
    check('首导入新增2条', (ok, upd, len(fail)) == (2, 0, 0), (ok, upd, fail))
    check('库内2条', count() == 2)

    # 2) 同键（管段号+工程师+计划完成日期相同）再导入，更新其余列，空单元格保留原值
    cat1a = exc.CAT1[0]
    r1b = rec('A-001', '张三', proj='P9', pdate='2026-12-20',
              cat1=cat1a, cat2='测试小类', descr='改后描述')
    ok, upd, syn, fail, urows = plan.bulk_insert(c, [r1b], 'tester')
    got = row('A-001', '张三', '2026-12-20')
    check('同键再导入走更新', (ok, upd, len(fail)) == (0, 1, 0), (ok, upd, fail))
    check('仍只有2条(未重复插入)', count() == 2, count())
    check('其余列已更新(项目号/描述)', got[0] == 'P9' and got[1] == '2026-12-20' and got[3] == '改后描述', got)
    check('空单元格保留原值(实际完成日期)', got[2] == '2026-12-18', got)

    # 3) 管段号+工程师相同：同周期不同日期被拒；跨周期不同日期允许新增（保留历史排产轨迹）
    # 2026-12-20 属于 12-18~12-24；2026-12-22 同周期被拒；2026-12-25 属于 12-25~12-31 跨周期放行
    r1_same_cyc = rec('A-001', '张三', proj='P9', pdate='2026-12-22', adate='')
    ok, upd, syn, fail, urows = plan.bulk_insert(c, [r1_same_cyc], 'tester')
    check('同周期不同日期批量导入被拒',
          (ok, upd, len(fail), count()) == (0, 0, 1, 2) and '同一周期仅允许排一个日期' in ''.join(fail[0]['errs']),
          (ok, upd, fail, count()))
    r1c = rec('A-001', '张三', proj='P9', pdate='2026-12-25', adate='')
    ok, upd, syn, fail, urows = plan.bulk_insert(c, [r1c], 'tester')
    check('跨周期不同日期→新增不覆盖', (ok, upd, len(fail), count()) == (1, 0, 0, 3), (ok, upd, fail, count()))

    # 4) 同批次内同周期重复（同日期或不同日期）→ 后行报错；跨周期不同日期 → 全部入库
    d1 = rec('B-001', '王五', pdate='2026-12-20')
    d2 = rec('B-001', '王五', pdate='2026-12-20', proj='P2')
    d2b = rec('B-001', '王五', pdate='2026-12-23', proj='P2')  # 与 d1 同周期 12-18~12-24
    d3 = rec('B-001', '王五', pdate='2026-12-28')  # 下一周期 12-25~12-31
    ok, upd, syn, fail, urows = plan.bulk_insert(c, [d1, d2, d2b, d3], 'tester')
    check('同批次同周期重复(同日+异日)均报错',
          len(fail) == 2 and all('重复' in ''.join(f['errs']) for f in fail), fail)
    check('同批次跨周期放行(入2条)', ok + upd == 2 and count() == 5, (ok, upd, count()))

    # 5) 同管段号不同工程师 → 各自成行
    ok, upd, syn, fail, urows = plan.bulk_insert(c, [rec('C-001', '赵六'), rec('C-001', '孙七')], 'tester')
    check('同管段号不同工程师各自成行', (ok, upd, len(fail), count()) == (2, 0, 0, 7), (ok, upd, fail, count()))

    # 6) 报告能区分「导入更新」
    rep = exc.build_report(['项目号', '管段号', '主管'], [['P9', 'A-001', '张三']], [], [1])
    check('报告标记导入更新', rep['rows'][0][-1] == '导入更新', rep['rows'])

    # 7) 单条新建查重：同周期同日期/不同日期均被拒；跨周期或不同工程师放行
    before = count()
    _, errs, act = plan.create_item(c, rec('A-001', '张三', pdate='2026-12-20'), 'tester')
    check('单条新建同键同日期被拒', bool(errs) and '已存在' in ''.join(errs) and count() == before, errs)
    # 2026-12-29 与已有的 2026-12-25 同属 12-25~12-31 周期，必须被拒
    _, errs_same_cyc, _ = plan.create_item(c, rec('A-001', '张三', pdate='2026-12-29'), 'tester')
    check('单条新建同周期不同日期被拒',
          bool(errs_same_cyc) and '同一周期仅允许排一个日期' in ''.join(errs_same_cyc) and count() == before,
          errs_same_cyc)
    # 2027-01-02 属于新周期 2027-01-01~2027-01-07，放行
    _, errs_diff_cyc, _ = plan.create_item(c, rec('A-001', '张三', pdate='2027-01-02'), 'tester')
    check('单条新建跨周期放行', not errs_diff_cyc and count() == before + 1, errs_diff_cyc)
    # 同管段号不同工程师仍可新建
    _, errs2, _ = plan.create_item(c, rec('A-001', '新主管'), 'tester')
    check('单条新建不同工程师放行', not errs2 and count() == before + 2, errs2)

    # 8) 单条编辑把键改重（同日期）必须被拒；改回自己同键不误报
    pid = c.execute('SELECT id FROM plan_items WHERE pipe_no=? AND supervisor=?',
                    ('A-002', '李四')).fetchone()[0]
    _, errs3, _ = plan.update_item(c, pid, {'管段号': 'A-001', '主管': '张三', '计划完成日期': '2026-12-20'}, 'tester')
    check('编辑改成他人键被拒', bool(errs3) and '已存在' in ''.join(errs3), errs3)
    _, errs3b, _ = plan.update_item(c, pid, {'管段号': 'A-001', '主管': '张三', '计划完成日期': '2026-12-21'}, 'tester')
    check('编辑改成他人同周期不同日期被拒', bool(errs3b) and '同一周期仅允许排一个日期' in ''.join(errs3b), errs3b)
    _, errs4, _ = plan.update_item(c, pid, {'管段号': 'A-002', '主管': '李四',
                                            '项目号': 'P1', '计划完成日期': '2026-12-22'}, 'tester')
    check('编辑自身同周期改期不误报', not errs4, errs4)
    check('被拒的编辑未落库', c.execute('SELECT supervisor FROM plan_items WHERE id=?',
                                       (pid,)).fetchone()[0] == '李四')

    # 9) 分类校验的边界：只改其他列不该被存量异常组合拦；改到分类时按合并后的组合判规范
    pid2 = c.execute("SELECT id FROM plan_items WHERE pipe_no='A-001' AND supervisor='张三'"
                     ).fetchone()[0]
    _, e9, _ = plan.update_item(c, pid2, {'计划完成日期': '2027-01-10'}, 'tester')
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
