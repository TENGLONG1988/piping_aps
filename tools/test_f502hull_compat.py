# -*- coding: utf-8 -*-
"""海工 F502HULL 管段状态清单兼容性与差异化看板端到端测试。

覆盖：
1. 合成 F502HULL 边界场景（换行表头、根数=0 去重与作废、寸径→DN 换算、ISO 解析系统/管级、
   分段→一级区域派生、海工专项异常且无商船缺列误报、分段聚合降级、Excel 导出）；
2. 若环境存在真实《管段状态清单报表.xlsx》（37,643 行），自动执行全量导入与四大视图验真。
"""
import io
import os
import sqlite3
import sys
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server import project as pj
from server import project_offshore as pjo
from server import project_demand as pjd
pjo.install_hooks()


def _make_f502_xlsx():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = '管段状态清单'
    headers = [
        '分段短号', 'iso属性号', '管段号', '管段版本', '变更单号', '材质', '寸径', '重量', '根数',
        '作业阶段', '下料日期', '组对日期', '组对报验日期', '焊接日期', '焊接报验日期',
        '内场焊接班组', 'NDT检验日期', '试压日期', '实际实验压力', '试压检验日期', '试压报告',
        '预制放行日期', '预制放行检验日期', '预制放行报告', '预制放行班组', '交接集配日期',
        '吊装实际作\n业阶段', '吊装施工班\n组信息', '吊装日期',
        '安装组对日期', '安装焊接日期', '安装NDT检验日期', '安装完成日期', '安装班组',
    ]
    ws.append(headers)
    # 1. 正常全链路完成管段（含旧版 根数=0 重复行，测试自动合并）
    ws.append([
        'E200', 'E200-54-4"-VA-A04A1H-1001-HC', 'SP-F502-001', '00', 'F502EC-DCR-0001', 'C.S', 4.0, 50.0, 0,
        '涂装后A', '2026-01-01', '', '', '', '',
        '', '', '', '', '', '',
        '', '', '', '', '',
        '', '', '',
        '', '', '', '', '',
    ])
    ws.append([
        'E200', 'E200-54-4"-VA-A04A1H-1001-HC', 'SP-F502-001', '01', 'F502EC-DCR-0001', 'C.S', 4.0, 52.5, 1,
        '涂装后A', '2026-01-02', '2026-01-05', '2026-01-06', '2026-01-08', '2026-01-09',
        '机管-集萃内场-焊接-菅秀华班组', '2026-01-10', '2026-01-12', '24bar', '2026-01-12', 'TR-001',
        '2026-01-15', '2026-01-15', 'RR-001', '机管-集萃内场-焊接-菅秀华班组', '2026-01-18',
        '涂装后A', '运兴施工队', '2026-01-20',
        '2026-01-22', '2026-01-23', '2026-01-24', '2026-01-25', '运兴施工队',
    ])
    # 2. 已吊装但未交接集配（触发 FIELD_HOIST_NO_HANDOVER）+ 试压无报告（QUAL_TEST_NO_REPORT）+ 放行无报告（QUAL_REL_NO_REPORT）
    ws.append([
        'D300', 'D300-12-2"-WF-B01C-2002', 'SP-F502-002', '00', '', '316/316L SS Dual Cert', 2.0, 18.0, 1,
        '船坞D', '2026-01-03', '2026-01-04', '', '2026-01-06', '',
        '机管-惠森内场-焊接-王永库班组', '', '2026-01-10', '18', '', '',
        '2026-01-12', '', '', '机管-惠森内场-焊接-王永库班组', '',
        '船坞D', '云羽施工队', '2026-01-22',
        '', '', '', '', '云羽施工队',
    ])
    # 3. 已安装完成但无吊装日期（触发 FIELD_INSTALL_NO_HOIST）+ 安装完成早于交接（FIELD_DATE_INVERSION）
    ws.append([
        'D300', 'D300-12-6"-WP-C02-3003', 'SP-F502-003', '02', 'F502EC-DCR-0096', 'SDSS', 6.0, 95.0, 1,
        '船坞D', '2026-01-05', '2026-01-07', '2026-01-07', '2026-01-09', '2026-01-09',
        '机管-本工-启东', '2026-01-11', '', '', '', '',
        '2026-01-15', '2026-01-15', 'RR-003', '机管-本工-启东', '2026-01-20',
        '', '', '',
        '', '', '', '2026-01-18', '南京新核',
    ])
    # 4. 全部根数=0 的作废管段（应自动归入 excluded，不报错）
    ws.append([
        'L600', 'L600-54-1/2"-WP-A04A1H-9289-HC', 'SP-F502-CANCEL', '00', 'F502EC-DCR-0096', 'C.S', 0.5, 3.2, 0,
        '总段G', '', '', '', '', '',
        '', '', '', '', '', '',
        '', '', '', '', '',
        '', '', '',
        '', '', '', '', '',
    ])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_synthetic_f502hull():
    c = sqlite3.connect(':memory:')
    pj.init_project_db(c)
    pjd.init_demand_db(c)
    data = _make_f502_xlsx()

    # 1. 干跑预览
    prev = pj.preview_full_import(c, 'F502HULL', '管段状态清单报表.xlsx', data)
    assert prev['project_type'] == '海工', prev
    assert prev['superseded_rows'] == 1, prev
    assert prev['effective_rows'] == 3, prev
    assert prev['excluded_rows'] == 1, prev

    # 2. 全量入库
    res = pj.execute_full_import(c, 'F502HULL', '管段状态清单报表.xlsx', data, who='tester')
    assert res['effective_rows'] == 3
    assert res['excluded_rows'] == 1
    assert res['superseded_rows'] == 1

    # 验证异常检测：海工专项异常命中，且无商船缺列误报（TECH_ZERO_LEN / QUAL_REL_NO_SUP）
    an = pj.build_anomalies_board(c, 'F502HULL')
    codes = {x['code']: x['total'] for x in an['dictionary'] if x['total'] > 0}
    assert codes.get('FIELD_HOIST_NO_HANDOVER', 0) == 1, codes
    assert codes.get('FIELD_INSTALL_NO_HOIST', 0) == 1, codes
    assert codes.get('FIELD_DATE_INVERSION', 0) == 1, codes
    assert codes.get('QUAL_TEST_NO_REPORT', 0) == 1, codes
    assert codes.get('QUAL_REL_NO_REPORT', 0) == 1, codes
    assert 'TECH_ZERO_LEN' not in codes, codes
    assert 'QUAL_REL_NO_SUP' not in codes, codes
    assert len(an['teams']) >= 2, an['teams']

    # 3. 项目总览验证
    ov = pj.build_overview(c, 'F502HULL')
    caps = ov['capabilities']
    assert caps['has_inch_dia'] is True
    assert caps['has_pallet'] is False
    assert caps['has_field_data'] is True
    assert caps['has_report_data'] is True
    assert caps['has_dcr_data'] is True
    assert ov['kpi']['pallet_unit_label'] == '分段'
    assert abs(ov['kpi']['total_inch'] - 12.0) < 0.01
    assert ov['field_summary']['hoist_cnt'] == 2
    assert ov['field_summary']['install_done_cnt'] == 2
    assert ov['qa_summary']['test_cnt'] == 2
    assert ov['qa_summary']['test_report_cnt'] == 1
    assert ov['qa_summary']['release_report_cnt'] == 2
    assert ov['dcr_summary']['dcr_spools'] == 2
    assert ov['dcr_summary']['unique_dcrs'] == 2
    assert any(b['key'] == 'hoist' for b in ov['process_bars'])
    assert any(b['key'] == 'install_done' for b in ov['process_bars'])

    # 4. 项目特征验证
    pf = pj.build_profile(c, 'F502HULL')
    assert pf['capabilities']['has_inch_dia'] is True
    assert pf['capabilities']['has_surface_data'] is False
    assert pf['summary']['system_cnt'] == 3  # VA, WF, WP
    assert len(pf['install_teams']) == 3
    assert len(pf['top_dcrs']) == 2
    assert len(pf['pressure_bands']) == 2

    # 5. 管段台账（分段聚合降级 + 明细海工字段 + 筛选 + 导出）
    blk_res = pjd.query_spools_with_demand(c, 'F502HULL', mode='pallet')
    assert blk_res['group_by_block'] is True
    assert blk_res['total'] == 2  # E200, D300
    assert any(it['block'] == 'D300' and it['un_handover'] == 1 for it in blk_res['items'])

    sp_d300 = pjd.query_spools_with_demand(c, 'F502HULL', mode='spool', block='D300')
    assert sp_d300['total'] == 2
    assert all(it['inch_dia'] > 0 for it in sp_d300['items'])

    sp_dcr = pjd.query_spools_with_demand(c, 'F502HULL', mode='spool', stage='has_dcr')
    assert sp_dcr['total'] == 2

    sp_ss = pjd.query_spools_with_demand(c, 'F502HULL', mode='spool', material='SS_ALL')
    assert sp_ss['total'] == 2  # 316/316L SS Dual Cert + SDSS

    # 6. 导出验证（含海工列）
    xlsx_bytes = pjd.export_spools_with_demand(c, 'F502HULL')
    wb_out = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), read_only=True)
    hdrs = [cell for cell in next(wb_out.active.iter_rows(values_only=True))]
    wb_out.close()
    assert '寸径' in hdrs and '变更单号' in hdrs and '吊装日期' in hdrs and '安装完成日期' in hdrs, hdrs

    an_xlsx = pj.export_anomalies_xlsx(c, 'F502HULL')
    assert len(an_xlsx) > 1000
    print('SYNTHETIC F502HULL COMPAT TESTS PASSED!')


