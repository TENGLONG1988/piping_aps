# -*- coding: utf-8 -*-
"""
配料计划 + 组对计划 + 后道顺流推演与滞留预警引擎（Phase 2）

遵循「前紧后顺」双模排产架构：
  - 前道三工序（下料 → 配料 → 组对）重点精排：
      1) 配料波次计划（Kitting Wave）：按托盘波次排入配料发料区，受托盘日产能上限与车间日历约束，
         自动剔除人工缺件标记（aps_kitting_shortages）与未闭环异常（exceptions）。
      2) 组对班组日计划（Fit-up Team Daily Plan）：全车间总节拍器，排到「班组/工位组 + 日寸径负荷红线」，
         不锁死具体工人与胎架，留给班组长现场微调；严格遵循材质/口径适配与车间日历。
  - 后道四工序（焊接 → NDT → 试压 → 放行 → 交接）顺流推演 + 滞留预警：
      1) 从组对计划日自动推演：预计焊接完成日 (D) → 当晚 NDT、次日 D+1 14:00 出结果 →
         预计试压日 (≥ D+1 14:00 闸门之后) → 预计放行/交接日，并与安装需求日比对识别逾期风险。
      2) 实时扫描在制滞留（WIP Stalls）：已组对未焊、已焊完未试压/放行、已放行未交接超期管段。
"""
import datetime
import io
import json
import sqlite3
from urllib.parse import parse_qs, urlparse

from . import schedule_config as sc_mod


# ---------------------------------------------------------------------------
# 1. Schema 初始化（2 张持久化表，对应 RLS 已在 server/schema.sql 声明）
# ---------------------------------------------------------------------------
STAGE_PLAN_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS aps_stage_plan_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_name TEXT DEFAULT '',
    project_no TEXT DEFAULT 'all',
    start_date TEXT NOT NULL,
    horizon_days INTEGER DEFAULT 14,
    params_json TEXT DEFAULT '{}',
    summary_json TEXT DEFAULT '{}',
    status TEXT DEFAULT 'draft',
    created_by TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    published_at TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS aps_stage_plan_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL,
    stage TEXT NOT NULL,
    plan_date TEXT NOT NULL,
    workcenter_code TEXT NOT NULL,
    workcenter_name TEXT DEFAULT '',
    team_name TEXT DEFAULT '',
    project_no TEXT NOT NULL,
    fab_pallet TEXT DEFAULT '',
    block_no TEXT DEFAULT '',
    spool_no TEXT NOT NULL,
    material TEXT DEFAULT '',
    dn_mm REAL DEFAULT 0,
    inch_dia REAL DEFAULT 0,
    weight_kg REAL DEFAULT 0,
    priority_rank INTEGER DEFAULT 0,
    install_req_date TEXT DEFAULT '',
    est_weld_date TEXT DEFAULT '',
    est_ndt_ready_at TEXT DEFAULT '',
    est_test_date TEXT DEFAULT '',
    est_handover_date TEXT DEFAULT '',
    due_status TEXT DEFAULT 'no_due',
    locked INTEGER DEFAULT 0,
    note TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_stage_items_run_stage ON aps_stage_plan_items(run_id, stage, plan_date);
