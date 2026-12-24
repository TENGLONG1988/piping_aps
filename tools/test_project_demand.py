# -*- coding: utf-8 -*-
"""项目看板需求计划导入与安装需求日期升序排序单元测试。"""
import io
import sqlite3
import sys
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server import app, project as pj, project_demand as pdm

pj.install_routes(app)
pdm.install_routes(app)


def _make_spools_workbook(rows):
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


def _make_demand_workbook(rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append([
        '分段号', '预制托盘号', '项目计划开始日期', '项目计划完成日期', '安装需求日期',
        '安装场地', '切割开始', '小组预制完成', '大组上胎', '分段下胎', '分段涂装开始',
    ])
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def run_tests():
    c = sqlite3.connect(':memory:')
    pj.init_project_db(c)

    rows = [
        ['H000', 'H000/HB00', 'H000/HB00/B10A', 'H000/HB00/B10A/B101', 'SP-A1', '0', '成品管', 'LR III', '涂装前B',
         'PAL-A', 'C.S', 2000, 50.0, '热浸锌', '热浸锌', 'S3', 0.5, 0.6, 150, 'CTA', 'PCST80C', 0, '10', '45', '10', '45',
         0, 0, 0, 0, '15', '', 'Y', '2026-12-01', '', '', '', '', '', '', '', '', ''],
        ['E000', 'E000/E400', 'E000/E400/E40A', 'E000/E400/E40A/E401', 'SP-B1', '0', '成品管', 'LR III', '涂装前B',
         'PAL-B', 'C.S', 1500, 30.0, '热浸锌', '热浸锌', 'S3', 0.3, 0.4, 50, 'ELA', 'PCST40C', 0, '10', '45', '10', '45',
         0, 0, 0, 0, '15', '', 'Y', '2026-12-02', '', '', '', '', '', '', '', '', ''],
        ['E000', 'E000/E400', 'E000/E400/E40A', 'E000/E400/E40A/E402', 'SP-C1', '0', '成品管', 'LR III', '涂装前B',
         'PAL-C', 'SS', 1200, 20.0, '钝化', '钝化', 'S1', 0.2, 0.3, 100, 'BAA', 'PSS22053C', 0, '10', '45', '10', '45',
         0, 0, 0, 0, '0', '', 'Y', '2026-12-03', '', '', '', '', '', '', '', '', ''],
        ['E000', 'E000/E400', 'E000/E400/E40A', 'E000/E400/E40A/E402', 'SP-C2', '0', '成品管', 'LR III', '涂装前B',
         'PAL-C', 'SS', 1100, 18.0, '钝化', '钝化', 'S1', 0.2, 0.3, 100, 'BAA', 'PSS22053C', 0, '10', '45', '10', '45',
         0, 0, 0, 0, '0', '', 'Y', '2026-12-04', '', '', '', '', '', '', '', '', ''],
    ]
    data_sp = _make_spools_workbook(rows)
    pj.execute_full_import(c, 'S416-1', 'spools.xlsx', data_sp, who='tester')

    # 空数据模板应给出清晰提示
    try:
        pdm.parse_demand_plan_xlsx(_make_demand_workbook([]))
        raise AssertionError('Expected ValueError for header-only demand workbook')
    except ValueError as e:
        assert '未解析到有效需求计划行' in str(e)

    # 46366 -> 2026-12-10，验证同托盘多行取更早日期与 Excel 序列号解析
    dem_rows = [
        ['E401', 'PAL-B', '2026-11-01', '2026-12-30', '2026/12/20', '船台1', '', '', '', '', ''],
        ['E402', 'PAL-C', '2026-11-01', '2026-12-30', '2026-12-15', '船台2', '', '', '', '', ''],
        ['E402', 'PAL-C', '2026-11-01', '2026-12-30', 46366, '船台2', '', '', '', '', ''],
        ['X999', 'PAL-FUTURE', '2026-11-01', '2027-01-20', '2027-01-15', '船台3', '', '', '', '', ''],
    ]
    data_dem = _make_demand_workbook(dem_rows)

    prev = pdm.preview_demand_plan_import(c, 'S416-1', 'S416-1管段需求计划.xlsx', data_dem)
    assert prev['total_rows'] == 3 and prev['dup_merged_cnt'] == 1
    assert prev['matched_pallets'] == 2 and prev['matched_spools'] == 3 and prev['unmatched_pallets'] == 1
    assert prev['date_min'] == '2026-12-10' and prev['date_max'] == '2027-01-15'

    res = pdm.execute_demand_plan_import(c, 'S416-1', 'S416-1管段需求计划.xlsx', data_dem, who='tester')
    assert res['matched_pallets'] == 2 and res['matched_spools'] == 3

    # 1) 管段明细按安装需求日期升序（空值置底）
    sp_res = pj.query_spools(c, 'S416-1', mode='spool')
    sp_order = [(x['spool_no'], x['install_req_date']) for x in sp_res['items']]
    assert sp_order == [
        ('SP-C1', '2026-12-10'),
        ('SP-C2', '2026-12-10'),
        ('SP-B1', '2026-12-20'),
        ('SP-A1', ''),
    ], f'Unexpected spool order: {sp_order}'

    # 2) 托盘聚合按安装需求日期升序（空值置底）
    pal_res = pj.query_spools(c, 'S416-1', mode='pallet')
    pal_order = [(x['fab_pallet'], x['install_req_date']) for x in pal_res['items']]
    assert pal_order == [
        ('PAL-C', '2026-12-10'),
        ('PAL-B', '2026-12-20'),
        ('PAL-A', ''),
    ], f'Unexpected pallet order: {pal_order}'

    # 3) 导出台账包含安装需求日期且按升序排列
    xlsx_s = pj.export_spools_xlsx(c, 'S416-1')
    wb_s = openpyxl.load_workbook(io.BytesIO(xlsx_s))
    ws_s = wb_s.active
    hdr = [ws_s.cell(1, ci).value for ci in range(1, ws_s.max_column + 1)]
    assert '安装需求日期' in hdr
    req_col = hdr.index('安装需求日期') + 1
    exported = [(ws_s.cell(ri, 1).value, ws_s.cell(ri, req_col).value or '') for ri in range(2, ws_s.max_row + 1)]
    assert exported == [
        ('SP-C1', '2026-12-10'),
        ('SP-C2', '2026-12-10'),
        ('SP-B1', '2026-12-20'),
        ('SP-A1', ''),
    ], f'Unexpected exported order: {exported}'

    # 4) 二次全量导入管段后需求日期保持不丢失
    pj.execute_full_import(c, 'S416-1', 'spools_v2.xlsx', data_sp, who='tester')
    pal_res2 = pj.query_spools(c, 'S416-1', mode='pallet')
    assert [(x['fab_pallet'], x['install_req_date']) for x in pal_res2['items']] == pal_order

    # 5) replace=True 清空旧计划覆盖
    dem_replace = _make_demand_workbook([
        ['B101', 'PAL-A', '', '', '2026-12-05', '船台0', '', '', '', '', ''],
    ])
    pdm.execute_demand_plan_import(c, 'S416-1', 'replace.xlsx', dem_replace, who='tester', replace=True)
    pal_res3 = pj.query_spools(c, 'S416-1', mode='pallet')
    assert [(x['fab_pallet'], x['install_req_date']) for x in pal_res3['items']] == [
        ('PAL-A', '2026-12-05'),
        ('PAL-B', ''),
        ('PAL-C', ''),
    ]

    print('ALL PROJECT DEMAND TESTS PASSED!')


if __name__ == '__main__':
    run_tests()
