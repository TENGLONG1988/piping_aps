# -*- coding: utf-8 -*-
"""计划管理模块：日计划看板与计划明细，并与异常管理（server/exc.py）单向自动闭环。

表头 8 列：项目号、管段号、计划完成日期、实际完成日期、主管、异常大类、异常小类、异常描述。
- 异常大类 / 异常小类 / 异常描述 复用 server/exc.py 的 CAT1 枚举与 exc_rules 填写规范；
- 计划行填齐异常三项后自动转入同站 exceptions 表（幂等：同 plan_id 或同 管段号+解决人 更新而不重复创建）。
"""
import io, json, time
from datetime import date, datetime, timedelta
from server import exc

FIELDS = ['项目号', '管段号', '计划完成日期', '实际完成日期', '主管',
          '异常大类', '异常小类', '异常描述']
# 业务列 / 系统列分开：业务列要出现在表单、导入、导出里，系统列只在库里
BIZ = ['project_no', 'pipe_no', 'plan_date', 'actual_date', 'supervisor',
       'cat1', 'cat2', 'descr']
SYS = ['exc_id', 'exc_synced_at', 'creator', 'created_at', 'updated_at']
COLS = BIZ
REQUIRED = ['项目号', '管段号', '计划完成日期', '主管']
F2K = dict(zip(FIELDS, COLS))
# 读取列清单只留一份：增列时改这里，四处查询自动跟随（原先硬编码四份，改名必踩漏）
SEL = 'id,' + ','.join(BIZ + SYS)

XLSX_WIDTHS = {
    '序号': 8, '项目号': 14, '管段号': 18, '计划完成日期': 14, '实际完成日期': 14,
    '主管': 11, '异常大类': 11, '异常小类': 14, '异常描述': 30,
    '履约状态': 11, '偏差(天)': 10, '关联异常ID': 12,
}


def norm(v):
    return exc.norm(v)


def now():
    return time.strftime('%Y-%m-%d %H:%M:%S')


def derive_status(plan_date, actual_date):
    p = norm(plan_date)
    a = norm(actual_date)
    today = date.today().isoformat()
    if a:
        return '按期完成' if (not p or a <= p) else '延期完成'
    if p and p < today:
        return '逾期未完'
    if p and p == today:
        return '今日到期'
    return '计划中'


def calc_delay(plan_date, actual_date):
    p = norm(plan_date)
    a = norm(actual_date)
    if not p:
        return ''
    try:
        pd = date.fromisoformat(p)
        if a:
            return (date.fromisoformat(a) - pd).days
        td = date.today()
        if pd < td:
            return (td - pd).days
        return ''
    except ValueError:
        return ''


def init_plan_db(c):
    c.executescript('''
CREATE TABLE IF NOT EXISTS plan_items(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 project_no TEXT NOT NULL,
 pipe_no TEXT NOT NULL,
 plan_date TEXT NOT NULL,
 actual_date TEXT DEFAULT '',
 supervisor TEXT NOT NULL,
 cat1 TEXT DEFAULT '',
 cat2 TEXT DEFAULT '',
 descr TEXT DEFAULT '',
 exc_id INTEGER,
 exc_synced_at TEXT DEFAULT '',
 creator TEXT DEFAULT '',
 created_at TEXT,
 updated_at TEXT);
CREATE INDEX IF NOT EXISTS idx_plan_key ON plan_items(project_no, pipe_no, plan_date);
CREATE INDEX IF NOT EXISTS idx_plan_uniq ON plan_items(pipe_no, supervisor);
CREATE INDEX IF NOT EXISTS idx_plan_uniq_date ON plan_items(pipe_no, supervisor, plan_date);
CREATE INDEX IF NOT EXISTS idx_plan_date ON plan_items(plan_date);
CREATE TABLE IF NOT EXISTS weekly_plan_items(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 project_no TEXT NOT NULL,
 cut_date TEXT DEFAULT '',
 field_need_date TEXT DEFAULT '',
 block_no TEXT DEFAULT '',
 pipe_no TEXT NOT NULL,
 pipe_dia TEXT DEFAULT '',
 prefab_inch REAL,
 weight_kg REAL,
 pipe_class TEXT DEFAULT '',
 material TEXT DEFAULT '',
 spool_type TEXT DEFAULT '',
 work_stage TEXT DEFAULT '',
 tray_no TEXT DEFAULT '',
 task_item TEXT DEFAULT '',
 owner TEXT NOT NULL,
 plan_date TEXT NOT NULL,
 note TEXT DEFAULT '',
 priority TEXT DEFAULT '',
 week_start TEXT DEFAULT '',
 week_end TEXT DEFAULT '',
 importer TEXT DEFAULT '',
 imported_at TEXT);
CREATE INDEX IF NOT EXISTS idx_wp_key ON weekly_plan_items(project_no, pipe_no, task_item, owner);
CREATE INDEX IF NOT EXISTS idx_wp_key_cyc ON weekly_plan_items(project_no, pipe_no, task_item, owner, week_start);
CREATE INDEX IF NOT EXISTS idx_wp_pipe ON weekly_plan_items(project_no, pipe_no);
CREATE INDEX IF NOT EXISTS idx_wp_cycle ON weekly_plan_items(plan_date, owner);
CREATE TABLE IF NOT EXISTS weekly_audit_logs(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 cycle_start TEXT NOT NULL,
 cycle_end TEXT NOT NULL,
 checked_at TEXT NOT NULL,
 trigger_type TEXT DEFAULT 'manual',
 checked_by TEXT DEFAULT '',
 summary_json TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_wa_cycle ON weekly_audit_logs(cycle_start, cycle_end, id);
''')
    wp_cols = [r[1] for r in c.execute('PRAGMA table_info(weekly_plan_items)')]
    if 'priority' not in wp_cols:
        c.execute("ALTER TABLE weekly_plan_items ADD COLUMN priority TEXT DEFAULT ''")
    c.commit()


def row_to_dict(r):
    d = dict(zip(['id'] + BIZ + SYS, r))
    d['plan_status'] = derive_status(d['plan_date'], d['actual_date'])
    d['delay_days'] = calc_delay(d['plan_date'], d['actual_date'])
    return d


def attach_engineering_qty(c, rows):
    """从周计划按管段号匹配预制寸径（海工）与重量KG（商船）。
    优先按 (project_no, pipe_no) 精确匹配，未命中时兜底按 pipe_no 匹配；
    周计划同一管段多道工序去重取非空值（MAX），避免重复累加。"""
    if not rows:
        return rows
    by_proj_pipe = {}
    by_pipe = {}
    for pno, pipe, inch, wt in c.execute(
        'SELECT project_no, pipe_no, MAX(prefab_inch), MAX(weight_kg) '
        'FROM weekly_plan_items GROUP BY project_no, pipe_no'
    ).fetchall():
        by_proj_pipe[(pno, pipe)] = (inch, wt)
        prev = by_pipe.get(pipe)
        if prev is None:
            by_pipe[pipe] = (inch, wt)
        else:
            by_pipe[pipe] = (prev[0] if prev[0] is not None else inch,
                             prev[1] if prev[1] is not None else wt)
    for r in rows:
        hit = by_proj_pipe.get((r.get('project_no'), r.get('pipe_no')))
        if hit is None:
            hit = by_pipe.get(r.get('pipe_no'))
        if hit is not None:
            r['prefab_inch'] = hit[0]
            r['weight_kg'] = hit[1]
        else:
            r['prefab_inch'] = None
            r['weight_kg'] = None
    return rows


def all_rows(c, q=''):
    rs = [row_to_dict(r) for r in c.execute(
        'SELECT ' + SEL + ' FROM plan_items ORDER BY plan_date DESC, id DESC'
    ).fetchall()]
    attach_engineering_qty(c, rs)
    for i, r in enumerate(rs, start=1):
        r['seq'] = i
    if q:
        ql = q.lower()
        rs = [r for r in rs if any(ql in norm(r.get(k)).lower()
                                   for k in ('project_no', 'pipe_no', 'supervisor', 'cat1', 'cat2', 'descr'))]
    return rs


def validate(c, rec, partial=False, allow_partial_exc=False, touched=None):
    """touched = 本次实际改动的列集合。异常三项（大类/小类/描述）是一个整体约束，
    只在本次真正改到它们时才校验；否则改一个截止日期也会被存量数据的旧组合拦住。"""
    errs = []
    req_keys = REQUIRED if not partial else [k for k in REQUIRED if k in rec]
    for k in req_keys:
        if not norm(rec.get(k)):
            errs.append(k + ' 不能为空')
    for k in ('计划完成日期', '实际完成日期'):
        if k in rec and norm(rec.get(k)) and not exc.date10(rec[k]):
            errs.append(k + ' 不是合法日期')
    if touched is None or '项目号' in touched:
        errs.extend(exc.project_rule_errs(*exc.get_project_rules(c), rec.get('项目号')))
    cat_touched = touched is None or any(
        k in touched for k in ('异常大类', '异常小类', '异常描述'))
    if not cat_touched:
        return errs
    cat1 = norm(rec.get('异常大类'))
    cat2 = norm(rec.get('异常小类'))
    descr = norm(rec.get('异常描述'))
    if cat1 and cat1 not in exc.CAT1:
        errs.append('异常大类限：' + ' / '.join(exc.CAT1))
    has_any_exc = bool(cat1 or cat2 or descr)
    has_all_exc = bool(cat1 and cat2 and descr)
    if has_any_exc and not allow_partial_exc and not has_all_exc:
        errs.append('填写异常时，异常大类、异常小类、异常描述须同时完整')
    errs.extend(exc.rule_errs(*exc.get_rules(c), cat1, cat2))
    return errs