def test_real_f502hull_file_if_present():
    sample_path = os.environ.get(
        'F502HULL_XLSX_PATH',
        '/working_dir/c_f1e15bdeccdcd4a1/user_uploaded_files/ttl=63d/user_uploaded/管段状态清单报表.xlsx',
    )
    if not os.path.isfile(sample_path):
        print(f'Real F502HULL file not found at {sample_path}, skipping real-data benchmark.')
        return

    raw = Path(sample_path).read_bytes()
    c = sqlite3.connect(':memory:')
    pj.init_project_db(c)
    pjd.init_demand_db(c)

    prev = pj.preview_full_import(c, 'F502HULL', os.path.basename(sample_path), raw)
    assert prev['effective_rows'] == 35881, prev
    assert prev['superseded_rows'] == 1530, prev
    assert prev['excluded_rows'] == 232, prev
    assert prev['project_type'] == '海工', prev

    res = pj.execute_full_import(c, 'F502HULL', os.path.basename(sample_path), raw, who='verify')
    assert res['effective_rows'] == 35881, res

    ov = pj.build_overview(c, 'F502HULL')
    assert ov['kpi']['effective_cnt'] == 35881
    assert abs(ov['kpi']['total_wt_t'] - 2072.59) < 0.1, ov['kpi']['total_wt_t']
    assert abs(ov['kpi']['total_inch'] - 139735.8) < 1.0, ov['kpi']['total_inch']
    assert ov['field_summary']['hoist_cnt'] == 15382, ov['field_summary']
    assert ov['field_summary']['install_done_cnt'] == 10351, ov['field_summary']
    assert ov['dcr_summary']['unique_dcrs'] == 89, ov['dcr_summary']

    pf = pj.build_profile(c, 'F502HULL')
    assert pf['summary']['system_cnt'] == 45, pf['summary']
    assert pf['summary']['block_cnt'] > 400, pf['summary']

    an = pj.build_anomalies_board(c, 'F502HULL')
    an_map = {x['code']: x['total'] for x in an['dictionary'] if x['total'] > 0}
    assert an_map.get('FIELD_HOIST_NO_HANDOVER', 0) == 1002, an_map
    assert an_map.get('FIELD_INSTALL_NO_HOIST', 0) == 90, an_map
    assert 'TECH_ZERO_LEN' not in an_map, an_map

    blk = pjd.query_spools_with_demand(c, 'F502HULL', mode='pallet')
    assert blk['group_by_block'] is True
    assert blk['total'] > 400

    print(
        f"REAL F502HULL (37,643 rows -> {ov['kpi']['effective_cnt']} effective, "
        f"{ov['kpi']['total_inch']} inch-dia, {ov['kpi']['total_wt_t']} t, "
        f"hoist={ov['field_summary']['hoist_cnt']}, install={ov['field_summary']['install_done_cnt']}, "
        f"DCRs={ov['dcr_summary']['unique_dcrs']}, anomalies={an['kpi']['total_items']}) PASSED!"
    )


if __name__ == '__main__':
    test_synthetic_f502hull()
    test_real_f502hull_file_if_present()
    print('ALL F502HULL COMPAT TESTS PASSED!')
