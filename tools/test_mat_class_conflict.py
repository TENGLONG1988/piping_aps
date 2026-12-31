# -*- coding: utf-8 -*-
"""回归测试：TECH_MAT_CLASS_CONFLICT 共享检测模块（材质族归一化、两级规则、零硬编码误报、海工/商船一致性）。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server.material_class import (
    normalize_material_family,
    build_pipe_class_baselines,
    check_material_class_conflict,
)
from server import project as pj
from server import project_offshore_io as off_io


def _mk_rec(mat, pclass, excl=0):
    return {
        'material': mat,
        'pipe_class': pclass,
        'is_excluded': excl,
        'dn_mm': 100,
        'weight_kg': 20.0,
        'length_mm': 1000.0,
        'pipe_grade': 'LR III',
        'working_stage': '涂装前B',
        'in_surface': '',
        'out_surface': '',
        'surface_route': '',
        'design_pressure': '10',
        'design_temp': '45',
        'operate_temp': '45',
        'shop_test_pressure': '15',
        'rt_pct': 0, 'ut_pct': 0, 'mt_pct': 0, 'pt_pct': 0,
    }


def run_tests():
    # 1. 材质族归一化
    assert normalize_material_family('C.S') == 'CS'
    assert normalize_material_family('C.S.') == 'CS'
    assert normalize_material_family('CS') == 'CS'
    assert normalize_material_family('Carbon Steel') == 'CS'
    assert normalize_material_family('A106B') == 'CS'
    assert normalize_material_family('A333-6') == 'CS'
    assert normalize_material_family('GALV') == 'CS'
    assert normalize_material_family('316L') == 'SS'
    assert normalize_material_family('A312-TP316L') == 'SS'
    assert normalize_material_family('304/304L') == 'SS'
    assert normalize_material_family('316/316L') == 'SS'
    assert normalize_material_family('2205') == 'DSS'
    assert normalize_material_family('S31803') == 'DSS'
    assert normalize_material_family('S32205') == 'DSS'
    assert normalize_material_family('2507') == 'SDSS'
    assert normalize_material_family('S32750') == 'SDSS'
    assert normalize_material_family('S32760') == 'SDSS'
    assert normalize_material_family('CuNi 90/10') == 'CuNi'
    assert normalize_material_family('Ti Gr.2') == 'Ti'
    assert normalize_material_family('GRE') == 'GRE'
    assert normalize_material_family('ANTI-RUST') == ''

    # 2. 不再硬编码 PSS / PSS2 全局误报 P0
    rec_no_rule = _mk_rec('SS', 'PSS22053C')
    assert check_material_class_conflict(rec_no_rule, baselines={}, project_pipe_class_map=None) is None
    hits_pj = [c for c, _ in pj.detect_spool_anomalies(rec_no_rule)]
    hits_off = [c for c, _ in off_io.detect_spool_anomalies(rec_no_rule)]
    assert 'TECH_MAT_CLASS_CONFLICT' not in hits_pj
    assert 'TECH_MAT_CLASS_CONFLICT' not in hits_off

    # 3. Tier 1: 跨项目零配置统计离群检测（N>=5 且主导族 >=90% -> P1）
    batch = [_mk_rec('A106B', 'PC-100') for _ in range(9)] + [_mk_rec('A312-TP316L', 'PC-100')]
    # 小样本 N=4 不触发
    batch += [_mk_rec('CS', 'PC-SMALL') for _ in range(3)] + [_mk_rec('316L', 'PC-SMALL')]
    # 排除管段不计入基线
    batch += [_mk_rec('316L', 'PC-EXCL', excl=1) for _ in range(6)] + [_mk_rec('CS', 'PC-EXCL')]

    baselines = build_pipe_class_baselines(batch)
    assert 'PC-100' in baselines and baselines['PC-100']['dominant_family'] == 'CS'
    assert 'PC-SMALL' not in baselines
    assert 'PC-EXCL' not in baselines

    # 正常主导族不报
    assert check_material_class_conflict(_mk_rec('C.S', 'PC-100'), baselines=baselines) is None
    # 离群少数派报 P1 并含基线说明
    hit = check_material_class_conflict(_mk_rec('A312-TP316L', 'PC-100'), baselines=baselines)
    assert hit is not None and hit[0] == 'P1'
    assert '90%' in hit[1] and '(9/10)' in hit[1] and 'CS' in hit[1] and 'SS' in hit[1]

    # 4. Tier 2: 显式项目映射规则 -> P0 硬冲突，且显式允许时覆盖统计基线
    cfg_map = {'PSS2*': ['DSS'], 'PC-100': ['CS', 'SS']}
    h_p0 = check_material_class_conflict(_mk_rec('316L', 'PSS22053C'), baselines=baselines, project_pipe_class_map=cfg_map)
    assert h_p0 is not None and h_p0[0] == 'P0' and 'DSS' in h_p0[1]
    assert check_material_class_conflict(_mk_rec('A312-TP316L', 'PC-100'), baselines=baselines, project_pipe_class_map=cfg_map) is None

    # 5. 双端共享一致性：server/project.py 与 server/project_offshore_io.py 给出完全一致结果与严重度
    sev_pj, sev_off = {}, {}
    outlier = _mk_rec('A312-TP316L', 'PC-100')
    res_pj = dict(pj.detect_spool_anomalies(outlier, mat_class_baselines=baselines, severity_out=sev_pj))
    res_off = dict(off_io.detect_spool_anomalies(outlier, mat_class_baselines=baselines, severity_out=sev_off))
    assert res_pj.get('TECH_MAT_CLASS_CONFLICT') == res_off.get('TECH_MAT_CLASS_CONFLICT')
    assert sev_pj.get('TECH_MAT_CLASS_CONFLICT') == 'P1'
    assert sev_off.get('TECH_MAT_CLASS_CONFLICT') == 'P1'

    print('PASS: test_mat_class_conflict.py')


if __name__ == '__main__':
    run_tests()