def sync_to_exception(c, plan_row, who, touched=None):
    """计划明细 → 异常明细同步（以 管段号+主管 为定位键）：
    1. 若异常明细已有同 (管段号, 主管) 记录：自动同步实际完成日期、异常大类、异常小类、异常描述
       （遵守既有填写规范，不写非法组合），并补绑 exc_id；
    2. 若尚无对应异常记录：保持原规则，仅当异常三项（大类/小类/描述）填齐且合规时自动建单，
       同时带入当前实际完成日期。
    返回 (exc_id, action): action 为 'created' / 'updated' / 'none'。"""
    pipe_no = norm(plan_row.get('pipe_no'))
    solver = norm(plan_row.get('supervisor'))
    if not (pipe_no and solver):
        return plan_row.get('exc_id'), 'none'

    cat1 = norm(plan_row.get('cat1'))
    cat2 = norm(plan_row.get('cat2'))
    descr = norm(plan_row.get('descr'))
    actual_date = exc.date10(plan_row.get('actual_date')) if norm(plan_row.get('actual_date')) else ''
    plan_date = exc.date10(plan_row.get('plan_date')) or date.today().isoformat()
    proj = norm(plan_row.get('project_no'))
    rules, rule_on = exc.get_rules(c)
    ts = now()

    # 优先匹配本计划行已绑定的异常；未绑定时仅匹配未关闭的同 (管段号, 主管) 异常，避免跨周期撞到历史已关闭异常
    bound_eid = plan_row.get('exc_id')
    hit = c.execute(
        'SELECT id, cat1, cat2, descr, done_date FROM exceptions WHERE id=? AND pipe_no=? AND solver=?',
        (bound_eid, pipe_no, solver)).fetchone() if bound_eid else None
    if not hit:
        hit = c.execute(
            "SELECT id, cat1, cat2, descr, done_date FROM exceptions "
            "WHERE pipe_no=? AND solver=? AND COALESCE(done_date, '') = '' "
            "ORDER BY id DESC LIMIT 1",
            (pipe_no, solver)).fetchone()
    if hit:
        eid, cur_c1, cur_c2, cur_ds, cur_done = hit[0], norm(hit[1]), norm(hit[2]), norm(hit[3]), norm(hit[4])
        patch = {}
        if touched is None:
            if actual_date and not cur_done:
                patch['实际完成日期'] = actual_date
            if cat1 and cat1 in exc.CAT1 and cat1 != cur_c1:
                patch['异常大类'] = cat1
            if cat2 and cat2 != cur_c2:
                patch['异常小类'] = cat2
            if descr and descr != cur_ds:
                patch['异常描述'] = descr
        else:
            if '实际完成日期' in touched and actual_date != cur_done:
                if actual_date and not cur_done:
                    patch['实际完成日期'] = actual_date
                elif not actual_date and cur_done:
                    patch['实际完成日期'] = ''
            if '异常大类' in touched and cat1 and cat1 in exc.CAT1 and cat1 != cur_c1:
                patch['异常大类'] = cat1
            if '异常小类' in touched and cat2 and cat2 != cur_c2:
                patch['异常小类'] = cat2
            if '异常描述' in touched and descr and descr != cur_ds:
                patch['异常描述'] = descr
        if '异常大类' in patch or '异常小类' in patch:
            if exc.rule_errs(rules, rule_on,
                             patch.get('异常大类', cur_c1),
                             patch.get('异常小类', cur_c2)):
                patch.pop('异常大类', None)
                patch.pop('异常小类', None)
        if patch:
            exc.update_row(c, eid, patch, who, 'plan-sync-' + ts.replace(' ', '_'), sync_plan=False)
        if plan_row.get('exc_id') != eid or patch:
            c.execute('UPDATE plan_items SET exc_id=?, exc_synced_at=? WHERE id=?',
                      (eid, ts, plan_row['id']))
        return eid, ('updated' if patch else 'none')

    # 无已存在同键异常：仅当异常三项齐全且合规时自动转入新建
    if not (cat1 and cat2 and descr):
        return plan_row.get('exc_id'), 'none'
    if cat1 not in exc.CAT1:
        return plan_row.get('exc_id'), 'none'
    if rule_on and cat2 not in rules.get(cat1, set()):
        return plan_row.get('exc_id'), 'none'

    note = '来源：日计划（项目 %s，计划完成 %s）' % (proj, plan_date)
    exc_rec = {
        '项目': proj,
        '提出日期': plan_date,
        '提出人': who or '日计划转入',
        '管段号': pipe_no,
        '异常大类': cat1,
        '异常小类': cat2,
        '异常描述': descr,
        '主管': solver,
        '要求完成日期': plan_date,
        '实际完成日期': actual_date,
        '进展': '',
        '备注': note,
        'creator': who or '日计划转入',
    }
    eid = exc.insert_row(c, exc_rec, sync_plan=False)
    c.execute('UPDATE plan_items SET exc_id=?, exc_synced_at=? WHERE id=?',
              (eid, ts, plan_row['id']))
    return eid, 'created'


DUP_KEY_MSG = '管段号「%s」+工程师「%s」+计划完成日期「%s」组合已存在，不能重复录入'
DUP_CYCLE_MSG = '管段号「%s」+工程师「%s」在本周期（%s ~ %s）已排在「%s」，同一周期仅允许排一个日期，如需改期请直接编辑原记录'


def dup_key_errs(c, pipe_no, sup, plan_date='', exclude_id=None):
    """单条新建/编辑的同周期唯一性查重：
    同一「周五~下周四」周期内，同一 (管段号, 工程师) 仅允许排一个日期；
    跨周期滚入允许新增；编辑时传 exclude_id=自身 id，允许本记录在周期内改期。"""
    pipe_no, sup = norm(pipe_no), norm(sup)
    pdate = exc.date10(plan_date) or norm(plan_date)
    if not (pipe_no and sup and pdate):
        return []
    ws, we = fri_thu_cycle(pdate)
    sql = (
        'SELECT plan_date FROM plan_items '
        'WHERE pipe_no=? AND supervisor=? AND plan_date>=? AND plan_date<=?'
    )
    args = [pipe_no, sup, ws, we]
    if exclude_id not in (None, ''):
        sql += ' AND id<>?'
        args.append(exclude_id)
    sql += ' ORDER BY plan_date ASC, id ASC LIMIT 1'
    hit = c.execute(sql, args).fetchone()
    if hit:
        exist_d = norm(hit[0])
        if exist_d == pdate:
            return [DUP_KEY_MSG % (pipe_no, sup, pdate)]
        return [DUP_CYCLE_MSG % (pipe_no, sup, ws, we, exist_d)]
    return []


def create_item(c, rec, who):
    errs = validate(c, rec, partial=False, allow_partial_exc=False)
    if not errs:
        errs = dup_key_errs(c, rec.get('管段号'), rec.get('主管'), rec.get('计划完成日期'))
    if errs:
        return None, errs, 'none'
    pdate = exc.date10(rec.get('计划完成日期')) or norm(rec.get('计划完成日期'))
    adate = exc.date10(rec.get('实际完成日期')) if norm(rec.get('实际完成日期')) else ''
    ts = now()
    cur = c.execute(
        'INSERT INTO plan_items(' + ','.join(BIZ) + ',creator,created_at,updated_at) '
        'VALUES(' + ','.join('?' * (len(BIZ) + 3)) + ')',
        (norm(rec.get('项目号')), norm(rec.get('管段号')), pdate, adate,
         norm(rec.get('主管')), norm(rec.get('异常大类')), norm(rec.get('异常小类')),
         norm(rec.get('异常描述')), who, ts, ts),
    )
    pid = cur.lastrowid
    row = row_to_dict(c.execute(
        'SELECT ' + SEL + ' FROM plan_items WHERE id=?', (pid,),
    ).fetchone())
    eid, act = sync_to_exception(c, row, who, touched=None)
    row['exc_id'] = eid
    c.commit()
    return row, [], act


def update_item(c, pid, patch, who, allow_partial_exc=True):
    r = c.execute('SELECT ' + SEL + ' FROM plan_items WHERE id=?', (pid,)).fetchone()
    if not r:
        return None, ['计划记录不存在'], 'none'
    base = row_to_dict(r)
    merged = {k: base.get(F2K[k], '') for k in FIELDS}
    for k, v in patch.items():
        if k in F2K:
            merged[k] = norm(v)
    errs = validate(c, merged, partial=False, allow_partial_exc=allow_partial_exc,
                    touched=set(patch))
    if not errs:
        # 编辑改到定位列时同样查重（排除自身），否则唯一键会被改重
        errs = dup_key_errs(c, merged['管段号'], merged['主管'], merged['计划完成日期'], exclude_id=pid)
    if errs:
        return None, errs, 'none'
    pdate = exc.date10(merged['计划完成日期']) or merged['计划完成日期']
    adate = exc.date10(merged['实际完成日期']) if norm(merged['实际完成日期']) else ''
    ts = now()
    sets = ['project_no=?', 'pipe_no=?', 'plan_date=?', 'actual_date=?', 'supervisor=?',
            'cat1=?', 'cat2=?', 'descr=?', 'updated_at=?']
    c.execute('UPDATE plan_items SET ' + ','.join(sets) + ' WHERE id=?',
              (merged['项目号'], merged['管段号'], pdate, adate, merged['主管'],
               merged['异常大类'], merged['异常小类'], merged['异常描述'], ts, pid))
    row = row_to_dict(c.execute(
        'SELECT ' + SEL + ' FROM plan_items WHERE id=?', (pid,),
    ).fetchone())
    eid, act = sync_to_exception(c, row, who, touched=set(patch))
    row['exc_id'] = eid
    c.commit()
    return row, [], act


def complete_rows(c, ids, who, actual_date=''):
    """把一批计划标记为完工（实际完成日期），返回实际完成条数。

    单一实现：/api/plan/complete 与待办批量完成共用；已完成的行不覆盖历史日期。
    不提交事务，由调用方统一 commit。
    """
    ids = [int(i) for i in ids]
    if not ids:
        return 0
    adate = exc.norm(actual_date) or now()[:10]
    n = 0
    for pid in ids:
        r = c.execute('SELECT actual_date FROM plan_items WHERE id=?', (pid,)).fetchone()
        if not r or exc.norm(r[0]):
            continue
        row, errs, _ = update_item(c, pid, {'实际完成日期': adate}, who, allow_partial_exc=True)
        if row and not errs:
            n += 1
    return n


