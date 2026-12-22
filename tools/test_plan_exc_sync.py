# -*- coding: utf-8 -*-
"""计划明细 ↔ 异常明细深度双向联动回归测试：
1. 异常明细表头/导出/模板统一为「主管」，同时兼容历史「解决人」表头导入；
2. 定位键 (管段号, 主管) 双向自动同步：
   - 计划明细 实际完成日期 ↔ 异常明细 实际完成日期（含完工、关闭、清空、回退、批量导入）；
   - 异常大类 / 异常小类 / 异常描述 双向自动同步；
   - 遵守既有填写规范 (exc_rules)，非法组合被拦截且两侧不污染；
   - 同管段号不同主管互不干扰。
"""
import os, sys, sqlite3

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from server import exc, plan

c = sqlite3.connect(':memory:')
c.row_factory = sqlite3.Row
exc.init_exc_db(c)
plan.init_plan_db(c)

ok = fail = 0


def check(name, cond, detail=''):
    global ok, fail
    if cond:
        ok += 1
        print('PASS', name)
    else:
        fail += 1
        print('FAIL', name, detail)


# 0. 表头统一为「主管」
check('exc.FIELDS 使用「主管」替代「解决人」', '主管' in exc.FIELDS and '解决人' not in exc.FIELDS)
check('exc.IMPORT_REQUIRED 使用「主管」', '主管' in exc.IMPORT_REQUIRED and '解决人' not in exc.IMPORT_REQUIRED)

# 启用填写规范
exc.set_rules(c, [('人', '前道工序'), ('人', '焊工不足'), ('料', '缺料'), ('机', '设备故障')])

# 1. 计划创建（无异常）+ 异常创建同键 → 异常自动反向同步到计划并绑定 exc_id
prow, perrs, pact = plan.create_item(c, {
    '项目号': 'F502', '管段号': 'SYNC-01', '计划完成日期': '2026-12-10', '主管': '张主管'
}, '测试员')
check('创建普通计划成功', prow is not None and not perrs and pact == 'none')

eid1 = exc.insert_row(c, {
    '项目': 'F502', '提出日期': '2026-12-08', '提出人': '调度', '管段号': 'SYNC-01',
    '异常大类': '料', '异常小类': '缺料', '异常描述': '法兰未到货',
    '主管': '张主管', '要求完成日期': '2026-12-10', 'creator': '调度'
})
c.commit()
p_after = plan.all_rows(c)[0]
check('异常创建后按(管段号+主管)反向同步分类与描述到计划',
      p_after['cat1'] == '料' and p_after['cat2'] == '缺料' and p_after['descr'] == '法兰未到货')
check('异常创建后自动补绑计划 exc_id', p_after['exc_id'] == eid1)

# 2. 计划明细填写实际完成日期 → 异常明细自动更新实完成并关闭
prow2, perrs2, pact2 = plan.update_item(c, prow['id'], {'实际完成日期': '2026-12-09'}, '张主管')
e_after = [r for r in exc.all_rows(c) if r['id'] == eid1][0]
check('计划更新实际完成日期 → 异常实完成自动同步',
      not perrs2 and e_after['done_date'] == '2026-12-09' and e_after['status'] == '已关闭',
      e_after)

# 3. 计划明细清空实际完成日期 → 异常明细同步清空
plan.update_item(c, prow['id'], {'实际完成日期': ''}, '张主管')
e_cleared = [r for r in exc.all_rows(c) if r['id'] == eid1][0]
check('计划清空实际完成日期 → 异常实完成同步清空', e_cleared['done_date'] == '', e_cleared)

# 4. 异常明细批量关闭 → 计划明细实际完成日期自动更新
n_closed = exc.close_rows(c, [eid1], '张主管', done_date='2026-12-11', note='已到货焊完')
c.commit()
p_closed = [r for r in plan.all_rows(c) if r['id'] == prow['id']][0]
check('异常批量关闭 → 计划实际完成日期自动同步',
      n_closed == 1 and p_closed['actual_date'] == '2026-12-11' and p_closed['plan_status'] == '延期完成',
      p_closed)

