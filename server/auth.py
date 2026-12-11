# -*- coding: utf-8 -*-
"""认证与权限单一实现：注册/登录/会话/角色/细粒度权限。

- 仅允许 @wison.com 邮箱注册；
- 角色是权限预设的展示标签：admin(全部) / editor(常规编辑) / viewer(只读) / pending(待审批)；
- 细粒度权限按类目管理(PERMS)，存 auth_users.perms JSON，是唯一判权依据；
  改角色=套用该角色预设，管理员可在「用户与权限」面板逐项微调；
- 预置管理员 wangtenglong@wison.com（初始密码 12345678，首次登录后应修改）；
- 会话为 HttpOnly Cookie（aps_session），有效期 7 天。
密码用标准库 scrypt 加随机盐存储，不存明文。
"""
import hashlib, json, secrets, time

DOMAIN = '@wison.com'
ADMIN_EMAIL = 'wangtenglong@wison.com'
ROLES = ('admin', 'editor', 'viewer', 'pending')
ROLE_NAMES = {'admin': '管理员', 'editor': '编辑', 'viewer': '只读', 'pending': '待审批'}
SESSION_DAYS = 7

# 修改权限类目（顺序即面板展示顺序）
PERMS = ('add', 'import', 'edit', 'close', 'delete', 'revert', 'rules', 'users')
PERM_NAMES = {
    'add': '登记异常', 'import': '导入Excel', 'edit': '编辑明细',
    'close': '关闭异常', 'delete': '删除异常', 'revert': '改动回退',
    'rules': '修改规范', 'users': '用户管理',
}
# 角色预设：改角色时整组套用
ROLE_PERMS = {
    'admin': PERMS,
    'editor': ('add', 'import', 'edit', 'close', 'revert'),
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
    cols = [r[1] for r in c.execute('PRAGMA table_info(auth_users)')]
    if 'perms' not in cols:
        c.execute('ALTER TABLE auth_users ADD COLUMN perms TEXT')
    for email, role, perms in c.execute('SELECT email,role,perms FROM auth_users').fetchall():
        if perms is None:
            c.execute('UPDATE auth_users SET perms=? WHERE email=?',
                      (json.dumps(perms_of_role(role)), email))
    if not c.execute('SELECT 1 FROM auth_users WHERE email=?', (ADMIN_EMAIL,)).fetchone():
        salt = secrets.token_hex(16)
        c.execute('INSERT INTO auth_users(email,name,pwd_hash,salt,role,perms,created_at) '
                  'VALUES(?,?,?,?,?,?,?)',
                  (ADMIN_EMAIL, '管理员', _hash('12345678', salt), salt, 'admin',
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


def login(c, email, pwd):
    email = norm_email(email)
    row = c.execute('SELECT * FROM auth_users WHERE email=?', (email,)).fetchone()
    if not row or _hash(pwd or '', row['salt']) != row['pwd_hash']:
        raise ValueError('邮箱或密码错误')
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