def locked_cycle_cutoff(ref_date=None):
    """返回已锁定周期的截止日期（严格早于该日期的记录视为已锁定）。
    业务规则：周期为「周五 ~ 下周四」，过了新周期的周五 24:00（即周六 00:00）锁定上一周期；
    因此周五当天（weekday == 4）保留宽限期，仅锁定上上周期及更早日期。"""
    if ref_date is None or ref_date == '':
        td = date.today()
    elif isinstance(ref_date, datetime):
        td = ref_date.date()
    elif isinstance(ref_date, date):
        td = ref_date
    else:
        s = _parse_weekly_date(ref_date)
        td = date.fromisoformat(s) if s else date.today()
    cur_start = td - timedelta(days=(td.weekday() - 4) % 7)
    return cur_start - timedelta(days=7) if td.weekday() == 4 else cur_start


def is_date_locked(date_str, ref_date=None):
    s = exc.date10(date_str) or norm(date_str)
    if not s:
        return False
    try:
        d = date.fromisoformat(s[:10])
    except ValueError:
        return False
    return d < locked_cycle_cutoff(ref_date)


def plan_delete_lock_guard(actor, plan_dates, ref_date=None):
    """非管理员禁止删除已锁定历史周期的日计划。"""
    restricted, _ = exc._actor_info(actor)
    if not restricted:
        return None
    for d in (plan_dates or []):
        if is_date_locked(d, ref_date=ref_date):
            return '上一周期日计划已于周五 24:00 锁定（含 %s），仅管理员可删除' % (norm(d)[:10] or '历史记录')
    return None


def plan_create_guard(actor, rec, ref_date=None):
    """非管理员新增/导入计划：主管须为本人，且不可写入已锁定历史周期。"""
    restricted, me = exc._actor_info(actor)
    if not restricted:
        return None
    if not me:
        return '账号未填写姓名，无法校验归属，请联系管理员补全姓名'
    pdate = exc.date10(rec.get('计划完成日期')) or norm(rec.get('计划完成日期'))
    if pdate and is_date_locked(pdate, ref_date=ref_date):
        return '上一周期日计划已于周五 24:00 锁定（%s），仅管理员可新增或导入' % pdate[:10]
    sup = norm(rec.get('主管'))
    if sup == me:
        return None
    return '仅允许新增或导入主管为本人的计划（当前主管「%s」）' % (sup or '（空）')


def plan_update_guard(actor, base, patch, ref_date=None):
    """非管理员修改/覆盖已有计划：原主管须为本人，不可改派他人；
    已锁定历史周期对非管理员彻底只读（含实际完成日期与异常字段），异常进展请到异常明细更新。"""
    restricted, me = exc._actor_info(actor)
    if not restricted:
        return None
    if not me:
        return '账号未填写姓名，无法校验归属，请联系管理员补全姓名'
    base_sup = norm(base.get('supervisor'))
    if base_sup != me:
        return '无权修改他人计划：该记录主管为「%s」' % (base_sup or '（空）')
    if '主管' in patch and norm(patch.get('主管')) != base_sup:
        return '非管理员不可将计划主管改派给他人，请联系管理员处理'
    base_pdate = norm(base.get('plan_date'))
    if is_date_locked(base_pdate, ref_date=ref_date):
        if _plan_patch_has_diff(base, patch):
            return '上一周期日计划已于周五 24:00 锁定（%s），仅管理员可修改；未完成请排入新周期，异常进展请到异常明细更新' % base_pdate[:10]
        return None
    elif '计划完成日期' in patch:
        new_pdate = exc.date10(patch.get('计划完成日期')) or norm(patch.get('计划完成日期'))
        if new_pdate and is_date_locked(new_pdate, ref_date=ref_date):
            return '不可将计划日期修改至已锁定的历史周期（%s），仅管理员可操作' % new_pdate[:10]
    return None


def _plan_patch_has_diff(base, patch):
    """判断非空 patch 相对库中原计划是否确有字段变化（用于导入时智能跳过未改动的他人行）。"""
    for f, v in patch.items():
        if f not in F2K:
            continue
        k = F2K[f]
        nv = exc.date10(v) if f in ('计划完成日期', '实际完成日期') else norm(v)
        ov = norm(base.get(k))
        if nv != ov:
            return True
    return False


def bulk_insert(c, recs, who, actor=None, skipped_rows=None):
    """批量导入日计划（同周期内「管段号 + 工程师」仅允许排一个日期，跨周期滚入允许新增）。
    - 库中已存在同「管段号 + 工程师 + 计划完成日期」→ 更新该行「其余列」（非空才覆盖，空单元格保留原值）；
    - 库中同「周五~下周四」周期已存在同「管段号 + 工程师」但日期不同 → 报错拒绝（不静默改期）；
    - 非管理员仅允许新增/更新工程师为本人的计划；导出全表重导时未改动的他人行智能跳过；
    - 同批次内同周期出现重复的 (管段号, 工程师)（同日期或不同日期）→ 报错，不允许重复导入；
    - 异常三项齐全且合规时自动转入 / 同步同站异常明细。"""
    ok, updated, synced, fail, upd_rows = 0, 0, 0, [], []
    seen_cycle = {}  # (pipe_no, supervisor, week_start, week_end) -> (首次出现行号, 计划完成日期)
    for i, rec in enumerate(recs, start=1):
        pipe_no = norm(rec.get('管段号'))
        sup = norm(rec.get('主管'))
        pdate = exc.date10(rec.get('计划完成日期')) or norm(rec.get('计划完成日期'))
        key = (pipe_no, sup, pdate)
        hit = c.execute(
            'SELECT ' + SEL + ' FROM plan_items WHERE pipe_no=? AND supervisor=? AND plan_date=?',
            key).fetchone() if all(key) else None
        if hit:
            base = row_to_dict(hit)
            patch = {k: norm(rec.get(k)) for k in FIELDS if norm(rec.get(k))}
            deny = plan_update_guard(actor, base, patch)
            if deny:
                if not _plan_patch_has_diff(base, patch):
                    if skipped_rows is not None:
                        skipped_rows.append(i)
                    continue
                fail.append({'row': i, 'pipe_no': pipe_no, 'errs': [deny]})
                continue
        else:
            deny = plan_create_guard(actor, rec)
            if deny:
                fail.append({'row': i, 'pipe_no': pipe_no, 'errs': [deny]})
                continue
        errs = validate(c, rec, partial=False, allow_partial_exc=False)
        if errs:
            fail.append({'row': i, 'pipe_no': pipe_no, 'errs': errs})
            continue
        ws, we = fri_thu_cycle(pdate)
        ckey = (pipe_no, sup, ws, we)
        if ckey in seen_cycle:
            prev_row, prev_date = seen_cycle[ckey]
            if prev_date == pdate:
                msg = '管段号「%s」+工程师「%s」+计划完成日期「%s」与本次导入第 %d 行重复，不能重复导入' % (
                    pipe_no, sup, pdate, prev_row)
            else:
                msg = '管段号「%s」+工程师「%s」在本周期（%s ~ %s）与本次导入第 %d 行（%s）重复排期，同一周期仅允许排一个日期' % (
                    pipe_no, sup, ws, we, prev_row, prev_date)
            fail.append({'row': i, 'pipe_no': pipe_no, 'errs': [msg]})
            continue
        if hit:
            # 非空才覆盖：空单元格保留库中原值（与异常明细 upsert 同口径）
            patch = {k: norm(rec.get(k)) for k in FIELDS if norm(rec.get(k))}
            _, uerrs, act = update_item(c, hit[0], patch, who, allow_partial_exc=False)
            if uerrs:
                fail.append({'row': i, 'pipe_no': pipe_no, 'errs': uerrs})
            else:
                seen_cycle[ckey] = (i, pdate)
                updated += 1
                upd_rows.append(i)
                if act in ('created', 'updated'):
                    synced += 1
        else:
            _, cerrs, act = create_item(c, rec, who)
            if cerrs:
                fail.append({'row': i, 'pipe_no': pipe_no, 'errs': cerrs})
            else:
                seen_cycle[ckey] = (i, pdate)
                ok += 1
                if act in ('created', 'updated'):
                    synced += 1
    c.commit()
    return ok, updated, synced, fail, upd_rows


def parse_xlsx(data, sheet_name='日计划明细'):
    import openpyxl
    from datetime import datetime as _dt, date as _date
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        ws = wb[sheet_name] if sheet_name in wb.sheetnames else (wb['计划明细'] if '计划明细' in wb.sheetnames else wb.active)
        it = ws.iter_rows(values_only=True)
        head = [norm(x) for x in next(it, ())]

        def cell(v):
            if v is None:
                return ''
            if isinstance(v, _dt):
                return v.date().isoformat()
            if isinstance(v, _date):
                return v.isoformat()
            return norm(v)

        rows, recs = [], []
        for r in it:
            cells = [cell(v) for v in r]
            rec = {('主管' if h in ('工程师', '责任人') else h): cells[i] for i, h in enumerate(head) if h in F2K or h in ('工程师', '责任人')}
            if any(rec.values()):
                rows.append(cells)
                recs.append(rec)
        return head, rows, recs
    finally:
        wb.close()


def build_export_xlsx(rows):
    head = ['序号'] + FIELDS + ['履约状态', '偏差(天)', '关联异常ID']
    vals = [[
        exc._safe_xlsx_cell(r.get('seq', '')),
        exc._safe_xlsx_cell(r.get('project_no', '')),
        exc._safe_xlsx_cell(r.get('pipe_no', '')),
        exc._safe_xlsx_cell(r.get('plan_date', '')),
        exc._safe_xlsx_cell(r.get('actual_date', '')),
        exc._safe_xlsx_cell(r.get('supervisor', '')),
        exc._safe_xlsx_cell(r.get('cat1', '')),
        exc._safe_xlsx_cell(r.get('cat2', '')),
        exc._safe_xlsx_cell(r.get('descr', '')),
        exc._safe_xlsx_cell(r.get('plan_status', '')),
        exc._safe_xlsx_cell(r.get('delay_days', '')),
        exc._safe_xlsx_cell(r.get('exc_id') or ''),
    ] for r in rows]
    xml = exc.sheet_xml(head, vals, XLSX_WIDTHS,
                        autofilter='A1:%s%d' % (chr(64 + len(head)), len(vals) + 1))
    return exc.make_xlsx([('日计划明细', xml)])


