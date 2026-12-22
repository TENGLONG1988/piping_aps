# -*- coding: utf-8 -*-
"""个人待办汇总（异常 + 计划 两条来源合一，只读汇总，写入仍走各自模块）。

口径（单一来源，不另设判定）：
- 异常待办：未完成（实际完成日期为空，状态由 exc.derive_status 派生），且解决人 = 当前用户；
- 计划待办：未完成（实际完成日期为空），且主管 = 当前用户；
- 管理员可见全部（scope='all'），用于替他人处理 / 指派；
- 非管理员恒限定「自己的」，不接受 scope 参数绕过。
"""
from datetime import date, timedelta

from server import exc
from server import plan

STATUS_CLOSED = '已关闭'

# 表格列 → 两条来源的真实列名。None = 该来源没有这一列，前端出「—」不给假输入框。
# 行内编辑按这张表取列名，前端不许自己猜；改哪一列只提交哪一列。
FIELD_MAP = {
    'project':  {'exc': '项目', 'plan': '项目号'},
    'pipe_no':  {'exc': '管段号', 'plan': '管段号'},
    'title':    {'exc': '异常描述', 'plan': '异常描述'},
    'cat1':     {'exc': '异常大类', 'plan': '异常大类'},
    'cat2':     {'exc': '异常小类', 'plan': '异常小类'},
    'owner':    {'exc': '主管', 'plan': '主管'},
    'due':      {'exc': '要求完成日期', 'plan': '计划完成日期'},
    'done':     {'exc': '实际完成日期', 'plan': '实际完成日期'},
    'progress': {'exc': '进展', 'plan': None},
    'note':     {'exc': '备注', 'plan': None},
}

# 定位键＝唯一键的两半（异常「管段号+解决人」、计划「管段号+主管」）。
# 改动它等于换一条记录，所以待办页只读；改身份去明细页按新建/删除处理。
KEY_FIELDS = ['pipe_no', 'owner']

# 批量动作 → 所需权限类目（与 auth.PERMS 同源；None=该来源不支持此动作）
ACTION_PERM = {
    'complete':  {'exc': 'close', 'plan': 'plan_edit'},
    'due':       {'exc': 'edit', 'plan': 'plan_edit'},
    'due_shift': {'exc': 'edit', 'plan': 'plan_edit'},
    'project':   {'exc': 'edit', 'plan': 'plan_edit'},
    'cat':       {'exc': 'edit', 'plan': 'plan_edit'},
    'title':     {'exc': 'edit', 'plan': 'plan_edit'},
    'note':      {'exc': 'edit', 'plan': None},
    'progress':  {'exc': 'edit', 'plan': None},
    # 转派=把待办交给别人，属派活，按用户管理权限（管理员级）收口
    'owner':     {'exc': 'users', 'plan': 'users'},
    'delete':    {'exc': 'delete', 'plan': 'plan_delete'},
}
ACTION_NAME = {
    'complete': '批量完成',
    'due': '批量改截止日期',
    'due_shift': '批量顺延/提前截止日期',
    'project': '批量改项目号',
    'cat': '批量改异常分类',
    'title': '批量改异常描述',
    'note': '批量写备注',
    'progress': '批量写进展',
    'owner': '批量转派',
    'delete': '批量删除',
}


def keys_of(kind):
    """该来源的公共字段 → 真实列名映射（None 表示无此列）。"""
    return {k: v.get(kind) for k, v in FIELD_MAP.items()}


def norm(v):
    return exc.norm(v)


