# -*- coding: utf-8 -*-
"""周计划导入、上周五~本周四日计划分解遗漏校验、项目海工/商船类型与寸径/重量匹配回归测试。"""
import io
import os
import sqlite3
import sys
from datetime import date, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from server import exc, plan


def make_db():
    c = sqlite3.connect(':memory:')
    c.row_factory = sqlite3.Row
    exc.init_exc_db(c)
    plan.init_plan_db(c)
    return c


def test_fri_thu_cycle():
    # 周四 2026-12-17 -> 上周五 2026-12-11 ~ 本周四 2026-12-17
    assert plan.fri_thu_cycle(date(2026, 12, 17)) == ('2026-12-11', '2026-12-17')
    # 周五 2026-12-11 -> 2026-12-11 ~ 2026-12-17
    assert plan.fri_thu_cycle(date(2026, 12, 11)) == ('2026-12-11', '2026-12-17')
    # 周三 2026-12-16 -> 2026-12-11 ~ 2026-12-17
    assert plan.fri_thu_cycle(date(2026, 12, 16)) == ('2026-12-11', '2026-12-17')
    # 周五 2026-12-18 -> 新周期 2026-12-18 ~ 2026-12-24
    assert plan.fri_thu_cycle(date(2026, 12, 18)) == ('2026-12-18', '2026-12-24')


def test_project_types_offshore_and_merchant():
    c = make_db()
    # 支持对象形式设置海工/商船
    n = exc.set_project_rules(c, [
        {'project_no': 'F502HULL', 'project_type': '海工'},
        {'project_no': 'S416-1', 'project_type': '商船'},
        {'project_no': 'F450TOPSIDE'},  # 缺省默认海工
    ])
    assert n == 3
    projs, on = exc.get_project_rules(c)
    assert on and set(projs) == {'F502HULL', 'S416-1', 'F450TOPSIDE'}
    pt = exc.get_project_types(c)
    assert pt['F502HULL'] == '海工'
    assert pt['S416-1'] == '商船'
    assert pt['F450TOPSIDE'] == '海工'

    # 兼容旧字符串列表保存时保留既有项目类型
    exc.set_project_rules(c, ['F502HULL', 'S416-1'])
    pt2 = exc.get_project_types(c)
    assert pt2['S416-1'] == '商船'
    assert pt2['F502HULL'] == '海工'


def test_weekly_import_serial_date_audit_and_qty_match():
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(plan.WEEKLY_HEADERS)
    # 含正常日期与 Excel 序列号日期 (46374 -> 2026-12-18, 下周期; 46370 -> 2026-12-14, 本周期)
    ws.append([1, 'F502HULL', '2026-12-07', 'NA', 'L300', 'L300-49-SP1', 2, 12.5, None,
               'DNV III', '316L', '成品管', '船坞D', 'NA', '下料-组对', '示例主管A', '2026-12-12', ''])
    ws.append([2, 'F502HULL', '2026-12-07', 'NA', 'L300', 'L300-49-SP1', 2, 12.5, None,
               'DNV III', '316L', '成品管', '船坞D', 'NA', '焊前-焊后', '王云龙', 46370, ''])
    ws.append([3, 'S416-1', '2026-12-08', 'NA', 'B101', 'B101-01-SP1', 4, None, 1850.0,
               'CCS', 'CS', '成品管', '总段', 'NA', '焊前-焊后', '王云龙', '2026-12-15', ''])
    # 下周期 (2026-12-18) 不应计入 12-11~12-17 校验
    ws.append([4, 'F502HULL', '2026-12-10', 'NA', 'L300', 'L300-99-SP1', 3, 20.0, None,
               'DNV III', '316L', '成品管', '船坞D', 'NA', '下料-组对', '示例主管A', 46374, ''])

    buf = io.BytesIO()
    wb.save(buf)
    head, recs = plan.parse_weekly_xlsx(buf.getvalue())
    assert len(recs) == 4
    assert recs[1]['plan_date'] == '2026-12-14'
    assert recs[3]['plan_date'] == '2026-12-18'

    c = make_db()
    res = plan.import_weekly_items(c, recs, who='测试员')
    assert res['added'] == 4 and res['updated'] == 0 and res['failed_count'] == 0
    # 幂等重导应走 update 而不重复插入
    res2 = plan.import_weekly_items(c, recs, who='测试员')
    assert res2['added'] == 0 and res2['updated'] == 4

    # 录入部分日计划：示例主管A已分解 L300-49-SP1，王云龙仅分解了 L300-49-SP1，遗漏了 B101-01-SP1
    plan.create_item(c, {'项目号': 'F502HULL', '管段号': 'L300-49-SP1', '计划完成日期': '2026-12-12', '主管': '示例主管A'}, '测试员')
    plan.create_item(c, {'项目号': 'F502HULL', '管段号': 'L300-49-SP1', '计划完成日期': '2026-12-14', '主管': '王云龙'}, '测试员')

    # 验证 all_rows 自动按管段号匹配到预制寸径（不去重出错、也不重复翻倍）
    rows = plan.all_rows(c)
    assert len(rows) == 2
    assert all(r['prefab_inch'] == 12.5 for r in rows)

    # 模拟周四 2026-12-17 07:00 校验上周五(12-11)~本周四(12-17)
    audit = plan.run_weekly_audit(c, ref_date=date(2026, 12, 17), trigger_type='scheduled', who='系统定时', save=True)
    assert audit['cycle_start'] == '2026-12-11'
    assert audit['cycle_end'] == '2026-12-17'
    assert audit['total_weekly'] == 3  # 第 4 条 12-18 属于下周期，不在本周期内
    assert audit['total_decomposed'] == 2
    assert audit['total_missing'] == 1
    sup_map = {s['supervisor']: s for s in audit['supervisors']}
    assert sup_map['示例主管A']['missing_count'] == 0
    assert sup_map['王云龙']['missing_count'] == 1
    assert sup_map['王云龙']['missing_items'][0]['pipe_no'] == 'B101-01-SP1'

    # 实时校验口径（本次改动：get_weekly_audit 不再读旧快照，打开即实时计算）
    snap = plan.get_weekly_audit(c, ref_date=date(2026, 12, 17))
    assert snap['from_snapshot'] is False
    assert snap['total_missing'] == 1