def build_template_xlsx(c=None):
    head = ['序号'] + FIELDS
    # 序号(A) 项目号(B) 管段号(C) 计划完成日期(D) 实际完成日期(E) 主管(F)
    # 异常大类(G) 异常小类(H) 异常描述(I)
    dvs = [('G', exc.CAT1)]
    notes = [
        ['用法', '在「日计划明细」表填数据行；表头 %d 列（含序号），勿增删或改名' % (len(FIELDS) + 1)],
        ['必填列', ' / '.join(REQUIRED)],
        ['异常联动', '异常大类、异常小类、异常描述三项填齐后，导入/保存时自动转入同站「异常明细」管理'],
        ['异常大类', '限 ' + ' / '.join(exc.CAT1) + '（与异常管理口径一致）'],
        ['唯一键', '同一周期（周五~下周四）内同一「管段号 + 工程师」仅允许排一个日期；同日期重复导入自动更新该行其他列（空单元格保留原值），同周期改期请直接编辑原记录；跨周期滚入允许新增'],
    ]
    if c is not None:
        proj_rules, proj_on = exc.get_project_rules(c)
        if proj_on:
            dvs.append(('B', proj_rules))
            notes.append(['规范·项目号', '项目号限：' + ' / '.join(proj_rules)])
        rules, rule_on = exc.get_rules(c)
        if rule_on:
            for a in sorted(rules):
                notes.append(['规范·%s' % a, '异常小类限：' + ' / '.join(sorted(rules[a]))])
        if proj_on or rule_on:
            notes.append(['规范拦截', '不在上述规范内的项目号或分类组合无法导入；如需新增请联系%s在「填写设置」中添加' % exc.RULE_OWNER])
    xml = exc.sheet_xml(head, [], XLSX_WIDTHS,
                        autofilter='A1:%s1' % chr(64 + len(head)), dvs=dvs)
    note = exc.sheet_xml(['项目', '说明'], notes, {'项目': 16, '说明': 66})
    return exc.make_xlsx([('日计划明细', xml), ('填写说明', note)])


# ---------- 周计划导入与每周四 07:00 日计划分解遗漏校验 ----------
WEEKLY_HEADERS = [
    '序号', '项目号', '开料日期', '外场需求日期', '分段号/模块号', '管段号',
    '管径', '预制寸径', '重量KG', '管道级别', '材质类别', '管段类型',
    '作业阶段', '预制托盘号', '任务项', '责任人', '计划完成时间', '备注', '优先级',
]
WEEKLY_TEMPLATE_WIDTHS = {
    '序号': 8, '项目号': 14, '开料日期': 13, '外场需求日期': 14, '分段号/模块号': 16,
    '管段号': 18, '管径': 10, '预制寸径': 11, '重量KG': 11, '管道级别': 11,
    '材质类别': 12, '管段类型': 12, '作业阶段': 12, '预制托盘号': 14, '任务项': 14,
    '责任人': 11, '计划完成时间': 14, '备注': 26, '优先级': 10,
}
WEEKLY_ALIAS = {
    '项目号': 'project_no', '项目': 'project_no',
    '开料日期': 'cut_date',
    '外场需求日期': 'field_need_date',
    '分段号/模块号': 'block_no', '分段号': 'block_no', '模块号': 'block_no',
    '管段号': 'pipe_no',
    '管径': 'pipe_dia',
    '预制寸径': 'prefab_inch', '预制吋径': 'prefab_inch', '寸径': 'prefab_inch', '吋径': 'prefab_inch',
    '重量KG': 'weight_kg', '重量(KG)': 'weight_kg', '重量kg': 'weight_kg', '重量': 'weight_kg',
    '管道级别': 'pipe_class',
    '材质类别': 'material',
    '管段类型': 'spool_type',
    '作业阶段': 'work_stage',
    '预制托盘号': 'tray_no',
    '任务项': 'task_item',
    '责任人': 'owner', '主管': 'owner', '工程师': 'owner',
    '计划完成时间': 'plan_date', '计划完成日期': 'plan_date',
    '备注': 'note',
    '优先级': 'priority',
}


def _norm_priority(v):
    """优先级仅识别「高」，其余统一视作普通（空字符串）。"""
    return '高' if norm(v) == '高' else ''


def build_weekly_template_xlsx(c=None):
    """生成 19 列周滚动计划导入模板（含「备注」后的「优先级」列与填写说明）。"""
    head = list(WEEKLY_HEADERS)
    dvs = [('S', ['高'])]
    notes = [
        ['必填列', '项目号、管段号、责任人、计划完成时间（4 项均不可为空）'],
        ['日期格式', '开料日期、外场需求日期、计划完成时间支持 YYYY-MM-DD 或 Excel 日期格式'],
        ['优先级', '位于「备注」列之后：仅需对重点推进管段填写「高」，普通管段留空即可'],
        ['重点看板', '标记为「高」优先级的管段会自动进入计划看板「高优先级重点推进看板」，实时跟踪分解、异常阻塞与完工状态'],
        ['去重更新', '同一周期（周五~下周四）内同一「项目号 + 管段号 + 任务项 + 责任人」重复导入会自动更新该行字段（含优先级变更）；跨周期滚入自动保留各自周期记录'],
    ]
    if c is not None:
        proj_rules, proj_on = exc.get_project_rules(c)
        if proj_on and proj_rules:
            dvs.insert(0, ('B', proj_rules))
            notes.append(['项目号参考', ' / '.join(proj_rules)])
    xml = exc.sheet_xml(head, [], WEEKLY_TEMPLATE_WIDTHS,
                        autofilter='A1:%s1' % chr(64 + len(head)), dvs=dvs)
    note = exc.sheet_xml(['项目', '说明'], notes, {'项目': 16, '说明': 68})
    return exc.make_xlsx([('周计划明细', xml), ('填写说明', note)])


def fri_thu_cycle(ref_date=None):
    """返回包含 ref_date 的「周五 ~ 下周四」7 天周期 (week_start, week_end)。
    例如：周四 2026-12-17 属于上周五 2026-12-11 ~ 本周四 2026-12-17；
    周五 2026-12-18 属于本周五 2026-12-18 ~ 下周四 2026-12-24。"""
    if ref_date is None or ref_date == '':
        d = date.today()
    elif isinstance(ref_date, datetime):
        d = ref_date.date()
    elif isinstance(ref_date, date):
        d = ref_date
    else:
        s = _parse_weekly_date(ref_date)
        d = date.fromisoformat(s) if s else date.today()
    days_since_fri = (d.weekday() - 4) % 7
    start = d - timedelta(days=days_since_fri)
    end = start + timedelta(days=6)
    return start.isoformat(), end.isoformat()


def _parse_weekly_date(v):
    """兼容 datetime/date、标准日期字符串及 Excel 序列号（如 46374）。"""
    if v is None:
        return ''
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        iv = int(round(v))
        if 35000 <= iv <= 70000:
            return (date(1899, 12, 30) + timedelta(days=iv)).isoformat()
    s = norm(v)
    if not s or s.upper() in ('NA', 'N/A', 'NONE', '-'):
        return ''
    if s.isdigit():
        iv = int(s)
        if 35000 <= iv <= 70000:
            return (date(1899, 12, 30) + timedelta(days=iv)).isoformat()
    d10 = exc.date10(s)
    return d10 or ''


def _parse_float(v):
    if v is None:
        return None
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    s = norm(v)
    if not s or s.upper() in ('NA', 'N/A', 'NONE', '-'):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def parse_weekly_xlsx(data):
    """解析车间双周/周滚动计划 Excel（18 列标准表头），兼容 Excel 日期序列号。"""
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        ws = wb.active
        it = ws.iter_rows(values_only=True)
        head = [norm(x) for x in next(it, ())]
        col_map = []
        for idx, h in enumerate(head):
            k = WEEKLY_ALIAS.get(h)
            if k:
                col_map.append((idx, k))
        if not any(k == 'pipe_no' for _, k in col_map):
            raise ValueError('未识别到「管段号」表头，请确认上传的是周滚动计划 Excel')
        recs = []
        for r in it:
            rec = {}
            for idx, k in col_map:
                v = r[idx] if idx < len(r) else None
                if k in ('cut_date', 'field_need_date', 'plan_date'):
                    rec[k] = _parse_weekly_date(v)
                elif k in ('prefab_inch', 'weight_kg'):
                    rec[k] = _parse_float(v)
                elif k == 'priority':
                    rec[k] = _norm_priority(v)
                else:
                    sv = norm(v)
                    rec[k] = '' if sv.upper() in ('NA', 'NONE') else sv
            if any(rec.get(k) for k in ('project_no', 'pipe_no', 'owner')):
                recs.append(rec)
        return head, recs
    finally:
        wb.close()