def _exc_items(c, name=None):
    rows = c.execute(
        'SELECT id, project, pipe_no, cat1, cat2, descr, raiser, solver, raise_date, '
        'due_date, done_date, progress, note FROM exceptions '
        "WHERE IFNULL(done_date,'')='' ORDER BY id").fetchall()
    out = []
    for r in rows:
        d = exc.row_to_dict(r)
        solver = norm(d.get('solver'))
        if name is not None and solver != name:
            continue
        out.append({
            'kind': 'exc',
            'id': d.get('id'),
            'project': norm(d.get('project')),
            'pipe_no': norm(d.get('pipe_no')),
            'title': norm(d.get('descr')),
            'cat1': norm(d.get('cat1')),
            'cat2': norm(d.get('cat2')),
            'cat': ' / '.join(x for x in (norm(d.get('cat1')), norm(d.get('cat2'))) if x),
            'owner': solver,
            'raiser': norm(d.get('raiser')),
            'due': exc.date10(d.get('due_date')) or norm(d.get('due_date')),
            'start': exc.date10(d.get('raise_date')) or norm(d.get('raise_date')),
            'status': exc.derive_status(d.get('due_date'), d.get('done_date')) or '待处理',
            'done': False,
            'progress': norm(d.get('progress')),
            'note': norm(d.get('note')),
            'keys': keys_of('exc'),
        })
    return out


def _plan_items(c, name=None):
    rows = c.execute(
        "SELECT " + plan.SEL + " FROM plan_items WHERE IFNULL(actual_date,'')='' ORDER BY id").fetchall()
    out = []
    for r in rows:
        d = plan.row_to_dict(r)
        sup = norm(d.get('supervisor'))
        if name is not None and sup != name:
            continue
        out.append({
            'kind': 'plan',
            'id': d.get('id'),
            'project': norm(d.get('project_no')),
            'pipe_no': norm(d.get('pipe_no')),
            'title': norm(d.get('descr')) or '计划完成',
            'cat1': norm(d.get('cat1')),
            'cat2': norm(d.get('cat2')),
            'cat': ' / '.join(x for x in (norm(d.get('cat1')), norm(d.get('cat2'))) if x),
            'owner': sup,
            'raiser': '',
            'due': exc.date10(d.get('plan_date')) or norm(d.get('plan_date')),
            'start': '',
            'status': '未完成',
            'done': False,
            'progress': '',
            'note': '',
            'keys': keys_of('plan'),
        })
    return out


def sort_items(items, today=None):
    """排序：逾期在前 → 截止日期升序（无日期垫底）→ 类型 → id。"""
    today = today or exc.now()[:10]

    def key(it):
        due = it.get('due') or ''
        overdue = bool(due) and due < today
        return (0 if overdue else 1, due or '9999-99-99', it.get('kind'), it.get('id') or 0)

    return sorted(items, key=key)


def collect(c, user, scope=None, today=None):
    """返回 {'items': [...], 'counts': {...}, 'scope': ...}。
    scope: None=按角色默认（管理员=全部、其余=本人）；'mine'/'all' 显式指定，
    非管理员传 'all' 一律降级为本人（防越权）。"""
    is_admin = bool(user and user.get('role') == 'admin')
    if scope is None:
        scope = 'all' if is_admin else 'mine'
    scope = 'all' if (scope == 'all' and is_admin) else 'mine'
    name = norm((user or {}).get('name'))
    only = None if scope == 'all' else (name or '__none__')
    items = _exc_items(c, only) + _plan_items(c, only)
    items = sort_items(items, today=today)
    today = today or exc.now()[:10]
    counts = {
        'total': len(items),
        'exc': sum(1 for i in items if i['kind'] == 'exc'),
        'plan': sum(1 for i in items if i['kind'] == 'plan'),
        'overdue': sum(1 for i in items if i.get('due') and i['due'] < today),
        'due_today': sum(1 for i in items if i.get('due') == today),
    }
    rules, rule_on = exc.get_rules(c)
    proj_rules, proj_on = exc.get_project_rules(c)
    return {'items': items, 'counts': counts, 'scope': scope, 'me': name, 'today': today,
            'key_fields': KEY_FIELDS,
            'rules': {'cats': exc.CAT1, 'enabled': rule_on,
                      'map': {a: sorted(bs) for a, bs in rules.items()},
                      'project_enabled': proj_on, 'projects': proj_rules}}