def test_cross_cycle_decomposition_isolated():
    """跨周期隔离回归：上周日计划已分解的同一管段，不得计入本周期周计划的已分解状态。"""
    c = make_db()
    # 本周期 2026-12-18 ~ 2026-12-24 的高优先级周计划
    plan.import_weekly_items(c, [{
        'project_no': 'F502HULL',
        'pipe_no': 'ROLL-01-SP1',
        'task_item': '下料-组对',
        'owner': '示例主管A',
        'plan_date': '2026-12-22',
        'priority': '高',
    }], who='测试员')
    # 仅存在上一周期（2026-12-11 ~ 2026-12-17）的同管段+同主管日计划
    row_prev, errs, _ = plan.create_item(c, {
        '项目号': 'F502HULL',
        '管段号': 'ROLL-01-SP1',
        '计划完成日期': '2026-12-14',
        '主管': '示例主管A',
    }, '测试员')
    assert row_prev and not errs

    # 1) run_weekly_audit: 本周期必须判为未分解
    audit = plan.run_weekly_audit(c, ref_date=date(2026, 12, 22), save=False)
    assert audit['total_weekly'] == 1
    assert audit['total_decomposed'] == 0
    assert audit['total_missing'] == 1

    # 2) list_weekly_items: 本周期明细必须标注未分解且不带上周日期
    lst = plan.list_weekly_items(c, cycle='current', ref_date=date(2026, 12, 22))
    assert len(lst['rows']) == 1
    assert lst['rows'][0]['decomposed'] is False
    assert lst['rows'][0]['day_plan_date'] == ''

    # 3) get_weekly_priority_board: 高优先级看板必须判为未分解（stage=undecomposed）
    board = plan.get_weekly_priority_board(c, cycle='current', ref_date=date(2026, 12, 22))
    assert len(board['items']) == 1
    assert board['items'][0]['decomposed'] is False
    assert board['items'][0]['stage'] == 'undecomposed'

    # 补录本周期（2026-12-21）日计划后，三处均应变为已分解
    row_cur, errs2, _ = plan.create_item(c, {
        '项目号': 'F502HULL',
        '管段号': 'ROLL-01-SP1',
        '计划完成日期': '2026-12-21',
        '主管': '示例主管A',
    }, '测试员')
    assert row_cur and not errs2

    audit2 = plan.run_weekly_audit(c, ref_date=date(2026, 12, 22), save=False)
    assert audit2['total_decomposed'] == 1 and audit2['total_missing'] == 0

    lst2 = plan.list_weekly_items(c, cycle='current', ref_date=date(2026, 12, 22))
    assert lst2['rows'][0]['decomposed'] is True
    assert lst2['rows'][0]['day_plan_date'] == '2026-12-21'

    board2 = plan.get_weekly_priority_board(c, cycle='current', ref_date=date(2026, 12, 22))
    assert board2['items'][0]['decomposed'] is True
    assert board2['items'][0]['day_plan_date'] == '2026-12-21'




