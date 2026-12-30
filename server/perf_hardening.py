# -*- coding: utf-8 -*-
"""全站速度、安全与稳定性加固模块（非侵入式挂载于 server/__main__.py）。

1. 速度（项目看板 & F502HULL 重点优化）：
   - 按 SQLite 数据库文件路径做一次性 init_project_db 幂等守护，消除每次 GET/POST 请求重复执行 DDL、24 条异常表 UPDATE 与 3 次写事务提交；
   - 自动补建 5 条大表复合索引（block_no / material / working_stage / dcr_no / anomalies.assigned_team）；
   - 将 _project_filter_options 的 4 次全表扫描合并为 1 次单遍扫描；
   - 为 /api/project/projects、/api/project/anomalies、/api/project/spools、/api/project/batches 补齐 send_cached_json 内存预压缩缓存，写入接口自动 bump_data_ver() 失效；
   - 为 /cloud.js 补齐内存缓存、ETag (304) 与 Gzip 压缩。
2. 安全：
   - 公网读鉴权闸门（默认开启 APS_REQUIRE_AUTH_READ=1）：未登录拦截业务 /api/*、/storage/deliverables/* 与真实 /seed.js；TV 大屏支持独立只读 APS_TV_TOKEN；
   - 强化 _sec_headers：增加 Content-Security-Policy、Permissions-Policy、X-Permitted-Cross-Domain-Policies，HTTPS 下自动附加 HSTS；
   - 兜底校验非法 Content-Length 返回 400 而非 500。
3. 稳定性：
   - 为 _API_CACHE 增加总字节上限（默认 64MB，可配 APS_API_CACHE_MAX_MB），防止大载荷缓存放大内存；
   - 为 /api/project/spools 与 /api/project/anomalies 增加分页越界自动回夹；
   - 为 Handler 设置 socket 超时（timeout = 30s），防止慢连接/半开连接泄漏工作线程；
   - 将 ThreadingHTTPServer.request_queue_size 提升至 128，消除高并发看板突发请求时的连接复位。
"""
import gzip
import hashlib
import hmac
import os
import posixpath
import threading
from collections import Counter
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote

from . import project as pj
from . import project_offshore as pjo
from . import project_demand as pjd
from . import tv_token as tvt

_INIT_LOCK = threading.Lock()
_INITED_DBS = set()
_CLOUD_CACHE_LOCK = threading.Lock()
_CLOUD_CACHE = {'sig': None, 'etag': '', 'raw': b'', 'gz': b''}

_EXTRA_INDEX_SQL = (
    'CREATE INDEX IF NOT EXISTS idx_proj_spools_block ON project_spools(project_no, is_active, is_excluded, block_no)',
    'CREATE INDEX IF NOT EXISTS idx_proj_spools_mat ON project_spools(project_no, is_active, is_excluded, material)',
    'CREATE INDEX IF NOT EXISTS idx_proj_spools_ws ON project_spools(project_no, is_active, is_excluded, working_stage)',
    'CREATE INDEX IF NOT EXISTS idx_proj_spools_dcr ON project_spools(project_no, is_active, is_excluded, dcr_no)',
    'CREATE INDEX IF NOT EXISTS idx_proj_anom_team ON project_anomalies(project_no, is_active, status, assigned_team)',
    'CREATE INDEX IF NOT EXISTS idx_plan_items_proj_pipe ON plan_items(project_no, pipe_no)',
)

_TV_ALLOW_PATHS = frozenset((
    '/api/home/overview',
    '/api/plan/weekly_priority_board',
    '/api/tv/workshops',
))
_PUBLIC_API_PATHS = frozenset(('/api/health', '/api/auth/me'))
_STUB_SEED_JS = b'window.APS_SEED = {};\n'


def _require_auth_read():
    v = (os.environ.get('APS_REQUIRE_AUTH_READ') or '1').strip().lower()
    return v not in ('0', 'false', 'no', 'off')


