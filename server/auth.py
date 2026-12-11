# -*- coding: utf-8 -*-
"""认证与权限单一实现：注册/登录/会话/角色。

- 仅允许 @wison.com 邮箱注册；
- 角色：admin(最高权限) / editor(可编辑) / viewer(只读)；未登录为游客(只读)；
- 预置管理员 wangtenglong@wison.com（初始密码 12345678，首次登录后应修改）；
- 会话为 HttpOnly Cookie（aps_session），有效期 7 天。
密码用标准库 scrypt 加随机盐存储，不存明文。
"""
import hashlib, secrets, time

DOMAIN = '@wison.com'
ADMIN_EMAIL = 'wangtenglong@wison.com'
ROLES = ('admin', 'editor', 'viewer', 'pending')
ROLE_NAMES = {'admin': '管理员', 'editor': '编辑', 'viewer': '只读', 'pending': '待审批'}
SESSION_DAYS = 7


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
    if not c.execute('SELECT 1 FROM auth_users WHERE email=?', (ADMIN_EMAIL,)).fetchone():
        salt = secrets.token_hex(16)
        c.execute('INSERT INTO auth_users(email,name,pwd_hash,salt,role,created_at) '
                  'VALUES(?,?,?,?,?,?)',
                  (ADMIN_EMAIL, '管理员', _hash('12345678', salt), salt, 'admin', now()))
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
    # 注册不直接给权限: 默认 pending, 管理员在「用户与权限」面板批准后才能编辑
    c.execute('INSERT INTO auth_users(email,name,pwd_hash,salt,role,created_at) '
              'VALUES(?,?,?,?,?,?)',
              (email, (name or '').strip() or email.split('@')[0],
               _hash(pwd, salt), salt, 'pending', now()))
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
    return token, {'email': row['email'], 'name': row['name'], 'role': row['role']}


def logout(c, token):
    if token:
        c.execute('DELETE FROM auth_sessions WHERE token=?', (token,))
        c.commit()


def user_of(c, token):
    """按会话 token 取当前用户；无效/过期返回 None（游客）。"""
    if not token:
        return None
    row = c.execute(
        'SELECT u.email,u.name,u.role FROM auth_sessions s '
        'JOIN auth_users u ON u.email=s.email '
        'WHERE s.token=? AND s.expires_at>=?', (token, now())).fetchone()
    return dict(row) if row else None


def list_users(c):
    return [dict(r) for r in c.execute(
        'SELECT email,name,role,created_at FROM auth_users ORDER BY created_at')]


def set_role(c, email, role):
    if role not in ROLES:
        raise ValueError('未知角色 ' + str(role))
    email = norm_email(email)
    if not c.execute('SELECT 1 FROM auth_users WHERE email=?', (email,)).fetchone():
        raise ValueError('用户不存在')
    c.execute('UPDATE auth_users SET role=? WHERE email=?', (role, email))
    c.commit()