def test_weekly_rollover_preserves_history_and_project_scoped_exc():
    """Fix #1 & #5 回归：
    1. 周计划跨周期滚入同一 (project_no, pipe_no, task_item, owner) 保留上周历史并新增本周记录，且不误触非管理员锁定期拦截；
    2. 高优先级看板异常兜底按 (project_no, pipe_no) 隔离，不同项目同名管段不误挂阻塞。"""
    c = make_db()
    # 使用相对 date.today() 的上周与本周周期，确保任意日期运行都不被历史锁定期误伤
    today = date.today()
    cur_start_s, _ = plan.fri_thu_cycle(today)
    cur_start = date.fromisoformat(cur_start_s)
    prev_mid = (cur_start - timedelta(days=3)).isoformat()
    cur_mid_d = cur_start + timedelta(days=2)
    cur_mid = cur_mid_d.isoformat()
    cur_raise = cur_start.isoformat()
    cur_due = (cur_start + timedelta(days=3)).isoformat()

    # 上周期周计划（管理员/导入无锁定期限制）
    r1 = plan.import_weekly_items(c, [{
        'project_no': 'F502HULL', 'pipe_no': 'ROLL-WK-01', 'task_item': '下料-组对',
        'owner': '示例主管A', 'plan_date': prev_mid, 'priority': '高',
    }], who='测试员')
    assert r1['added'] == 1 and r1['failed_count'] == 0

    # 本周期以非管理员身份滚入同一管段，不应覆盖上周记录也不应被锁定期误拦
    editor = {'role': 'editor', 'name': '示例主管A'}
    r2 = plan.import_weekly_items(c, [{
        'project_no': 'F502HULL', 'pipe_no': 'ROLL-WK-01', 'task_item': '下料-组对',
        'owner': '示例主管A', 'plan_date': cur_mid, 'priority': '高',
    }], who='示例主管A', actor=editor)
    assert r2['added'] == 1 and r2['updated'] == 0 and r2['failed_count'] == 0, r2
    cnt = c.execute("SELECT COUNT(*) FROM weekly_plan_items WHERE pipe_no='ROLL-WK-01'").fetchone()[0]
    assert cnt == 2

    # Fix #5：另一项目 S416-1 存在同名管段 ROLL-WK-01 的未关闭异常（不同主管），不得挂到 F502HULL 看板阻塞
    plan.create_item(c, {
        '项目号': 'F502HULL', '管段号': 'ROLL-WK-01', '计划完成日期': cur_mid, '主管': '示例主管A'
    }, '测试员')
    exc.insert_row(c, {
        '项目': 'S416-1', '提出日期': cur_raise, '提出人': '调度', '管段号': 'ROLL-WK-01',
        '异常大类': '料', '异常小类': '缺料', '异常描述': '他项目缺料',
        '主管': '其他主管', '要求完成日期': cur_due, 'creator': '调度'
    })
    c.commit()
    board = plan.get_weekly_priority_board(c, cycle='current', ref_date=cur_mid_d)
    assert len(board['items']) == 1
    assert board['items'][0]['has_blocker'] is False, board['items'][0]
    assert board['items'][0]['open_exc_count'] == 0
    dm = board['daily_matrix']
    assert dm['grand']['total'] == 1 and dm['grand']['scheduled_total'] == 1
    assert dm['rows'][0]['scheduled_total'] == sum(ct['total'] for ct in dm['col_totals'].values())




