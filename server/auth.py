# -*- coding: utf-8 -*-
"""认证与权限单一实现：注册/登录/会话/角色/全站细粒度权限。

- 仅允许 @wison.com 邮箱注册；
- 角色是权限预设的展示标签：admin(全部) / editor(常规编辑) / viewer(只读) / pending(待审批)；
- 细粒度权限覆盖全站（下料作业 + 异常管理 + 系统管理），按类目管理(PERMS)，
  存 auth_users.perms JSON，是唯一判权依据；
  改角色=套用该角色预设，管理员可在「权限管理」面板逐项微调；
- 预置管理员邮箱由 APS_ADMIN_EMAIL 配置（默认 admin@example.com），初始密码由 APS_ADMIN_PASSWORD 配置（未设置时启动随机生成并输出警告，首次登录后应修改）；
- 会话为 HttpOnly Cookie（aps_session），有效期 7 天。
密码用标准库 scrypt 加随机盐存储，不存明文。
"""
import hashlib, hmac, json, os, secrets, sys, threading, time

DOMAIN = '@wison.com'
ADMIN_EMAIL = (os.environ.get('APS_ADMIN_EMAIL') or 'admin@example.com').strip().lower()
_ADMIN_PWD_ENV = os.environ.get('APS_ADMIN_PASSWORD')
ADMIN_INIT_PWD = _ADMIN_PWD_ENV if _ADMIN_PWD_ENV else secrets.token_urlsafe(18)
_ADMIN_PWD_AUTO_GENERATED = not bool(_ADMIN_PWD_ENV)
ROLES = ('admin', 'editor', 'viewer', 'pending')
ROLE_NAMES = {'admin': '管理员', 'editor': '编辑', 'viewer': '只读', 'pending': '待审批'}
SESSION_DAYS = 7

# 登录防爆破滑窗限流：同一邮箱/IP 5 分钟内连续失败超过 10 次锁定
_FAIL_WINDOW_SEC = 300
_FAIL_MAX = 10
_FAIL_MAX_KEYS = 4096
_FAIL_SWEEP_THRESHOLD = 512
_fail_lock = threading.Lock()
_fail_log = {}

# 旧版权限预设集合（用于已有数据库的平滑升级迁移）
_LEGACY_EXC_PERMS = ('add', 'import', 'edit', 'close', 'delete', 'revert', 'rules', 'users')
_LEGACY_EDITOR_PERMS = ('add', 'import', 'edit', 'close', 'revert')
_LEGACY_12_PERMS = (
    'cut_import', 'cut_run', 'cut_report', 'cut_params',
    'add', 'import', 'edit', 'close', 'delete', 'revert', 'rules', 'users',
)
_LEGACY_9_EDITOR_PERMS = (
    'cut_import', 'cut_run', 'cut_report', 'cut_params',
    'add', 'import', 'edit', 'close', 'revert',
)
_LEGACY_14_PERMS = (
    'cut_import', 'cut_run', 'cut_report', 'cut_params',
    'plan_edit', 'plan_delete',
    'add', 'import', 'edit', 'close', 'delete', 'revert', 'rules',
    'users',
)
_LEGACY_10_EDITOR_PERMS = (
    'cut_import', 'cut_run', 'cut_report', 'cut_params',
    'plan_edit',
    'add', 'import', 'edit', 'close', 'revert',
)
_LEGACY_15_PERMS = _LEGACY_14_PERMS + ('energy_edit',)
_LEGACY_16_PERMS = _LEGACY_15_PERMS + ('project_import',)
_LEGACY_11_EDITOR_PERMS = _LEGACY_10_EDITOR_PERMS + ('energy_edit',)
_LEGACY_12_EDITOR_PERMS = _LEGACY_11_EDITOR_PERMS + ('project_import',)
_CUTTING_PERMS = ('cut_import', 'cut_run', 'cut_report', 'cut_params')

# 全站修改权限类目（顺序即面板展示顺序：下料作业 4 项 + 计划管理 2 项 + 能源管理 1 项 + 项目看板 3 项 + 异常管理 7 项 + 系统管理 1 项）
PERMS = (
    'cut_import', 'cut_run', 'cut_report', 'cut_params',
    'plan_edit', 'plan_delete',
    'energy_edit',
    'project_import', 'project_demand_import', 'project_manage',
    'add', 'import', 'edit', 'close', 'delete', 'revert', 'rules',
    'users',
)
PERM_NAMES = {
    'cut_import': '导入原始表',
    'cut_run': '执行排程',
    'cut_report': '工人报工',
    'cut_params': '排程参数',
    'plan_edit': '计划编辑',
    'plan_delete': '计划删除',
    'energy_edit': '能源管理',
    'project_import': '管段状态导入',
    'project_demand_import': '需求计划导入',
    'project_manage': '项目规则与异常',
    'add': '登记异常',
    'import': '导入Excel',
    'edit': '编辑明细',
    'close': '关闭异常',
    'delete': '删除异常',
    'revert': '改动回退',
    'rules': '修改规范',
    'users': '用户管理',
}
# 角色预设：改角色时整组套用
ROLE_PERMS = {
    'admin': PERMS,
    'editor': ('cut_import', 'cut_run', 'cut_report', 'cut_params',
               'plan_edit', 'energy_edit',
               'project_import', 'project_demand_import', 'project_manage',
               'add', 'import', 'edit', 'close', 'revert'),
    'viewer': (),
    'pending': (),
}