def import_weekly_items(c, recs, who='', actor=None):
    """幂等导入周计划（按 project_no + pipe_no + task_item + owner + week_start 同周期更新或跨周期新增）。
    上一周期过了周五 24:00 后锁定，非管理员不可新增或覆盖锁定周期内的数据。"""
    restricted, _ = exc._actor_info(actor)
    added, updated, fail = 0, 0, []
    missing_inch, missing_weight = 0, 0
    high_priority_count = 0
    cycles = set()
    ts = now()
    for i, rec in enumerate(recs, start=1):
        pno = norm(rec.get('project_no'))
        pipe = norm(rec.get('pipe_no'))
        owner = norm(rec.get('owner'))
        pdate = _parse_weekly_date(rec.get('plan_date'))
        task_item = norm(rec.get('task_item'))
        errs = []
        if not pno:
            errs.append('项目号不能为空')
        if not pipe:
            errs.append('管段号不能为空')
        if not owner:
            errs.append('责任人不能为空')
        if not pdate:
            errs.append('计划完成时间不能为空或格式无效')
        if errs:
            fail.append({'row': i, 'pipe_no': pipe, 'errs': errs})
            continue
        ws, we = fri_thu_cycle(pdate)
        cycles.add((ws, we))
        inch = _parse_float(rec.get('prefab_inch'))
        wt = _parse_float(rec.get('weight_kg'))
        if inch is None:
            missing_inch += 1
        if wt is None:
            missing_weight += 1
        hit = c.execute(
            'SELECT id, plan_date FROM weekly_plan_items '
            'WHERE project_no=? AND pipe_no=? AND task_item=? AND owner=? AND week_start=?',
            (pno, pipe, task_item, owner, ws),
        ).fetchone()
        if restricted:
            if is_date_locked(pdate):
                fail.append({'row': i, 'pipe_no': pipe, 'errs': ['上一周期周计划已于周五 24:00 锁定（%s），仅管理员可新增或修改' % pdate]})
                continue
            if hit and is_date_locked(hit[1]):
                fail.append({'row': i, 'pipe_no': pipe, 'errs': ['原记录属于已锁定周期（%s），仅管理员可覆盖修改' % norm(hit[1])]})
                continue
        prio = _norm_priority(rec.get('priority'))
        if prio == '高':
            high_priority_count += 1
        vals = (
            norm(rec.get('cut_date')), norm(rec.get('field_need_date')), norm(rec.get('block_no')),
            norm(rec.get('pipe_dia')), inch, wt,
            norm(rec.get('pipe_class')), norm(rec.get('material')), norm(rec.get('spool_type')),
            norm(rec.get('work_stage')), norm(rec.get('tray_no')), pdate, norm(rec.get('note')),
            prio, ws, we, who, ts,
        )
        if hit:
            c.execute(
                'UPDATE weekly_plan_items SET cut_date=?, field_need_date=?, block_no=?, '
                'pipe_dia=?, prefab_inch=?, weight_kg=?, pipe_class=?, material=?, spool_type=?, '
                'work_stage=?, tray_no=?, plan_date=?, note=?, priority=?, week_start=?, week_end=?, '
                'importer=?, imported_at=? WHERE id=?',
                vals + (hit[0],),
            )
            updated += 1
        else:
            c.execute(
                'INSERT INTO weekly_plan_items('
                'project_no, pipe_no, task_item, owner, '
                'cut_date, field_need_date, block_no, pipe_dia, prefab_inch, weight_kg, '
                'pipe_class, material, spool_type, work_stage, tray_no, plan_date, note, priority, '
                'week_start, week_end, importer, imported_at) '
                'VALUES(' + ','.join('?' * 22) + ')',
                (pno, pipe, task_item, owner) + vals,
            )
            added += 1
    c.commit()
    return {
        'total': len(recs),
        'added': added,
        'updated': updated,
        'high_priority_count': high_priority_count,
        'missing_inch': missing_inch,
        'missing_weight': missing_weight,
        'cycles': [{'start': a, 'end': b} for a, b in sorted(cycles)],
        'failed': fail[:50],
        'failed_count': len(fail),
    }


def _resolve_audit_cycle(ref_date=None, cycle=None):
    cyc = norm(cycle)
    if cyc and cyc != 'current' and '~' in cyc:
        a, b = cyc.split('~', 1)
        sa = exc.date10(a.strip())
        sb = exc.date10(b.strip())
        if sa and sb and sa <= sb:
            return sa, sb
    return fri_thu_cycle(ref_date)


def run_weekly_audit(c, ref_date=None, trigger_type='manual', who='', save=True, cycle=None):
    """按「上周五 ~ 本周四」周期校验每位主管日计划分解是否有遗漏。
    比对键：(管段号, 责任人 ↔ 主管)。
    周计划内同一 (管段号, 责任人) 若多条去重合并，与 plan_items 唯一键同口径。"""
    cycle_start, cycle_end = _resolve_audit_cycle(ref_date=ref_date, cycle=cycle)
    w_rows = []
    for r in c.execute(
        'SELECT project_no, pipe_no, task_item, owner, plan_date, prefab_inch, weight_kg '
        'FROM weekly_plan_items ORDER BY owner, plan_date, project_no, pipe_no'
    ).fetchall():
        wp_d = exc.date10(r[4]) or norm(r[4])[:10]
        if wp_d and cycle_start <= wp_d <= cycle_end:
            w_rows.append((r[0], r[1], r[2], r[3], wp_d, r[5], r[6]))
    # 仅统计本周期（周五~下周四）内日计划已分解的 (管段号, 主管) 集合，跨周期历史日计划不计入本周期分解
    # 统一归一化 plan_date（兼容历史非标准日期或带时间后缀），避免字符串区间比较误判为未分解
    day_keys = set()
    for pipe_v, sup_v, pdate_v in c.execute(
        'SELECT pipe_no, supervisor, plan_date FROM plan_items'
    ).fetchall():
        dp_d = exc.date10(pdate_v) or norm(pdate_v)[:10]
        if dp_d and cycle_start <= dp_d <= cycle_end:
            day_keys.add((norm(pipe_v), norm(sup_v)))
    by_owner = {}
    seen_key = set()
    for pno, pipe, task_item, owner, pdate, inch, wt in w_rows:
        owner = norm(owner) or '未指派'
        pipe = norm(pipe)
        k = (pipe, owner)
        if k in seen_key:
            continue
        seen_key.add(k)
        slot = by_owner.setdefault(owner, {
            'supervisor': owner,
            'task_items': set(),
            'weekly_count': 0,
            'decomposed_count': 0,
            'missing_count': 0,
            'missing_items': [],
        })
        if task_item:
            slot['task_items'].add(task_item)
        slot['weekly_count'] += 1
        if k in day_keys:
            slot['decomposed_count'] += 1
        else:
            slot['missing_count'] += 1
            slot['missing_items'].append({
                'project_no': pno,
                'pipe_no': pipe,
                'task_item': task_item,
                'plan_date': pdate,
                'prefab_inch': inch,
                'weight_kg': wt,
            })

    supervisors = []
    tot_w, tot_d, tot_m = 0, 0, 0
    for owner in sorted(by_owner, key=lambda o: (-by_owner[o]['missing_count'], -by_owner[o]['weekly_count'], o)):
        s = by_owner[owner]
        wc, dc, mc = s['weekly_count'], s['decomposed_count'], s['missing_count']
        tot_w += wc
        tot_d += dc
        tot_m += mc
        supervisors.append({
            'supervisor': owner,
            'task_label': ' / '.join(sorted(s['task_items'])),
            'weekly_count': wc,
            'decomposed_count': dc,
            'missing_count': mc,
            'rate': round(dc / wc * 100, 1) if wc else 100.0,
            'missing_items': s['missing_items'],
        })

    checked_at = now()
    result = {
        'cycle_start': cycle_start,
        'cycle_end': cycle_end,
        'checked_at': checked_at,
        'trigger_type': trigger_type,
        'checked_by': who,
        'total_weekly': tot_w,
        'total_decomposed': tot_d,
        'total_missing': tot_m,
        'overall_rate': round(tot_d / tot_w * 100, 1) if tot_w else 100.0,
        'supervisors': supervisors,
    }
    if save:
        c.execute(
            'INSERT INTO weekly_audit_logs(cycle_start, cycle_end, checked_at, trigger_type, checked_by, summary_json) '
            'VALUES(?,?,?,?,?,?)',
            (cycle_start, cycle_end, checked_at, trigger_type, who, json.dumps(result, ensure_ascii=False)),
        )
        c.commit()
    return result


def get_weekly_audit(c, ref_date=None, cycle=None):
    """获取指定周期（默认当前日期所在「周五~下周四」）的实时校验结果，并返回可选周周期列表。
    周四 07:00 定时任务仍会写入 weekly_audit_logs 供历史留痕与推送。"""
    cur_start, cur_end = fri_thu_cycle(ref_date)
    weekly_total_all = c.execute('SELECT COUNT(*) FROM weekly_plan_items').fetchone()[0]
    live = run_weekly_audit(c, ref_date=ref_date, trigger_type='live', who='', save=False, cycle=cycle)
    cyc_set = {(cur_start, cur_end)}
    for r in c.execute(
        'SELECT DISTINCT week_start, week_end FROM weekly_plan_items '
        'WHERE week_start != "" AND week_end != ""'
    ).fetchall():
        ws = exc.date10(r[0])
        we = exc.date10(r[1])
        if ws and we and ws <= we:
            cyc_set.add((ws, we))
    for (pdate_v,) in c.execute('SELECT DISTINCT plan_date FROM plan_items WHERE plan_date != ""').fetchall():
        dp = exc.date10(pdate_v)
        if dp:
            cyc_set.add(fri_thu_cycle(dp))
    cycles = [
        {'start': a, 'end': b, 'label': a + ' ~ ' + b}
        for a, b in sorted(cyc_set, key=lambda x: x[0], reverse=True)
    ]
    live['has_weekly_data'] = weekly_total_all > 0
    live['weekly_total_all'] = weekly_total_all
    live['from_snapshot'] = False
    live['current_cycle'] = cur_start + '~' + cur_end
    live['active_cycle'] = live['cycle_start'] + '~' + live['cycle_end']
    live['cycles'] = cycles
    return live


