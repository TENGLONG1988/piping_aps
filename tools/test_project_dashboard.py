# -*- coding: utf-8 -*-
"""项目看板模块单元测试（全量 Diff 导入、班组判定、22 项标准化异常、转发闭环与自动核销）。"""
import io
import sqlite3
import sys
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server import project as pj


def _make_workbook(rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append([
        '*一级区域\nArea No.1', '二级区域/模块号', '总段号/甲板层', '分段号/片体号',
        '*管段号\nSpool No', '*管段版本号', '管段类型', '管道级别', '作业阶段',
        '托盘号(制作)', '*材质', '*管段总长', '重量', '内表面处理', '外表面处理',
        '表面处理工艺路线', '管子内表面积', '管子外表面积', '*通径', '工艺系统代码',
        '管道等级', '绝缘厚度', '设计压力', '设计温度', '工作压力', '工作温度',
        'RT(%)', 'UT(%)', 'MT(%)', 'PT(%)', '车间试压压力', '备注', '是否有效',
        '下料日期', '组对日期', '组对班组', '焊接日期', '焊接班组',
        '放行日期', '放行班组', '放行主管确认时间', '放行质检确认时间', '交接集配时间',
    ])
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def run_tests():
    c = sqlite3.connect(':memory:')
    pj.init_project_db(c)
    # 配置显式管道等级映射规则，验证 Tier 2 TECH_MAT_CLASS_CONFLICT (P0)
    pj.save_project_config(c, {
        'project_no': 'S416-1',
        'team_rule': {
            **pj.DEFAULT_TEAM_RULES['S416-1'],
            'pipe_class_map': {'PSS2*': ['DSS']},
        },
    }, who='tester')

    # 1. 构造 4 根测试管段（含 1 根不制作、1 根 C.S DN150 集萃、1 根 C.S DN50 惠森、1 根 SS DN200 惠森）
    rows_v1 = [
        ['H000', 'H000/HB00', 'H000/HB00/B10A', 'H000/HB00/B10A/B121', 'SP-001', '0', '成品管', 'LR III', '涂装前B',
         'PAL-1', 'C.S', 2000, 0, '热浸锌', '热浸锌', 'S3', 0.5, 0.6, 150, 'CTA', 'PCST80C', 0, '10', '45', '10', '45',
         0, 0, 0, 0, '15', '', 'Y', '2026-12-01', '2026-12-05', '机管-集萃内场-组对-朱起全班组',
         '2026-12-08', '机管-集萃内场-焊接-菅秀华班组', '2026-12-10', '机管-集萃内场-放行-马骥班组', '', '', '2026-12-09'],
        ['E000', 'E000/E400', 'E000/E400/E40A', 'E000/E400/E40A/E401', 'SP-002', '0', '成品管', 'LR II', '填入安装阶段代码',
         'PAL-2', 'C.S', 1500, 12.5, '酸洗磷化', '油漆', '', 0.2, 0.3, 50, 'ELA', 'PCST40C', 20, '10', '45', '10', '-100000',
         10, 0, 10, 0, '15', '', 'Y', '2026-12-01', '', '', '', '', '', '', '', '', ''],
        ['E000', 'E000/E400', 'E000/E400/E40A', 'E000/E400/E40A/E401', 'SP-003', '0', '成品管（穿舱件）', 'LR III', '涂装前B',
         'PAL-2', 'SS', 1200, 35.0, '钝化', '钝化', 'S1', 0.3, 0.4, 200, 'BAA', 'PSS22053C', 0, '10', '45', '10', '45',
         0, 0, 0, 0, '0', '', 'Y', '2026-12-20', '2026-12-21', '机管-惠森内场-组对-赵章结班组',
         '2026-12-22', '机管-惠森内场-焊接-王永库班组', '2026-12-23', '机管-惠森内场-放行-赵章结班组', '2026-12-23', '2026-12-23', '2026-12-23'],
        ['E000', 'E000/E400', 'E000/E400/E40A', 'E000/E400/E40A/E401', 'SP-004', '0', '成品管', 'LR III', '涂装前B',
         'PAL-2', 'C.S', 1000, 10.0, '热浸锌', '热浸锌', 'S3', 0.1, 0.1, 50, 'LSA', 'PCST40C', 0, '10', '45', '10', '45',
         0, 0, 0, 0, '0', '不制作', 'Y', '', '', '', '', '', '', '', '', '', ''],
    ]
    data_v1 = _make_workbook(rows_v1)

    prev1 = pj.preview_full_import(c, 'S416-1', 'v1.xlsx', data_v1)
    assert prev1['total_rows'] == 4 and prev1['effective_rows'] == 3 and prev1['excluded_rows'] == 1
    assert prev1['team_preview'] == {'集萃班组': 1, '惠森班组': 2}

    imp1 = pj.execute_full_import(c, 'S416-1', 'v1.xlsx', data_v1, who='tester')
    assert imp1['effective_rows'] == 3 and imp1['added_cnt'] == 4

    # 校验标准化异常命中
    ab1 = pj.build_anomalies_board(c, 'S416-1')
    codes_hit = {d['code'] for d in ab1['dictionary'] if d['total'] > 0}
    for must_have in (
        'TECH_WEIGHT_ZERO', 'TECH_MAT_CLASS_CONFLICT', 'TECH_STAGE_PLACEHOLDER',
        'TECH_SURFACE_ROUTE_MISSING', 'TECH_OPER_TEMP_INVALID',
        'PROD_DATE_INVERSION', 'PROD_WIP_OVERDUE_14D',
        'PROD_SHOP_TEST_MISSING', 'QUAL_RELEASE_NO_QC', 'PROD_RELEASE_NO_SUP',
    ):
        assert must_have in codes_hit, f'Missing expected anomaly: {must_have}'

    # 转发 SP-001 零重量异常
    fwd = pj.forward_anomalies(c, {
        'project_no': 'S416-1', 'assignee': '技术张工', 'due_date': '2026-12-30',
        'note': '核对重量', 'filter': {'code': 'TECH_WEIGHT_ZERO'},
    }, who='tester')
    assert fwd['updated'] == 1 and '技术张工' in fwd['wecom_text']

    # 2. 第二次全量导入：修复 SP-001 的重量与日期倒挂，推进 SP-002 组对，移出 SP-004
    rows_v2 = [
        ['H000', 'H000/HB00', 'H000/HB00/B10A', 'H000/HB00/B10A/B121', 'SP-001', '0', '成品管', 'LR III', '涂装前B',
         'PAL-1', 'C.S', 2000, 120.5, '热浸锌', '热浸锌', 'S3', 0.5, 0.6, 150, 'CTA', 'PCST80C', 0, '10', '45', '10', '45',
         0, 0, 0, 0, '15', '', 'Y', '2026-12-01', '2026-12-05', '机管-集萃内场-组对-朱起全班组',
         '2026-12-08', '机管-集萃内场-焊接-菅秀华班组', '2026-12-10', '机管-集萃内场-放行-马骥班组', '2026-12-10', '2026-12-11', '2026-12-12'],
        ['E000', 'E000/E400', 'E000/E400/E40A', 'E000/E400/E40A/E401', 'SP-002', '0', '成品管', 'LR II', '涂装前B',
         'PAL-2', 'C.S', 1500, 12.5, '酸洗磷化', '油漆', 'S3', 0.2, 0.3, 50, 'ELA', 'PCST40C', 20, '10', '45', '10', '45',
         10, 0, 10, 0, '15', '', 'Y', '2026-12-01', '2026-12-24', '机管-惠森内场-组对-赵章结班组', '', '', '', '', '', '', ''],
        ['E000', 'E000/E400', 'E000/E400/E40A', 'E000/E400/E40A/E401', 'SP-003', '0', '成品管（穿舱件）', 'LR III', '涂装前B',
         'PAL-2', 'SS', 1200, 35.0, '钝化', '钝化', 'S1', 0.3, 0.4, 200, 'BAA', 'PSS22053C', 0, '10', '45', '10', '45',
         0, 0, 0, 0, '0', '', 'Y', '2026-12-20', '2026-12-21', '机管-惠森内场-组对-赵章结班组',
         '2026-12-22', '机管-惠森内场-焊接-王永库班组', '2026-12-23', '机管-惠森内场-放行-赵章结班组', '2026-12-23', '2026-12-23', '2026-12-23'],
    ]
    data_v2 = _make_workbook(rows_v2)
    imp2 = pj.execute_full_import(c, 'S416-1', 'v2.xlsx', data_v2, who='tester')
    assert imp2['progressed_cnt'] == 1  # SP-002 cut -> fit
    assert imp2['removed_cnt'] == 1     # SP-004 soft-deleted
    assert imp2['auto_closed_anomalies'] >= 6

    # 校验导出
    xlsx_a = pj.export_anomalies_xlsx(c, 'S416-1')
    wb_a = openpyxl.load_workbook(io.BytesIO(xlsx_a))
    assert '数据异常整改清单' in wb_a.sheetnames and '标准化异常汇总' in wb_a.sheetnames

    xlsx_s = pj.export_spools_xlsx(c, 'S416-1')
    wb_s = openpyxl.load_workbook(io.BytesIO(xlsx_s))
    assert wb_s.active.max_row == 4  # header + 3 effective active spools


    # 3. 审计规则专项回归验证
    # 3a. 刚放行但未交接：不误报未主管/未质检确认；预填班组未完工不误报不配对；10%抽检NDT不误报单根异常；不锈钢无表面处理不误报工艺路线缺失；80mm短管不误报长度异常
    rec_pending = {
        'material': 'SS', 'dn_mm': 50, 'weight_kg': 5.0, 'length_mm': 80,
        'pipe_grade': 'LR III', 'pipe_class': 'PS10', 'working_stage': '涂装前B',
        'in_surface': '', 'out_surface': '无', 'surface_route': '',
        'design_pressure': '', 'design_temp': '', 'operate_temp': '40',
        'rt_pct': 10, 'ut_pct': 0, 'mt_pct': 0, 'pt_pct': 0, 'shop_test_pressure': '0',
        'spool_type': '成品管', 'assigned_team': '惠森班组',
        'cut_date': '2026-12-20', 'fit_date': '2026-12-21', 'fit_team': '惠森班组',
        'weld_date': '2026-12-22', 'weld_team': '惠森班组',
        'release_date': '2026-12-23', 'release_team': '惠森班组',
        'release_sup_date': '', 'release_qc_date': '', 'handover_date': '',
        'ndt_date': '', 'ndt_result': '', 'test_date': '', 'is_excluded': 0,
    }
    hits_pending = {code for code, _ in pj.detect_spool_anomalies(rec_pending, ref_date='2026-12-24', import_today='2026-12-24')}
    assert not hits_pending, f'Expected zero false positives, got {hits_pending}'

    # 3b. 预填派工班组但未完工不报警；已完工无班组才报警
    rec_pre = dict(rec_pending, cut_date='2026-12-20', fit_date='', fit_team='惠森班组', weld_date='', weld_team='', release_date='', release_team='')
    hits_pre = {code for code, _ in pj.detect_spool_anomalies(rec_pre, ref_date='2026-12-24', import_today='2026-12-24')}
    assert 'PROD_DATE_TEAM_UNPAIRED' not in hits_pre

    # 3c. 100% NDT 放行无记录 -> QUAL_NDT_MISSING；主管确认<放行 -> PROD_SUP_DATE_INVERSION；未来日期 -> PROD_FUTURE_DATE；长度=0 -> TECH_LENGTH_EXTREME
    rec_bad = dict(
        rec_pending, rt_pct=100, length_mm=0,
        release_sup_date='2026-12-22', handover_date='2099-01-01',
    )
    hits_bad = {code for code, _ in pj.detect_spool_anomalies(rec_bad, ref_date='2026-12-24', import_today='2026-12-24')}
    for exp in ('QUAL_NDT_MISSING', 'PROD_SUP_DATE_INVERSION', 'PROD_FUTURE_DATE', 'TECH_LENGTH_EXTREME', 'QUAL_RELEASE_NO_QC'):
        assert exp in hits_bad, f'Expected {exp} in {hits_bad}'
    assert 'QUAL_SIGN_DATE_INVERSION' not in hits_bad

    # 3d. 存量数据库旧编码自动迁移验证
    c_mig = sqlite3.connect(':memory:')
    pj.init_project_db(c_mig)
    c_mig.execute(
        "INSERT INTO project_anomalies(project_no, spool_no, anomaly_code, category, anomaly_name, severity, dept, is_active) "
        "VALUES('S416-1','SP-OLD-1','QUAL_RELEASE_NO_SUP','qual','已放行未主管确认','P1','车间主管',1),"
        "('S416-1','SP-OLD-2','QUAL_SHOP_TEST_MISSING','qual','应试压管段放行无试压记录','P0','质量部(QC)',1)"
    )
    c_mig.commit()
    pj.init_project_db(c_mig)
    migrated = dict(c_mig.execute('SELECT spool_no, anomaly_code || ":" || category FROM project_anomalies').fetchall())
    assert migrated == {'SP-OLD-1': 'PROD_RELEASE_NO_SUP:prod', 'SP-OLD-2': 'PROD_SHOP_TEST_MISSING:prod'}, migrated

    print('ALL PROJECT DASHBOARD TESTS PASSED!')


if __name__ == '__main__':
    run_tests()