def _norm_req_path(raw_path):
    p = unquote(raw_path or '/')
    if not p.startswith('/'):
        p = '/' + p
    return posixpath.normpath(p)


_ACTIVE_APP_MOD = None


def _resolve_expected_tv_token(app_mod=None):
    mod = app_mod if app_mod is not None else _ACTIVE_APP_MOD
    if mod is not None and hasattr(mod, 'db'):
        c_tok = None
        try:
            c_tok = mod.db()
            tok, _src, _ts, _by = tvt.load_tv_token(c_tok)
            return (tok or '').strip()
        except Exception:
            pass
        finally:
            if c_tok is not None:
                try:
                    c_tok.close()
                except Exception:
                    pass
    return (os.environ.get('APS_TV_TOKEN') or '').strip()


def _tv_token_ok(handler, q, app_mod=None):
    expected = _resolve_expected_tv_token(app_mod)
    if not expected:
        return False
    supplied = (handler.headers.get('X-TV-Token') or '').strip()
    if not supplied:
        auth_hdr = (handler.headers.get('Authorization') or '').strip()
        if auth_hdr.lower().startswith('bearer '):
            supplied = auth_hdr[7:].strip()
    if not supplied:
        supplied = ((q.get('tv_token') or [''])[0] or '').strip()
    if not supplied:
        return False
    return hmac.compare_digest(supplied, expected)


def _cache_max_bytes():
    try:
        mb = float(os.environ.get('APS_API_CACHE_MAX_MB') or '64')
    except (TypeError, ValueError):
        mb = 64.0
    return max(1, int(mb * 1024 * 1024))


def _evict_api_cache_bytes(cache, max_bytes):
    total = sum(len(v[0]) + (len(v[1]) if v[1] else 0) for v in cache.values())
    while total > max_bytes and len(cache) > 1:
        k = next(iter(cache))
        v = cache.pop(k)
        total -= len(v[0]) + (len(v[1]) if v[1] else 0)


def _sqlite_db_file(c):
    try:
        for row in c.execute('PRAGMA database_list').fetchall():
            if row[1] == 'main':
                return os.path.abspath(row[2]) if row[2] else ''
    except Exception:
        pass
    return ''


def _fast_filter_options(c, project_no):
    team_set = set()
    mat_cnt = Counter()
    stg_cnt = Counter()
    area_cnt = Counter()
    for tm, mat, stg, a1 in c.execute(
        'SELECT assigned_team, material, working_stage, area1 '
        'FROM project_spools WHERE project_no=? AND is_active=1 AND is_excluded=0',
        (project_no,),
    ):
        if tm:
            team_set.add(tm)
        if mat:
            mat_cnt[mat] += 1
        if stg:
            stg_cnt[stg] += 1
        if a1:
            area_cnt[a1] += 1
    return {
        'teams': sorted(team_set),
        'materials': [k for k, _ in mat_cnt.most_common()],
        'working_stages': [k for k, _ in stg_cnt.most_common()],
        'areas': [k for k, _ in area_cnt.most_common()],
    }


def _build_cloud_js_cached(cloud_js_path):
    st = os.stat(cloud_js_path)
    sig = (st.st_mtime_ns, st.st_size, len(getattr(pj, '_CLOUD_LOADER_SNIPPET', '')), len(getattr(pjd, '_DEMAND_CLOUD_LOADER_SNIPPET', '')), len(getattr(tvt, '_CLOUD_LOADER_SNIPPET', '')))
    with _CLOUD_CACHE_LOCK:
        if _CLOUD_CACHE['sig'] == sig and _CLOUD_CACHE['raw']:
            return _CLOUD_CACHE['etag'], _CLOUD_CACHE['raw'], _CLOUD_CACHE['gz']
    raw_txt = cloud_js_path.read_text(encoding='utf-8')
    if 'apsProjectCss' not in raw_txt:
        raw_txt = raw_txt + '\n' + getattr(pj, '_CLOUD_LOADER_SNIPPET', '')
    if 'apsProjectDemandJs' not in raw_txt:
        raw_txt = raw_txt + '\n' + getattr(pjd, '_DEMAND_CLOUD_LOADER_SNIPPET', '')
    if 'apsTvTokenJs' not in raw_txt:
        raw_txt = raw_txt + '\n' + getattr(tvt, '_CLOUD_LOADER_SNIPPET', '')
    raw_b = raw_txt.encode('utf-8')
    gz_b = gzip.compress(raw_b, compresslevel=6) if len(raw_b) > 512 else b''
    etag = '"%s"' % hashlib.md5(raw_b).hexdigest()[:16]
    with _CLOUD_CACHE_LOCK:
        _CLOUD_CACHE.update({'sig': sig, 'etag': etag, 'raw': raw_b, 'gz': gz_b})
    return etag, raw_b, gz_b