CREATE INDEX IF NOT EXISTS idx_stage_items_run_wc ON aps_stage_plan_items(run_id, workcenter_code, plan_date);
"""


def _now_str():
    return datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def _today_str():
    return datetime.date.today().strftime('%Y-%m-%d')


def _parse_date(s):
    if not s:
        return None
    txt = str(s).strip()[:10].replace('/', '-')
    try:
        return datetime.date.fromisoformat(txt)
    except Exception:
        return None


def _fmt_date(d):
    return d.strftime('%Y-%m-%d') if isinstance(d, datetime.date) else ''


def _dn_to_inch_dia(dn_mm):
    try:
        dn = float(dn_mm or 0)
    except Exception:
        dn = 0.0
    if dn <= 0:
        return 1.0
    return round(max(dn, 15.0) / 25.0, 2)


def _material_matches(material, scope):
    sc = (scope or 'ALL').strip().upper()
    if sc in ('', 'ALL', '*'):
        return True
    m = (material or '').strip().upper()
    is_ss = any(k in m for k in ('SS', 'S.S', '304', '316', '321', '2205', '2507', 'DUPLEX', '双相', '不锈', 'INCONEL', 'MONEL', 'ALLOY'))
    if sc == 'SS_ALL':
        return is_ss
    if sc in ('C.S', 'CS', 'CARBON'):
        return not is_ss
    return sc in m


def _build_calendar_map(conn):
    """返回 {(scope, date_str): (day_type, capacity_factor)}，兼容 scope='ALL' 与具体工位/工序代码。"""
    rows = conn.execute(
        'SELECT scope, cal_date, day_type, shift_hours FROM aps_sched_calendars'
    ).fetchall()
    out = {}
    for r in rows:
        sc = (r['scope'] or 'ALL').strip()
        dt = (r['cal_date'] or '').strip()[:10]
        if not dt:
            continue
        dtype = (r['day_type'] or 'workday').strip().lower()
        sh = float(r['shift_hours'] if r['shift_hours'] is not None else 0.0)
        if dtype in ('holiday', 'maintenance'):
            factor = 0.0
        elif dtype == 'overtime':
            factor = round(sh / 8.0, 2) if sh > 0 else 1.25
        else:
            factor = round(sh / 8.0, 2) if sh > 0 else 1.0
        out[(sc, dt)] = (dtype, factor)
    return out


def get_day_capacity_factor(date_obj, cal_map, wc_code=''):
    """返回指定日期与工位的产能系数；holiday / maintenance 返回 0.0。"""
    ds = _fmt_date(date_obj)
    entry = cal_map.get((wc_code, ds)) or cal_map.get(('ALL', ds)) or cal_map.get(('', ds))
    if not entry:
        return 1.0
    day_type, factor = entry
    if day_type in ('holiday', 'maintenance') or factor <= 0:
        return 0.0
    return max(0.0, float(factor))


def advance_workdays(start_date, workdays, cal_map, wc_code=''):
    """从 start_date 出发向后推进 workdays 个有效工作日（含 0 表示取当日或下一个工作日）。"""
    cur = start_date
    guard = 0
    if workdays <= 0:
        while get_day_capacity_factor(cur, cal_map, wc_code) <= 0 and guard < 120:
            cur += datetime.timedelta(days=1)
            guard += 1
        return cur
    rem = int(workdays)
    while rem > 0 and guard < 180:
        cur += datetime.timedelta(days=1)
        guard += 1
        if get_day_capacity_factor(cur, cal_map, wc_code) > 0:
            rem -= 1
    return cur


def compute_downstream_dates(fit_date_obj, install_req_str, cal_map,
                             weld_days=1, test_days=1, handover_days=1):
    """
    后道顺流推演（严格嵌入 NDT 次日 14:00 闸门）：
      - 组对日 = fit_date_obj
      - 预计焊接完成日 (D) = advance_workdays(fit_date_obj, weld_days)
      - NDT 规则：焊接完成日 D 当晚拍片/探伤，次日 (D + 1 自然日) 14:00 出结果
      - 预计试压日：最早不早于 (D + 1 自然日) 之后的下一个工作日（确保越过次日 14:00 闸门）
      - 预计放行/交接日：试压后 + handover_days 个工作日
    """
    if not isinstance(fit_date_obj, datetime.date):
        return {
            'est_weld_date': '',
            'est_ndt_ready_at': '',
            'est_test_date': '',
            'est_handover_date': '',
            'due_status': 'no_due',
        }
    weld_d = advance_workdays(fit_date_obj, max(1, int(weld_days)), cal_map)
    ndt_day = weld_d + datetime.timedelta(days=1)
    est_ndt_ready_at = f'{_fmt_date(ndt_day)} 14:00'
    # 试压最早安排在 NDT 结果（D+1 14:00）之后的完整工作日
    test_d = advance_workdays(ndt_day, max(1, int(test_days)), cal_map)
    handover_d = advance_workdays(test_d, max(1, int(handover_days)), cal_map)

    req_d = _parse_date(install_req_str)
    if req_d is None:
        due_status = 'no_due'
    elif handover_d > req_d:
        due_status = 'overdue'
    elif (req_d - handover_d).days <= 2:
        due_status = 'at_risk'
    else:
        due_status = 'on_time'

    return {
        'est_weld_date': _fmt_date(weld_d),
        'est_ndt_ready_at': est_ndt_ready_at,
        'est_test_date': _fmt_date(test_d),
        'est_handover_date': _fmt_date(handover_d),
        'due_status': due_status,
    }


def ensure_schema(conn):
    sc_mod.init_schedule_config_db(conn)
    conn.executescript(STAGE_PLAN_SCHEMA_SQL)
    conn.commit()


# ---------------------------------------------------------------------------
# 2. 核心排程求解器（前紧：配料波次 + 组对班组；后顺：焊接→NDT 14:00→试压→交接）
# ---------------------------------------------------------------------------
def _load_candidate_spools(conn, project_no='all', policy=None):
    """按双条件准入与缺件剔除，加载待配料/待组对管段池。"""
    pol = policy or sc_mod.get_policy(conn)
    req_open = bool(pol.get('require_open_date', 1))
    req_exc = bool(pol.get('require_exc_closed', 1))
    kit_req_cut = bool(pol.get('kitting_require_cut_date', 1))

    # 1) 活跃未关闭异常集合（exceptions 表管段号列为 pipe_no）
    open_exc_spools = set()
    try:
        for r in conn.execute(
            "SELECT DISTINCT pipe_no FROM exceptions "
            "WHERE TRIM(COALESCE(pipe_no, '')) != '' "
            "  AND TRIM(COALESCE(done_date, '')) = '' "
            "  AND COALESCE(status, '') != '已关闭'"
        ).fetchall():
            open_exc_spools.add((r['pipe_no'] or '').strip())
    except sqlite3.OperationalError:
        pass

    # 2) 人工缺件标记集合
    shortage_keys = set()
    for r in conn.execute(
        "SELECT project_no, spool_no FROM aps_kitting_shortages WHERE is_shortage=1"
    ).fetchall():
        shortage_keys.add((r['project_no'], r['spool_no']))

    # 3) 需求计划安装日映射
    demand_map = {}
    try:
        for r in conn.execute(
            'SELECT project_no, block_no, fab_pallet, install_req_date FROM project_demand_plans'
        ).fetchall():
            pno = (r['project_no'] or '').strip()
            blk = (r['block_no'] or '').strip()
            pal = (r['fab_pallet'] or '').strip()
            dt = (r['install_req_date'] or '').strip()
            if not dt:
                continue
            if pal:
                demand_map[(pno, 'P', pal)] = dt
            if blk:
                demand_map[(pno, 'B', blk)] = dt
    except sqlite3.OperationalError:
        pass

    where = ['is_active=1', 'is_excluded=0', "TRIM(COALESCE(handover_date, '')) = ''"]
    params = []
    if project_no and project_no != 'all':
        where.append('project_no=?')
        params.append(project_no)

    sql = (
        'SELECT project_no, spool_no, fab_pallet, block_no, material, dn_mm, weight_kg, '
        '       assigned_team, open_date, cut_date, fit_date, current_stage '
        'FROM project_spools WHERE ' + ' AND '.join(where)
    )
    rows = conn.execute(sql, params).fetchall()

    kitting_pool = []
    fitup_pool = []
    blocked_counts = {
        'no_open_date': 0,
        'open_exception': 0,
        'kitting_shortage': 0,
        'waiting_cut': 0,
        'already_fit': 0,
    }

    for r in rows:
        pno = (r['project_no'] or '').strip()
        sp = (r['spool_no'] or '').strip()
        pal = (r['fab_pallet'] or '').strip()
        blk = (r['block_no'] or '').strip()
        open_d = (r['open_date'] or '').strip()
        cut_d = (r['cut_date'] or '').strip()
        fit_d = (r['fit_date'] or '').strip()

        if fit_d:
            blocked_counts['already_fit'] += 1
            continue
        if req_open and not open_d:
            blocked_counts['no_open_date'] += 1
            continue
        if req_exc and sp in open_exc_spools:
            blocked_counts['open_exception'] += 1
            continue
        if (pno, sp) in shortage_keys:
            blocked_counts['kitting_shortage'] += 1
            continue

        req_date = (
            demand_map.get((pno, 'P', pal))
            or demand_map.get((pno, 'B', blk))
            or ''
        )
        dn = float(r['dn_mm'] or 0)
        item = {
            'project_no': pno,
            'spool_no': sp,
            'fab_pallet': pal,
            'block_no': blk,
            'material': (r['material'] or '').strip(),
            'dn_mm': dn,
            'inch_dia': _dn_to_inch_dia(dn),
            'weight_kg': float(r['weight_kg'] or 0),
            'assigned_team': (r['assigned_team'] or '').strip(),
            'open_date': open_d,
            'cut_date': cut_d,
            'install_req_date': req_date,
        }

        if kit_req_cut and not cut_d:
            blocked_counts['waiting_cut'] += 1
            continue

        kitting_pool.append(item)
        fitup_pool.append(item)

    return kitting_pool, fitup_pool, blocked_counts


def _pick_workcenter(item, wcs, wc_load_on_day, stage='fitup'):
    """
    为托盘或管段挑选最匹配的工位/班组：
      1) 优先同时满足材质范围 + 口径范围（fitup）
      2) 其次优先 assigned_team 匹配
      3) 同等级中挑选当前负荷率最低者
    """
    if not wcs:
        return None
    mat = item.get('material', '')
    dn = float(item.get('dn_mm') or 0)
    team = (item.get('assigned_team') or '').strip()

    def _score(wc):
        mat_ok = 1 if _material_matches(mat, wc.get('material_scope', 'ALL')) else 0
        dn_ok = 1
        if stage == 'fitup' and dn > 0:
            dn_min = float(wc.get('dn_min') or 0)
            dn_max = float(wc.get('dn_max') or 9999)
            dn_ok = 1 if (dn_min <= dn <= dn_max) else 0
        team_ok = 1 if (team and team == (wc.get('team_name') or '').strip()) else 0
        cap = max(1.0, float(wc.get('daily_cap_value') or 1.0))
        load = wc_load_on_day.get(wc['code'], 0.0)
        util = load / cap
        # 越大越优：先匹配材质与口径，再匹配班组，最后选利用率低者
        return (mat_ok, dn_ok, team_ok, -util, -int(wc.get('id') or 0))

    return max(wcs, key=_score)


def _spool_load_value(spool, cap_unit):
    u = (cap_unit or '寸径/天').strip()
    if u == '根/天':
        return 1.0
    if u == '吨/天':
        return round(max(0.01, float(spool.get('weight_kg') or 0) / 1000.0), 4)
    return float(spool.get('inch_dia') or 1.0)


def generate_stage_plan(conn, params=None, username=''):
    """
    生成并持久化一期「配料波次 + 组对班组 + 后道顺流推演」日计划。
    """
    ensure_schema(conn)
    params = params or {}
    pol = sc_mod.get_policy(conn)

    project_no = str(params.get('project_no') or 'all').strip() or 'all'
    start_d = _parse_date(params.get('start_date')) or datetime.date.today()
    horizon_days = max(3, min(60, int(params.get('horizon_days') or pol.get('horizon_days') or 14)))
    kitting_buffer_days = max(0, min(14, int(
        params['kitting_buffer_days'] if 'kitting_buffer_days' in params and params['kitting_buffer_days'] is not None
        else pol.get('kitting_buffer_days', 1)
    )))
    kitting_daily_cap_global = max(1, int(
        params['kitting_daily_pallet_cap'] if 'kitting_daily_pallet_cap' in params and params['kitting_daily_pallet_cap'] is not None
        else pol.get('kitting_daily_pallet_cap', 20)
    ))
    fitup_wip_cap = max(5, int(
        params['fitup_wip_cap'] if 'fitup_wip_cap' in params and params['fitup_wip_cap'] is not None
        else pol.get('fitup_wip_cap', 60)
    ))
    weld_days = max(1, min(7, int(params.get('weld_days') or 1)))
    test_days = max(1, min(7, int(params.get('test_days') or 1)))
    handover_days = max(1, min(7, int(params.get('handover_days') or 1)))
    plan_name = str(params.get('plan_name') or '').strip() or (
        f"{'全项目' if project_no == 'all' else project_no} 配料与组对计划 ({_fmt_date(start_d)})"
    )

    cal_map = _build_calendar_map(conn)
    all_wcs = sc_mod.list_workcenters(conn)
    kit_wcs = [w for w in all_wcs if w['stage'] == 'kitting' and w['enabled']]
    fit_wcs = [w for w in all_wcs if w['stage'] == 'fitup' and w['enabled']]

    kitting_pool, fitup_pool, blocked_counts = _load_candidate_spools(conn, project_no=project_no, policy=pol)

    # ------------------------------------------------------------------
    # Step A: 配料波次日计划（按托盘波次排产，受托盘日产能上限与日历约束）
    # ------------------------------------------------------------------
    pallet_groups = {}
    for sp in kitting_pool:
        pal_key = (sp['project_no'], sp['fab_pallet'] or f"SINGLE-{sp['spool_no']}")
        g = pallet_groups.setdefault(pal_key, {
            'project_no': sp['project_no'],
            'fab_pallet': sp['fab_pallet'] or f"SINGLE-{sp['spool_no']}",
            'block_no': sp['block_no'],
            'spools': [],
            'total_inch_dia': 0.0,
            'earliest_req': '',
            'material': sp['material'],
            'assigned_team': sp['assigned_team'],
        })
        g['spools'].append(sp)
        g['total_inch_dia'] += sp['inch_dia']
        if sp['install_req_date']:
            if not g['earliest_req'] or sp['install_req_date'] < g['earliest_req']:
                g['earliest_req'] = sp['install_req_date']

    sorted_pallets = sorted(
        pallet_groups.values(),
        key=lambda g: (g['earliest_req'] or '9999-12-31', -g['total_inch_dia'], g['fab_pallet'])
    )

    # 日期范围（允许自动顺延最多 horizon_days + 21 天以避免截断，同时标记 horizon 内/外）
    max_search_days = horizon_days + 21
    kit_wc_day_load = {}     # (wc_code, date_str) -> pallet_count
    kit_global_day_load = {} # date_str -> pallet_count
    pallet_kit_date = {}     # (project_no, fab_pallet_key) -> date_obj
    kitting_items = []

    for rank, pal in enumerate(sorted_pallets, 1):
        chosen_wc = _pick_workcenter(pal, kit_wcs, {}, stage='kitting')
        if not chosen_wc:
            continue
        wc_code = chosen_wc['code']
        base_cap = max(1.0, float(chosen_wc.get('daily_cap_value') or 10.0))

        assigned_date = None
        for offset in range(max_search_days):
            d = start_d + datetime.timedelta(days=offset)
            ds = _fmt_date(d)
            factor = get_day_capacity_factor(d, cal_map, wc_code)
            if factor <= 0:
                continue
            eff_cap = max(1.0, base_cap * factor)
            eff_global = max(1.0, kitting_daily_cap_global * get_day_capacity_factor(d, cal_map, ''))
            cur_wc = kit_wc_day_load.get((wc_code, ds), 0.0)
            cur_gl = kit_global_day_load.get(ds, 0.0)
            if cur_wc + 1.0 <= eff_cap and cur_gl + 1.0 <= eff_global:
                assigned_date = d
                kit_wc_day_load[(wc_code, ds)] = cur_wc + 1.0
                kit_global_day_load[ds] = cur_gl + 1.0
                break

        if assigned_date is None:
            assigned_date = advance_workdays(start_d + datetime.timedelta(days=horizon_days - 1), 1, cal_map, wc_code)
            ds = _fmt_date(assigned_date)
            kit_wc_day_load[(wc_code, ds)] = kit_wc_day_load.get((wc_code, ds), 0.0) + 1.0
            kit_global_day_load[ds] = kit_global_day_load.get(ds, 0.0) + 1.0

        pal_key = (pal['project_no'], pal['fab_pallet'])
        pallet_kit_date[pal_key] = assigned_date
        ds = _fmt_date(assigned_date)

        for sp in pal['spools']:
            kitting_items.append({
                'stage': 'kitting',
                'plan_date': ds,
                'workcenter_code': wc_code,
                'workcenter_name': chosen_wc['name'],
                'team_name': chosen_wc['team_name'],
                'project_no': sp['project_no'],
                'fab_pallet': sp['fab_pallet'],
                'block_no': sp['block_no'],
                'spool_no': sp['spool_no'],
                'material': sp['material'],
                'dn_mm': sp['dn_mm'],
                'inch_dia': sp['inch_dia'],
                'weight_kg': sp['weight_kg'],
                'priority_rank': rank,
                'install_req_date': sp['install_req_date'],
                'est_weld_date': '',
                'est_ndt_ready_at': '',
                'est_test_date': '',
                'est_handover_date': '',
                'due_status': 'no_due',
                'locked': 0,
                'note': f"托盘波次 #{rank}",
            })

    # ------------------------------------------------------------------
    # Step B: 组对班组日计划 + 后道顺流推演（不锁死工人/胎架）
    # ------------------------------------------------------------------
    def _fit_sort_key(sp):
        pal_key = (sp['project_no'], sp['fab_pallet'] or f"SINGLE-{sp['spool_no']}")
        kd = pallet_kit_date.get(pal_key, start_d)
        return (
            sp['install_req_date'] or '9999-12-31',
            _fmt_date(kd),
            -sp['inch_dia'],
            sp['spool_no'],
        )

    sorted_fit_spools = sorted(fitup_pool, key=_fit_sort_key)
    fit_wc_day_load = {}    # (wc_code, date_str) -> load (inch_dia / count / ton)
    fit_day_spool_cnt = {}  # date_str -> spool_count (checked against fitup_wip_cap)
    fitup_items = []
    due_counts = {'on_time': 0, 'at_risk': 0, 'overdue': 0, 'no_due': 0}

    for rank, sp in enumerate(sorted_fit_spools, 1):
        pal_key = (sp['project_no'], sp['fab_pallet'] or f"SINGLE-{sp['spool_no']}")
        kd = pallet_kit_date.get(pal_key, start_d)
        earliest_d = advance_workdays(kd, kitting_buffer_days, cal_map)

        # 选定最合适的班组/工位组
        day0_loads = {w['code']: fit_wc_day_load.get((w['code'], _fmt_date(earliest_d)), 0.0) for w in fit_wcs}
        chosen_wc = _pick_workcenter(sp, fit_wcs, day0_loads, stage='fitup')
        if not chosen_wc:
            continue
        wc_code = chosen_wc['code']
        base_cap = max(1.0, float(chosen_wc.get('daily_cap_value') or 100.0))
        load_val = _spool_load_value(sp, chosen_wc.get('cap_unit', '寸径/天'))

        assigned_date = None
        for offset in range(max_search_days):
            d = earliest_d + datetime.timedelta(days=offset)
            ds = _fmt_date(d)
            factor = get_day_capacity_factor(d, cal_map, wc_code)
            if factor <= 0:
                continue
            eff_cap = max(1.0, base_cap * factor)
            cur_load = fit_wc_day_load.get((wc_code, ds), 0.0)
            cur_cnt = fit_day_spool_cnt.get(ds, 0)
            # 若当日为空，允许单根超大管段（自身寸径 > 日产能）落地，防止死循环
            fits_cap = (cur_load + load_val <= eff_cap) or (cur_load == 0.0)
            fits_wip = (cur_cnt + 1 <= fitup_wip_cap)
            if fits_cap and fits_wip:
                assigned_date = d
                fit_wc_day_load[(wc_code, ds)] = round(cur_load + load_val, 3)
                fit_day_spool_cnt[ds] = cur_cnt + 1
                break

        if assigned_date is None:
            assigned_date = advance_workdays(earliest_d + datetime.timedelta(days=horizon_days), 1, cal_map, wc_code)
            ds = _fmt_date(assigned_date)
            fit_wc_day_load[(wc_code, ds)] = round(fit_wc_day_load.get((wc_code, ds), 0.0) + load_val, 3)
            fit_day_spool_cnt[ds] = fit_day_spool_cnt.get(ds, 0) + 1

        ds = _fmt_date(assigned_date)
        downstream = compute_downstream_dates(
            assigned_date, sp['install_req_date'], cal_map,
            weld_days=weld_days, test_days=test_days, handover_days=handover_days,
        )
        due_counts[downstream['due_status']] = due_counts.get(downstream['due_status'], 0) + 1

        fitup_items.append({
            'stage': 'fitup',
            'plan_date': ds,
            'workcenter_code': wc_code,
            'workcenter_name': chosen_wc['name'],
            'team_name': chosen_wc['team_name'],
            'project_no': sp['project_no'],
            'fab_pallet': sp['fab_pallet'],
            'block_no': sp['block_no'],
            'spool_no': sp['spool_no'],
            'material': sp['material'],
            'dn_mm': sp['dn_mm'],
            'inch_dia': sp['inch_dia'],
            'weight_kg': sp['weight_kg'],
            'priority_rank': rank,
            'install_req_date': sp['install_req_date'],
            'est_weld_date': downstream['est_weld_date'],
            'est_ndt_ready_at': downstream['est_ndt_ready_at'],
            'est_test_date': downstream['est_test_date'],
            'est_handover_date': downstream['est_handover_date'],
            'due_status': downstream['due_status'],
            'locked': 0,
            'note': '',
        })

    # ------------------------------------------------------------------
    # Step C: 持久化 Run + Items
    # ------------------------------------------------------------------
    total_fit_inch = round(sum(i['inch_dia'] for i in fitup_items), 1)
    summary = {
        'kitting_pallets': len(pallet_kit_date),
        'kitting_spools': len(kitting_items),
        'fitup_spools': len(fitup_items),
        'fitup_total_inch_dia': total_fit_inch,
        'due_counts': due_counts,
        'blocked_counts': blocked_counts,
    }
    saved_params = {
        'project_no': project_no,
        'start_date': _fmt_date(start_d),
        'horizon_days': horizon_days,
        'kitting_buffer_days': kitting_buffer_days,
        'kitting_daily_pallet_cap': kitting_daily_cap_global,
        'fitup_wip_cap': fitup_wip_cap,
        'weld_days': weld_days,
        'test_days': test_days,
        'handover_days': handover_days,
    }

    cur = conn.execute(
        'INSERT INTO aps_stage_plan_runs '
        '(plan_name, project_no, start_date, horizon_days, params_json, summary_json, status, created_by, created_at) '
        'VALUES (?,?,?,?,?,?,?,?,?)',
        (
            plan_name,
            project_no,
            _fmt_date(start_d),
            horizon_days,
            json.dumps(saved_params, ensure_ascii=False),
            json.dumps(summary, ensure_ascii=False),
            'draft',
            username or '',
            _now_str(),
        ),
    )
    run_id = cur.lastrowid

    all_items = kitting_items + fitup_items
    if all_items:
        conn.executemany(
            'INSERT INTO aps_stage_plan_items ('
            ' run_id, stage, plan_date, workcenter_code, workcenter_name, team_name,'
            ' project_no, fab_pallet, block_no, spool_no, material, dn_mm, inch_dia, weight_kg,'
            ' priority_rank, install_req_date, est_weld_date, est_ndt_ready_at, est_test_date,'
            ' est_handover_date, due_status, locked, note'
            ') VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            [
                (
                    run_id, it['stage'], it['plan_date'], it['workcenter_code'], it['workcenter_name'],
                    it['team_name'], it['project_no'], it['fab_pallet'], it['block_no'], it['spool_no'],
                    it['material'], it['dn_mm'], it['inch_dia'], it['weight_kg'], it['priority_rank'],
                    it['install_req_date'], it['est_weld_date'], it['est_ndt_ready_at'],
                    it['est_test_date'], it['est_handover_date'], it['due_status'], it['locked'], it['note'],
                )
                for it in all_items
            ],
        )
    conn.commit()
    return get_plan_overview(conn, run_id=run_id)


# ---------------------------------------------------------------------------
# 3. 负荷热力图、明细查询、手工微调与发布
# ---------------------------------------------------------------------------
def _compute_load_matrix(conn, run_row, wcs, cal_map):
    """计算工位/班组 × 日期负荷矩阵（用于前端红线热力图）。"""
    run_id = run_row['id']
    start_d = _parse_date(run_row['start_date']) or datetime.date.today()
    horizon = max(7, min(30, int(run_row['horizon_days'] or 14)))
    dates = [_fmt_date(start_d + datetime.timedelta(days=i)) for i in range(horizon)]

    # 读取该 run 的所有明细
    rows = conn.execute(
        'SELECT stage, plan_date, workcenter_code, fab_pallet, spool_no, inch_dia, weight_kg '
        'FROM aps_stage_plan_items WHERE run_id=?',
        (run_id,),
    ).fetchall()

    # 若有排到 horizon 之后的日期，自动补入 dates（最多再加 7 列）
    extra_dates = sorted({r['plan_date'] for r in rows if r['plan_date'] and r['plan_date'] > dates[-1]})[:7]
    dates = dates + extra_dates

    wc_map = {w['code']: w for w in wcs}
    agg = {}  # (stage, wc_code, date) -> {'spools': int, 'pallets': set, 'inch_dia': float, 'weight_kg': float}
    for r in rows:
        k = (r['stage'], r['workcenter_code'], r['plan_date'])
        a = agg.setdefault(k, {'spools': 0, 'pallets': set(), 'inch_dia': 0.0, 'weight_kg': 0.0})
        a['spools'] += 1
        a['pallets'].add(r['fab_pallet'] or f"SINGLE-{r['spool_no']}")
        a['inch_dia'] += float(r['inch_dia'] or 0)
        a['weight_kg'] += float(r['weight_kg'] or 0)

    matrix = {'kitting': [], 'fitup': []}
    overload_cells = 0

    for stage in ('kitting', 'fitup'):
        stage_wcs = [w for w in wcs if w['stage'] == stage and w['enabled']]
        for w in stage_wcs:
            wc_code = w['code']
            cap_unit = w.get('cap_unit') or ('托盘/天' if stage == 'kitting' else '寸径/天')
            base_cap = max(1.0, float(w.get('daily_cap_value') or 1.0))
            cells = []
            for ds in dates:
                d_obj = _parse_date(ds)
                factor = get_day_capacity_factor(d_obj, cal_map, wc_code) if d_obj else 1.0
                eff_cap = round(base_cap * factor, 1)
                a = agg.get((stage, wc_code, ds))
                if a:
                    if stage == 'kitting' or cap_unit == '托盘/天':
                        used = float(len(a['pallets']))
                    elif cap_unit == '根/天':
                        used = float(a['spools'])
                    elif cap_unit == '吨/天':
                        used = round(a['weight_kg'] / 1000.0, 2)
                    else:
                        used = round(a['inch_dia'], 1)
                    spools_cnt = a['spools']
                    pallets_cnt = len(a['pallets'])
                else:
                    used = 0.0
                    spools_cnt = 0
                    pallets_cnt = 0

                if factor <= 0:
                    status = 'off' if used == 0 else 'overload'
                    pct = 0 if used == 0 else 999
                else:
                    pct = round((used / eff_cap) * 100, 1) if eff_cap > 0 else 0.0
                    if pct > 100.0:
                        status = 'overload'
                    elif pct >= 85.0:
                        status = 'high'
                    elif used > 0:
                        status = 'normal'
                    else:
                        status = 'idle'
                if status == 'overload':
                    overload_cells += 1
                cells.append({
                    'date': ds,
                    'used': round(used, 1),
                    'cap': eff_cap,
                    'pct': pct,
                    'spools': spools_cnt,
                    'pallets': pallets_cnt,
                    'status': status,
                })
            matrix[stage].append({
                'code': wc_code,
                'name': w['name'],
                'team_name': w['team_name'],
                'cap_unit': cap_unit,
                'daily_cap_value': base_cap,
                'cells': cells,
            })

    return {'dates': dates, 'matrix': matrix, 'overload_cells': overload_cells}


def get_plan_overview(conn, run_id=None, project_no='all'):
    ensure_schema(conn)
    runs_rows = conn.execute(
        'SELECT id, plan_name, project_no, start_date, horizon_days, params_json, summary_json, '
        '       status, created_by, created_at, published_at '
        'FROM aps_stage_plan_runs ORDER BY id DESC LIMIT 20'
    ).fetchall()
    runs = []
    for r in runs_rows:
        runs.append({
            'id': r['id'],
            'plan_name': r['plan_name'],
            'project_no': r['project_no'],
            'start_date': r['start_date'],
            'horizon_days': r['horizon_days'],
            'params': json.loads(r['params_json'] or '{}'),
            'summary': json.loads(r['summary_json'] or '{}'),
            'status': r['status'],
            'created_by': r['created_by'],
            'created_at': r['created_at'],
            'published_at': r['published_at'],
        })

    active_row = None
    if run_id:
        active_row = conn.execute('SELECT * FROM aps_stage_plan_runs WHERE id=?', (int(run_id),)).fetchone()
    if active_row is None and runs_rows:
        active_row = runs_rows[0]

    wcs = sc_mod.list_workcenters(conn)
    cal_map = _build_calendar_map(conn)
    projects = [
        r['project_no']
        for r in conn.execute(
            'SELECT DISTINCT project_no FROM project_spools WHERE is_active=1 ORDER BY project_no'
        ).fetchall()
    ]

    # 同时附带后道滞留预警摘要
    stalls = scan_wip_stalls(conn, project_no=project_no if project_no != 'all' else (active_row['project_no'] if active_row else 'all'))

    if active_row is None:
        return {
            'ok': True,
            'active_run': None,
            'runs': runs,
            'projects': projects,
            'workcenters': wcs,
            'load_matrix': {'dates': [], 'matrix': {'kitting': [], 'fitup': []}, 'overload_cells': 0},
            'wip_stall_summary': stalls['summary'],
        }

    load_data = _compute_load_matrix(conn, active_row, wcs, cal_map)
    active_run = {
        'id': active_row['id'],
        'plan_name': active_row['plan_name'],
        'project_no': active_row['project_no'],
        'start_date': active_row['start_date'],
        'horizon_days': active_row['horizon_days'],
        'params': json.loads(active_row['params_json'] or '{}'),
        'summary': json.loads(active_row['summary_json'] or '{}'),
        'status': active_row['status'],
        'created_by': active_row['created_by'],
        'created_at': active_row['created_at'],
        'published_at': active_row['published_at'],
    }
    return {
        'ok': True,
        'active_run': active_run,
        'runs': runs,
        'projects': projects,
        'workcenters': wcs,
        'load_matrix': load_data,
        'wip_stall_summary': stalls['summary'],
    }


def list_plan_items(conn, run_id=None, stage='fitup', workcenter_code='', plan_date='',
                    due_status='', q='', page=1, page_size=100):
    ensure_schema(conn)
    if not run_id:
        row = conn.execute('SELECT id FROM aps_stage_plan_runs ORDER BY id DESC LIMIT 1').fetchone()
        if not row:
            return {'ok': True, 'run_id': None, 'items': [], 'total': 0, 'page': 1, 'page_size': page_size}
        run_id = row['id']

    where = ['run_id=?']
    params = [int(run_id)]
    if stage in ('kitting', 'fitup'):
        where.append('stage=?')
        params.append(stage)
    if workcenter_code and workcenter_code != 'all':
        where.append('workcenter_code=?')
        params.append(workcenter_code)
    if plan_date and plan_date != 'all':
        where.append('plan_date=?')
        params.append(plan_date)
    if due_status and due_status != 'all':
        where.append('due_status=?')
        params.append(due_status)
    if q:
        like = f'%{q.strip()}%'
        where.append('(spool_no LIKE ? OR fab_pallet LIKE ? OR block_no LIKE ? OR team_name LIKE ?)')
        params.extend([like, like, like, like])

    wsql = ' AND '.join(where)
    total = conn.execute(f'SELECT COUNT(*) FROM aps_stage_plan_items WHERE {wsql}', params).fetchone()[0]
    page = max(1, int(page or 1))
    page_size = max(10, min(500, int(page_size or 100)))
    offset = (page - 1) * page_size

    rows = conn.execute(
        f'SELECT * FROM aps_stage_plan_items WHERE {wsql} '
        f'ORDER BY plan_date ASC, priority_rank ASC, id ASC LIMIT ? OFFSET ?',
        params + [page_size, offset],
    ).fetchall()

    items = [dict(r) for r in rows]
    return {
        'ok': True,
        'run_id': int(run_id),
        'items': items,
        'total': total,
        'page': page,
        'page_size': page_size,
    }


def move_plan_item(conn, payload):
    """
    手工微调单条计划的日期、班组/工位组、锁定状态或备注。
    若是组对计划，自动联动重算后道焊接→NDT(次日14:00)→试压→交接时间与交期风险，
    并检查目标工位/日期是否超负荷。
    """
    ensure_schema(conn)
    item_id = int(payload.get('item_id') or 0)
    row = conn.execute('SELECT * FROM aps_stage_plan_items WHERE id=?', (item_id,)).fetchone()
    if not row:
        raise ValueError('未找到对应的计划明细记录')

    new_date = str(payload.get('plan_date') or row['plan_date']).strip()[:10]
    d_obj = _parse_date(new_date)
    if d_obj is None:
        raise ValueError('计划日期格式无效，应为 YYYY-MM-DD')

    new_wc = str(payload.get('workcenter_code') or row['workcenter_code']).strip()
    wcs = {w['code']: w for w in sc_mod.list_workcenters(conn)}
    wc_info = wcs.get(new_wc)
    wc_name = wc_info['name'] if wc_info else row['workcenter_name']
    team_name = wc_info['team_name'] if wc_info else row['team_name']
    locked = int(payload['locked']) if 'locked' in payload and payload['locked'] is not None else int(row['locked'] or 0)
    note = str(payload['note']) if 'note' in payload and payload['note'] is not None else (row['note'] or '')

    est_weld = row['est_weld_date']
    est_ndt = row['est_ndt_ready_at']
    est_test = row['est_test_date']
    est_handover = row['est_handover_date']
    due_status = row['due_status']

    cal_map = _build_calendar_map(conn)
    if row['stage'] == 'fitup':
        run_row = conn.execute('SELECT params_json FROM aps_stage_plan_runs WHERE id=?', (row['run_id'],)).fetchone()
        rparams = json.loads(run_row['params_json'] or '{}') if run_row else {}
        ds_calc = compute_downstream_dates(
            d_obj, row['install_req_date'], cal_map,
            weld_days=rparams.get('weld_days', 1),
            test_days=rparams.get('test_days', 1),
            handover_days=rparams.get('handover_days', 1),
        )
        est_weld = ds_calc['est_weld_date']
        est_ndt = ds_calc['est_ndt_ready_at']
        est_test = ds_calc['est_test_date']
        est_handover = ds_calc['est_handover_date']
        due_status = ds_calc['due_status']

    conn.execute(
        'UPDATE aps_stage_plan_items '
        'SET plan_date=?, workcenter_code=?, workcenter_name=?, team_name=?, '
        '    est_weld_date=?, est_ndt_ready_at=?, est_test_date=?, est_handover_date=?, '
        '    due_status=?, locked=?, note=? '
        'WHERE id=?',
        (
            _fmt_date(d_obj), new_wc, wc_name, team_name,
            est_weld, est_ndt, est_test, est_handover,
            due_status, locked, note, item_id,
        ),
    )

    # 同步刷新 run summary 的交期统计
    if row['stage'] == 'fitup':
        cnt_rows = conn.execute(
            "SELECT due_status, COUNT(*) AS c FROM aps_stage_plan_items "
            "WHERE run_id=? AND stage='fitup' GROUP BY due_status",
            (row['run_id'],),
        ).fetchall()
        due_counts = {'on_time': 0, 'at_risk': 0, 'overdue': 0, 'no_due': 0}
        for cr in cnt_rows:
            due_counts[cr['due_status']] = cr['c']
        run_row = conn.execute('SELECT summary_json FROM aps_stage_plan_runs WHERE id=?', (row['run_id'],)).fetchone()
        if run_row:
            summ = json.loads(run_row['summary_json'] or '{}')
            summ['due_counts'] = due_counts
            conn.execute(
                'UPDATE aps_stage_plan_runs SET summary_json=? WHERE id=?',
                (json.dumps(summ, ensure_ascii=False), row['run_id']),
            )

    conn.commit()
    updated = dict(conn.execute('SELECT * FROM aps_stage_plan_items WHERE id=?', (item_id,)).fetchone())

    # 实时检查目标日期与工位负荷是否超红线
    warning = ''
    if wc_info:
        factor = get_day_capacity_factor(d_obj, cal_map, new_wc)
        eff_cap = float(wc_info.get('daily_cap_value') or 1.0) * factor
        same_rows = conn.execute(
            'SELECT fab_pallet, spool_no, inch_dia, weight_kg FROM aps_stage_plan_items '
            'WHERE run_id=? AND stage=? AND workcenter_code=? AND plan_date=?',
            (row['run_id'], row['stage'], new_wc, _fmt_date(d_obj)),
        ).fetchall()
        cap_unit = wc_info.get('cap_unit') or ('托盘/天' if row['stage'] == 'kitting' else '寸径/天')
        if row['stage'] == 'kitting' or cap_unit == '托盘/天':
            used = float(len({sr['fab_pallet'] or sr['spool_no'] for sr in same_rows}))
        elif cap_unit == '根/天':
            used = float(len(same_rows))
        elif cap_unit == '吨/天':
            used = round(sum(float(sr['weight_kg'] or 0) for sr in same_rows) / 1000.0, 2)
        else:
            used = round(sum(float(sr['inch_dia'] or 0) for sr in same_rows), 1)
        if factor <= 0:
            warning = f"{_fmt_date(d_obj)} 为非工作日/检修日，当前已排 {used} {cap_unit.replace('/天', '')}"
        elif used > eff_cap:
            warning = f"{wc_name} 在 {_fmt_date(d_obj)} 已超产能红线：{used}/{round(eff_cap, 1)} ({cap_unit})"

    return {'ok': True, 'item': updated, 'warning': warning}


def publish_plan_run(conn, run_id, username=''):
    ensure_schema(conn)
    row = conn.execute('SELECT id, status FROM aps_stage_plan_runs WHERE id=?', (int(run_id),)).fetchone()
    if not row:
        raise ValueError('未找到指定的计划版本')
    now = _now_str()
    conn.execute(
        "UPDATE aps_stage_plan_runs SET status='published', published_at=? WHERE id=?",
        (now, int(run_id)),
    )
    conn.commit()
    return {'ok': True, 'run_id': int(run_id), 'status': 'published', 'published_at': now}


# ---------------------------------------------------------------------------
# 4. 后道在制滞留预警扫描（焊接 / NDT 次日14:00 / 试压放行 / 交接）
# ---------------------------------------------------------------------------
def scan_wip_stalls(conn, project_no='all', fit_stall_days=3, weld_stall_days=3,
                    release_stall_days=2, ref_date_str=''):
    """
    扫描已进入组对及后道环节、但尚未完成交接的滞留管段：
      1) fit_done_no_weld: 已组对未焊接 ≥ fit_stall_days 天
      2) weld_done_no_test: 已焊完未试压/放行 ≥ weld_stall_days 天（并标注 NDT 次日14:00 闸门状态）
      3) release_done_no_handover: 已试压或放行未交接 ≥ release_stall_days 天
    """
    ref_d = _parse_date(ref_date_str) or datetime.date.today()
    fit_thr = max(1, int(fit_stall_days or 3))
    weld_thr = max(1, int(weld_stall_days or 3))
    rel_thr = max(1, int(release_stall_days or 2))

    where = [
        'is_active=1',
        'is_excluded=0',
        "TRIM(COALESCE(handover_date, '')) = ''",
        "TRIM(COALESCE(fit_date, '')) != ''",
    ]
    params = []
    if project_no and project_no != 'all':
        where.append('project_no=?')
        params.append(project_no)

    sql = (
        'SELECT project_no, spool_no, fab_pallet, block_no, material, dn_mm, assigned_team, '
        '       fit_date, weld_date, ndt_date, ndt_result, test_date, release_date '
        'FROM project_spools WHERE ' + ' AND '.join(where)
    )
    rows = conn.execute(sql, params).fetchall()

    stalls = []
    counts = {
        'fit_done_no_weld': 0,
        'weld_done_no_test': 0,
        'release_done_no_handover': 0,
        'total': 0,
    }

    for r in rows:
        fit_d = _parse_date(r['fit_date'])
        weld_d = _parse_date(r['weld_date'])
        test_d = _parse_date(r['test_date'])
        rel_d = _parse_date(r['release_date'])

        stall_type = ''
        stall_label = ''
        since_d = None
        ndt_gate_note = ''

        if fit_d and not weld_d:
            days = (ref_d - fit_d).days
            if days >= fit_thr:
                stall_type = 'fit_done_no_weld'
                stall_label = '组对完成滞留未焊'
                since_d = fit_d
        elif weld_d and not test_d and not rel_d:
            days = (ref_d - weld_d).days
            ndt_ready_d = weld_d + datetime.timedelta(days=1)
            ndt_gate_note = f"NDT 闸门: {_fmt_date(ndt_ready_d)} 14:00"
            if (r['ndt_result'] or '').strip():
                ndt_gate_note += f"（结果: {r['ndt_result']}）"
            elif ref_d > ndt_ready_d:
                ndt_gate_note += '（已过出结果时间）'
            if days >= weld_thr:
                stall_type = 'weld_done_no_test'
                stall_label = '焊完滞留未试压/放行'
                since_d = weld_d
        elif test_d or rel_d:
            last_d = max([d for d in (test_d, rel_d) if d is not None])
            days = (ref_d - last_d).days
            if days >= rel_thr:
                stall_type = 'release_done_no_handover'
                stall_label = '试压/放行滞留未交接'
                since_d = last_d

        if stall_type and since_d:
            days = (ref_d - since_d).days
            counts[stall_type] += 1
            counts['total'] += 1
            stalls.append({
                'project_no': r['project_no'],
                'spool_no': r['spool_no'],
                'fab_pallet': r['fab_pallet'] or '',
                'block_no': r['block_no'] or '',
                'material': r['material'] or '',
                'dn_mm': float(r['dn_mm'] or 0),
                'inch_dia': _dn_to_inch_dia(r['dn_mm']),
                'assigned_team': r['assigned_team'] or '',
                'stall_type': stall_type,
                'stall_label': stall_label,
                'since_date': _fmt_date(since_d),
                'stalled_days': days,
                'fit_date': r['fit_date'] or '',
                'weld_date': r['weld_date'] or '',
                'ndt_gate_note': ndt_gate_note,
                'test_date': r['test_date'] or '',
                'release_date': r['release_date'] or '',
            })

    stalls.sort(key=lambda x: (-x['stalled_days'], x['project_no'], x['spool_no']))
    return {
        'ok': True,
        'ref_date': _fmt_date(ref_d),
        'thresholds': {
            'fit_stall_days': fit_thr,
            'weld_stall_days': weld_thr,
            'release_stall_days': rel_thr,
        },
        'summary': counts,
        'items': stalls,
    }


# ---------------------------------------------------------------------------
# 5. Excel 导出（3 个工作表：配料波次日计划 / 组对班组日计划与后道推演 / 后道滞留预警）
# ---------------------------------------------------------------------------
def export_plan_xlsx(conn, run_id=None):
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill

    ensure_schema(conn)
    if not run_id:
        row = conn.execute('SELECT id FROM aps_stage_plan_runs ORDER BY id DESC LIMIT 1').fetchone()
        if not row:
            raise ValueError('当前暂无可导出的计划，请先点击「一键生成计划」')
        run_id = row['id']

    run_row = conn.execute('SELECT * FROM aps_stage_plan_runs WHERE id=?', (int(run_id),)).fetchone()
    if not run_row:
        raise ValueError('未找到指定的计划版本')

    kit_rows = conn.execute(
        "SELECT * FROM aps_stage_plan_items WHERE run_id=? AND stage='kitting' "
        "ORDER BY plan_date ASC, priority_rank ASC, id ASC",
        (int(run_id),),
    ).fetchall()
    fit_rows = conn.execute(
        "SELECT * FROM aps_stage_plan_items WHERE run_id=? AND stage='fitup' "
        "ORDER BY plan_date ASC, priority_rank ASC, id ASC",
        (int(run_id),),
    ).fetchall()
    stalls = scan_wip_stalls(conn, project_no=run_row['project_no'])

    wb = openpyxl.Workbook()
    hdr_fill = PatternFill('solid', fgColor='1E3A8A')
    hdr_font = Font(bold=True, color='FFFFFF', size=10)
    center = Alignment(horizontal='center', vertical='center')

    def _style_header(ws, headers, widths):
        ws.append(headers)
        for idx, w in enumerate(widths, 1):
            cell = ws.cell(row=1, column=idx)
            cell.fill = hdr_fill
            cell.font = hdr_font
            cell.alignment = center
            ws.column_dimensions[openpyxl.utils.get_column_letter(idx)].width = w
        ws.freeze_panes = 'A2'

    # Sheet 1: 配料波次日计划
    ws1 = wb.active
    ws1.title = '配料波次日计划'
    _style_header(
        ws1,
        ['计划日期', '配料区', '班组', '项目号', '制作托盘', '分段', '管段号', '材质', 'DN(mm)', '寸径', '安装需求日', '备注'],
        [13, 18, 12, 12, 16, 12, 22, 10, 10, 8, 13, 18],
    )
    for r in kit_rows:
        ws1.append([
            r['plan_date'], r['workcenter_name'] or r['workcenter_code'], r['team_name'],
            r['project_no'], r['fab_pallet'], r['block_no'], r['spool_no'],
            r['material'], r['dn_mm'], r['inch_dia'], r['install_req_date'], r['note'],
        ])

    # Sheet 2: 组对班组日计划与后道推演
    ws2 = wb.create_sheet('组对班组日计划与后道推演')
    _style_header(
        ws2,
        ['组对计划日', '班组/工位组', '班组', '项目号', '制作托盘', '管段号', '材质', 'DN(mm)', '寸径',
         '预计焊接日(D)', 'NDT结果闸门(D+1 14:00)', '预计试压日', '预计放行交接日', '安装需求日', '交期状态', '备注'],
        [13, 22, 12, 12, 16, 22, 10, 10, 8, 14, 22, 13, 15, 13, 11, 18],
    )
    due_cn = {'on_time': '正常', 'at_risk': '紧张(≤2天)', 'overdue': '逾期风险', 'no_due': '无需求日'}
    for r in fit_rows:
        ws2.append([
            r['plan_date'], r['workcenter_name'] or r['workcenter_code'], r['team_name'],
            r['project_no'], r['fab_pallet'], r['spool_no'], r['material'], r['dn_mm'], r['inch_dia'],
            r['est_weld_date'], r['est_ndt_ready_at'], r['est_test_date'], r['est_handover_date'],
            r['install_req_date'], due_cn.get(r['due_status'], r['due_status']), r['note'],
        ])

    # Sheet 3: 后道滞留预警
    ws3 = wb.create_sheet('后道滞留预警')
    _style_header(
        ws3,
        ['预警类型', '滞留天数', '项目号', '制作托盘', '管段号', '责任班组', '材质', 'DN(mm)',
         '组对日期', '焊接日期', 'NDT 闸门备注', '试压日期', '放行日期'],
        [20, 10, 12, 16, 22, 12, 10, 10, 13, 13, 28, 13, 13],
    )
    for st in stalls['items']:
        ws3.append([
            st['stall_label'], st['stalled_days'], st['project_no'], st['fab_pallet'],
            st['spool_no'], st['assigned_team'], st['material'], st['dn_mm'],
            st['fit_date'], st['weld_date'], st['ndt_gate_note'], st['test_date'], st['release_date'],
        ])

    buf = io.BytesIO()
    wb.save(buf)
    filename = f"stage_plan_{run_row['project_no']}_{run_row['start_date']}_r{run_id}.xlsx"
    return buf.getvalue(), filename


# ---------------------------------------------------------------------------
# 6. HTTP 路由挂载（挂载至 app_mod.Handler）
# ---------------------------------------------------------------------------
def install_routes(app_mod):
    if getattr(app_mod, '_stage_planner_installed', False):
        return
    app_mod._stage_planner_installed = True

    orig_init_db = app_mod.init_db

    def _wrapped_init_db():
        orig_init_db()
        c = app_mod.db()
        try:
            ensure_schema(c)
        finally:
            c.close()

    app_mod.init_db = _wrapped_init_db

    Handler = app_mod.Handler
    orig_do_get = Handler.do_GET
    orig_post_inner = Handler._do_POST_inner

    def _do_get(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if not path.startswith('/api/stage-plan'):
            return orig_do_get(self)

        qs = parse_qs(parsed.query)

        def _q(k, default=''):
            vals = qs.get(k)
            return vals[0] if vals else default

        conn = app_mod.db()
        try:
            ensure_schema(conn)
            user = self.sess_user(conn)
            if not user:
                return self.send_json({'ok': False, 'error': '请先登录后查看排程计划'}, 401)

            if path == '/api/stage-plan/overview':
                run_id = _q('run_id')
                res = get_plan_overview(conn, run_id=int(run_id) if run_id.isdigit() else None,
                                        project_no=_q('project_no', 'all'))
                return self.send_json(res)

            if path == '/api/stage-plan/items':
                run_id = _q('run_id')
                res = list_plan_items(
                    conn,
                    run_id=int(run_id) if run_id.isdigit() else None,
                    stage=_q('stage', 'fitup'),
                    workcenter_code=_q('workcenter_code', 'all'),
                    plan_date=_q('plan_date', 'all'),
                    due_status=_q('due_status', 'all'),
                    q=_q('q', ''),
                    page=int(_q('page', '1') or 1),
                    page_size=int(_q('page_size', '100') or 100),
                )
                return self.send_json(res)

            if path == '/api/stage-plan/wip-stalls':
                res = scan_wip_stalls(
                    conn,
                    project_no=_q('project_no', 'all'),
                    fit_stall_days=int(_q('fit_stall_days', '3') or 3),
                    weld_stall_days=int(_q('weld_stall_days', '3') or 3),
                    release_stall_days=int(_q('release_stall_days', '2') or 2),
                    ref_date_str=_q('ref_date', ''),
                )
                return self.send_json(res)

            if path == '/api/stage-plan/export':
                run_id = _q('run_id')
                data, fname = export_plan_xlsx(conn, run_id=int(run_id) if run_id.isdigit() else None)
                self.send_response(200)
                self.send_header('Content-Type', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
                self.send_header('Content-Disposition', f'attachment; filename="{fname}"')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return

            return self.send_json({'ok': False, 'error': '未知接口'}, 404)
        except ValueError as e:
            return self.send_json({'ok': False, 'error': str(e)}, 400)
        except Exception as e:
            return self.send_json({'ok': False, 'error': f'配料与组对计划接口异常: {e}'}, 500)
        finally:
            conn.close()

    def _do_post_inner(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if not path.startswith('/api/stage-plan'):
            return orig_post_inner(self)

        conn = app_mod.db()
        try:
            ensure_schema(conn)
            user = self.sess_user(conn)
            if not user:
                return self.send_json({'ok': False, 'error': '请先登录后操作排程计划'}, 401)
            if not (self.user_can(user, 'plan_edit') or user.get('role') == 'admin'):
                return self.send_json({'ok': False, 'error': '需要「计划编辑」或管理员权限'}, 403)

            body = self.body_json() or {}
            uname = user.get('name') or user.get('email') or ''

            if path == '/api/stage-plan/generate':
                res = generate_stage_plan(conn, params=body, username=uname)
                return self.send_json(res)

            if path == '/api/stage-plan/item/move':
                res = move_plan_item(conn, body)
                return self.send_json(res)

            if path == '/api/stage-plan/publish':
                run_id = int(body.get('run_id') or 0)
                if not run_id:
                    return self.send_json({'ok': False, 'error': '缺少 run_id'}, 400)
                res = publish_plan_run(conn, run_id, username=uname)
                return self.send_json(res)

            return self.send_json({'ok': False, 'error': '未知接口'}, 404)
        except ValueError as e:
            return self.send_json({'ok': False, 'error': str(e)}, 400)
        except Exception as e:
            return self.send_json({'ok': False, 'error': f'配料与组对计划操作异常: {e}'}, 500)
        finally:
            conn.close()

    Handler.do_GET = _do_get
    Handler._do_POST_inner = _do_post_inner
