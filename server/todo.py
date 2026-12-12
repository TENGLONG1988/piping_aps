# -*- coding: utf-8 -*-
"""个人待办汇总（异常 + 计划 两条来源合一，只读汇总，写入仍走各自模块）。

口径（单一来源，不另设判定）：
- 异常待办：未完成（实际完成日期为空，状态由 exc.derive_status 派生），且解决人 = 当前用户；
- 计划待办：未完成（实际完成日期为空），且主管 = 当前用户；
- 管理员可见全部（scope='all'），用于替他人处理 / 指派；
- 非管理员恒限定「自己的」，不接受 scope 参数绕过。
"""
from server import exc
from server import plan

STATUS_CLOSED = '已关闭'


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
            'cat': ' / '.join(x for x in (norm(d.get('cat1')), norm(d.get('cat2'))) if x),
            'owner': solver,
            'raiser': norm(d.get('raiser')),
            'due': exc.date10(d.get('due_date')) or norm(d.get('due_date')),
            'start': exc.date10(d.get('raise_date')) or norm(d.get('raise_date')),
            'status': exc.derive_status(d.get('due_date'), d.get('done_date')) or '待处理',
            'done': False,
            'progress': norm(d.get('progress')),
            'note': norm(d.get('note')),
        })
    return out


def _plan_items(c, name=None):
    rows = c.execute(
        "SELECT * FROM plan_items WHERE IFNULL(actual_date,'')='' ORDER BY id").fetchall()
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
            'cat': ' / '.join(x for x in (norm(d.get('cat1')), norm(d.get('cat2'))) if x),
            'owner': sup,
            'raiser': '',
            'due': exc.date10(d.get('plan_date')) or norm(d.get('plan_date')),
            'start': '',
            'status': '未完成',
            'done': False,
            'progress': '',
            'note': '',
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
    }
    return {'items': items, 'counts': counts, 'scope': scope, 'me': name}
