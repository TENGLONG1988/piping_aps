# -*- coding: utf-8 -*-
"""三层级首页看板统一数据聚合模块（高层经营驾驶舱 / 中层车间作战室 / 基层我的工作台）。

所有指标直接从 SQLite 业务表实时聚合（plan_items / weekly_plan_items / weekly_audit_logs /
project_rules / exceptions / batches / detail_rows / reports / remnants），保证单一数据源、
零口径分裂，并支持按项目号向下穿透与按角色自动决定默认视角。
"""
import datetime
import json

from server import exc as exc_mod
from server import plan as plan_mod
from server import todo as todo_mod


def _today_str(ref_date=None):
    s = (ref_date or '').strip()[:10]
    if len(s) == 10 and s[4] == '-' and s[7] == '-':
        return s
    return datetime.date.today().strftime('%Y-%m-%d')


def _parse_date(s):
    try:
        return datetime.date.fromisoformat((s or '').strip()[:10])
    except Exception:
        return None


def infer_default_tier(user):
    """按登录用户角色/权限推导首页默认落位视角。"""
    if not user:
        return 'exec'
    role = (user.get('role') or '').strip()
    perms = user.get('perms') or {}
    if role == 'admin':
        return 'exec'
    if role == 'viewer':
        return 'exec'
    if role == 'editor':
        if perms.get('plan_edit') or perms.get('cut_run') or perms.get('edit'):
            return 'mid'
        return 'front'
    return 'front'


