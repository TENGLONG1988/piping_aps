# -*- coding: utf-8 -*-
"""项目看板需求计划、托盘聚合未完成下钻、分段结构制作状态与管段明细现场异常匹配回归测试。"""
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
        '材料齐全', '开料日期',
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
    c.executescript("""
CREATE TABLE IF NOT EXISTS exceptions(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 project TEXT, pipe_no TEXT, cat1 TEXT, cat2 TEXT, descr TEXT, status TEXT, done_date TEXT
);
""")

    rows = [
        ['H000', 'H000/HB00', 'H000/HB00/B10A', 'H000/HB00/B10A/B101', 'SP-A1', '0', '成品管', 'LR III', '涂装前B',
         'PAL-A', 'C.S', 2000, 50.0, '热浸锌', '热浸锌', 'S3', 0.5, 0.6, 150, 'CTA', 'PCST80C', 0, '10', '45', '10', '45',
         0, 0, 0, 0, '15', '', 'Y', '2026-11-28', '2026-11-30',
         '2026-12-01', '2026-12-02', '机管-集萃内场-组对-朱起全班组', '2026-12-03', '机管-集萃内场-焊接-菅秀华班组',
         '2026-12-04', '机管-集萃内场-放行-马骥班组', '2026-12-04', '2026-12-04', '2026-12-05'],
        ['E000', 'E000/E400', 'E000/E400/E40A', 'E000/E400/E40A/E401', 'SP-B1', '0', '成品管', 'LR III', '涂装前B',
         'PAL-B', 'C.S', 1500, 30.0, '热浸锌', '热浸锌', 'S3', 0.3, 0.4, 50, 'ELA', 'PCST40C', 0, '10', '45', '10', '45',
         0, 0, 0, 0, '15', '', 'Y', '2026-11-29', '2026-12-01',
         '2026-12-02', '', '', '', '', '', '', '', '', ''],
        ['E000', 'E000/E400', 'E000/E400/E40A', 'E000/E400/E40A/E402', 'SP-C1', '0', '成品管', 'LR III', '涂装前B',
         'PAL-C', 'SS', 1200, 20.0, '钝化', '钝化', 'S1', 0.2, 0.3, 100, 'BAA', 'PSS22053C', 0, '10', '45', '10', '45',
         0, 0, 0, 0, '0', '', 'Y', '2026-12-01', '',
         '', '', '', '', '', '', '', '', '', ''],
        ['E000', 'E000/E400', 'E000/E400/E40A', 'E000/E400/E40A/E402', 'SP-C2', '0', '成品管', 'LR III', '涂装前B',
         'PAL-C', 'SS', 1100, 18.0, '钝化', '钝化', 'S1', 0.2, 0.3, 100, 'BAA', 'PSS22053C', 0, '10', '45', '10', '45',
         0, 0, 0, 0, '0', '', 'Y', '', '',
         '', '', '', '', '', '', '', '', '', ''],
        ['E000', 'E000/E400', 'E000/E400/E40A', 'E000/E400/E40A/E402', 'SP-C3', '0', '成品管', 'LR III', '涂装前B',
         'PAL-C2', 'SS', 1000, 15.0, '钝化', '钝化', 'S1', 0.2, 0.3, 80, 'BAA', 'PSS22053C', 0, '10', '45', '10', '45',
         0, 0, 0, 0, '0', '', 'Y', '2026-12-02', '2026-12-03',
         '', '', '', '', '', '', '', '', '', ''],
    ]
    data_sp = _make_spools_workbook(rows)
    pj.execute_full_import(c, 'S416-1', 'spools.xlsx', data_sp, who='tester')

    c.execute("INSERT INTO exceptions(project, pipe_no, cat1, cat2, descr, status, done_date) VALUES(?,?,?,?,?,?,?)",
              ('S416-1', 'SP-C1', '材料异常', '缺法兰', 'DN100法兰缺货', '处理中', ''))
    c.execute("INSERT INTO exceptions(project, pipe_no, cat1, cat2, descr, status, done_date) VALUES(?,?,?,?,?,?,?)",
              ('S416-1', 'SP-C2', '技术异常', '尺寸冲突', '穿舱坐标待核', '已关闭', '2026-12-10'))
    c.execute("INSERT INTO exceptions(project, pipe_no, cat1, cat2, descr, status, done_date) VALUES(?,?,?,?,?,?,?)",
              ('', 'SP-B1', '生产异常', '待下料', '历史无项目号异常兜底', '处理中', ''))
    c.commit()

    try:
        pdm.parse_demand_plan_xlsx(_make_demand_workbook([]))
        raise AssertionError('Expected ValueError for header-only demand workbook')
    except ValueError as e:
        assert '未解析到有效需求计划行' in str(e)

    dem_rows = [
        ['E401', 'PAL-B', '2026-11-01', '2026-12-30', '2026/12/20', '船台1', '2026-10-10', '2026-11-01', '2026-11-20', '', ''],
        ['E402', 'PAL-C', '2026-11-01', '2026-12-30', '2026-12-15', '船台2', '2026-10-05', '2026-10-25', '2026-11-15', '2026-12-01', '2026-12-08'],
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

    # 1) 托盘聚合：安装需求日期升序 + 7道未完成数 + 分段结构制作状态 + 分段兜底
    pal_res = pj.query_spools(c, 'S416-1', mode='pallet')
    pal_map = {x['fab_pallet']: x for x in pal_res['items']}
    assert [x['fab_pallet'] for x in pal_res['items']] == ['PAL-C', 'PAL-B', 'PAL-A', 'PAL-C2']

    pc = pal_map['PAL-C']
    assert pc['struct_status'] == '分段涂装开始' and pc['struct_date'] == '2026-12-08' and pc['struct_step'] == 5
    assert (pc['un_mat_ready'], pc['un_open'], pc['un_cut'], pc['un_fit'], pc['un_weld'], pc['un_release'], pc['un_handover']) == (1, 2, 2, 2, 2, 2, 2)

    pb = pal_map['PAL-B']
    assert pb['struct_status'] == '大组上胎' and pb['struct_date'] == '2026-11-20' and pb['struct_step'] == 3
    assert (pb['un_mat_ready'], pb['un_open'], pb['un_cut'], pb['un_fit'], pb['un_weld'], pb['un_release'], pb['un_handover']) == (0, 0, 0, 1, 1, 1, 1)

    pa = pal_map['PAL-A']
    assert (pa['un_mat_ready'], pa['un_open'], pa['un_cut'], pa['un_fit'], pa['un_weld'], pa['un_release'], pa['un_handover']) == (0, 0, 0, 0, 0, 0, 0)

    pc2 = pal_map['PAL-C2']
    assert pc2['struct_status'] == '分段涂装开始' and pc2['struct_date'] == '2026-12-08'
    assert (pc2['un_mat_ready'], pc2['un_open'], pc2['un_cut'], pc2['un_handover']) == (0, 0, 1, 1)

    # 2) 下钻一致性校验
    dr_mat = pj.query_spools(c, 'S416-1', mode='spool', pallet='PAL-C', stage='un_mat_ready')
    assert [x['spool_no'] for x in dr_mat['items']] == ['SP-C2']
    dr_open = pj.query_spools(c, 'S416-1', mode='spool', pallet='PAL-C', stage='un_open')
    assert [x['spool_no'] for x in dr_open['items']] == ['SP-C1', 'SP-C2']

    # 3) 管段明细：含材料配齐/已开料/结构状态/未关闭现场异常三列（已关闭不带出）
    sp_res = pj.query_spools(c, 'S416-1', mode='spool')
    sp_map = {x['spool_no']: x for x in sp_res['items']}
    assert sp_map['SP-C1']['mat_ready_date'] == '2026-12-01' and sp_map['SP-C1']['open_date'] == ''
    assert sp_map['SP-C1']['exc_cat1'] == '材料异常' and sp_map['SP-C1']['exc_cat2'] == '缺法兰' and sp_map['SP-C1']['exc_descr'] == 'DN100法兰缺货'
    assert sp_map['SP-C2']['exc_cat1'] == ''
    assert sp_map['SP-B1']['exc_cat1'] == '生产异常' and sp_map['SP-B1']['exc_cat2'] == '待下料'

    # 4) 导出台账包含新列
    xlsx_s = pj.export_spools_xlsx(c, 'S416-1')
    wb_s = openpyxl.load_workbook(io.BytesIO(xlsx_s))
    ws_s = wb_s.active
    hdr = [ws_s.cell(1, ci).value for ci in range(1, ws_s.max_column + 1)]
    for col in ('安装需求日期', '结构制作状态', '材料配齐', '已开料', '异常大类', '异常小类', '异常描述'):
        assert col in hdr, f'Missing export col: {col}'

    # 5) replace=True 清空旧计划覆盖
    dem_replace = _make_demand_workbook([
        ['B101', 'PAL-A', '', '', '2026-12-05', '船台0', '2026-11-01', '', '', '', ''],
    ])
    pdm.execute_demand_plan_import(c, 'S416-1', 'replace.xlsx', dem_replace, who='tester', replace=True)
    pal_res3 = pj.query_spools(c, 'S416-1', mode='pallet')
    assert pal_res3['items'][0]['fab_pallet'] == 'PAL-A'
    assert pal_res3['items'][0]['struct_status'] == '切割开始'

    print('ALL PROJECT DEMAND TESTS PASSED!')


if __name__ == '__main__':
    run_tests()