# ---------------- 批量写 ----------------

def _owners(c, kind, ids):
    """批量取归属人：异常看解决人、计划看主管。"""
    if not ids:
        return {}
    qs = ','.join('?' * len(ids))
    if kind == 'exc':
        rows = c.execute('SELECT id, solver FROM exceptions WHERE id IN (%s)' % qs, ids).fetchall()
        return {int(r[0]): norm(r[1]) for r in rows}
    rows = c.execute('SELECT id, supervisor FROM plan_items WHERE id IN (%s)' % qs, ids).fetchall()
    return {int(r[0]): norm(r[1]) for r in rows}


def _parse_cat_value(raw):
    """解析批量改分类的值：支持 dict {cat1, cat2} 或字符串 '大类|小类'。"""
    if isinstance(raw, dict):
        return norm(raw.get('cat1')), norm(raw.get('cat2'))
    s = norm(raw)
    if '|' in s:
        a, b = s.split('|', 1)
        return norm(a), norm(b)
    return s, ''


def batch(c, user, action, items, value, today=None):
    """批量处理待办，逐条独立裁决：成功计数 + 逐条失败原因，不做"一条失败全批回滚"。

    三层关卡，顺序固定（先权限、再归属、最后写）：
    1. 动作权限：按 ACTION_PERM 取类目，以 auth 下发的 perms 为唯一依据；
    2. 归属：非管理员只能动自己的（异常看解决人、计划看主管）；
    3. 写：复用 exc.close_rows / plan.complete_rows / update_row / update_item，
       不另写一套校验，保证与明细页同口径。
    返回 {'ok': n, 'failed': [{kind,id,pipe_no,owner,error}], 'action': action}。
    """
    action = norm(action)
    if action not in ACTION_PERM:
        raise ValueError('未知批量动作 ' + action)
    is_admin = (user or {}).get('role') == 'admin'
    me = norm((user or {}).get('name'))
    perms = (user or {}).get('perms') or {}
    today = today or exc.now()[:10]

    shift_days = 0
    cat1_val, cat2_val = '', ''
    if action == 'cat':
        cat1_val, cat2_val = _parse_cat_value(value)
        if cat1_val and not cat2_val:
            raise ValueError('选了异常大类就必须同时填写异常小类')
        value_str = (cat1_val + ' / ' + cat2_val).strip(' /')
    elif action == 'delete':
        value_str = ''
    elif action == 'due_shift':
        try:
            shift_days = int(str(value).strip())
        except Exception:
            raise ValueError('顺延/提前天数必须是整数（如 3 或 -2）')
        if shift_days == 0 or abs(shift_days) > 365:
            raise ValueError('顺延/提前天数需在 -365 ~ 365 之间且不能为 0')
        value_str = ('+' if shift_days > 0 else '') + str(shift_days) + '天'
    else:
        value = norm(value)
        if action in ('complete', 'due'):
            if not exc.date10(value):
                raise ValueError('日期不合法，请填 YYYY-MM-DD')
            value = exc.date10(value)
        elif not value:
            raise ValueError(ACTION_NAME[action] + '的内容不能为空')
        value_str = value

    # 规整 + 去重（同一 id 选两次只处理一次）
    want, seen = [], set()
    for it in items:
        kind, rid = norm(it.get('kind')), it.get('id')
        if kind not in ('exc', 'plan') or isinstance(rid, bool) or not str(rid or '').isdigit():
            continue
        rid = int(rid)
        if (kind, rid) in seen:
            continue
        seen.add((kind, rid))
        want.append((kind, rid))
    if not want:
        raise ValueError('没有选中任何待办')

    exc_ids = [r for k, r in want if k == 'exc']
    plan_ids = [r for k, r in want if k == 'plan']
    owners = {'exc': _owners(c, 'exc', exc_ids), 'plan': _owners(c, 'plan', plan_ids)}

    ok, failed = 0, []
    closed_exc, closed_plan = [], []
    del_exc, del_plan = [], []
    batch_tag = 'todo-' + exc.now().replace(' ', '_')
    for kind, rid in want:
        own = owners[kind].get(rid)
        if own is None:
            failed.append({'kind': kind, 'id': rid, 'error': '记录不存在或已被删除'})
            continue
        need = ACTION_PERM[action][kind]
        if need is None:
            failed.append({'kind': kind, 'id': rid, 'owner': own,
                           'error': '该来源不支持「%s」' % ACTION_NAME[action]})
            continue
        if not perms.get(need):
            failed.append({'kind': kind, 'id': rid, 'owner': own,
                           'error': '无「%s」权限' % (ACTION_NAME[action])})
            continue
        if not is_admin and own != me:
            failed.append({'kind': kind, 'id': rid, 'owner': own,
                           'error': '只能处理自己的待办（%s是「%s」）'
                                        % ('工程师', own or '空')})
            continue
        plan_base = None
        if kind == 'plan':
            r_pb = c.execute('SELECT ' + plan.SEL + ' FROM plan_items WHERE id=?', (rid,)).fetchone()
            plan_base = plan.row_to_dict(r_pb) if r_pb else None
        try:
            if action == 'complete':
                if kind == 'plan' and plan_base:
                    deny = plan.plan_update_guard(user, plan_base, {'实际完成日期': value}, ref_date=today)
                    if deny:
                        failed.append({'kind': kind, 'id': rid, 'owner': own, 'error': deny})
                        continue
                (closed_exc if kind == 'exc' else closed_plan).append(rid)
                ok += 1
                continue
            if action == 'delete':
                if kind == 'plan' and plan_base:
                    deny = plan.plan_delete_lock_guard(user, [plan_base.get('plan_date')], ref_date=today)
                    if deny:
                        failed.append({'kind': kind, 'id': rid, 'owner': own, 'error': deny})
                        continue
                (del_exc if kind == 'exc' else del_plan).append(rid)
                ok += 1
                continue
            if action == 'due_shift':
                if kind == 'exc':
                    row_d = c.execute('SELECT due_date FROM exceptions WHERE id=?', (rid,)).fetchone()
                else:
                    row_d = c.execute('SELECT plan_date FROM plan_items WHERE id=?', (rid,)).fetchone()
                cur_d = exc.date10(row_d[0]) if row_d else ''
                if not cur_d:
                    failed.append({'kind': kind, 'id': rid, 'owner': own,
                                   'error': '当前没有有效的截止日期，无法顺延'})
                    continue
                new_d = (date.fromisoformat(cur_d) + timedelta(days=shift_days)).isoformat()
                col = FIELD_MAP['due'][kind]
                if kind == 'exc':
                    errs = exc.validate({col: new_d}, partial=True)
                    if errs:
                        failed.append({'kind': kind, 'id': rid, 'owner': own, 'error': '、'.join(errs)})
                        continue
                    exc.update_row(c, rid, {col: new_d}, me or '待办批量', batch_tag)
                else:
                    if plan_base:
                        deny = plan.plan_update_guard(user, plan_base, {col: new_d}, ref_date=today)
                        if deny:
                            failed.append({'kind': kind, 'id': rid, 'owner': own, 'error': deny})
                            continue
                    row, perrs, _ = plan.update_item(c, rid, {col: new_d}, me or '待办批量',
                                                     allow_partial_exc=True)
                    if perrs:
                        failed.append({'kind': kind, 'id': rid, 'owner': own, 'error': '、'.join(perrs)})
                        continue
                ok += 1
                continue
            if action == 'cat':
                patch = {FIELD_MAP['cat1'][kind]: cat1_val,
                         FIELD_MAP['cat2'][kind]: cat2_val if cat1_val else ''}
                if kind == 'exc':
                    errs = exc.validate(patch, partial=True)
                    if not errs:
                        rules, rule_on = exc.get_rules(c)
                        errs = exc.rule_errs(rules, rule_on, cat1_val, cat2_val if cat1_val else '')
                    if errs:
                        failed.append({'kind': kind, 'id': rid, 'owner': own, 'error': '、'.join(errs)})
                        continue
                    exc.update_row(c, rid, patch, me or '待办批量', batch_tag)
                else:
                    if plan_base:
                        deny = plan.plan_update_guard(user, plan_base, patch, ref_date=today)
                        if deny:
                            failed.append({'kind': kind, 'id': rid, 'owner': own, 'error': deny})
                            continue
                    row, perrs, _ = plan.update_item(c, rid, patch, me or '待办批量',
                                                     allow_partial_exc=True)
                    if perrs:
                        failed.append({'kind': kind, 'id': rid, 'owner': own, 'error': '、'.join(perrs)})
                        continue
                ok += 1
                continue
            col = FIELD_MAP[action][kind]
            if action in ('progress', 'note'):
                # 追加而非覆盖：多人多次写进展时不能踩掉前面的话
                tbl = 'exceptions' if kind == 'exc' else 'plan_items'
                sel_col = 'progress' if action == 'progress' else 'note'
                cur = c.execute('SELECT %s FROM %s WHERE id=?' % (sel_col, tbl), (rid,)).fetchone()
                base = norm(cur[0]) if cur else ''
                val = (base + '；' + value).strip('；')
                if kind == 'exc':
                    errs = exc.validate({col: val}, partial=True)
                    if errs:
                        failed.append({'kind': kind, 'id': rid, 'owner': own, 'error': '、'.join(errs)})
                        continue
                    exc.update_row(c, rid, {col: val}, me or '待办批量', batch_tag)
                else:
                    row, perrs, _ = plan.update_item(c, rid, {col: val}, me or '待办批量',
                                                     allow_partial_exc=True)
                    if perrs:
                        failed.append({'kind': kind, 'id': rid, 'owner': own, 'error': '、'.join(perrs)})
                        continue
            elif action in ('due', 'project', 'title'):
                if kind == 'exc':
                    errs = exc.validate({col: value}, partial=True)
                    if not errs and action == 'project':
                        projects, proj_on = exc.get_project_rules(c)
                        errs = exc.project_rule_errs(projects, proj_on, value)
                    if errs:
                        failed.append({'kind': kind, 'id': rid, 'owner': own, 'error': '、'.join(errs)})
                        continue
                    exc.update_row(c, rid, {col: value}, me or '待办批量', batch_tag)
                else:
                    if plan_base:
                        deny = plan.plan_update_guard(user, plan_base, {col: value}, ref_date=today)
                        if deny:
                            failed.append({'kind': kind, 'id': rid, 'owner': own, 'error': deny})
                            continue
                    row, perrs, _ = plan.update_item(c, rid, {col: value}, me or '待办批量',
                                                     allow_partial_exc=True)
                    if perrs:
                        failed.append({'kind': kind, 'id': rid, 'owner': own, 'error': '、'.join(perrs)})
                        continue
            elif action == 'owner':
                # 转派 = 改唯一键的一侧，必须查重，否则会把两条记录改成同键
                if kind == 'exc':
                    pipe_no = norm(c.execute('SELECT pipe_no FROM exceptions WHERE id=?', (rid,)).fetchone()[0])
                    dup = exc.dup_key_errs(c, pipe_no, value, exclude_id=rid)
                else:
                    r_plan = c.execute('SELECT pipe_no, plan_date FROM plan_items WHERE id=?', (rid,)).fetchone()
                    pipe_no, pdate = norm(r_plan[0]), norm(r_plan[1])
                    dup = plan.dup_key_errs(c, pipe_no, value, pdate, exclude_id=rid)
                if dup:
                    failed.append({'kind': kind, 'id': rid, 'owner': own, 'error': '、'.join(dup)})
                    continue
                if kind == 'exc':
                    exc.update_row(c, rid, {col: value}, me or '待办批量', batch_tag)
                else:
                    row, perrs, _ = plan.update_item(c, rid, {col: value}, me or '待办批量',
                                                     allow_partial_exc=True)
                    if perrs:
                        failed.append({'kind': kind, 'id': rid, 'owner': own, 'error': '、'.join(perrs)})
                        continue
            ok += 1
        except Exception as e:  # 单条异常不拖垮整批
            failed.append({'kind': kind, 'id': rid, 'owner': own, 'error': str(e)})

    if closed_exc:
        n = exc.close_rows(c, closed_exc, me or '待办批量', value)
        c.commit()
        if n < len(closed_exc):
            failed.append({'kind': 'exc', 'id': 0,
                           'error': '异常侧 %d 条已有实际完成日期，未覆盖历史' % (len(closed_exc) - n)})
        ok -= (len(closed_exc) - n)
    if closed_plan:
        n = plan.complete_rows(c, closed_plan, me or '待办批量', value)
        if n < len(closed_plan):
            failed.append({'kind': 'plan', 'id': 0,
                           'error': '计划侧 %d 条已有实际完成日期，未覆盖历史' % (len(closed_plan) - n)})
        ok -= (len(closed_plan) - n)
    if del_exc:
        qs = ','.join('?' * len(del_exc))
        c.execute('DELETE FROM exceptions WHERE id IN (%s)' % qs, del_exc)
    if del_plan:
        qs = ','.join('?' * len(del_plan))
        c.execute('DELETE FROM plan_items WHERE id IN (%s)' % qs, del_plan)
    # 改期/进展/备注/转派/删除走的是 update_row 或直接 SQL，统一落库
    c.commit()
    return {'ok': ok, 'failed': failed, 'action': action, 'value': value_str}


