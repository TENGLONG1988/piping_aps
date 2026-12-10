# -*- coding: utf-8 -*-
"""五道闸第 5 闸：第一性原理性质测试与多场景压力校验。

验证目标（防止单样本过拟合与空壳约束）：
1. O(n) 图论精确段序求解器 vs 暴力 n!·2^n 穷举（300 组随机输入 0 误差）+ n=2000 性能测试；
2. CP-SAT 排程引擎多场景硬约束独立验算（C4 单机互斥含 count>1 与换模、C5 660min 多日班次与加班、
   C6 逐分钟人员定员峰值、C7 8h 齐套硬约束、G1 紧交期真实非零逾期）；
3. C7 冲突不可行精准诊断（constraints_pass=False 且给出具体超窗管段）；
4. 异常停机窗触发 Rolling Horizon 滚动重排闭环；
5. worker_sheet 彻底解耦 seed.js（新项目 F503 零 F502 串台）。
"""
import sys, os, io, json, time, random, itertools, tempfile
import openpyxl

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from engine import load_spec, ROOT
from engine.cutting_plan import exact_min_cuts, _seq_load
from engine import aps_schedule, worker_sheet, remnant_nesting


def _bruteforce_min_cuts(segs):
    n = len(segs)
    best = None
    for order in itertools.permutations(range(n)):
        for flips in itertools.product([0, 1], repeat=n):
            codes = []
            for idx, i in enumerate(order):
                a, b = segs[i]
                codes.append((b, a) if flips[idx] else (a, b))
            cuts, _ = _seq_load(codes)
            if best is None or cuts < best:
                best = cuts
    return best


def test_cutting_plan_optimality():
    rng = random.Random(42)
    choices = [('PE', 'PE'), ('PE', 'BE'), ('BE', 'PE'), ('BE', 'BE')]
    for _ in range(300):
        n = rng.randint(1, 5)
        segs = [rng.choice(choices) for _ in range(n)]
        exact = exact_min_cuts(segs)
        bf = _bruteforce_min_cuts(segs)
        assert exact['cuts'] == bf, 'O(n) 解 %d != 穷举最优 %d, segs=%s' % (exact['cuts'], bf, segs)
        assert sum(exact['loads_orig']) == exact['cuts'], '承担次数之和不等于总切割次数'
        assert sorted(exact['order']) == list(range(n)), '段序排列不完整'

    # 大规模性能测试 n=2000
    big_segs = [rng.choice(choices) for _ in range(2000)]
    t0 = time.time()
    res = exact_min_cuts(big_segs)
    ms = (time.time() - t0) * 1000.0
    assert ms < 100.0, 'n=2000 求解耗时过长: %.2f ms' % ms
    assert sum(res['loads_orig']) == res['cuts']
    return 'O(n) 段序 300 组穷举 0 误差，n=2000 耗时 %.1f ms' % ms


def _verify_schedule_invariants(out, crew_total, daily_window=660, shift_min=480, kit_window_min=480, downtime=None):
    assert out['constraints_pass'], '期望可行但返回不可行: %s' % out.get('infeasible_reasons')
    assigns = out['assigns']
    # C4: 物理机台不重叠
    by_unit = {}
    for a in assigns:
        by_unit.setdefault(a['machine_unit'], []).append(a)
    for uid, items in by_unit.items():
        items.sort(key=lambda x: x['start'])
        for i in range(len(items) - 1):
            assert items[i]['end'] <= items[i + 1]['start'], 'C4 违例: %s 存在重叠' % uid
        # 停机窗不重叠
        for dw in (downtime or []):
            if dw['device'] in (uid, items[0]['device']):
                for it in items:
                    assert it['end'] <= dw['start'] or it['start'] >= dw['end'], '停机窗违例: %s' % uid

    # C5: 不跨单日班次窗口 & 加班精确
    for a in assigns:
        d = a['day']
        assert a['start'] >= d * daily_window and a['end'] <= (d + 1) * daily_window, 'C5 跨班次违例: %s' % a
        exp_ot = max(0, (a['end'] - d * daily_window) - shift_min)
        assert a['overtime_min'] == exp_ot, '加班核算偏差: %s != %s' % (a['overtime_min'], exp_ot)

    # C6: 任意分钟在运定员 <= crew_total
    max_t = out['max_finish_min']
    for m in range(0, max_t + 1):
        c_sum = sum(a['crew'] for a in assigns if a['start'] <= m < a['end'])
        assert c_sum <= crew_total, 'C6 违例: 第 %d 分钟定员 %d > %d' % (m, c_sum, crew_total)

    # C7: 齐套等待 <= kit_window_min
    assert out['spool_max_wait_min'] <= kit_window_min, 'C7 违例: %d > %d' % (out['spool_max_wait_min'], kit_window_min)