def perms_of_role(role):
    return list(ROLE_PERMS.get(role, ()))


def _norm_perms(perms):
    """校验并归一为 PERMS 顺序的列表；未知键报错，重复键去重。"""
    if not isinstance(perms, (list, tuple, set)):
        raise ValueError('权限必须是列表')
    seen = set()
    for k in perms:
        if k not in PERMS:
            raise ValueError('未知权限 ' + str(k))
        seen.add(k)
    return [k for k in PERMS if k in seen]


def now():
    return time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime())


def _hash(pwd, salt):
    return hashlib.scrypt(pwd.encode('utf-8'), salt=bytes.fromhex(salt),
                          n=16384, r=8, p=1).hex()


def init_auth_db(c):
    c.executescript('''
CREATE TABLE IF NOT EXISTS auth_users(
 email TEXT PRIMARY KEY, name TEXT, pwd_hash TEXT, salt TEXT,
 role TEXT NOT NULL DEFAULT 'editor', created_at TEXT);
CREATE TABLE IF NOT EXISTS auth_sessions(
 token TEXT PRIMARY KEY, email TEXT NOT NULL, expires_at TEXT NOT NULL);
''')
    # 迁移: 旧库补 perms 列(JSON, 可空)。NULL=旧数据未配置过, 按角色预设回填;
    # 显式 '[]' 是「故意只读」, 永不回填。
    # 若已有账号停留在旧版 8 类预设，自动补齐新增的下料作业权限。
    cols = [r[1] for r in c.execute('PRAGMA table_info(auth_users)')]
    if 'perms' not in cols:
        c.execute('ALTER TABLE auth_users ADD COLUMN perms TEXT')
    for email, role, perms in c.execute('SELECT email,role,perms FROM auth_users').fetchall():
        if perms is None:
            c.execute('UPDATE auth_users SET perms=? WHERE email=?',
                      (json.dumps(perms_of_role(role)), email))
            continue
        try:
            cur = json.loads(perms)
        except (ValueError, TypeError):
            cur = None
        if isinstance(cur, list):
            cur_set = set(cur)
            if role == 'admin' and cur_set in (
                set(_LEGACY_EXC_PERMS), set(_LEGACY_12_PERMS), set(_LEGACY_14_PERMS),
                set(_LEGACY_15_PERMS), set(_LEGACY_16_PERMS),
            ):
                c.execute('UPDATE auth_users SET perms=? WHERE email=?',
                          (json.dumps(perms_of_role('admin')), email))
            elif role == 'editor' and cur_set in (
                set(_LEGACY_EDITOR_PERMS), set(_LEGACY_9_EDITOR_PERMS), set(_LEGACY_10_EDITOR_PERMS),
                set(_LEGACY_11_EDITOR_PERMS), set(_LEGACY_12_EDITOR_PERMS),
            ):
                c.execute('UPDATE auth_users SET perms=? WHERE email=?',
                          (json.dumps(perms_of_role('editor')), email))
    if not c.execute('SELECT 1 FROM auth_users WHERE email=?', (ADMIN_EMAIL,)).fetchone():
        if _ADMIN_PWD_AUTO_GENERATED:
            sys.stderr.write(
                '[APS auth] WARNING: APS_ADMIN_PASSWORD is not set; generated a random bootstrap '
                'password for %s (set APS_ADMIN_PASSWORD to specify one).\n' % ADMIN_EMAIL
            )
        salt = secrets.token_hex(16)
        c.execute('INSERT INTO auth_users(email,name,pwd_hash,salt,role,perms,created_at) '
                  'VALUES(?,?,?,?,?,?,?)',
                  (ADMIN_EMAIL, '管理员', _hash(ADMIN_INIT_PWD, salt), salt, 'admin',
                   json.dumps(perms_of_role('admin')), now()))
    c.commit()


def norm_email(e):
    return (e or '').strip().lower()