# ---------------- 导出 ----------------

EXPORT_HEAD = ['序号', '来源', '项目', '管段号', '标题', '分类', '负责人',
               '提出/开始日期', '截止日期', '逾期天数', '状态', '进展', '备注', '实际完成日期']


def build_export_xlsx(items, today=None):
    """把待办清单导成 xlsx：只读快照，用于线下分派、汇报、贴在会上过。

    列口径与页面表格一致；逾期天数为正数表示已逾期，0/空表示未逾期。
    完成日期列导出空（待办本身即未完成），保留列位是为了线下批注后人工核对。
    """
    today = today or exc.now()[:10]
    vals = []
    for i, it in enumerate(items, start=1):
        due = norm(it.get('due'))
        late = ''
        if due:
            a, b = exc.date10(due), exc.date10(today)
            if a and b:
                late = max(0, (date.fromisoformat(b) - date.fromisoformat(a)).days)
        vals.append([i, '异常' if it.get('kind') == 'exc' else '计划',
                     norm(it.get('project')), norm(it.get('pipe_no')), norm(it.get('title')),
                     norm(it.get('cat')), norm(it.get('owner')), norm(it.get('start')),
                     due, late if late else '', norm(it.get('status')),
                     norm(it.get('progress')), norm(it.get('note')), ''])
    widths = {'序号': 6, '来源': 6, '项目': 12, '管段号': 16, '标题': 30, '分类': 18,
              '负责人': 10, '提出/开始日期': 14, '截止日期': 12, '逾期天数': 9,
              '状态': 10, '进展': 28, '备注': 24, '实际完成日期': 13}
    xml = exc.sheet_xml(EXPORT_HEAD, vals, widths,
                        autofilter='A1:%s%d' % (chr(64 + len(EXPORT_HEAD)), len(vals) + 1))
    return exc.make_xlsx([('我的待办', xml)])