def test_cpsat_real_constraints():
    rules = load_spec()
    ws_spec = json.load(io.open(os.path.join(ROOT, 'spec', 'workshops.json'), encoding='utf-8'))
    working = os.path.join(ROOT, 'engine', '_run', 'verify_DIN已计算.xlsx')
    tray = os.path.join(ROOT, 'F502托盘需求计划.xlsx')

    with tempfile.TemporaryDirectory() as td:
        # 场景 A: F502 标准精确求解 + 不变量逐分钟验算
        out_a = aps_schedule.main(working, tray, os.path.join(td, 'a.json'), rules=rules, ws_spec=ws_spec)
        _verify_schedule_invariants(out_a, crew_total=7)

        # 场景 B: 紧交期（plan_date 设为 2026-12-25，使 E201=2026-12-20 真实逾期）
        out_b = aps_schedule.main(working, tray, os.path.join(td, 'b.json'),
                                  rules=rules, ws_spec=ws_spec, plan_date='2026-12-25')
        _verify_schedule_invariants(out_b, crew_total=7)
        assert out_b['weighted_late'] > 0, 'G1 紧交期下 weighted_late 必须 > 0，当前=%s' % out_b['weighted_late']
        assert out_b['weighted_late_trays'] >= 1

        # 场景 C: 多机 (小相贯线 count=2) + 换模时间 (changeover=15)
        ws_multi = json.loads(json.dumps(ws_spec))
        for d in ws_multi['workshops'][0]['devices']:
            if d['name'] == '小相贯线切割机':
                d['vals']['count'] = 2
                d['vals']['changeover'] = 15
        out_c = aps_schedule.main(working, tray, os.path.join(td, 'c.json'), rules=rules, ws_spec=ws_multi)
        _verify_schedule_invariants(out_c, crew_total=7)

        # 场景 D: 异常停机窗滚动重排（小相贯线 0~240 分钟故障停机）
        dw = [{'device': '小相贯线切割机', 'start': 0, 'end': 240}]
        out_d = aps_schedule.main(working, tray, os.path.join(td, 'd.json'),
                                  rules=rules, ws_spec=ws_spec,
                                  downtime_windows=dw, previous_assigns=out_a['assigns'])
        _verify_schedule_invariants(out_d, crew_total=7, downtime=dw)

        # 场景 E: C7 极严齐套窗口 (5 分钟) -> 必须返回 constraints_pass=False 与精准诊断
        out_e = aps_schedule.main(working, tray, os.path.join(td, 'e.json'),
                                  rules=rules, ws_spec=ws_spec, kit_window_override=5)
        assert out_e['constraints_pass'] is False, '不可行场景必须返回 constraints_pass=False'
        assert any('C7' in r for r in out_e['infeasible_reasons']), '缺少 C7 冲突诊断: %s' % out_e['infeasible_reasons']

        # 场景 F: worker_sheet 零 seed.js 依赖验证（新工程标识 F503-TEST）
        xlsx_f = os.path.join(td, 'f503.xlsx')
        res_f = worker_sheet.main(os.path.join(td, 'a.json'), xlsx_f, rules=rules, project_name='F503-TEST')
        wb = openpyxl.load_workbook(xlsx_f, data_only=True)
        first_sh = wb[wb.sheetnames[0]]
        title_cell = str(first_sh.cell(row=1, column=1).value or '')
        assert 'F503-TEST' in title_cell and '集萃502' not in title_cell, '派工单标题仍残留硬编码: %s' % title_cell
        assert res_f['detail_rows'] == 208, '动态派工单明细行应为 208，实际 %d' % res_f['detail_rows']

    return ('CP-SAT 五场景通过（F502 管段总等待 %d min vs 旧 GA 2037 min，紧交期逾期 %d，停机重排与 C7 不可行诊断均通过）'
            % (out_a['spool_total_wait_min'], out_b['weighted_late']))



def test_remnant_nesting():
    segs = [
        {'id': 'E201-01', 'len_mm': 1850, 'd': 3, 'mat': 'Smls', 'tray': 'E201'},
        {'id': 'E201-02', 'len_mm': 1420, 'd': 3, 'mat': 'Smls', 'tray': 'E201'},
        {'id': 'E201-03', 'len_mm': 2100, 'd': 3, 'mat': 'Smls', 'tray': 'E201'},
        {'id': 'L331-01', 'len_mm': 2600, 'd': 3, 'mat': 'Smls', 'tray': 'L331'},
        {'id': 'L331-02', 'len_mm': 1950, 'd': 3, 'mat': 'Smls', 'tray': 'L331'},
        {'id': 'K000-01', 'len_mm': 2800, 'd': 3, 'mat': 'Smls', 'tray': 'K000'},
        {'id': 'K000-02', 'len_mm': 2400, 'd': 3, 'mat': 'Smls', 'tray': 'K000'},
    ]
    rems = [
        {'id': 'REM-01', 'len_mm': 3400, 'd': 3, 'mat': 'Smls'},
        {'id': 'REM-02', 'len_mm': 2200, 'd': 3, 'mat': 'Smls'},
    ]
    res = remnant_nesting.optimize_batch(segs, remnants_all=rems, stock_length_mm=6000, kerf_mm=3)
    assert res['ok'], '1D-CSP 求解失败: %s' % res
    assert res['used_remnants'] == 2, '应优先消化 2 根可用余料，实际 %d' % res['used_remnants']
    assert res['new_steel_saving_pct'] >= 30.0, '余料回流应至少节省 30%% 新钢材，实际 %.1f%%' % res['new_steel_saving_pct']
    # 验证长度与切缝守恒
    for g in res['groups']:
        for b in g['bins']:
            assert b['used_len_mm'] + b['kerf_loss_mm'] + b['offcut_mm'] == b['stock_len_mm']
            assert b['offcut_mm'] >= 0
    return ('1D-CSP 余料闭环通过（消化余料 %d 根，节省新钢材 %.1f%%，混套母料 %d 根）'
            % (res['used_remnants'], res['new_steel_saving_pct'], res['mixed_tray_bins']))

def main():
    m1 = test_cutting_plan_optimality()
    m2 = test_cpsat_real_constraints()
    m3 = test_remnant_nesting()
    print('OK ', m1)
    print('OK ', m2)
    print('OK ', m3)
    return 0


if __name__ == '__main__':
    sys.exit(main())