def register(c, email, pwd, name=''):
    email = norm_email(email)
    if not email.endswith(DOMAIN) or email == DOMAIN:
        raise ValueError('仅允许 @wison.com 邮箱注册')
    if len(pwd or '') < 8:
        raise ValueError('密码至少 8 位')
    if c.execute('SELECT 1 FROM auth_users WHERE email=?', (email,)).fetchone():
        raise ValueError('该邮箱已注册，请直接登录')
    salt = secrets.token_hex(16)
    # 注册不直接给权限: 默认 pending(无修改权限), 管理员批准后按角色预设赋权
    c.execute('INSERT INTO auth_users(email,name,pwd_hash,salt,role,perms,created_at) '
              'VALUES(?,?,?,?,?,?,?)',
              (email, (name or '').strip() or email.split('@')[0],
               _hash(pwd, salt), salt, 'pending', json.dumps(perms_of_role('pending')), now()))
    c.commit()


def _prune_fails(key, now_ts):
    arr = [t for t in _fail_log.get(key, ()) if now_ts - t < _FAIL_WINDOW_SEC]
    if arr:
        _fail_log[key] = arr
    else:
        _fail_log.pop(key, None)
    return arr


def check_login_rate(key):
    now_ts = time.time()
    with _fail_lock:
        if len(_prune_fails(key, now_ts)) >= _FAIL_MAX:
            raise ValueError('登录失败次数过多，请 5 分钟后再试')


def _sweep_expired_fails(now_ts):
    cutoff = now_ts - _FAIL_WINDOW_SEC
    expired = [k for k, ts_list in _fail_log.items() if not ts_list or ts_list[-1] <= cutoff]
    for k in expired:
        _fail_log.pop(k, None)
    if len(_fail_log) > _FAIL_MAX_KEYS:
        overflow = len(_fail_log) - _FAIL_MAX_KEYS
        oldest = sorted(_fail_log.items(), key=lambda kv: kv[1][-1] if kv[1] else 0)[:overflow]
        for k, _ in oldest:
            _fail_log.pop(k, None)


def record_login_fail(key):
    now_ts = time.time()
    with _fail_lock:
        arr = _prune_fails(key, now_ts)
        arr.append(now_ts)
        _fail_log[key] = arr
        if len(_fail_log) >= _FAIL_SWEEP_THRESHOLD:
            _sweep_expired_fails(now_ts)


def clear_login_fail(key):
    with _fail_lock:
        _fail_log.pop(key, None)


def login(c, email, pwd, client_ip=''):
    email = norm_email(email)
    rate_key = (client_ip or '') + '|' + email
    check_login_rate(rate_key)
    row = c.execute('SELECT * FROM auth_users WHERE email=?', (email,)).fetchone()
    ok = bool(row) and hmac.compare_digest(_hash(pwd or '', row['salt']), row['pwd_hash'])
    if not ok:
        record_login_fail(rate_key)
        raise ValueError('邮箱或密码错误')
    clear_login_fail(rate_key)
    token = secrets.token_urlsafe(32)
    expires = time.strftime('%Y-%m-%d %H:%M:%S',
                            time.gmtime(time.time() + SESSION_DAYS * 86400))
    c.execute('DELETE FROM auth_sessions WHERE expires_at < ?', (now(),))
    c.execute('INSERT INTO auth_sessions(token,email,expires_at) VALUES(?,?,?)',
              (token, email, expires))
    c.commit()
    return token, user_public(row)


def user_public(row):
    """对外的用户对象: 角色标签 + 细粒度权限字典。"""
    try:
        plist = json.loads(row['perms']) if row['perms'] else perms_of_role(row['role'])
    except (ValueError, TypeError):
        plist = perms_of_role(row['role'])
    return {'email': row['email'], 'name': row['name'], 'role': row['role'],
            'perms': {k: (k in plist) for k in PERMS}}


def logout(c, token):
    if token:
        c.execute('DELETE FROM auth_sessions WHERE token=?', (token,))
        c.commit()


def user_of(c, token):
    """按会话 token 取当前用户；无效/过期返回 None（游客）。"""
    if not token:
        return None
    row = c.execute(
        'SELECT u.* FROM auth_sessions s '
        'JOIN auth_users u ON u.email=s.email '
        'WHERE s.token=? AND s.expires_at>=?', (token, now())).fetchone()
    return user_public(row) if row else None


def list_users(c):
    return [user_public(r) | {'created_at': r['created_at']}
            for r in c.execute('SELECT * FROM auth_users ORDER BY created_at')]