def test_non_iso_date_format_decomposition_match():
    """历史存量或外部导入若存在 YYYY/M/D 或带时间戳的 plan_date，周期内分解校验仍应正确识别。"""
    c = make_db()
    admin = {'role': 'admin', 'name': '管理员'}
    # 本周期 2026-12-18 ~ 2026-12-24
    plan.import_weekly_items(c, [
        {'project_no': 'F502HULL', 'pipe_no': 'FMT-01', 'task_item': '下料-组对',
         'owner': '示例主管A', 'plan_date': '2026-12-22', 'priority': '高'},
        {'project_no': 'F502HULL', 'pipe_no': 'FMT-02', 'task_item': '下料-组对',
         'owner': '示例主管A', 'plan_date': '2026-12-24', 'priority': '高'},
    ], who='管理员', actor=admin)
    # 模拟历史非标准格式写入 plan_items：斜杠格式 & 带时间后缀（且落在周期最后一天）
    c.execute(
        "INSERT INTO plan_items(project_no, pipe_no, plan_date, actual_date, supervisor, creator, created_at, updated_at) "
        "VALUES('F502HULL', 'FMT-01', '2026/12/21', '', '示例主管A', '测试', '2026-12-20 08:00:00', '2026-12-20 08:00:00')"
    )
    c.execute(
        "INSERT INTO plan_items(project_no, pipe_no, plan_date, actual_date, supervisor, creator, created_at, updated_at) "
        "VALUES('F502HULL', 'FMT-02', '2026-12-24 00:00:00', '', '示例主管A', '测试', '2026-12-20 08:00:00', '2026-12-20 08:00:00')"
    )
    c.commit()

    aud = plan.get_weekly_audit(c, ref_date=date(2026, 12, 22))
    assert aud['total_weekly'] == 2 and aud['total_decomposed'] == 2 and aud['total_missing'] == 0, aud

    wl = plan.list_weekly_items(c, cycle='current', ref_date=date(2026, 12, 22))
    assert wl['total'] == 2 and wl['decomposed_count'] == 2 and wl['missing_count'] == 0, wl

    pb = plan.get_weekly_priority_board(c, cycle='current', ref_date=date(2026, 12, 22))
    assert pb['summary']['total'] == 2 and pb['summary']['undecomposed'] == 0, pb['summary']



def test_weekly_audit_cycle_selection_and_cycles_list():
    """验证 weekly_audit 支持按指定周周期查询未分解，并返回周计划+日计划合并去重后的周期下拉列表。"""
    c = make_db()
    admin = {'name': '管理员', 'role': 'admin'}
    # 上周期 2026-12-11 ~ 2026-12-17：2条周计划，仅分解1条
    # 本周期 2026-12-18 ~ 2026-12-24：1条周计划，未分解
    plan.import_weekly_items(c, [
        {'project_no': 'F502HULL', 'pipe_no': 'CYC-PREV-1', 'task_item': '下料-组对',
         'owner': '示例主管A', 'plan_date': '2026-12-14'},
        {'project_no': 'F502HULL', 'pipe_no': 'CYC-PREV-2', 'task_item': '下料-组对',
         'owner': '示例主管A', 'plan_date': '2026-12-15'},
        {'project_no': 'F502HULL', 'pipe_no': 'CYC-CUR-1', 'task_item': '下料-组对',
         'owner': '示例主管A', 'plan_date': '2026-12-22'},
    ], who='管理员', actor=admin)
    plan.create_item(c, {
        '项目号': 'F502HULL', '管段号': 'CYC-PREV-1',
        '计划完成日期': '2026-12-14', '主管': '示例主管A',
    }, '管理员')
    # 仅存在日计划的下周期 2026-12-25 ~ 2026-12-31，也应出现在可选周期列表中
    plan.create_item(c, {
        '项目号': 'F502HULL', '管段号': 'CYC-NEXT-1',
        '计划完成日期': '2026-12-26', '主管': '示例主管A',
    }, '管理员')

    cur = plan.get_weekly_audit(c, ref_date=date(2026, 12, 22))
    assert cur['current_cycle'] == '2026-12-18~2026-12-24', cur
    assert cur['active_cycle'] == '2026-12-18~2026-12-24', cur
    assert cur['total_weekly'] == 1 and cur['total_missing'] == 1, cur
    cyc_keys = [x['start'] + '~' + x['end'] for x in cur['cycles']]
    assert '2026-12-25~2026-12-31' in cyc_keys, cyc_keys
    assert '2026-12-18~2026-12-24' in cyc_keys, cyc_keys
    assert '2026-12-11~2026-12-17' in cyc_keys, cyc_keys

    prev = plan.get_weekly_audit(c, ref_date=date(2026, 12, 22), cycle='2026-12-11~2026-12-17')
    assert prev['active_cycle'] == '2026-12-11~2026-12-17', prev
    assert prev['current_cycle'] == '2026-12-18~2026-12-24', prev
    assert prev['total_weekly'] == 2 and prev['total_decomposed'] == 1 and prev['total_missing'] == 1, prev


if __name__ == '__main__':
    test_fri_thu_cycle()
    test_project_types_offshore_and_merchant()
    test_weekly_import_serial_date_audit_and_qty_match()
    test_cross_cycle_decomposition_isolated()
    test_weekly_rollover_preserves_history_and_project_scoped_exc()
    test_non_iso_date_format_decomposition_match()
    test_weekly_audit_cycle_selection_and_cycles_list()
    print('ALL WEEKLY PLAN & MATRIX TESTS PASSED')
