# -*- coding: utf-8 -*-
"""第六道闸：数学性质闸（暴力穷举 + 守恒性质独立校验求解器）。

检查项：
  1. O(n) 段序求解器 best_plan_detail / best_plan：300 组随机输入与 n!*2^n 穷举 0 误差，
     段序/朝向回放真实切割次数等于返回值；n=2000 性能测试；
  2. 余料库闭环 1D-CSP remnant_nesting：长度+切缝守恒、余料优先回流、新钢材节省量化、
     无余料/短余料/超长段/空输入/多规格分组边界性质。
（CP-SAT 排程硬约束性质校验属第 2 批并入能力，合入后在本闸补齐。）

用法: python tools/check_properties.py
"""
import sys, os, io, json, time, random, itertools, tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from engine.cutting_plan import best_plan, best_plan_detail, _seq_load
from engine import load_spec, ROOT
from engine import remnant_nesting, aps_schedule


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
        cuts, loads, order, flips = best_plan_detail(segs)
        bf = _bruteforce_min_cuts(segs)
        assert cuts == bf, 'O(n) 解 %d != 穷举最优 %d, segs=%s' % (cuts, bf, segs)
        assert sum(loads) == cuts, '承担次数之和不等于总切割次数'
        assert sorted(order) == list(range(n)), '段序排列不完整'
        assert len(flips) == n, '朝向列表长度与段数不一致'
        codes = []
        for pos, orig in enumerate(order):
            a, b = segs[orig]
            codes.append((b, a) if flips[pos] == '对调' else (a, b))
        rc, _ = _seq_load(codes)
        assert rc == cuts, '回放段序切割次数 %d != 返回 %d' % (rc, cuts)
        c2, loads2 = best_plan(segs)
        assert (c2, loads2) == (cuts, loads), 'best_plan 与 best_plan_detail 口径不一致'

    # 大规模性能测试 n=2000
    big_segs = [rng.choice(choices) for _ in range(2000)]
    t0 = time.time()
    cuts, loads, order, flips = best_plan_detail(big_segs)
    ms = (time.time() - t0) * 1000.0
    assert ms < 100.0, 'n=2000 求解耗时过长: %.2f ms' % ms
    assert sum(loads) == cuts and sorted(order) == list(range(2000))
    return 'O(n) 段序 300 组穷举 0 误差，n=2000 耗时 %.1f ms' % ms


def _check_conservation(res, kerf=3):
    for g in res['groups']:
        for b in g['bins']:
            gap = b['used_len_mm'] + b['kerf_loss_mm'] + b['offcut_mm'] - b['stock_len_mm']
            assert gap == 0, 'conservation gap=%s bin=%s' % (gap, b['bin_id'])
            assert b['offcut_mm'] >= 0, 'negative offcut: %s' % b['bin_id']
            assert b['kerf_loss_mm'] == kerf * len(b['segments']), 'kerf loss mismatch: %s' % b['bin_id']
            assert b['used_len_mm'] == sum(s['len_mm'] for s in b['segments']), 'used len mismatch: %s' % b['bin_id']
            assert b['used_len_mm'] + b['kerf_loss_mm'] <= b['stock_len_mm'], 'over stock: %s' % b['bin_id']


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
    assert res['ok'], '1D-CSP failed: %s' % res
    assert res['used_remnants'] == 2, 'expected 2 remnants used, got %d' % res['used_remnants']
    assert res['new_steel_saving_pct'] >= 30.0, 'saving too low: %.1f%%' % res['new_steel_saving_pct']
    _check_conservation(res)
    ids = [s['id'] for b in res['groups'][0]['bins'] for s in b['segments']]
    assert sorted(ids) == sorted(s['id'] for s in segs), 'segments not assigned exactly once'

    # no-remnant baseline: zero reused remnants, zero saving
    res_no = remnant_nesting.optimize_batch(segs, remnants_all=[])
    assert res_no['ok'] and res_no['used_remnants'] == 0
    assert res_no['new_steel_saved_mm'] == 0, 'baseline saving should be 0'
    _check_conservation(res_no)

    # short remnant cannot hold any segment -> never opened
    short = [{'id': 'REM-S', 'len_mm': 100, 'd': 3, 'mat': 'Smls'}]
    res_s = remnant_nesting.optimize_batch(segs, remnants_all=short)
    assert res_s['ok'] and res_s['used_remnants'] == 0

    # over-long segment -> explicit INFEASIBLE
    bad = remnant_nesting.optimize_batch([{'id': 'X1', 'len_mm': 7000, 'd': 3, 'mat': 'Smls', 'tray': 'T1'}])
    assert bad['ok'] is False and bad['groups'][0]['status'] == 'INFEASIBLE'

    # empty input
    empty = remnant_nesting.optimize_batch([])
    assert empty['ok'] and empty['groups'] == [] and empty['total_demand_mm'] == 0
    eg = remnant_nesting.optimize_group([])
    assert eg['status'] == 'EMPTY' and eg['bins'] == []

    # group by (d, mat)
    mixed = segs + [{'id': 'D4-01', 'len_mm': 1500, 'd': 4, 'mat': 'Smls', 'tray': 'T4'}]
    res_m = remnant_nesting.optimize_batch(mixed)
    assert res_m['ok'] and res_m['group_count'] == 2, 'expected 2 groups'
    _check_conservation(res_m)

    return ('1D-CSP ok: used_remnants=%d saving=%.1f%% mixed_bins=%d; boundary cases ok'
            % (res['used_remnants'], res['new_steel_saving_pct'], res['mixed_tray_bins']))