# 5. 异常明细修改大类/小类/描述（合规） → 计划明细自动同步
exc.update_row(c, eid1, {'异常大类': '人', '异常小类': '焊工不足', '异常描述': '氩弧焊工短缺'}, '张主管', 'edit-sync-1')
c.commit()
p_cat = [r for r in plan.all_rows(c) if r['id'] == prow['id']][0]
check('异常修改大类/小类/描述 → 计划自动同步',
      p_cat['cat1'] == '人' and p_cat['cat2'] == '焊工不足' and p_cat['descr'] == '氩弧焊工短缺',
      p_cat)

# 6. 计划明细修改大类/小类（合规） → 异常明细自动同步
_, perrs3, _ = plan.update_item(c, prow['id'], {'异常大类': '机', '异常小类': '设备故障'}, '张主管')
e_cat = [r for r in exc.all_rows(c) if r['id'] == eid1][0]
check('计划修改大类/小类 → 异常自动同步',
      not perrs3 and e_cat['cat1'] == '机' and e_cat['cat2'] == '设备故障',
      e_cat)

# 7. 计划明细修改为不合规组合 → 被填写规范拦截且两侧不污染
_, perrs_bad, _ = plan.update_item(c, prow['id'], {'异常大类': '料', '异常小类': '设备故障'}, '张主管')
e_keep = [r for r in exc.all_rows(c) if r['id'] == eid1][0]
check('计划非法分类组合被填写规范拦截', bool(perrs_bad) and e_keep['cat1'] == '机' and e_keep['cat2'] == '设备故障')

# 8. 异常侧按批次回退 → 计划侧同步回退
rbatch = 'edit-sync-revert'
exc.update_row(c, eid1, {'实际完成日期': '2026-12-12'}, '张主管', rbatch)
c.commit()
check('异常改实完成同步至计划(2026-12-12)',
      [r for r in plan.all_rows(c) if r['id'] == prow['id']][0]['actual_date'] == '2026-12-12')
exc.revert_batch(c, rbatch, '张主管')
check('异常回退批次 → 计划实际完成日期同步回退至 2026-12-11',
      [r for r in plan.all_rows(c) if r['id'] == prow['id']][0]['actual_date'] == '2026-12-11')

# 9. 同管段号不同主管互不干扰
prow_other, _, _ = plan.create_item(c, {
    '项目号': 'F502', '管段号': 'SYNC-01', '计划完成日期': '2026-12-10', '主管': '李主管'
}, '测试员')
exc.update_row(c, eid1, {'实际完成日期': '2026-12-13'}, '张主管', 'edit-sync-2')
c.commit()
p_other = [r for r in plan.all_rows(c) if r['id'] == prow_other['id']][0]
check('同管段号不同主管互不干扰', p_other['actual_date'] == '' and p_other['cat1'] == '')

# 10. 计划明细批量完工 → 同步关闭异常明细；且兼容历史「解决人」导入更新
prow3, _, pact3 = plan.create_item(c, {
    '项目号': 'F503', '管段号': 'SYNC-02', '计划完成日期': '2026-12-14', '主管': '王主管',
    '异常大类': '料', '异常小类': '缺料', '异常描述': '弯头缺货'
}, '测试员')
check('计划填齐三项自动转异常', pact3 == 'created' and prow3['exc_id'])
n_comp = plan.complete_rows(c, [prow3['id']], '王主管', actual_date='2026-12-14')
c.commit()
e3 = [r for r in exc.all_rows(c) if r['id'] == prow3['exc_id']][0]
check('计划批量完工 → 对应异常自动关闭',
      n_comp == 1 and e3['done_date'] == '2026-12-14' and e3['status'] == '已关闭', e3)