def list_weekly_items(c, q='', cycle='current', status='all', owner='', ref_date=None, priority=''):
    """查询周计划明细，并实时比对 plan_items 标注每条是否已分解到日计划。"""
    cur_start, cur_end = fri_thu_cycle(ref_date)
    # 所有已导入的周期（降序）
    cyc_rows = c.execute(
        'SELECT DISTINCT week_start, week_end FROM weekly_plan_items '
        'WHERE week_start != "" AND week_end != "" ORDER BY week_start DESC'
    ).fetchall()
    cycles = [{'start': r[0], 'end': r[1], 'label': r[0] + ' ~ ' + r[1]} for r in cyc_rows]
    # 若当前周期尚无数据但在库中有其他数据，仍保留在下拉选项里
    if not any(x['start'] == cur_start and x['end'] == cur_end for x in cycles):
        cycles.insert(0, {'start': cur_start, 'end': cur_end, 'label': cur_start + ' ~ ' + cur_end + '（当前周期）'})

    sql = (
        'SELECT id, project_no, pipe_no, task_item, owner, cut_date, field_need_date, '
        'block_no, pipe_dia, prefab_inch, weight_kg, pipe_class, material, spool_type, '
        'work_stage, tray_no, plan_date, note, priority, week_start, week_end, importer, imported_at '
        'FROM weekly_plan_items WHERE 1=1'
    )
    params = []
    cyc = norm(cycle)
    if cyc == 'current' or cyc == '':
        sql += ' AND plan_date>=? AND plan_date<=?'
        params.extend([cur_start, cur_end])
        active_cycle = cur_start + '~' + cur_end
    elif cyc == 'all':
        active_cycle = 'all'
    elif '~' in cyc:
        a, b = cyc.split('~', 1)
        sql += ' AND plan_date>=? AND plan_date<=?'
        params.extend([a.strip(), b.strip()])
        active_cycle = a.strip() + '~' + b.strip()
    else:
        active_cycle = 'all'

    sql += ' ORDER BY plan_date, owner, project_no, pipe_no, id'
    raw = c.execute(sql, tuple(params)).fetchall()

    # 已分解的 (管段号, 工程师) -> [(日计划日期, 日计划完成日期), ...]
    day_map = {}
    for pipe_v, sup_v, pdate_v, adate_v in c.execute(
        'SELECT pipe_no, supervisor, plan_date, actual_date FROM plan_items '
        'ORDER BY plan_date ASC, id ASC'
    ).fetchall():
        dp_d = exc.date10(pdate_v) or norm(pdate_v)[:10]
        da_d = exc.date10(adate_v) or norm(adate_v)[:10] if norm(adate_v) else ''
        day_map.setdefault((norm(pipe_v), norm(sup_v)), []).append((dp_d, da_d))

    owners_set = set()
    all_items = []
    for r in raw:
        pipe = norm(r[2])
        ow = norm(r[4]) or '未指派'
        owners_set.add(ow)
        ws_item = exc.date10(r[19]) or ''
        we_item = exc.date10(r[20]) or ''
        if not (ws_item and we_item):
            ws_item, we_item = fri_thu_cycle(r[16])
        hits = [h for h in (day_map.get((pipe, ow)) or []) if ws_item <= h[0] <= we_item]
        decomposed = bool(hits)
        day_plan_dates = list(dict.fromkeys(p for p, _ in hits if p))
        day_actual_dates = list(dict.fromkeys(a for _, a in hits if a))
        all_items.append({
            'id': r[0],
            'project_no': r[1],
            'pipe_no': pipe,
            'task_item': r[3],
            'owner': ow,
            'cut_date': r[5],
            'field_need_date': r[6],
            'block_no': r[7],
            'pipe_dia': r[8],
            'prefab_inch': r[9],
            'weight_kg': r[10],
            'pipe_class': r[11],
            'material': r[12],
            'spool_type': r[13],
            'work_stage': r[14],
            'tray_no': r[15],
            'plan_date': r[16],
            'day_plan_date': ' / '.join(day_plan_dates),
            'day_actual_date': ' / '.join(day_actual_dates),
            'note': r[17],
            'priority': _norm_priority(r[18]),
            'week_start': r[19],
            'week_end': r[20],
            'importer': r[21],
            'imported_at': r[22],
            'decomposed': decomposed,
            'decomp_status': '已分解' if decomposed else '漏分解',
        })

    # 基于周期内全量先计算汇总计数，再按工程师/关键词/优先级/状态筛选
    ow_f = norm(owner)
    kw = norm(q).lower()
    st_f = norm(status).lower()
    pr_f = norm(priority).lower()

    scoped = [x for x in all_items if (not ow_f or x['owner'] == ow_f)]
    if kw:
        scoped = [
            x for x in scoped
            if kw in ' '.join([
                x['project_no'], x['pipe_no'], x['owner'], x['task_item'],
                x['block_no'], x['tray_no'], x['note'], x['priority'],
                x['day_plan_date'], x['day_actual_date'],
            ]).lower()
        ]

    high_cnt = sum(1 for x in scoped if x['priority'] == '高')
    if pr_f in ('high', '高', '1', 'true'):
        scoped = [x for x in scoped if x['priority'] == '高']

    tot = len(scoped)
    decomp_cnt = sum(1 for x in scoped if x['decomposed'])
    miss_cnt = tot - decomp_cnt

    if st_f in ('missing', '漏分解', 'miss'):
        rows = [x for x in scoped if not x['decomposed']]
    elif st_f in ('decomposed', '已分解', 'ok'):
        rows = [x for x in scoped if x['decomposed']]
    else:
        rows = scoped

    return {
        'rows': rows,
        'total': tot,
        'decomposed_count': decomp_cnt,
        'missing_count': miss_cnt,
        'high_priority_count': high_cnt,
        'current_cycle': cur_start + '~' + cur_end,
        'active_cycle': active_cycle,
        'cycles': cycles,
        'owners': sorted(owners_set),
    }


class WeeklyDeleteBlockedError(PermissionError):
    """周计划删除被归属或周期锁定拦截时携带汇总诊断信息。"""
    def __init__(self, msg, details=None):
        super().__init__(msg)
        self.details = details or {}


class WeeklyDeleteConflictError(ValueError):
    """并发变更导致实际命中条数与预期不一致。"""


def delete_weekly_items(c, ids=None, filters=None, actor=None, who='', expected_count=None):
    """按勾选 ID 或当前筛选条件批量删除周计划明细，删除后同步刷新周计划校验快照。"""
    target_pairs = []  # [(id, owner, plan_date), ...]
    ref_date = None
    skipped_missing = 0
    if ids is not None:
        clean_ids = []
        seen = set()
        for x in ids:
            if isinstance(x, bool):
                raise ValueError('周计划记录 ID 无效')
            try:
                iv = int(x)
            except (TypeError, ValueError):
                raise ValueError('周计划记录 ID 无效')
            if iv <= 0:
                raise ValueError('周计划记录 ID 无效')
            if iv not in seen:
                seen.add(iv)
                clean_ids.append(iv)
        if not clean_ids:
            raise ValueError('请至少选择一条周计划明细')
        for i in range(0, len(clean_ids), 500):
            chunk = clean_ids[i:i + 500]
            rows = c.execute(
                'SELECT id, owner, plan_date FROM weekly_plan_items WHERE id IN (%s)' % ','.join('?' * len(chunk)),
                chunk,
            ).fetchall()
            target_pairs.extend((int(r[0]), norm(r[1]), norm(r[2])) for r in rows)
        skipped_missing = max(0, len(clean_ids) - len(target_pairs))
    elif isinstance(filters, dict):
        ref_date = norm(filters.get('ref_date') or filters.get('date')) or None
        matched = list_weekly_items(
            c,
            q=filters.get('q') or '',
            cycle=filters.get('cycle') or 'current',
            status=filters.get('status') or 'all',
            owner=filters.get('owner') or '',
            ref_date=ref_date,
            priority=filters.get('priority') or '',
        )
        target_pairs = [(int(r['id']), norm(r.get('owner')), norm(r.get('plan_date'))) for r in (matched.get('rows') or [])]
        if expected_count is not None:
            if isinstance(expected_count, bool):
                raise ValueError('expected_count 无效')
            try:
                exp = int(expected_count)
            except (TypeError, ValueError):
                raise ValueError('expected_count 无效')
            if exp != len(target_pairs):
                raise WeeklyDeleteConflictError(
                    '数据已变更：弹窗预期删除 %d 条，当前实际匹配 %d 条，已取消删除，请刷新列表后重试' % (exp, len(target_pairs))
                )
    else:
        raise ValueError('缺少删除条件（ids 或 filters）')

    if not target_pairs:
        return {'deleted': 0, 'ids': [], 'skipped_missing': skipped_missing, 'audit': None}

    # 非管理员归属与周期锁定校验：完整扫描所有命中记录并给出准确统计诊断
    if actor and actor.get('role') != 'admin':
        me = norm(actor.get('name'))
        if not me:
            raise WeeklyDeleteBlockedError(
                '账号未填写姓名，无法匹配周计划归属：请联系管理员补姓名或代为处理',
                {'total': len(target_pairs), 'deletable_count': 0, 'other_owner_count': len(target_pairs), 'locked_count': 0},
            )
        other_counts = {}
        locked_dates = []
        locked_count = 0
        other_count = 0
        deletable_count = 0
        for _, ow, pdate in target_pairs:
            is_other = ow != me
            is_locked = is_date_locked(pdate, ref_date=ref_date)
            if is_other:
                other_count += 1
                lbl = ow or '（空）'
                other_counts[lbl] = other_counts.get(lbl, 0) + 1
            if is_locked:
                locked_count += 1
                d10 = pdate[:10] if pdate else '历史记录'
                if d10 not in locked_dates:
                    locked_dates.append(d10)
            if not is_other and not is_locked:
                deletable_count += 1
        if other_count or locked_count:
            parts = []
            if other_count:
                top = sorted(other_counts.items(), key=lambda x: (-x[1], x[0]))
                owners_txt = '、'.join('%s×%d' % (k, v) for k, v in top[:5])
                if len(top) > 5:
                    owners_txt += ' 等'
                parts.append('属于他人 %d 条（%s）' % (other_count, owners_txt))
            if locked_count:
                locked_dates.sort()
                dates_txt = '、'.join(locked_dates[:3])
                if len(locked_dates) > 3:
                    dates_txt += ' 等'
                parts.append('已锁定周期 %d 条（含 %s）' % (locked_count, dates_txt))
            msg = '无法整批删除：共命中 %d 条（其中可删除 %d 条），含%s。请先取消勾选受限记录或联系管理员处理。' % (
                len(target_pairs), deletable_count, '，'.join(parts)
            )
            raise WeeklyDeleteBlockedError(msg, {
                'total': len(target_pairs),
                'deletable_count': deletable_count,
                'other_owner_count': other_count,
                'other_owners': other_counts,
                'locked_count': locked_count,
                'locked_dates': locked_dates[:10],
            })

    target_ids = [pid for pid, _, _ in target_pairs]
    for i in range(0, len(target_ids), 500):
        chunk = target_ids[i:i + 500]
        c.execute(
            'DELETE FROM weekly_plan_items WHERE id IN (%s)' % ','.join('?' * len(chunk)),
            chunk,
        )
    c.commit()
    audit = run_weekly_audit(c, ref_date=ref_date, trigger_type='manual', who=who, save=True)
    return {'deleted': len(target_ids), 'ids': target_ids, 'skipped_missing': skipped_missing, 'audit': audit}