def _cutting_summary(c, batch=None, workshop_id='', workshop_name=''):
    """汇总当前活跃批次的下料设备负荷与刀次报工进度（支持按车间匹配对应批次）。"""
    ws_id = (workshop_id or '').strip().lower()
    ws_nm = (workshop_name or '').strip().lower()
    if not batch:
        row = None
        if ws_id and ws_id != 'all':
            cands = {ws_id}
            if ws_id.startswith('ws_'):
                cands.add(ws_id[3:])
            else:
                cands.add('ws_' + ws_id)
            if ws_nm:
                cands.add(ws_nm)
            all_b = c.execute(
                "SELECT id, name, workshop, status FROM batches ORDER BY CASE WHEN status='active' THEN 0 ELSE 1 END, created_at DESC"
            ).fetchall()
            for r in all_b:
                bw = (r[2] or '').strip().lower()
                if bw in cands:
                    row = r
                    break
        else:
            row = c.execute(
                "SELECT id, name, workshop FROM batches WHERE status='active' ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
            if not row:
                row = c.execute(
                    "SELECT id, name, workshop FROM batches ORDER BY created_at DESC LIMIT 1"
                ).fetchone()
        batch_id = row[0] if row else ''
        batch_name = row[1] if row else ''
    else:
        batch_id = batch
        row = c.execute('SELECT name FROM batches WHERE id=?', (batch_id,)).fetchone()
        batch_name = row[0] if row else batch_id

    if not batch_id:
        return {
            'batch': '',
            'batch_name': '',
            'total_cuts': 0,
            'done_cuts': 0,
            'unreported_cuts': 0,
            'progress_pct': 0.0,
            'load_pct': 0.0,
            'devices': [],
            'tasks': [],
        }

    detail_rows = c.execute(
        'SELECT id, device, raw_no, cut_no, drawing, seg_len, endpoint, orient, plan_start, plan_end '
        'FROM detail_rows WHERE batch=? ORDER BY device, raw_no, cut_no',
        (batch_id,),
    ).fetchall()

    reported_keys = set(
        r[0] for r in c.execute(
            "SELECT rkey FROM reports WHERE batch=? AND (actual_end IS NOT NULL AND actual_end != '' OR sign != '')",
            (batch_id,),
        ).fetchall()
    )
    remnant_map = {
        r[0]: r[1] for r in c.execute(
            'SELECT rkey, remnant_no FROM remnants WHERE batch=?', (batch_id,)
        ).fetchall()
    }

    dev_agg = {}
    tasks = []
    for r in detail_rows:
        dev = (r[1] or '未分配设备').strip()
        raw_no = (r[2] or '').strip()
        cut_no = r[3]
        rkey = '%s|%s|%s' % (dev, raw_no, cut_no)
        alt_rkey = '%s#%s' % (raw_no, cut_no)
        is_done = (rkey in reported_keys) or (alt_rkey in reported_keys)
        rem_no = remnant_map.get(raw_no) or remnant_map.get(rkey) or ''

        d = dev_agg.setdefault(dev, {'name': dev, 'total_cuts': 0, 'done_cuts': 0})
        d['total_cuts'] += 1
        if is_done:
            d['done_cuts'] += 1

        if len(tasks) < 40:
            tasks.append({
                'id': r[0],
                'rkey': rkey,
                'device': dev,
                'raw_no': raw_no,
                'cut_no': cut_no,
                'drawing': r[4] or '',
                'seg_len': r[5],
                'plan_start': r[8] or '',
                'plan_end': r[9] or '',
                'reported': is_done,
                'remnant_no': rem_no,
            })

    total_cuts = sum(d['total_cuts'] for d in dev_agg.values())
    done_cuts = sum(d['done_cuts'] for d in dev_agg.values())
    unreported = max(0, total_cuts - done_cuts)
    progress_pct = round(done_cuts / total_cuts * 100, 1) if total_cuts else 0.0

    # 按满载基准 90 刀/班次估算绝对负荷（避免相对峰值公式导致单台最大刀数设备永远 95% 误报瓶颈）
    devices = []
    for d in sorted(dev_agg.values(), key=lambda x: (-x['total_cuts'], x['name'])):
        pct = round(d['done_cuts'] / d['total_cuts'] * 100, 1) if d['total_cuts'] else 0.0
        est_load = round(min(100.0, d['total_cuts'] / 90.0 * 100.0), 1) if d['total_cuts'] else 0.0
        status = 'bottleneck' if est_load >= 90 else ('busy' if est_load >= 75 else 'normal')
        devices.append({
            'name': d['name'],
            'total_cuts': d['total_cuts'],
            'done_cuts': d['done_cuts'],
            'unreported_cuts': d['total_cuts'] - d['done_cuts'],
            'progress_pct': pct,
            'load_pct': est_load,
            'status': status,
        })
    avg_load = round(sum(d['load_pct'] for d in devices) / len(devices), 1) if devices else 0.0

    return {
        'batch': batch_id,
        'batch_name': batch_name,
        'total_cuts': total_cuts,
        'done_cuts': done_cuts,
        'unreported_cuts': unreported,
        'progress_pct': progress_pct,
        'load_pct': avg_load,
        'devices': devices,
        'tasks': tasks,
    }


def _weekly_audit_phase(today_dt, now_dt=None):
    """周计划漏分解考核阶段（周五~周二仅中性提示，周三及周四07:00前黄灯提醒，周四07:00后正式红灯考核）。"""
    wd = today_dt.weekday()  # 0=Mon .. 2=Wed, 3=Thu, 4=Fri .. 6=Sun
    if wd == 2:
        return 'warn'
    if wd == 3:
        cur = now_dt or datetime.datetime.now()
        if today_dt == cur.date() and cur.hour < 7:
            return 'warn'
        return 'enforce'
    return 'info'


def _risk_level(due_rate, overdue_exc, missing_weekly, due_total, due_done=0,
                has_week_plan=True, audit_phase='enforce',
                due_eng_rate=None, weekly_total=0, overdue_rate=0.0):
    """全比例项目健康判灯（95% 绿 / 85%~94.9% 黄 / <85% 红；超期异常按占比 <=5% 绿 / 5%~15% 黄 / >15% 红）。"""
    has_active_plan = bool(has_week_plan) or (weekly_total > 0)
    if not has_active_plan:
        if overdue_exc <= 0 or overdue_rate <= 5.0:
            return 'neutral'
        if overdue_rate > 15.0:
            return 'red'
        return 'amber'

    worst = 'green'

    def _escalate(lvl):
        nonlocal worst
        if _risk_rank(lvl) < _risk_rank(worst):
            worst = lvl

    # 1. 序时已到期达成率（取根数与 DI/t 工程量较低值；保留小样本保护）
    eff_due_rate = due_rate
    if due_rate is not None and due_eng_rate is not None:
        eff_due_rate = min(due_rate, due_eng_rate)
    if due_total > 0 and eff_due_rate is not None:
        missed = max(0, due_total - due_done)
        small_sample_guard = (due_total < 5 and missed <= 1 and overdue_exc == 0)
        if eff_due_rate < 85.0:
            _escalate('amber' if small_sample_guard else 'red')
        elif eff_due_rate < 95.0:
            _escalate('amber')

    # 2. 周计划分解率（周五~周二不考核；周三~周四07:00前最高黄灯；周四07:00后 <85% 红 / <95% 黄）
    if audit_phase in ('warn', 'enforce') and weekly_total > 0:
        wk_decomp_rate = round((weekly_total - missing_weekly) / weekly_total * 100, 1)
        if audit_phase == 'enforce':
            if wk_decomp_rate < 85.0:
                _escalate('red')
            elif wk_decomp_rate < 95.0:
                _escalate('amber')
        else:
            if wk_decomp_rate < 95.0:
                _escalate('amber')

    # 3. 超期异常占比（纯按比例：<=5% 绿 / 5%~15% 黄 / >15% 红）
    if overdue_exc > 0:
        if overdue_rate > 15.0:
            _escalate('red')
        elif overdue_rate > 5.0:
            _escalate('amber')

    return worst


def _risk_rank(level):
    return {'red': 0, 'amber': 1, 'green': 2, 'neutral': 3}.get(level, 4)


def build_overview(c, user=None, batch=None, project='', ref_date=None, who_filter='',
                   workshop_id='', workshop_name='', workshop_members=None):
    """聚合首页三层级看板全部数据（支持按车间成员集合做全口径隔离）。"""
    today = _today_str(ref_date)
    today_dt = _parse_date(today) or datetime.date.today()
    cycle_start, cycle_end = plan_mod.fri_thu_cycle(today)
    audit_phase = _weekly_audit_phase(today_dt)

    # 1. 基础业务读取（分车间时对计划、异常、周计划漏项、项目健康与下料批次全部做车间隔离）
    proj_types = exc_mod.get_project_types(c)
    plan_rows = plan_mod.all_rows(c)
    exc_rows = exc_mod.all_rows(c)
    weekly_audit = plan_mod.get_weekly_audit(c, ref_date=today)

    ws_scoped = workshop_members is not None
    ws_set = set(str(x).strip() for x in (workshop_members or []) if str(x).strip()) if ws_scoped else None

    if ws_scoped:
        plan_rows = [r for r in plan_rows if (r.get('supervisor') or '').strip() in ws_set]
        exc_rows = [r for r in exc_rows if (r.get('solver') or '').strip() in ws_set]
        ws_sups = [
            s for s in (weekly_audit.get('supervisors') or [])
            if (s.get('supervisor') or '').strip() in ws_set
        ]
        ws_tot_w = sum(int(s.get('weekly_count') or 0) for s in ws_sups)
        ws_tot_d = sum(int(s.get('decomposed_count') or 0) for s in ws_sups)
        ws_tot_m = sum(int(s.get('missing_count') or 0) for s in ws_sups)
        weekly_audit = dict(weekly_audit)
        weekly_audit['supervisors'] = ws_sups
        weekly_audit['total_weekly'] = ws_tot_w
        weekly_audit['total_decomposed'] = ws_tot_d
        weekly_audit['total_missing'] = ws_tot_m
        weekly_audit['overall_rate'] = round(ws_tot_d / ws_tot_w * 100, 1) if ws_tot_w else 100.0

    cutting = _cutting_summary(c, batch=batch, workshop_id=workshop_id, workshop_name=workshop_name)

    # 周计划涉及的项目集合（分车间时仅统计该车间成员名下的周计划项目）
    if ws_scoped:
        weekly_projects = []
        if ws_set:
            ph = ','.join(['?'] * len(ws_set))
            weekly_projects = [
                r[0] for r in c.execute(
                    "SELECT DISTINCT project_no FROM weekly_plan_items WHERE project_no != '' AND TRIM(owner) IN (" + ph + ") ORDER BY project_no",
                    tuple(sorted(ws_set)),
                ).fetchall()
            ]
    else:
        weekly_projects = [
            r[0] for r in c.execute(
                "SELECT DISTINCT project_no FROM weekly_plan_items WHERE project_no != '' ORDER BY project_no"
            ).fetchall()
        ]

    # 汇总项目清单：若已启用「项目号填写规范」（project_rules 非空），
    # 严格区分大小写；分车间时仅展示该车间实际有计划/异常/周计划的项目。
    active_proj_set = set()
    for r in plan_rows:
        if r.get('project_no'):
            active_proj_set.add(r['project_no'])
    for r in exc_rows:
        if r.get('project'):
            active_proj_set.add(r['project'])
    for p in weekly_projects:
        active_proj_set.add(p)

    if ws_scoped:
        all_proj_set = (active_proj_set & set(proj_types.keys())) if proj_types else active_proj_set
    elif proj_types:
        all_proj_set = set(proj_types.keys())
    else:
        all_proj_set = active_proj_set

    # 2. 按项目统计周计划缺失数
    missing_by_proj = {}
    all_missing_items = []
    for sup_rec in weekly_audit.get('supervisors') or []:
        sup_name = sup_rec.get('supervisor') or ''
        for it in sup_rec.get('missing_items') or []:
            pno = (it.get('project_no') or '').strip()
            if pno:
                missing_by_proj[pno] = missing_by_proj.get(pno, 0) + 1
            enriched = dict(it)
            enriched.setdefault('supervisor', sup_name)
            all_missing_items.append(enriched)

    weekly_total_by_proj = {}
    wk_cyc_s = weekly_audit.get('cycle_start') or cycle_start
    wk_cyc_e = weekly_audit.get('cycle_end') or cycle_end
    if ws_scoped:
        if ws_set:
            ph_ws = ','.join(['?'] * len(ws_set))
            for r in c.execute(
                "SELECT TRIM(project_no), COUNT(*) FROM weekly_plan_items "
                "WHERE project_no != '' AND week_start = ? AND week_end = ? AND TRIM(owner) IN (" + ph_ws + ") "
                "GROUP BY TRIM(project_no)",
                (wk_cyc_s, wk_cyc_e) + tuple(sorted(ws_set)),
            ).fetchall():
                weekly_total_by_proj[r[0]] = int(r[1] or 0)
    else:
        for r in c.execute(
            "SELECT TRIM(project_no), COUNT(*) FROM weekly_plan_items "
            "WHERE project_no != '' AND week_start = ? AND week_end = ? "
            "GROUP BY TRIM(project_no)",
            (wk_cyc_s, wk_cyc_e),
        ).fetchall():
            weekly_total_by_proj[r[0]] = int(r[1] or 0)

    # 3. 异常统计（超期 / 未关闭 / 跨部门阻塞 / 主管积压）
    open_excs = [r for r in exc_rows if r.get('status') != '已关闭']
    overdue_excs = []
    exc_by_proj = {}
    exc_by_cat1 = {}
    exc_by_solver = {}

    for r in open_excs:
        pno = (r.get('project') or '').strip()
        due_dt = _parse_date(r.get('due_date'))
        delay = (today_dt - due_dt).days if (due_dt and due_dt < today_dt) else 0
        is_late = (r.get('status') == '已延期') or (delay > 0)

        pstat = exc_by_proj.setdefault(pno, {'open': 0, 'overdue': 0})
        pstat['open'] += 1
        if is_late:
            pstat['overdue'] += 1
            overdue_excs.append((r, delay))

            cat1 = (r.get('cat1') or '未分类').strip()
            cb = exc_by_cat1.setdefault(cat1, {
                'cat1': cat1, 'count': 0, 'max_delay': 0, 'projects': set(), 'items': []
            })
            cb['count'] += 1
            if delay > cb['max_delay']:
                cb['max_delay'] = delay
            if pno:
                cb['projects'].add(pno)
            if len(cb['items']) < 12:
                cb['items'].append({
                    'id': r.get('id'),
                    'project': pno,
                    'pipe_no': r.get('pipe_no') or '',
                    'cat2': r.get('cat2') or '',
                    'descr': r.get('descr') or '',
                    'solver': r.get('solver') or '',
                    'due_date': r.get('due_date') or '',
                    'delay_days': delay,
                })

        solver = (r.get('solver') or '未指定').strip()
        sb = exc_by_solver.setdefault(solver, {'solver': solver, 'open': 0, 'overdue': 0, 'max_delay': 0})
        sb['open'] += 1
        if is_late:
            sb['overdue'] += 1
            if delay > sb['max_delay']:
                sb['max_delay'] = delay

    overdue_blockers = []
    for cb in sorted(exc_by_cat1.values(), key=lambda x: (-x['count'], -x['max_delay'], x['cat1']))[:6]:
        overdue_blockers.append({
            'cat1': cb['cat1'],
            'count': cb['count'],
            'max_delay': cb['max_delay'],
            'projects': sorted(cb['projects']),
            'items': cb['items'],
        })

    supervisor_exc = sorted(
        exc_by_solver.values(),
        key=lambda x: (-x['overdue'], -x['open'], x['solver']),
    )

    # 4. 本周（周五~下周四）计划统计 & 项目健康度卡片（拆分「序时已到期(plan_date < today)」与「全周累计」）
    week_rows = [
        r for r in plan_rows
        if cycle_start <= (r.get('plan_date') or '') <= cycle_end
    ]
    week_total = len(week_rows)
    week_done = sum(1 for r in week_rows if (r.get('actual_date') or '').strip())
    week_rate = round(week_done / week_total * 100, 1) if week_total else 0.0

    week_due_rows = [r for r in week_rows if (r.get('plan_date') or '') < today]
    week_due_total = len(week_due_rows)
    week_due_done = sum(1 for r in week_due_rows if (r.get('actual_date') or '').strip())
    week_due_rate = round(week_due_done / week_due_total * 100, 1) if week_due_total else None

    # 按项目聚合本周（若本周无数据，仅展示历史累计但不参与本周达成率判红）
    proj_week_map = {}
    proj_all_map = {}
    for r in plan_rows:
        pno = (r.get('project_no') or '').strip()
        if not pno:
            continue
        proj_all_map.setdefault(pno, []).append(r)
        if cycle_start <= (r.get('plan_date') or '') <= cycle_end:
            proj_week_map.setdefault(pno, []).append(r)

    project_health = []
    for pno in sorted(all_proj_set):
        ptype = proj_types.get(pno, '海工')
        is_ship = (ptype == '商船')
        unit = 't' if is_ship else 'DI'
        week_proj_rows = proj_week_map.get(pno) or []
        has_week_plan = bool(week_proj_rows)
        rows_for_proj = week_proj_rows if has_week_plan else (proj_all_map.get(pno) or [])
        scope_label = '本周' if has_week_plan else '累计'
        qt = len(rows_for_proj)
        qd = sum(1 for r in rows_for_proj if (r.get('actual_date') or '').strip())
        qr = round(qd / qt * 100, 1) if qt else 0.0

        due_proj_rows = [r for r in week_proj_rows if (r.get('plan_date') or '') < today]
        due_t = len(due_proj_rows)
        due_d = sum(1 for r in due_proj_rows if (r.get('actual_date') or '').strip())
        due_r = round(due_d / due_t * 100, 1) if due_t else None

        due_eng_t = 0.0
        due_eng_d = 0.0
        for r in due_proj_rows:
            v = r.get('weight_kg') if is_ship else r.get('prefab_inch')
            if v is not None:
                fv = float(v) / 1000.0 if is_ship else float(v)
                due_eng_t += fv
                if (r.get('actual_date') or '').strip():
                    due_eng_d += fv
        due_eng_r = round(due_eng_d / due_eng_t * 100, 1) if due_eng_t > 0 else None

        eng_t = 0.0
        eng_d = 0.0
        for r in rows_for_proj:
            v = r.get('weight_kg') if is_ship else r.get('prefab_inch')
            if v is not None:
                fv = float(v) / 1000.0 if is_ship else float(v)
                eng_t += fv
                if (r.get('actual_date') or '').strip():
                    eng_d += fv
        eng_t = round(eng_t, 2 if is_ship else 1)
        eng_d = round(eng_d, 2 if is_ship else 1)
        eng_r = round(eng_d / eng_t * 100, 1) if eng_t > 0 else None

        p_exc = exc_by_proj.get(pno) or {'open': 0, 'overdue': 0}
        miss_cnt = missing_by_proj.get(pno, 0)
        wk_tot = max(weekly_total_by_proj.get(pno, 0), miss_cnt)
        wk_decomp_r = round((wk_tot - miss_cnt) / wk_tot * 100, 1) if wk_tot > 0 else None
        exc_denom = len(week_proj_rows) or wk_tot or len(proj_all_map.get(pno) or [])
        if exc_denom > 0:
            ov_rate = round(p_exc['overdue'] / exc_denom * 100, 1)
        else:
            ov_rate = 100.0 if p_exc['overdue'] > 0 else 0.0

        risk = _risk_level(
            due_r, p_exc['overdue'], miss_cnt, due_t, due_done=due_d,
            has_week_plan=has_week_plan, audit_phase=audit_phase,
            due_eng_rate=due_eng_r, weekly_total=wk_tot, overdue_rate=ov_rate,
        )

        project_health.append({
            'project_no': pno,
            'project_type': ptype,
            'unit': unit,
            'scope': scope_label,
            'has_week_plan': has_week_plan,
            'qty_done': qd,
            'qty_total': qt,
            'qty_rate': qr,
            'due_done': due_d,
            'due_total': due_t,
            'due_rate': due_r,
            'due_eng_rate': due_eng_r,
            'eng_done': eng_d,
            'eng_total': eng_t,
            'eng_rate': eng_r,
            'open_exc': p_exc['open'],
            'overdue_exc': p_exc['overdue'],
            'overdue_rate': ov_rate,
            'weekly_total': wk_tot,
            'weekly_decomp_rate': wk_decomp_r,
            'missing_weekly': miss_cnt,
            'risk_level': risk,
        })

    project_health.sort(key=lambda x: (
        _risk_rank(x['risk_level']),
        0 if x['has_week_plan'] else 1,
        x['due_rate'] if x['due_rate'] is not None else 101.0,
        -x['overdue_exc'],
        x['project_no'],
    ))

    red_cnt = sum(1 for p in project_health if p['risk_level'] == 'red')
    amber_cnt = sum(1 for p in project_health if p['risk_level'] == 'amber')
    green_cnt = sum(1 for p in project_health if p['risk_level'] == 'green')
    top_risk_note = ''
    if project_health and project_health[0]['risk_level'] in ('red', 'amber'):
        p0 = project_health[0]
        if p0['due_total'] > 0 and p0['due_rate'] is not None:
            top_risk_note = '%s 序时 %.1f%% · 超期异常 %d 条' % (p0['project_no'], p0['due_rate'], p0['overdue_exc'])
        else:
            top_risk_note = '%s 超期异常 %d 条 · 待分解 %d 项' % (p0['project_no'], p0['overdue_exc'], p0['missing_weekly'])

    # 5. 近 14 天趋势（数量 + 预制寸径 DI）
    trend_dates = [
        (today_dt - datetime.timedelta(days=i)).strftime('%Y-%m-%d')
        for i in range(13, -1, -1)
    ]
    trend_map = {
        d: {'date': d, 'label': d[5:], 'plan_qty': 0, 'done_qty': 0, 'plan_di': 0.0, 'done_di': 0.0}
        for d in trend_dates
    }
    for r in plan_rows:
        pd = (r.get('plan_date') or '')[:10]
        if pd not in trend_map:
            continue
        t = trend_map[pd]
        t['plan_qty'] += 1
        done = bool((r.get('actual_date') or '').strip())
        if done:
            t['done_qty'] += 1
        di = r.get('prefab_inch')
        if di is not None:
            t['plan_di'] += float(di)
            if done:
                t['done_di'] += float(di)

    trend_14d = []
    for d in trend_dates:
        t = trend_map[d]
        t['plan_di'] = round(t['plan_di'], 1)
        t['done_di'] = round(t['done_di'], 1)
        t['qty_rate'] = round(t['done_qty'] / t['plan_qty'] * 100, 1) if t['plan_qty'] else None
        t['di_rate'] = round(t['done_di'] / t['plan_di'] * 100, 1) if t['plan_di'] > 0 else None
        trend_14d.append(t)

    # 6. 中层 · 车间作战室：今日预警 + 每日×主管完成矩阵（支持按项目切换单/双指标）
    selected_project = (project or '').strip()
    if selected_project and selected_project not in all_proj_set:
        selected_project = ''
    sel_ptype = proj_types.get(selected_project, '海工') if selected_project else ''
    sel_is_ship = (sel_ptype == '商船')
    sel_unit = ('t' if sel_is_ship else 'DI') if selected_project else ''

    # 矩阵日期列：当前 Fri-Thu 7 天
    cs_dt = _parse_date(cycle_start) or today_dt
    matrix_dates = [(cs_dt + datetime.timedelta(days=i)).strftime('%Y-%m-%d') for i in range(7)]
    matrix_rows = [
        r for r in plan_rows
        if (not selected_project or r.get('project_no') == selected_project)
        and (r.get('plan_date') or '') in matrix_dates
    ]

    # 按工程师汇总当前视角（全厂或单项目）的「未分解」与「异常阻塞（未闭环异常）」
    risk_by_sup = {}
    for s in weekly_audit.get('supervisors') or []:
        sup = (s.get('supervisor') or '').strip()
        if not sup:
            continue
        if selected_project:
            miss = sum(
                1 for it in (s.get('missing_items') or [])
                if (it.get('project_no') or '').strip() == selected_project
            )
        else:
            miss = int(s.get('missing_count') or 0)
        if miss > 0:
            risk_by_sup.setdefault(sup, {'undecomposed': 0, 'blocked': 0})['undecomposed'] += miss

    for r in open_excs:
        pno = (r.get('project') or '').strip()
        if selected_project and pno != selected_project:
            continue
        solver = (r.get('solver') or '').strip()
        if not solver:
            continue
        risk_by_sup.setdefault(solver, {'undecomposed': 0, 'blocked': 0})['blocked'] += 1

    sup_set = set()
    for r in matrix_rows:
        if r.get('supervisor'):
            sup_set.add(r['supervisor'])
    for s in weekly_audit.get('supervisors') or []:
        if s.get('supervisor'):
            sup_set.add(s['supervisor'])
    for sup in risk_by_sup:
        sup_set.add(sup)
    matrix_supervisors = sorted(sup_set)

    cells = {sup: {} for sup in matrix_supervisors}
    for r in matrix_rows:
        sup = r.get('supervisor') or ''
        pd = (r.get('plan_date') or '')[:10]
        if sup not in cells or pd not in matrix_dates:
            continue
        cell = cells[sup].setdefault(pd, {
            'qty_done': 0, 'qty_total': 0, 'qty_rate': 0.0,
            'eng_done': 0.0, 'eng_total': 0.0, 'eng_rate': None,
        })
        cell['qty_total'] += 1
        done = bool((r.get('actual_date') or '').strip())
        if done:
            cell['qty_done'] += 1
        if selected_project:
            v = r.get('weight_kg') if sel_is_ship else r.get('prefab_inch')
            if v is not None:
                fv = float(v) / 1000.0 if sel_is_ship else float(v)
                cell['eng_total'] += fv
                if done:
                    cell['eng_done'] += fv

    for sup, dmap in cells.items():
        for pd, cell in dmap.items():
            cell['qty_rate'] = round(cell['qty_done'] / cell['qty_total'] * 100, 1) if cell['qty_total'] else 0.0
            if selected_project:
                cell['eng_total'] = round(cell['eng_total'], 2 if sel_is_ship else 1)
                cell['eng_done'] = round(cell['eng_done'], 2 if sel_is_ship else 1)
                cell['eng_rate'] = round(cell['eng_done'] / cell['eng_total'] * 100, 1) if cell['eng_total'] > 0 else None

    overdue_plan_open = sum(
        1 for r in plan_rows
        if not (r.get('actual_date') or '').strip() and (r.get('plan_date') or '') < today
    )
    today_plan_open = sum(
        1 for r in plan_rows
        if not (r.get('actual_date') or '').strip() and (r.get('plan_date') or '') == today
    )
    due_today_open = overdue_plan_open + today_plan_open

    # 7. 基层 · 我的工作台：按目标主管汇总周计划漏项 + 统一待办（复用 todo.collect）
    all_sups = sorted(set(matrix_supervisors) | {
        (r.get('supervisor') or '').strip() for r in plan_rows if (r.get('supervisor') or '').strip()
    } | {
        (r.get('solver') or '').strip() for r in open_excs if (r.get('solver') or '').strip()
    })

    is_admin = bool(user and user.get('role') == 'admin')
    user_name = ((user or {}).get('name') or '').strip()
    if who_filter and (is_admin or not user):
        target_name = who_filter.strip()
    elif user_name and (user_name in all_sups or not is_admin):
        target_name = user_name
    elif all_sups:
        target_name = all_sups[0]
    else:
        target_name = user_name

    my_missing_weekly = [
        it for it in all_missing_items
        if (not target_name) or (it.get('supervisor') or '').strip() == target_name
    ]

    # 复用 todo.collect 口径构造当前目标人待办
    pseudo_user = {'name': target_name, 'role': 'editor'} if target_name else (user or {'name': '', 'role': 'viewer'})
    todo_data = todo_mod.collect(c, pseudo_user, scope='mine' if target_name else 'all', today=today)

    projects_list = [
        {
            'project_no': p['project_no'],
            'project_type': p['project_type'],
            'unit': p['unit'],
        }
        for p in sorted(project_health, key=lambda x: x['project_no'])
    ]

    return {
        'meta': {
            'today': today,
            'cycle_start': cycle_start,
            'cycle_end': cycle_end,
            'audit_schedule': '每周四 07:00',
            'weekly_audit_phase': audit_phase,
            'default_tier': infer_default_tier(user),
            'is_admin': is_admin,
            'user': {
                'name': user_name,
                'role': (user or {}).get('role') or 'guest',
                'perms': (user or {}).get('perms') or {},
            },
            'workshop': (workshop_id or 'all'),
            'active_batch': cutting['batch'],
            'active_batch_name': cutting['batch_name'],
            'projects': projects_list,
        },
        'exec': {
            'kpi': {
                'week_plan_total': week_total,
                'week_plan_done': week_done,
                'week_plan_rate': week_rate,
                'week_due_total': week_due_total,
                'week_due_done': week_due_done,
                'week_due_rate': week_due_rate,
                'risk_red': red_cnt,
                'risk_amber': amber_cnt,
                'risk_green': green_cnt,
                'risk_top_note': top_risk_note,
                'overdue_exc_total': len(overdue_excs),
                'open_exc_total': len(open_excs),
                'overdue_exc_top': [
                    {'cat1': b['cat1'], 'count': b['count']} for b in overdue_blockers[:3]
                ],
                'cutting_load_pct': cutting['load_pct'],
                'cutting_devices_count': len(cutting['devices']),
                'cutting_done_cuts': cutting['done_cuts'],
                'cutting_total_cuts': cutting['total_cuts'],
                'cutting_progress_pct': cutting['progress_pct'],
            },
            'project_health': project_health,
            'trend_14d': trend_14d,
            'overdue_blockers': overdue_blockers,
        },
        'mid': {
            'alerts': {
                'due_today_open': due_today_open,
                'overdue_plan_open': overdue_plan_open,
                'today_plan_open': today_plan_open,
                'overdue_exc': len(overdue_excs),
                'weekly_missing': weekly_audit.get('total_missing', 0),
                'cutting_unreported': cutting['unreported_cuts'],
            },
            'matrix': {
                'selected_project': selected_project,
                'project_type': sel_ptype,
                'unit': sel_unit,
                'dates': matrix_dates,
                'supervisors': matrix_supervisors,
                'cells': cells,
                'risk_by_sup': risk_by_sup,
            },
            'weekly_audit': weekly_audit,
            'supervisor_exc': supervisor_exc,
            'cutting': {
                'batch': cutting['batch'],
                'batch_name': cutting['batch_name'],
                'load_pct': cutting['load_pct'],
                'progress_pct': cutting['progress_pct'],
                'total_cuts': cutting['total_cuts'],
                'done_cuts': cutting['done_cuts'],
                'devices': cutting['devices'],
            },
        },
        'front': {
            'target_name': target_name,
            'can_switch_who': is_admin or not user,
            'supervisors': all_sups,
            'missing_weekly': my_missing_weekly,
            'todos': todo_data.get('items') or [],
            'todo_counts': todo_data.get('counts') or {},
            'cutting_tasks': cutting['tasks'],
        },
    }