# 导出异常明细表头应为「主管」
head, _, recs = exc.parse_xlsx(exc.build_export_xlsx(exc.all_rows(c)))
check('导出异常明细表头为「主管」且无「解决人」', '主管' in head and '解决人' not in head, head)
# 兼容旧模板「解决人」批量导入更新，且反向同步计划明细
a_leg, u_leg, f_leg, _ = exc.bulk_insert(c, [{
    '管段号': 'SYNC-02', '解决人': '王主管', '实际完成日期': '2026-12-15'
}], '测试员', upsert=True)
p3_after = [r for r in plan.all_rows(c) if r['id'] == prow3['id']][0]
check('兼容旧表头「解决人」重导更新并反向同步计划',
      a_leg == 0 and u_leg == 1 and not f_leg and p3_after['actual_date'] == '2026-12-15',
      (a_leg, u_leg, f_leg, p3_after))

# 11. 同管段号+同工程师存在多条不同计划完成日期时，异常关闭仅回写绑定/最新那条，不污染历史日期行
p_old, e_old, _ = plan.create_item(c, {
    '项目号': 'F504', '管段号': 'MULTI-01', '计划完成日期': '2026-12-01', '主管': '周工'
}, '测试员')
p_new, e_new, _ = plan.create_item(c, {
    '项目号': 'F504', '管段号': 'MULTI-01', '计划完成日期': '2026-12-10', '主管': '周工',
    '异常大类': '料', '异常小类': '缺料', '异常描述': '阀门延迟'
}, '测试员')
check('同管段同工程师不同计划日期可并存', p_old and p_new and not e_old and not e_new and p_new['exc_id'])
exc.close_rows(c, [p_new['exc_id']], '周工', done_date='2026-12-11')
c.commit()
rows_multi = {r['id']: r for r in plan.all_rows(c) if r['pipe_no'] == 'MULTI-01'}
check('异常关闭仅回写绑定/最新日计划，不污染历史日期行',
      rows_multi[p_new['id']]['actual_date'] == '2026-12-11' and rows_multi[p_old['id']]['actual_date'] == '',
      rows_multi)

# 12. 跨周期新异常不撞历史已关闭异常：上周异常已关闭后，本周滚入新日计划填异常应新建异常，且不污染上周日计划
p_w1, e_w1, act_w1 = plan.create_item(c, {
    '项目号': 'F504', '管段号': 'ROLL-EXC-01', '计划完成日期': '2026-12-12', '主管': '周工',
    '异常大类': '料', '异常小类': '缺料', '异常描述': '上周缺料'
}, '测试员')
exc.close_rows(c, [p_w1['exc_id']], '周工', done_date='2026-12-13')
c.commit()
p_w2, e_w2, act_w2 = plan.create_item(c, {
    '项目号': 'F504', '管段号': 'ROLL-EXC-01', '计划完成日期': '2026-12-20', '主管': '周工',
    '异常大类': '人', '异常小类': '焊工不足', '异常描述': '本周缺焊工'
}, '测试员')
old_exc = [r for r in exc.all_rows(c) if r['id'] == p_w1['exc_id']][0]
new_exc = [r for r in exc.all_rows(c) if r['id'] == p_w2['exc_id']][0]
check('跨周期新日计划填异常不覆写上周已关闭异常，自动新建本周异常',
      p_w2 and not e_w2 and act_w2 == 'created' and p_w2['exc_id'] != p_w1['exc_id']
      and old_exc['descr'] == '上周缺料' and old_exc['done_date'] == '2026-12-13'
      and new_exc['descr'] == '本周缺焊工' and new_exc['done_date'] == '',
      (p_w1, p_w2, old_exc, new_exc))

print(f'RESULT {"OK" if fail == 0 else "FAIL"} {ok}/{ok + fail}')
sys.exit(1 if fail else 0)
