# -*- coding: utf-8 -*-
"""计划管理模块：日计划看板与计划明细，并与异常管理（server/exc.py）单向自动闭环。

表头 8 列：项目号、管段号、计划完成日期、实际完成日期、主管、异常大类、异常小类、异常描述。
- 异常大类 / 异常小类 / 异常描述 复用 server/exc.py 的 CAT1 枚举与 exc_rules 填写规范；
- 计划行填齐异常三项后自动转入同站 exceptions 表（幂等：同 plan_id 或同 管段号+解决人 更新而不重复创建）。
"""
import io, time
from datetime import date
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
CREATE INDEX IF NOT EXISTS idx_plan_date ON plan_items(plan_date);
''')
    c.commit()


def row_to_dict(r):
    d = dict(zip(['id'] + BIZ + SYS, r))
    d['plan_status'] = derive_status(d['plan_date'], d['actual_date'])
    d['delay_days'] = calc_delay(d['plan_date'], d['actual_date'])
    return d


def all_rows(c, q=''):
    rs = [row_to_dict(r) for r in c.execute(
        'SELECT ' + SEL + ' FROM plan_items ORDER BY plan_date DESC, id DESC'
    ).fetchall()]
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

    # 按定位键 (管段号, 主管) 匹配同站异常记录
    hit = c.execute(
        'SELECT id, cat1, cat2, descr, done_date FROM exceptions WHERE pipe_no=? AND solver=?',
        (pipe_no, solver)).fetchone()
    if hit:
        eid, cur_c1, cur_c2, cur_ds, cur_done = hit[0], norm(hit[1]), norm(hit[2]), norm(hit[3]), norm(hit[4])
        patch = {}
        if touched is None:
            if actual_date and actual_date != cur_done:
                patch['实际完成日期'] = actual_date
            if cat1 and cat1 in exc.CAT1 and cat1 != cur_c1:
                patch['异常大类'] = cat1
            if cat2 and cat2 != cur_c2:
                patch['异常小类'] = cat2
            if descr and descr != cur_ds:
                patch['异常描述'] = descr
        else:
            if '实际完成日期' in touched and actual_date != cur_done:
                patch['实际完成日期'] = actual_date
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


DUP_KEY_MSG = '管段号「%s」+主管「%s」组合已存在，不能重复录入'


def dup_key_errs(c, pipe_no, sup, exclude_id=None):
    """单条新建/编辑的唯一键查重，口径同导入 (管段号, 主管)；
    编辑时传 exclude_id=自身 id，避免把自己当成重复。"""
    pipe_no, sup = norm(pipe_no), norm(sup)
    if not (pipe_no and sup):
        return []
    sql = 'SELECT COUNT(*) FROM plan_items WHERE pipe_no=? AND supervisor=?'
    args = [pipe_no, sup]
    if exclude_id not in (None, ''):
        sql += ' AND id<>?'
        args.append(exclude_id)
    if c.execute(sql, args).fetchone()[0]:
        return [DUP_KEY_MSG % (pipe_no, sup)]
    return []


def create_item(c, rec, who):
    errs = validate(c, rec, partial=False, allow_partial_exc=False)
    if not errs:
        errs = dup_key_errs(c, rec.get('管段号'), rec.get('主管'))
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
        errs = dup_key_errs(c, merged['管段号'], merged['主管'], exclude_id=pid)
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


def plan_create_guard(actor, rec):
    """非管理员新增/导入计划：主管须为本人。"""
    restricted, me = exc._actor_info(actor)
    if not restricted:
        return None
    if not me:
        return '账号未填写姓名，无法校验归属，请联系管理员补全姓名'
    sup = norm(rec.get('主管'))
    if sup == me:
        return None
    return '仅允许新增或导入主管为本人的计划（当前主管「%s」）' % (sup or '（空）')


def plan_update_guard(actor, base, patch):
    """非管理员修改/覆盖已有计划：原主管须为本人，且不可将主管改派给他人。"""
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
    """批量导入日计划（唯一键：管段号 + 主管，与异常明细「管段号+解决人」同口径）。
    - 库中已存在同键 → 更新该行「其余列」（非空才覆盖，空单元格保留原值），不重复插入；
    - 非管理员仅允许新增/更新主管为本人的计划；导出全表重导时未改动的他人行智能跳过；
    - 同批次内 (管段号, 主管) 重复 → 报错，不允许重复导入；
    - 异常三项齐全且合规时自动转入 / 同步同站异常明细。"""
    ok, updated, synced, fail, upd_rows = 0, 0, 0, [], []
    seen = {}  # (pipe_no, supervisor) -> 本批次首次出现行号
    for i, rec in enumerate(recs, start=1):
        pipe_no = norm(rec.get('管段号'))
        sup = norm(rec.get('主管'))
        key = (pipe_no, sup)
        hit = c.execute(
            'SELECT ' + SEL + ' FROM plan_items WHERE pipe_no=? AND supervisor=?',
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
        if key in seen:
            fail.append({'row': i, 'pipe_no': pipe_no,
                         'errs': ['管段号「%s」+主管「%s」与本次导入第 %d 行重复，不能重复导入'
                                  % (pipe_no, sup, seen[key])]})
            continue
        seen[key] = i
        if hit:
            # 非空才覆盖：空单元格保留库中原值（与异常明细 upsert 同口径）
            patch = {k: norm(rec.get(k)) for k in FIELDS if norm(rec.get(k))}
            _, uerrs, act = update_item(c, hit[0], patch, who, allow_partial_exc=False)
            if uerrs:
                fail.append({'row': i, 'pipe_no': pipe_no, 'errs': uerrs})
            else:
                updated += 1
                upd_rows.append(i)
                if act in ('created', 'updated'):
                    synced += 1
        else:
            _, cerrs, act = create_item(c, rec, who)
            if cerrs:
                fail.append({'row': i, 'pipe_no': pipe_no, 'errs': cerrs})
            else:
                ok += 1
                if act in ('created', 'updated'):
                    synced += 1
    c.commit()
    return ok, updated, synced, fail, upd_rows


def parse_xlsx(data, sheet_name='计划明细'):
    import openpyxl
    from datetime import datetime as _dt, date as _date
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        ws = wb[sheet_name] if sheet_name in wb.sheetnames else wb.active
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
            rec = {h: cells[i] for i, h in enumerate(head) if h in F2K}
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
    return exc.make_xlsx([('计划明细', xml)])


def build_template_xlsx(c=None):
    head = ['序号'] + FIELDS
    # 序号(A) 项目号(B) 管段号(C) 计划完成日期(D) 实际完成日期(E) 主管(F)
    # 异常大类(G) 异常小类(H) 异常描述(I)
    dvs = [('G', exc.CAT1)]
    notes = [
        ['用法', '在「计划明细」表填数据行；表头 %d 列（含序号），勿增删或改名' % (len(FIELDS) + 1)],
        ['必填列', ' / '.join(REQUIRED)],
        ['异常联动', '异常大类、异常小类、异常描述三项填齐后，导入/保存时自动转入同站「异常明细」管理'],
        ['异常大类', '限 ' + ' / '.join(exc.CAT1) + '（与异常管理口径一致）'],
        ['唯一键', '同一「管段号 + 主管」只允许一行；重复导入时自动更新该行其他列，空单元格保留原值'],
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
            notes.append(['规范拦截', '不在上述规范内的项目号或分类组合无法导入；如需新增请联系%s在「异常管理 → 填写设置」中添加' % exc.RULE_OWNER])
    xml = exc.sheet_xml(head, [], XLSX_WIDTHS,
                        autofilter='A1:%s1' % chr(64 + len(head)), dvs=dvs)
    note = exc.sheet_xml(['项目', '说明'], notes, {'项目': 16, '说明': 66})
    return exc.make_xlsx([('计划明细', xml), ('填写说明', note)])
