# -*- coding: utf-8 -*-
"""电视大屏安全 Token 网页端管理模块（挂载于 server/perf_hardening.py）。

设计原则：
1. 严格复用现有 SQLite `app_layout` 表（键名 `tv_security_token`），不新增表，兼容 `server/schema.sql` RLS 策略；
2. 优先级：网页设置（SQLite）优先于环境变量 `APS_TV_TOKEN`；清除网页设置后自动回退环境变量；
3. 管理接口 `/api/tv/token`（GET/POST）仅限已登录管理员访问（未登录 401，非管理员 403），
   POST 严格复用 `_same_origin_ok()` CSRF 校验（支持 `X-APS-Client: 1`）；
4. 响应强制 `Cache-Control: no-store`，绝不进入 `_API_CACHE`；
5. 审计日志（`events`）严禁记录明文 Token。
"""
import json
import os
import re
import secrets
from urllib.parse import quote

TV_TOKEN_LAYOUT_KEY = 'tv_security_token'
_TV_TOKEN_RE = re.compile(r'^[A-Za-z0-9._-]+$')

_CLOUD_LOADER_SNIPPET = """
/* 电视大屏安全 Token 管理（管理员设置页）动态加载 */
(function () {
  if (document.getElementById('apsTvTokenJs')) return;
  if (/\\/tv\\.html(?:$|[?#])/i.test(location.pathname + location.search)) return;
  var s = document.createElement('script');
  s.id = 'apsTvTokenJs';
  s.src = 'tv_token.js';
  s.defer = true;
  document.head.appendChild(s);
})();
"""


def mask_tv_token(tok):
    t = (tok or '').strip()
    if not t:
        return ''
    if len(t) >= 12:
        return t[:4] + '…' + t[-4:]
    if len(t) >= 4:
        return t[:2] + '…' + t[-2:]
    return '***'


def validate_tv_token(raw):
    t = str(raw or '').strip()
    if len(t) < 16 or len(t) > 128:
        raise ValueError('Token 长度须为 16～128 位')
    if not _TV_TOKEN_RE.fullmatch(t):
        raise ValueError('Token 仅允许字母、数字、点（.）、下划线（_）和连字符（-）')
    return t


def load_tv_token(c):
    """读取电视大屏安全 Token：优先 SQLite app_layout，其次环境变量 APS_TV_TOKEN。

    返回 (token, source, updated_at, updated_by)，source 为 'web' / 'env' / 'none'。
    """
    if c is not None:
        r = c.execute(
            'SELECT v,updated_at,updated_by FROM app_layout WHERE k=?',
            (TV_TOKEN_LAYOUT_KEY,),
        ).fetchone()
        if r and r['v']:
            tok = ''
            try:
                parsed = json.loads(r['v'])
                if isinstance(parsed, dict):
                    tok = str(parsed.get('token') or '').strip()
                elif isinstance(parsed, str):
                    tok = parsed.strip()
            except (ValueError, TypeError):
                tok = str(r['v']).strip()
            if tok:
                return tok, 'web', r['updated_at'], r['updated_by']
    env_tok = (os.environ.get('APS_TV_TOKEN') or '').strip()
    if env_tok:
        return env_tok, 'env', None, 'env'
    return '', 'none', None, None


def tv_token_status(c, include_token=False):
    tok, source, ts, by = load_tv_token(c)
    has_env = bool((os.environ.get('APS_TV_TOKEN') or '').strip())
    entry_path = (
        '/tv.html?tv_token=' + quote(tok, safe='')
        if (include_token and tok)
        else '/tv.html'
    )
    return {
        'ok': True,
        'configured': bool(tok),
        'source': source,
        'has_env_fallback': has_env,
        'masked': mask_tv_token(tok) if tok else '',
        'entry_path': entry_path,
        'token': tok if include_token else '',
        'updated_at': ts,
        'updated_by': by,
    }


def _require_admin(handler, c):
    user = handler.sess_user(c)
    if not user:
        handler.send_json({'ok': False, 'error': '请先登录后操作', 'need_login': True}, 401)
        return None
    if user.get('role') != 'admin':
        handler.send_json({'ok': False, 'error': '仅管理员可管理电视大屏安全 Token'}, 403)
        return None
    return user


def handle_get(handler, norm_path, app_mod):
    if norm_path != '/api/tv/token':
        return False
    c = app_mod.db()
    try:
        user = _require_admin(handler, c)
        if not user:
            return True
        handler.send_json(tv_token_status(c, include_token=True))
        return True
    finally:
        c.close()


def handle_post(handler, norm_path, app_mod):
    if norm_path != '/api/tv/token':
        return False
    if not handler._same_origin_ok():
        handler.send_json({'ok': False, 'error': '跨站请求被拒绝'}, 403)
        return True
    c = app_mod.db()
    try:
        user = _require_admin(handler, c)
        if not user:
            return True
        body = handler.body_json()
        action = str((body or {}).get('action') or '').strip().lower()
        ts = app_mod.now()
        by = user.get('name') or user.get('email') or '管理员'
        if action in ('generate', 'rotate'):
            new_tok = secrets.token_urlsafe(32)
            c.execute(
                'INSERT INTO app_layout(k,v,updated_at,updated_by) VALUES(?,?,?,?) '
                'ON CONFLICT(k) DO UPDATE SET v=excluded.v,updated_at=excluded.updated_at,updated_by=excluded.updated_by',
                (TV_TOKEN_LAYOUT_KEY, json.dumps({'token': new_tok}, ensure_ascii=False), ts, by),
            )
            app_mod.log_event(c, '', '安全配置', '生成/轮换电视大屏安全 Token', by)
            c.commit()
            app_mod.bump_data_version()
            handler.send_json(tv_token_status(c, include_token=True))
            return True
        if action in ('set', 'custom'):
            new_tok = validate_tv_token((body or {}).get('token'))
            c.execute(
                'INSERT INTO app_layout(k,v,updated_at,updated_by) VALUES(?,?,?,?) '
                'ON CONFLICT(k) DO UPDATE SET v=excluded.v,updated_at=excluded.updated_at,updated_by=excluded.updated_by',
                (TV_TOKEN_LAYOUT_KEY, json.dumps({'token': new_tok}, ensure_ascii=False), ts, by),
            )
            app_mod.log_event(c, '', '安全配置', '更新自定义电视大屏安全 Token', by)
            c.commit()
            app_mod.bump_data_version()
            handler.send_json(tv_token_status(c, include_token=True))
            return True
        if action in ('clear', 'reset'):
            c.execute('DELETE FROM app_layout WHERE k=?', (TV_TOKEN_LAYOUT_KEY,))
            app_mod.log_event(c, '', '安全配置', '清除网页端电视大屏安全 Token（回退环境变量）', by)
            c.commit()
            app_mod.bump_data_version()
            handler.send_json(tv_token_status(c, include_token=True))
            return True
        handler.send_json({'ok': False, 'error': '不支持的操作类型'}, 400)
        return True
    except ValueError as e:
        handler.send_json({'ok': False, 'error': str(e)}, 400)
        return True
    finally:
        c.close()