def _verify_exact_invariants(out, crew_total=7, daily_win=660, shift_min=480, kit_min=480, downtime=None):
    assert out.get('caliber_used') == 'exact', 'exact not used: %s' % out.get('fallback_reason')
    assert out['constraints_pass'], 'expected feasible: %s' % out.get('constraint_fails')
    assigns = out['assigns']
    assert assigns
    by_unit = {}
    for a in assigns:
        by_unit.setdefault(a['machine'], []).append(a)
    for uid, items in by_unit.items():
        items.sort(key=lambda x: x['start'])
        for i in range(len(items) - 1):
            assert items[i]['end'] <= items[i + 1]['start'], 'C4 overlap: %s' % uid
        for dw in (downtime or []):
            if dw['device'] in (uid, items[0]['device']):
                for it in items:
                    assert it['end'] <= dw['start'] or it['start'] >= dw['end'], 'downtime overlap: %s' % uid
    for a in assigns:
        d = a['start'] // daily_win
        assert a['start'] >= d * daily_win and a['end'] <= (d + 1) * daily_win, 'C5 cross-day: %s' % a['raw']
        exp_ot = max(0, (a['end'] - d * daily_win) - shift_min)
        assert int(a['overtime_min']) == exp_ot, 'overtime mismatch: %s vs %s' % (a['overtime_min'], exp_ot)
    max_t = int(out['max_finish_min'])
    for m in range(0, max_t + 1):
        c_sum = sum(a['crew'] for a in assigns if a['start'] <= m < a['end'])
        assert c_sum <= crew_total, 'C6 crew peak violation at %d: %d' % (m, c_sum)
    assert out['spool_max_wait_min'] <= kit_min, 'C7 violation: %d > %d' % (out['spool_max_wait_min'], kit_min)


def test_exact_scheduler():
    rules = load_spec()
    ws_spec = json.load(io.open(os.path.join(ROOT, 'spec', 'workshops.json'), encoding='utf-8'))
    working = os.path.join(ROOT, 'engine', '_run', 'verify_DIN已计算.xlsx')
    tray = os.path.join(ROOT, 'F502托盘需求计划.xlsx')
    with tempfile.TemporaryDirectory() as td:
        out_a = aps_schedule.main(working, tray, os.path.join(td, 'a.json'),
                                  rules=rules, ws_spec=ws_spec, caliber='exact', time_limit_sec=3.0)
        _verify_exact_invariants(out_a)
        out_b = aps_schedule.main(working, tray, os.path.join(td, 'b.json'),
                                  rules=rules, ws_spec=ws_spec, caliber='exact',
                                  plan_date='2026-12-25', time_limit_sec=3.0)
        _verify_exact_invariants(out_b)
        assert out_b['weighted_late'] > 0 and out_b['weighted_late_trays'] >= 1, 'tight due not late'
        ws_multi = json.loads(json.dumps(ws_spec))
        for d in ws_multi['workshops'][0]['devices']:
            if d['name'] == '小相贯线切割机':
                d['vals']['count'] = 2
                d['vals']['changeover'] = 15
        out_c = aps_schedule.main(working, tray, os.path.join(td, 'c.json'),
                                  rules=rules, ws_spec=ws_multi, caliber='exact', time_limit_sec=3.0)
        _verify_exact_invariants(out_c)
        dw = [{'device': '小相贯线切割机', 'start': 0, 'end': 240}]
        out_d = aps_schedule.main(working, tray, os.path.join(td, 'd.json'),
                                  rules=rules, ws_spec=ws_spec, caliber='exact',
                                  downtime_windows=dw, previous_assigns=out_a['assigns'],
                                  time_limit_sec=3.0)
        _verify_exact_invariants(out_d, downtime=dw)
        out_e = aps_schedule.main(working, tray, os.path.join(td, 'e.json'),
                                  rules=rules, ws_spec=ws_spec, caliber='exact',
                                  kit_window_override=5, time_limit_sec=2.0)
        assert out_e.get('caliber_used') == 'exact', 'infeasible must stay exact'
        assert out_e['constraints_pass'] is False, 'C7 conflict must be infeasible'
        assert any('C7' in r for r in out_e.get('infeasible_reasons', [])), 'missing C7 diag'
    return ('CP-SAT exact 五场景通过（F502 总等待 %d min，紧交期逾期 %s，多机换模/停机重排/C7 诊断均通过）'
            % (out_a['spool_total_wait_min'], out_b['weighted_late']))


def main():
    m1 = test_cutting_plan_optimality()
    m2 = test_remnant_nesting()
    m3 = test_exact_scheduler()
    print('OK ', m1)
    print('OK ', m2)
    print('OK ', m3)
    return 0


if __name__ == '__main__':
    sys.exit(main())