def install_routes(app_mod):
    global _ACTIVE_APP_MOD
    _ACTIVE_APP_MOD = app_mod
    if getattr(app_mod, '_perf_hardening_installed', False):
        return
    app_mod._perf_hardening_installed = True

    # 1. 一次性 init_project_db 守护 + 补齐复合索引
    orig_init_project_db = pj.init_project_db

    def _guarded_init_project_db(c):
        db_file = _sqlite_db_file(c)
        if db_file:
            with _INIT_LOCK:
                if db_file in _INITED_DBS:
                    return
        orig_init_project_db(c)
        for sql in _EXTRA_INDEX_SQL:
            try:
                c.execute(sql)
            except Exception:
                pass
        c.commit()
        if db_file:
            with _INIT_LOCK:
                _INITED_DBS.add(db_file)

    pj.init_project_db = _guarded_init_project_db

    # 2. 单遍扫描筛选项（4 次扫描 → 1 次扫描）
    pjo._project_filter_options = _fast_filter_options
    pj._project_filter_options = _fast_filter_options

    # 3. 稳定性：高并发监听队列 + Socket 超时防护
    ThreadingHTTPServer.request_queue_size = max(128, getattr(ThreadingHTTPServer, 'request_queue_size', 5))
    Handler = app_mod.Handler
    Handler.timeout = 30

    # 4. 安全：强化安全响应头（CSP / Permissions-Policy / HSTS）
    orig_sec_headers = Handler._sec_headers

    def _hardened_sec_headers(self):
        orig_sec_headers(self)
        self.send_header('Permissions-Policy', 'geolocation=(), microphone=(), camera=()')
        self.send_header('X-Permitted-Cross-Domain-Policies', 'none')
        self.send_header(
            'Content-Security-Policy',
            "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; "
            "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
        )
        if self._is_https():
            self.send_header('Strict-Transport-Security', 'max-age=31536000; includeSubDomains')

    Handler._sec_headers = _hardened_sec_headers

    # 5. 稳定性：安全解析 Content-Length（畸形头返回 400）
    orig_body_json = Handler.body_json

    def _safe_body_json(self):
        raw_cl = self.headers.get('Content-Length')
        if raw_cl is not None and raw_cl.strip():
            try:
                int(raw_cl)
            except (TypeError, ValueError):
                raise ValueError('非法的 Content-Length')
        return orig_body_json(self)

    Handler.body_json = _safe_body_json

    # 5b. 稳定性：为 _API_CACHE 增加总字节上限（默认 64MB，可通过 APS_API_CACHE_MAX_MB 配置）
    orig_send_cached_json = Handler.send_cached_json

    def _bounded_send_cached_json(self, cache_key, builder):
        res = orig_send_cached_json(self, cache_key, builder)
        max_b = _cache_max_bytes()
        with app_mod._CACHE_LOCK:
            cache = app_mod._API_CACHE
            hit = cache.get(cache_key)
            if hit is not None and (len(hit[0]) + (len(hit[1]) if hit[1] else 0)) > max_b:
                cache.pop(cache_key, None)
            _evict_api_cache_bytes(cache, max_b)
        return res

    Handler.send_cached_json = _bounded_send_cached_json

    # 6. 安全+速度：公网读鉴权闸门 + 缓存 /cloud.js + 项目看板全部读接口
    def _is_authenticated_read(handler, norm_path, q):
        if norm_path in _PUBLIC_API_PATHS or norm_path.startswith('/api/open/'):
            return True
        if norm_path in _TV_ALLOW_PATHS and _tv_token_ok(handler, q):
            return True
        c_auth = app_mod.db()
        try:
            return bool(handler.sess_user(c_auth))
        finally:
            c_auth.close()

    orig_do_get = Handler.do_GET
    orig_post_inner = Handler._do_POST_inner
    cloud_js_path = Path(__file__).resolve().parent.parent / 'aps_web' / 'cloud.js'

    def _perf_do_get(self):
        u = urlparse(self.path)
        p = _norm_req_path(u.path)
        q = parse_qs(u.query)

        # 电视大屏安全 Token 管理接口（仅管理员可访问，始终返回 401/403，不依赖 APS_REQUIRE_AUTH_READ）
        if tvt.handle_get(self, p, app_mod):
            return

        # 显式导出接口鉴权保护（即使 APS_REQUIRE_AUTH_READ=0，未登录也不允许导出项目台账/异常清单）
        if p in ('/api/project/anomalies/export', '/api/project/spools/export'):
            c_exp = app_mod.db()
            try:
                if not self.sess_user(c_exp):
                    return self.send_json({'ok': False, 'error': '请先登录后导出数据', 'need_login': True}, 401)
            finally:
                c_exp.close()

        # 公网读鉴权闸门：未登录拦截业务 /api/*、/storage/deliverables/* 以及真实 /seed.js
        if _require_auth_read():
            if p == '/seed.js':
                if not _is_authenticated_read(self, p, q):
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/javascript; charset=utf-8')
                    self.send_header('Cache-Control', 'no-store')
                    self._sec_headers()
                    self.send_header('Content-Length', str(len(_STUB_SEED_JS)))
                    self.end_headers()
                    self.wfile.write(_STUB_SEED_JS)
                    return
            elif p.startswith('/api/') or p.startswith('/storage/deliverables/'):
                if p == '/api/tv/workshops' and _tv_token_ok(self, q):
                    c_tv = app_mod.db()
                    try:
                        ck_tv = ('/api/tv/workshops', app_mod._db_cache_token(c_tv))
                        def _build_tv_ws_direct():
                            ws, ts, by = app_mod.load_tv_workshops(c_tv)
                            return {'ok': True, 'workshops': ws, 'updated_at': ts, 'updated_by': by}
                        return self.send_cached_json(ck_tv, _build_tv_ws_direct)
                    finally:
                        c_tv.close()
                if not _is_authenticated_read(self, p, q):
                    return self.send_json({'ok': False, 'error': '请先登录后访问', 'need_login': True}, 401)

        if p == '/cloud.js' and cloud_js_path.is_file():
            try:
                etag, raw_b, gz_b = _build_cloud_js_cached(cloud_js_path)
                inm = (self.headers.get('If-None-Match') or '').strip()
                if inm and (inm == etag or inm == 'W/' + etag):
                    self.send_response(304)
                    self.send_header('ETag', etag)
                    self.send_header('Cache-Control', 'public, max-age=60, must-revalidate')
                    self._sec_headers()
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                use_gz = bool(gz_b) and self._accepts_gzip()
                payload = gz_b if use_gz else raw_b
                self.send_response(200)
                self.send_header('Content-Type', 'application/javascript; charset=utf-8')
                if use_gz:
                    self.send_header('Content-Encoding', 'gzip')
                self.send_header('Vary', 'Accept-Encoding')
                self.send_header('ETag', etag)
                self.send_header('Cache-Control', 'public, max-age=60, must-revalidate')
                self._sec_headers()
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            except Exception:
                return orig_do_get(self)

        if p in ('/api/project/projects', '/api/project/anomalies', '/api/project/spools', '/api/project/batches', '/api/project/col_facets'):
            q = parse_qs(u.query)
            c = app_mod.db()
            try:
                pj.init_project_db(c)
                tok = app_mod._db_cache_token(c)
                if p == '/api/project/projects':
                    ck = ('/api/project/projects', tok)
                    return self.send_cached_json(ck, lambda: {'ok': True, **pj.list_projects(c)})

                proj = (q.get('project') or [''])[0].strip()
                if not proj:
                    projs = pj.list_projects(c)['projects']
                    proj = projs[0]['project_no'] if projs else ''
                if not proj:
                    if p == '/api/project/col_facets':
                        return self.send_json({'ok': True, 'col': (q.get('col') or [''])[0], 'values': [], 'total_distinct': 0, 'truncated': False})
                    if p == '/api/project/anomalies':
                        return self.send_json({'ok': True, 'empty': True, 'project_no': '', 'items': [], 'dictionary': [], 'trend': []})
                    if p == '/api/project/spools':
                        return self.send_json({'ok': True, 'items': [], 'total': 0, 'page': 1, 'page_size': 50})
                    return self.send_json({'ok': True, 'batches': []})

                if p == '/api/project/batches':
                    ck = ('/api/project/batches', proj, tok)
                    return self.send_cached_json(ck, lambda: {'ok': True, 'batches': pj.list_batches(c, proj)})

                if p == '/api/project/col_facets':
                    from . import project_demand as _pd
                    target = (q.get('target') or ['spools'])[0].strip()
                    col_key = (q.get('col') or [''])[0].strip()
                    if not col_key:
                        return self.send_json({'ok': True, 'col': '', 'values': [], 'total_distinct': 0, 'truncated': False})
                    if target == 'anomalies':
                        kw = dict(
                            category=(q.get('category') or ['all'])[0],
                            code=(q.get('code') or ['all'])[0],
                            severity=(q.get('severity') or ['all'])[0],
                            status=(q.get('status') or ['active'])[0],
                            team=(q.get('team') or ['all'])[0],
                            q=(q.get('q') or [''])[0],
                            col_filters=_pd.canonical_col_filters_str((q.get('col_filters') or [''])[0]),
                            col_facets=col_key,
                        )
                        ck = ('/api/project/col_facets', 'anomalies', proj, tuple(kw.items()), tok)
                        return self.send_cached_json(ck, lambda: {'ok': True, **_pd.query_anomalies_with_col_filters(c, proj, **kw)})
                    kw = dict(
                        mode=(q.get('mode') or ['spool'])[0],
                        area1=(q.get('area1') or [''])[0],
                        area2=(q.get('area2') or [''])[0],
                        block=(q.get('block') or [''])[0],
                        pallet=(q.get('pallet') or [''])[0],
                        stage=(q.get('stage') or [''])[0],
                        team=(q.get('team') or [''])[0],
                        material=(q.get('material') or [''])[0],
                        dn_band=(q.get('dn_band') or [''])[0],
                        wip_overdue=(q.get('wip_overdue') or [''])[0],
                        excluded=(q.get('excluded') or ['0'])[0],
                        q=(q.get('q') or [''])[0],
                        daily_plan=(q.get('daily_plan') or [''])[0],
                        col_filters=_pd.canonical_col_filters_str((q.get('col_filters') or [''])[0]),
                        col_facets=col_key,
                    )
                    ck = ('/api/project/col_facets', 'spools', proj, tuple(kw.items()), tok)
                    return self.send_cached_json(ck, lambda: {'ok': True, **pj.query_spools(c, proj, **kw)})

                if p == '/api/project/anomalies':
                    from . import project_demand as _pd
                    cf_raw = _pd.canonical_col_filters_str((q.get('col_filters') or [''])[0])
                    kw = dict(
                        category=(q.get('category') or ['all'])[0],
                        code=(q.get('code') or ['all'])[0],
                        severity=(q.get('severity') or ['all'])[0],
                        status=(q.get('status') or ['active'])[0],
                        team=(q.get('team') or ['all'])[0],
                        q=(q.get('q') or [''])[0],
                        page=(q.get('page') or ['1'])[0],
                        page_size=(q.get('page_size') or ['50'])[0],
                    )
                    ck = ('/api/project/anomalies', proj, tuple(kw.items()), cf_raw, tok)
                    def _build_anom_clamped():
                        if cf_raw:
                            from . import project_demand as _pd
                            res = _pd.query_anomalies_with_col_filters(c, proj, col_filters=cf_raw, **kw)
                            tot = int(res.get('total_filtered') or 0)
                            ps = max(1, int(res.get('page_size') or 50))
                            pg = max(1, int(res.get('page') or 1))
                            max_pg = max(1, (tot + ps - 1) // ps)
                            if pg > max_pg:
                                kw_retry = dict(kw, page=str(max_pg))
                                res = _pd.query_anomalies_with_col_filters(c, proj, col_filters=cf_raw, **kw_retry)
                            return {'ok': True, **res}
                        res = pj.build_anomalies_board(c, proj, **kw)
                        tot = int(res.get('total_filtered') or 0)
                        ps = max(1, int(res.get('page_size') or 50))
                        pg = max(1, int(res.get('page') or 1))
                        max_pg = max(1, (tot + ps - 1) // ps)
                        if pg > max_pg:
                            kw_retry = dict(kw, page=str(max_pg))
                            res = pj.build_anomalies_board(c, proj, **kw_retry)
                        return {'ok': True, **res}
                    return self.send_cached_json(ck, _build_anom_clamped)

                if p == '/api/project/spools':
                    from . import project_demand as _pd
                    kw = dict(
                        mode=(q.get('mode') or ['spool'])[0],
                        page=(q.get('page') or ['1'])[0],
                        page_size=(q.get('page_size') or ['50'])[0],
                        area1=(q.get('area1') or [''])[0],
                        area2=(q.get('area2') or [''])[0],
                        block=(q.get('block') or [''])[0],
                        pallet=(q.get('pallet') or [''])[0],
                        stage=(q.get('stage') or [''])[0],
                        team=(q.get('team') or [''])[0],
                        material=(q.get('material') or [''])[0],
                        dn_band=(q.get('dn_band') or [''])[0],
                        wip_overdue=(q.get('wip_overdue') or [''])[0],
                        excluded=(q.get('excluded') or ['0'])[0],
                        q=(q.get('q') or [''])[0],
                        daily_plan=(q.get('daily_plan') or [''])[0],
                        col_filters=_pd.canonical_col_filters_str((q.get('col_filters') or [''])[0]),
                    )
                    ck = ('/api/project/spools', proj, tuple(kw.items()), tok)
                    def _build_spools_clamped():
                        res = pj.query_spools(c, proj, **kw)
                        tot = int(res.get('total') or 0)
                        ps = max(1, int(res.get('page_size') or 50))
                        pg = max(1, int(res.get('page') or 1))
                        max_pg = max(1, (tot + ps - 1) // ps)
                        if pg > max_pg:
                            kw_retry = dict(kw, page=str(max_pg))
                            res = pj.query_spools(c, proj, **kw_retry)
                        return {'ok': True, **res}
                    return self.send_cached_json(ck, _build_spools_clamped)
            finally:
                c.close()

        return orig_do_get(self)

    def _perf_post_inner(self):
        u = urlparse(self.path)
        p = _norm_req_path(u.path)
        if tvt.handle_post(self, p, app_mod):
            return
        res = orig_post_inner(self)
        st = getattr(self, '_last_status', None)
        if (
            st is not None and 200 <= st < 300
            and (p.startswith('/api/project/') or p.startswith('/api/plan/'))
            and not p.endswith(('/preview_xlsx', '/report_xlsx'))
        ):
            app_mod.bump_data_version()
        return res

    Handler.do_GET = _perf_do_get
    Handler._do_POST_inner = _perf_post_inner