def set_role(c, email, role):
    """改角色 = 套用该角色的权限预设（面板可随后逐项微调）。"""
    if role not in ROLES:
        raise ValueError('未知角色 ' + str(role))
    email = norm_email(email)
    if not c.execute('SELECT 1 FROM auth_users WHERE email=?', (email,)).fetchone():
        raise ValueError('用户不存在')
    if email == ADMIN_EMAIL and role != 'admin':
        raise ValueError('预置管理员不可降级，防止失去管理入口')
    c.execute('UPDATE auth_users SET role=?, perms=? WHERE email=?',
              (role, json.dumps(perms_of_role(role)), email))
    c.commit()


def set_perms(c, email, perms):
    """逐项微调权限（不改角色标签）。预置管理员受保护，防止误锁。"""
    plist = _norm_perms(perms)
    email = norm_email(email)
    row = c.execute('SELECT * FROM auth_users WHERE email=?', (email,)).fetchone()
    if not row:
        raise ValueError('用户不存在')
    if email == ADMIN_EMAIL and 'users' not in plist:
        raise ValueError('预置管理员必须保留用户管理权限')
    c.execute('UPDATE auth_users SET perms=? WHERE email=?',
              (json.dumps(plist), email))
    c.commit()


def set_name(c, email, name):
    """改显示姓名，返回 (旧姓名, 新姓名)。

    姓名是跨模块的身份键（异常.解决人 / 计划.主管），因此：
    - 空姓名拒绝：没有姓名的人无法匹配任何待办；
    - 与其它账号重名拒绝：重名会让归属无法判定，先改名或合并账号；
    - 只改 auth_users，不在这里提交，调用方负责连同归属迁移一起 commit。
    """
    email = norm_email(email)
    name = (name or '').strip()
    if not name:
        raise ValueError('姓名不能为空')
    if len(name) > 20:
        raise ValueError('姓名最多 20 个字')
    if any(ch in name for ch in '\t\r\n'):
        raise ValueError('姓名不能包含换行或制表符')
    row = c.execute('SELECT name FROM auth_users WHERE email=?', (email,)).fetchone()
    if not row:
        raise ValueError('用户不存在')
    dup = c.execute('SELECT email FROM auth_users WHERE name=? AND email<>?',
                    (name, email)).fetchone()
    if dup:
        raise ValueError('姓名「%s」已被 %s 使用，两个账号重名会导致待办归属错乱' % (name, dup['email']))
    old = row['name'] or ''
    c.execute('UPDATE auth_users SET name=? WHERE email=?', (name, email))
    return old, name


def reject_user(c, email):
    """拒绝并删除待审批账号（仅允许处理 role='pending'，防止误删已激活用户或预置管理员）。"""
    email = norm_email(email)
    if email == ADMIN_EMAIL:
        raise ValueError('预置管理员不可拒绝或删除')
    row = c.execute('SELECT role, name FROM auth_users WHERE email=?', (email,)).fetchone()
    if not row:
        raise ValueError('用户不存在')
    if row['role'] != 'pending':
        raise ValueError('仅支持拒绝「待审批」状态的账号；已启用用户请通过角色下拉调整权限')
    c.execute('DELETE FROM auth_sessions WHERE email=?', (email,))
    c.execute('DELETE FROM auth_users WHERE email=?', (email,))
    c.commit()
    return row['name'] or ''


def change_password(c, email, old_pwd, new_pwd):
    """验证原密码并更新为新密码，同时清理该用户旧会话。"""
    email = norm_email(email)
    if len(new_pwd or '') < 8:
        raise ValueError('新密码至少 8 位')
    row = c.execute('SELECT * FROM auth_users WHERE email=?', (email,)).fetchone()
    if not row or not hmac.compare_digest(_hash(old_pwd or '', row['salt']), row['pwd_hash']):
        raise ValueError('原密码错误')
    salt = secrets.token_hex(16)
    c.execute('UPDATE auth_users SET pwd_hash=?, salt=? WHERE email=?',
              (_hash(new_pwd, salt), salt, email))
    c.execute('DELETE FROM auth_sessions WHERE email=?', (email,))
    c.commit()


def is_using_default_admin_password(c, email):
    """检测预置管理员是否仍在使用未覆盖的自动生成引导口令或弱口令（上线安全自检用）。"""
    email = norm_email(email)
    if email != ADMIN_EMAIL:
        return False
    row = c.execute('SELECT pwd_hash, salt FROM auth_users WHERE email=?', (email,)).fetchone()
    if not row:
        return False
    if _ADMIN_PWD_AUTO_GENERATED and hmac.compare_digest(_hash(ADMIN_INIT_PWD, row['salt']), row['pwd_hash']):
        return True
    return hmac.compare_digest(_hash('12345678', row['salt']), row['pwd_hash'])