WEEKLY_EXPORT_WIDTHS = {
    '序号': 8, '分解状态': 11, '项目号': 14, '管段号': 18, '任务项': 14,
    '工程师': 11, '计划完成时间': 14, '日计划日期': 18, '日计划完成日期': 18,
    '预制寸径': 11, '重量KG': 11, '管径': 10, '分段号/模块号': 16,
    '预制托盘号': 14, '开料日期': 13, '外场需求日期': 14,
    '材质类别': 12, '作业阶段': 12, '备注': 26, '优先级': 9,
}


def build_weekly_export_xlsx(rows):
    head = [
        '序号', '分解状态', '项目号', '管段号', '任务项', '工程师',
        '计划完成时间', '日计划日期', '日计划完成日期',
        '预制寸径', '重量KG', '管径', '分段号/模块号', '预制托盘号',
        '开料日期', '外场需求日期', '材质类别', '作业阶段', '备注', '优先级',
    ]
    vals = []
    for idx, r in enumerate(rows, start=1):
        inch = r.get('prefab_inch')
        wt = r.get('weight_kg')
        vals.append([
            exc._safe_xlsx_cell(idx),
            exc._safe_xlsx_cell(r.get('decomp_status', '')),
            exc._safe_xlsx_cell(r.get('project_no', '')),
            exc._safe_xlsx_cell(r.get('pipe_no', '')),
            exc._safe_xlsx_cell(r.get('task_item', '')),
            exc._safe_xlsx_cell(r.get('owner', '')),
            exc._safe_xlsx_cell(r.get('plan_date', '')),
            exc._safe_xlsx_cell(r.get('day_plan_date', '')),
            exc._safe_xlsx_cell(r.get('day_actual_date', '')),
            exc._safe_xlsx_cell('' if inch is None else inch),
            exc._safe_xlsx_cell('' if wt is None else wt),
            exc._safe_xlsx_cell(r.get('pipe_dia', '')),
            exc._safe_xlsx_cell(r.get('block_no', '')),
            exc._safe_xlsx_cell(r.get('tray_no', '')),
            exc._safe_xlsx_cell(r.get('cut_date', '')),
            exc._safe_xlsx_cell(r.get('field_need_date', '')),
            exc._safe_xlsx_cell(r.get('material', '')),
            exc._safe_xlsx_cell(r.get('work_stage', '')),
            exc._safe_xlsx_cell(r.get('note', '')),
            exc._safe_xlsx_cell(r.get('priority', '')),
        ])
    end_col = chr(64 + len(head))
    xml = exc.sheet_xml(head, vals, WEEKLY_EXPORT_WIDTHS,
                        autofilter='A1:%s%d' % (end_col, len(vals) + 1))
    return exc.make_xlsx([('周计划明细', xml)])


def get_weekly_priority_board(c, cycle='current', project='', owner='', ref_date=None):
    """第一性原理：高优先级周计划重点推进看板聚合。
    围绕「是否已分解 -> 是否有异常阻塞 -> 是否已逾期/今日到期 -> 是否已完工」四段闭环状态，
    实时串联 weekly_plan_items (priority='高')、plan_items 与未关闭 exceptions。"""
    today = _parse_weekly_date(ref_date) or date.today().isoformat()
    today_dt = date.fromisoformat(today)
    cur_start, cur_end = fri_thu_cycle(today)

    cyc_rows = c.execute(
        'SELECT DISTINCT week_start, week_end FROM weekly_plan_items '
        'WHERE week_start != "" AND week_end != "" ORDER BY week_start DESC'
    ).fetchall()
    cycles = [{'start': r[0], 'end': r[1], 'label': r[0] + ' ~ ' + r[1]} for r in cyc_rows]
    if not any(x['start'] == cur_start and x['end'] == cur_end for x in cycles):
        cycles.insert(0, {'start': cur_start, 'end': cur_end, 'label': cur_start + ' ~ ' + cur_end + '（当前周期）'})

    total_high_all = c.execute(
        "SELECT COUNT(*) FROM weekly_plan_items WHERE priority='高'"
    ).fetchone()[0]

    sql = (
        'SELECT id, project_no, pipe_no, task_item, owner, plan_date, field_need_date, '
        'prefab_inch, weight_kg, block_no, tray_no, work_stage, note, week_start, week_end '
        "FROM weekly_plan_items WHERE priority='高'"
    )
    params = []
    cyc = norm(cycle)
    if cyc == 'current' or cyc == '':
        sql += ' AND plan_date>=? AND plan_date<=?'
        params.extend([cur_start, cur_end])
        active_cycle = cur_start + '~' + cur_end
    elif cyc == 'all':
        active_cycle = 'all'
    elif '~' in cyc:
        a, b = cyc.split('~', 1)
        sql += ' AND plan_date>=? AND plan_date<=?'
        params.extend([a.strip(), b.strip()])
        active_cycle = a.strip() + '~' + b.strip()
    else:
        active_cycle = 'all'

    p_f = norm(project)
    o_f = norm(owner)
    if p_f:
        sql += ' AND project_no=?'
        params.append(p_f)
    if o_f:
        sql += ' AND owner=?'
        params.append(o_f)
    sql += ' ORDER BY plan_date ASC, field_need_date ASC, project_no ASC, pipe_no ASC, id ASC'
    raw = c.execute(sql, tuple(params)).fetchall()

    # 日计划映射：(pipe_no, supervisor) -> [{id, plan_date, actual_date, exc_id, cat1, cat2, descr}]
    day_map = {}
    for pid, pipe_v, sup_v, pdate_v, adate_v, exc_id, c1, c2, dsc in c.execute(
        'SELECT id, pipe_no, supervisor, plan_date, actual_date, exc_id, cat1, cat2, descr '
        'FROM plan_items ORDER BY plan_date ASC, id ASC'
    ).fetchall():
        day_map.setdefault((norm(pipe_v), norm(sup_v)), []).append({
            'id': pid,
            'plan_date': exc.date10(pdate_v) or norm(pdate_v)[:10],
            'actual_date': (exc.date10(adate_v) or norm(adate_v)[:10]) if norm(adate_v) else '',
            'exc_id': exc_id,
            'cat1': norm(c1),
            'cat2': norm(c2),
            'descr': norm(dsc),
        })

    # 未关闭异常映射：by id & by (pipe_no, solver) & by (project_no, pipe_no)
    exc_by_id = {}
    exc_by_pipe_owner = {}
    exc_by_proj_pipe = {}
    for eid, eproj, epipe, esolver, ecat1, ecat2, edescr, edue, estatus in c.execute(
        "SELECT id, project, pipe_no, solver, cat1, cat2, descr, due_date, status "
        "FROM exceptions WHERE COALESCE(status,'') != '已关闭' ORDER BY id DESC"
    ).fetchall():
        info = {
            'id': eid,
            'project': norm(eproj),
            'pipe_no': norm(epipe),
            'solver': norm(esolver),
            'cat1': norm(ecat1),
            'cat2': norm(ecat2),
            'descr': norm(edescr),
            'due_date': norm(edue),
            'status': norm(estatus),
        }
        exc_by_id[eid] = info
        exc_by_pipe_owner.setdefault((info['pipe_no'], info['solver']), []).append(info)
        exc_by_proj_pipe.setdefault((info['project'], info['pipe_no']), []).append(info)

    items = []
    by_owner = {}
    by_project = {}
    stage_counts = {
        'undecomposed': 0,
        'blocked': 0,
        'overdue': 0,
        'due_today': 0,
        'in_progress': 0,
        'done': 0,
    }

    for r in raw:
        wid, pno, pipe, task_item, ow, w_pdate, field_need, inch, wt, blk, tray, wstage, note, ws, we = r
        pipe = norm(pipe)
        ow = norm(ow) or '未指派'
        w_pdate = norm(w_pdate)
        field_need = norm(field_need)
        ws_item = exc.date10(ws) or ''
        we_item = exc.date10(we) or ''
        if not (ws_item and we_item):
            ws_item, we_item = fri_thu_cycle(w_pdate)
        hits = [h for h in (day_map.get((pipe, ow)) or []) if ws_item <= h['plan_date'] <= we_item]
        decomposed = bool(hits)
        day_plan_dates = list(dict.fromkeys(h['plan_date'] for h in hits if h['plan_date']))
        day_actual_dates = list(dict.fromkeys(h['actual_date'] for h in hits if h['actual_date']))
        completed = decomposed and all(bool(h['actual_date']) for h in hits)

        # 收集关联的未关闭异常（去重）
        open_excs = {}
        for h in hits:
            if h['exc_id'] and h['exc_id'] in exc_by_id:
                open_excs[h['exc_id']] = exc_by_id[h['exc_id']]
        for e in exc_by_pipe_owner.get((pipe, ow), []):
            open_excs[e['id']] = e
        if not open_excs:
            for e in exc_by_proj_pipe.get((norm(pno), pipe), []):
                open_excs[e['id']] = e
        exc_list = list(open_excs.values())
        has_blocker = bool(exc_list) and not completed

        # 到期判断：以周计划完成时间为硬底线（若日计划更晚也以周计划完成时间为交付承诺）
        delay_days = None
        is_overdue = False
        is_due_today = False
        if not completed and w_pdate:
            try:
                pd = date.fromisoformat(w_pdate)
                diff = (today_dt - pd).days
                if diff > 0:
                    is_overdue = True
                    delay_days = diff
                elif diff == 0:
                    is_due_today = True
                    delay_days = 0
                else:
                    delay_days = diff  # 负数表示距离到期还有几天
            except ValueError:
                pass

        # 外场需求倒计时（辅助紧急度提示）
        field_days_left = None
        if field_need:
            try:
                field_days_left = (date.fromisoformat(field_need) - today_dt).days
            except ValueError:
                pass

        # 第一性原理主推进阶段（互斥、按风险从高到低排序）
        if completed:
            stage, stage_label, stage_rank = 'done', '已完工', 6
        elif not decomposed:
            stage = 'undecomposed'
            stage_label = '未分解·已逾期' if is_overdue else ('未分解·今日到期' if is_due_today else '未分解')
            stage_rank = 0 if is_overdue else 2
        elif has_blocker:
            stage = 'blocked'
            stage_label = '异常阻塞'
            stage_rank = 1
        elif is_overdue:
            stage = 'overdue'
            stage_label = '已逾期'
            stage_rank = 3
        elif is_due_today:
            stage = 'due_today'
            stage_label = '今日到期'
            stage_rank = 4
        else:
            stage = 'in_progress'
            stage_label = '推进中'
            stage_rank = 5

        stage_counts[stage] += 1
        exc_summary = '；'.join(
            ('#%d %s/%s %s' % (e['id'], e['cat1'], e['cat2'], e['descr'])).strip()
            for e in exc_list[:2]
        )

        day_entries = [
            {'plan_date': h['plan_date'], 'done': bool(h['actual_date'])}
            for h in hits if h['plan_date']
        ]

        item = {
            'id': wid,
            'project_no': norm(pno),
            'pipe_no': pipe,
            'task_item': norm(task_item),
            'owner': ow,
            'plan_date': w_pdate,
            'field_need_date': field_need,
            'field_days_left': field_days_left,
            'day_plan_date': ' / '.join(day_plan_dates),
            'day_actual_date': ' / '.join(day_actual_dates),
            'day_entries': day_entries,
            'prefab_inch': inch,
            'weight_kg': wt,
            'block_no': norm(blk),
            'tray_no': norm(tray),
            'work_stage': norm(wstage),
            'note': norm(note),
            'priority': '高',
            'week_start': ws,
            'week_end': we,
            'decomposed': decomposed,
            'completed': completed,
            'is_overdue': is_overdue,
            'is_due_today': is_due_today,
            'delay_days': delay_days,
            'has_blocker': has_blocker,
            'open_exc_count': len(exc_list),
            'open_exc_id': exc_list[0]['id'] if exc_list else None,
            'open_exc_summary': exc_summary,
            'stage': stage,
            'stage_label': stage_label,
            'stage_rank': stage_rank,
        }
        items.append(item)

        ow_slot = by_owner.setdefault(ow, {
            'owner': ow, 'total': 0, 'done': 0, 'undecomposed': 0,
            'blocked': 0, 'urgent': 0, 'in_progress': 0,
        })
        ow_slot['total'] += 1
        if stage == 'done':
            ow_slot['done'] += 1
        elif stage == 'undecomposed':
            ow_slot['undecomposed'] += 1
        elif stage == 'blocked':
            ow_slot['blocked'] += 1
        elif stage in ('overdue', 'due_today'):
            ow_slot['urgent'] += 1
        else:
            ow_slot['in_progress'] += 1

        pr_slot = by_project.setdefault(norm(pno) or '未填项目', {
            'project_no': norm(pno) or '未填项目', 'total': 0, 'done': 0,
            'risk': 0, 'undecomposed': 0, 'blocked': 0,
        })
        pr_slot['total'] += 1
        if stage == 'done':
            pr_slot['done'] += 1
        elif stage in ('undecomposed', 'blocked', 'overdue', 'due_today'):
            pr_slot['risk'] += 1
            if stage == 'undecomposed':
                pr_slot['undecomposed'] += 1
            if stage == 'blocked':
                pr_slot['blocked'] += 1

    items.sort(key=lambda x: (x['stage_rank'], x['plan_date'] or '9999-99-99', x['field_need_date'] or '9999-99-99', x['pipe_no']))

    owner_list = []
    for o in by_owner.values():
        o['risk'] = o['undecomposed'] + o['blocked'] + o['urgent']
        o['rate'] = round(o['done'] / o['total'] * 100, 1) if o['total'] else 0.0
        owner_list.append(o)
    owner_list.sort(key=lambda x: (-x['risk'], -x['total'], x['owner']))

    proj_list = []
    for p in by_project.values():
        p['rate'] = round(p['done'] / p['total'] * 100, 1) if p['total'] else 0.0
        proj_list.append(p)
    proj_list.sort(key=lambda x: (-x['risk'], -x['total'], x['project_no']))

    # 构建各主管 × 日期的高优先级日计划完成矩阵
    if active_cycle != 'all' and '~' in active_cycle:
        a_s, b_s = active_cycle.split('~', 1)
        try:
            d_a = date.fromisoformat(a_s.strip())
            d_b = date.fromisoformat(b_s.strip())
            span = (d_b - d_a).days + 1
            if 1 <= span <= 14:
                matrix_dates = [(d_a + timedelta(days=i)).isoformat() for i in range(span)]
            else:
                active_dates = sorted({e['plan_date'] for it in items for e in it.get('day_entries') or [] if e.get('plan_date')})
                matrix_dates = active_dates[-14:]
        except ValueError:
            matrix_dates = []
        matrix_mode = 'cycle'
    else:
        active_dates = sorted({e['plan_date'] for it in items for e in it.get('day_entries') or [] if e.get('plan_date')})
        if active_dates:
            matrix_dates = active_dates[-14:]
            matrix_mode = 'recent'
        else:
            d_a = date.fromisoformat(cur_start)
            d_b = date.fromisoformat(cur_end)
            matrix_dates = [(d_a + timedelta(days=i)).isoformat() for i in range((d_b - d_a).days + 1)]
            matrix_mode = 'cycle'

    date_set = set(matrix_dates)
    dm_rows = {}
    col_totals = {d: {'total': 0, 'done': 0} for d in matrix_dates}
    for it in items:
        ow = it['owner']
        row_slot = dm_rows.setdefault(ow, {
            'owner': ow,
            'total': 0,
            'done': 0,
            'scheduled_total': 0,
            'scheduled_done': 0,
            'undecomposed': 0,
            'blocked': 0,
            'urgent': 0,
            'risk': 0,
            'cells': {},
        })
        row_slot['total'] += 1
        if it['stage'] == 'done':
            row_slot['done'] += 1
        elif it['stage'] == 'undecomposed':
            row_slot['undecomposed'] += 1
            row_slot['risk'] += 1
        elif it['stage'] == 'blocked':
            row_slot['blocked'] += 1
            row_slot['risk'] += 1
        elif it['stage'] in ('overdue', 'due_today'):
            row_slot['urgent'] += 1
            row_slot['risk'] += 1

        for e in it.get('day_entries') or []:
            dt = e['plan_date']
            if dt not in date_set:
                continue
            cell = row_slot['cells'].setdefault(dt, {'total': 0, 'done': 0, 'blocked': 0, 'rate': 0.0})
            cell['total'] += 1
            row_slot['scheduled_total'] += 1
            col_totals[dt]['total'] += 1
            if e['done']:
                cell['done'] += 1
                row_slot['scheduled_done'] += 1
                col_totals[dt]['done'] += 1
            elif it['has_blocker']:
                cell['blocked'] += 1

    matrix_rows = []
    for row_slot in dm_rows.values():
        row_slot['rate'] = round(row_slot['done'] / row_slot['total'] * 100, 1) if row_slot['total'] else 0.0
        for cell in row_slot['cells'].values():
            cell['rate'] = round(cell['done'] / cell['total'] * 100, 1) if cell['total'] else 0.0
        matrix_rows.append(row_slot)
    matrix_rows.sort(key=lambda x: (-x['risk'], -x['total'], x['owner']))

    for dt, ct in col_totals.items():
        ct['rate'] = round(ct['done'] / ct['total'] * 100, 1) if ct['total'] else 0.0

    total = len(items)
    done_cnt = stage_counts['done']
    decomp_cnt = sum(1 for x in items if x['decomposed'])
    urgent_cnt = stage_counts['overdue'] + stage_counts['due_today']
    sched_tot = sum(ct['total'] for ct in col_totals.values())
    sched_done = sum(ct['done'] for ct in col_totals.values())

    return {
        'today': today,
        'current_cycle': cur_start + '~' + cur_end,
        'active_cycle': active_cycle,
        'cycles': cycles,
        'total_high_all': total_high_all,
        'summary': {
            'total': total,
            'done': done_cnt,
            'undecomposed': stage_counts['undecomposed'],
            'blocked': stage_counts['blocked'],
            'overdue': stage_counts['overdue'],
            'due_today': stage_counts['due_today'],
            'urgent': urgent_cnt,
            'in_progress': stage_counts['in_progress'],
            'done_rate': round(done_cnt / total * 100, 1) if total else 0.0,
            'decomposed_rate': round(decomp_cnt / total * 100, 1) if total else 0.0,
        },
        'daily_matrix': {
            'mode': matrix_mode,
            'dates': matrix_dates,
            'rows': matrix_rows,
            'col_totals': col_totals,
            'grand': {
                'total': total,
                'done': done_cnt,
                'rate': round(done_cnt / total * 100, 1) if total else 0.0,
                'scheduled_total': sched_tot,
                'scheduled_done': sched_done,
                'scheduled_rate': round(sched_done / sched_tot * 100, 1) if sched_tot else 0.0,
                'undecomposed': stage_counts['undecomposed'],
                'blocked': stage_counts['blocked'],
            },
        },
        'by_owner': owner_list,
        'by_project': proj_list,
        'items': items,
    }
