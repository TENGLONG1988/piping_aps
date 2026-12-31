# -*- coding: utf-8 -*-
"""APS 云端后端服务：实现 spec/cloud-contract.json 的 14 个接口。

本地开发用 SQLite（标准库），部署到带后端的应用时可把 DB 层换成 PostgreSQL，
接口契约与引擎调用不变。RLS 以 SQL 显式定义，见 schema.sql。

启动: python -m server --port 8787
网页 aps_web/index.html 由本服务同源托管，/api 与前端同域，无需跨域配置。
"""
import os, re, sys, json, io, copy, gzip, sqlite3, hashlib, time, shutil, argparse, traceback, mimetypes, threading, zipfile, signal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote
from email.parser import BytesParser
from email.policy import default as email_policy

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, 'aps_web')
# 数据目录默认放仓库外：部署会把整个项目目录重新上传替换（仅排除 node_modules/.git 等），
# 数据若放在项目目录内，重部署时会被上传副本覆盖（2026-12-11 异常明细丢失的根因）。
# 代码与数据生命周期解耦——部署只同步代码，数据留在沙箱/本机的固定数据目录。
# 用 APS_DATA_DIR 环境变量可显式指定（如多实例隔离或回归测试时指向临时目录）。
DATA_DIR = os.environ.get('APS_DATA_DIR') or os.path.join(
    os.path.expanduser('~'), '.aps_workbench_data')
STORAGE = DATA_DIR
DB_PATH = os.path.join(STORAGE, 'aps.db')
sys.path.insert(0, ROOT)

from engine import column_prep, din_calc, aps_schedule, worker_sheet, remnant_nesting, load_spec, xls_compat
from engine import __main__ as engine_main
from server import exc
from server import auth
from server import plan
from server import todo
from server import integrations
from server import home

CONTRACT = json.load(io.open(os.path.join(ROOT, 'spec', 'cloud-contract.json'), encoding='utf-8'))
STAGES = [s['id'] for s in json.load(io.open(os.path.join(ROOT, 'spec', 'pipeline.json'), encoding='utf-8'))['stages']]

# CSRF 同源校验的可选补充白名单。默认为空——不要把部署域名写死：
# 域名会变（曾因写死旧域名，平台换域名后全站 POST 一律 403）。
# 正常路径不靠它：前端统一给写请求注入 X-APS-Client 自定义头，
# 跨站网页带该头必然触发 CORS 预检，而本服务不返回任何 CORS 允许头，请求发不出去。
PUBLIC_HOSTS = {h.strip().lower() for h in
                (os.environ.get('APS_PUBLIC_HOSTS') or '').split(',')
                if h.strip()}

# 写接口 → 权限类目 (server/auth.py PERMS 单一来源; 未列出的写接口如 report_xlsx 不设闸)
MAX_JSON_BYTES = 8 * 1024 * 1024
MAX_UPLOAD_BYTES = 32 * 1024 * 1024
_BATCH_RE = re.compile(r'^[A-Za-z0-9._\-\u4e00-\u9fff]{1,64}$')


class _PayloadTooLarge(ValueError):
    pass


def _safe_batch(raw):
    b = (raw or '').strip() or 'F502-J001'
    if '..' in b or '/' in b or '\\' in b or not _BATCH_RE.fullmatch(b):
        raise ValueError('非法批次号')
    return b


def _safe_int_ids(raw, limit=1000):
    if not isinstance(raw, list) or not raw:
        raise ValueError('请至少选择一条记录')
    if len(raw) > limit:
        raise ValueError('单次最多处理 %d 条记录，当前共 %d 条，请缩小筛选范围后分批操作' % (limit, len(raw)))
    out = []
    for x in raw:
        if isinstance(x, bool) or not isinstance(x, (int, str)) or not str(x).isdigit():
            raise ValueError('记录 ID 必须是整数')
        out.append(int(x))
    return out


EXC_WRITE_PERM = {
    '/api/exc/create': 'add',
    '/api/exc/import': 'import',
    '/api/exc/update': 'edit',
    '/api/exc/close': 'close',
    '/api/exc/delete': 'delete',
    '/api/exc/revert': 'revert',
    '/api/exc/rules': 'rules',
    '/api/exc/report_xlsx': 'import',
}

# 下料作业写接口 → 权限类目 (server/auth.py PERMS 单一来源)
CUT_WRITE_PERM = {
    '/api/import': 'cut_import',
    '/api/run': 'cut_run',
    '/api/run-all': 'cut_run',
    '/api/reports': 'cut_report',
    '/api/remnants': 'cut_report',
    '/api/params': 'cut_params',
    '/api/batches': 'cut_params',
    '/api/batches/archive': 'cut_params',
    '/api/reschedule': 'cut_run',
    '/api/nesting/optimize': 'cut_run',
}

# 计划管理写接口 → 权限类目
PLAN_WRITE_PERM = {
    '/api/plan/create': 'plan_edit',
    '/api/plan/update': 'plan_edit',
    '/api/plan/complete': 'plan_edit',
    '/api/plan/import': 'plan_edit',
    '/api/plan/report_xlsx': 'plan_edit',
    '/api/plan/weekly_audit/run': 'plan_edit',
    '/api/plan/delete': 'plan_delete',
    '/api/plan/weekly_delete': 'plan_delete',
}

# 概览卡片布局：允许的卡片 id 与尺寸档（安全校验白名单，防注入任意数据）
LAYOUT_CARDS = ('kpi', 'solver', 'trend', 'front', 'todo', 'cat1', 'cat2', 'descr')
LAYOUT_SIZES = ('full', 'half', 'third')
LAYOUT_HEIGHTS = ('short', 'normal', 'tall')


def norm_layout(v):
    """校验并规范化布局配置：返回规范 dict 或抛 ValueError。
    order 必须是 LAYOUT_CARDS 的一个排列(可少于全集=隐藏卡片);
    sizes 值属于 LAYOUT_SIZES；heights 值属于 LAYOUT_HEIGHTS（可选，缺省 normal）。
    同行卡片高度由前端 grid stretch 自动对齐，这里只存每卡的档位。"""
    if not isinstance(v, dict):
        raise ValueError('布局格式无效')
    order = v.get('order')
    sizes = v.get('sizes')
    if not isinstance(order, list) or not isinstance(sizes, dict):
        raise ValueError('布局缺少 order/sizes')
    if any(x not in LAYOUT_CARDS for x in order) or len(set(order)) != len(order):
        raise ValueError('布局含未知或重复卡片')
    for k, s in sizes.items():
        if k not in LAYOUT_CARDS or s not in LAYOUT_SIZES:
            raise ValueError('布局含未知卡片或尺寸档')
    heights = v.get('heights') or {}
    if not isinstance(heights, dict):
        raise ValueError('布局高度格式无效')
    for k, h in heights.items():
        if k not in LAYOUT_CARDS or h not in LAYOUT_HEIGHTS:
            raise ValueError('布局含未知卡片或高度档')
    return {'order': order, 'sizes': {k: sizes[k] for k in sizes},
            'heights': {k: heights[k] for k in heights}}


# 电视大屏车间花名册：默认仅含车间结构（不含硬编码真实姓名），由管理员在「权限管理」维护或通过 APS_TV_WORKSHOPS_JSON 引导
_DEFAULT_TV_WORKSHOPS = (
    {'id': 'carbon', 'name': '碳钢管车间', 'short': '碳钢管', 'supervisor': '', 'engineers': []},
    {'id': 'nonferrous', 'name': '有色金属管车间', 'short': '有色金属管', 'supervisor': '', 'engineers': []},
)
_TV_WS_ID_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{0,31}$')


def norm_tv_workshops(raw):
    """校验并规范化电视大屏车间花名册配置。"""
    if not isinstance(raw, list):
        raise ValueError('车间花名册必须是数组')
    if len(raw) > 20:
        raise ValueError('最多配置 20 个车间')
    seen_ids = set()
    out = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError('车间条目格式无效')
        wid = str(item.get('id') or '').strip().lower()
        if not wid or wid == 'all' or not _TV_WS_ID_RE.match(wid):
            raise ValueError('车间标识仅支持小写字母/数字/下划线/短横线，且不能为 all：' + wid)
        if wid in seen_ids:
            raise ValueError('车间标识重复：' + wid)
        seen_ids.add(wid)
        name = str(item.get('name') or '').strip()
        if not name or len(name) > 40:
            raise ValueError('车间名称必填且不超过 40 字（' + wid + '）')
        short = str(item.get('short') or '').strip()
        if not short:
            short = name[:-2] if name.endswith('车间') and len(name) > 2 else name
        short = short[:16]
        sup = str(item.get('supervisor') or '').strip()
        if len(sup) > 20 or any(ch in sup for ch in '\t\r\n'):
            raise ValueError('主管姓名格式无效（' + wid + '）')
        raw_engs = item.get('engineers')
        if isinstance(raw_engs, str):
            eng_tokens = re.split(r'[，,、;；\n]+', raw_engs)
        elif isinstance(raw_engs, list):
            eng_tokens = [str(x or '') for x in raw_engs]
        else:
            eng_tokens = []
        engs = []
        seen_e = set()
        for tok in eng_tokens:
            n = tok.strip()
            if not n or n == sup or n in seen_e:
                continue
            if len(n) > 20 or any(ch in n for ch in '\t\r\n'):
                raise ValueError('工程师姓名格式无效：' + n)
            seen_e.add(n)
            engs.append(n)
        if len(engs) > 50:
            raise ValueError('单个车间最多配置 50 位工程师（' + wid + '）')
        # 可选：工程师负责工序（跨项目固定一段工序，如「领料～组对」「焊前～焊后」「试压～交接」）
        raw_stages = item.get('engineer_stages')
        eng_stages = {}
        if isinstance(raw_stages, dict):
            valid_people = set(engs) | ({sup} if sup else set())
            for k, v in raw_stages.items():
                kn = str(k or '').strip()
                vn = str(v or '').strip()
                if not kn or not vn:
                    continue
                if kn in valid_people and len(vn) <= 30 and not any(ch in vn for ch in '\t\r\n'):
                    eng_stages[kn] = vn
        # 可选：项目 × 工程师 → 班长（定位键：(project_no, engineer)，后写覆盖前写）
        raw_foremen = item.get('foremen')
        fm_map = {}
        fm_order = []
        if isinstance(raw_foremen, list):
            for fm in raw_foremen:
                if not isinstance(fm, dict):
                    continue
                pno = str(fm.get('project_no') or '').strip()
                eng = str(fm.get('engineer') or '').strip()
                fname = str(fm.get('foreman') or '').strip()
                if not pno or not eng or not fname:
                    continue
                if len(pno) > 40 or len(eng) > 20 or len(fname) > 20:
                    raise ValueError('班长配置字段过长（' + wid + '）')
                if any(ch in (pno + eng + fname) for ch in '\t\r\n'):
                    raise ValueError('班长配置字段含非法换行符（' + wid + '）')
                key = (pno, eng)
                if key not in fm_map:
                    fm_order.append(key)
                fm_map[key] = {'project_no': pno, 'engineer': eng, 'foreman': fname}
            if len(fm_order) > 500:
                raise ValueError('单个车间最多配置 500 条项目班长映射（' + wid + '）')
        foremen = [fm_map[k] for k in fm_order]
        out.append({
            'id': wid,
            'name': name,
            'short': short,
            'supervisor': sup,
            'engineers': engs,
            'engineer_stages': eng_stages,
            'foremen': foremen,
        })
    return out


def load_tv_workshops(c):
    """读取电视大屏车间花名册：优先 SQLite app_layout，其次环境变量 APS_TV_WORKSHOPS_JSON，最后空花名册默认结构。"""
    r = c.execute('SELECT v,updated_at,updated_by FROM app_layout WHERE k=?', ('tv_workshops',)).fetchone()
    if r:
        try:
            ws = norm_tv_workshops(json.loads(r['v']))
            return ws, r['updated_at'], r['updated_by']
        except (ValueError, TypeError):
            pass
    env_raw = (os.environ.get('APS_TV_WORKSHOPS_JSON') or '').strip()
    if env_raw:
        try:
            ws = norm_tv_workshops(json.loads(env_raw))
            return ws, None, 'env'
        except (ValueError, TypeError):
            pass
    return [dict(x, engineers=list(x['engineers'])) for x in _DEFAULT_TV_WORKSHOPS], None, None


def _migrate_tv_workshops_name(c, old, new):
    """用户改名时同步迁移 tv_workshops 中的主管/工程师姓名（不提交，由调用方统一 commit）。"""
    if not old or not new or old == new:
        return 0
    r = c.execute('SELECT v,updated_by FROM app_layout WHERE k=?', ('tv_workshops',)).fetchone()
    if not r:
        return 0
    try:
        ws = norm_tv_workshops(json.loads(r['v']))
    except (ValueError, TypeError):
        return 0
    changed = 0
    for item in ws:
        if item['supervisor'] == old:
            item['supervisor'] = new
            changed += 1
        new_engs = []
        seen = set()
        for e in item['engineers']:
            e2 = new if e == old else e
            if e != e2:
                changed += 1
            if e2 and e2 != item['supervisor'] and e2 not in seen:
                seen.add(e2)
                new_engs.append(e2)
        item['engineers'] = new_engs
        old_stages = item.get('engineer_stages') or {}
        if isinstance(old_stages, dict) and old in old_stages:
            new_stages = {}
            for k, v in old_stages.items():
                nk = new if k == old else k
                new_stages[nk] = v
            item['engineer_stages'] = new_stages
            changed += 1
        old_fm = item.get('foremen') or []
        if isinstance(old_fm, list):
            for fm in old_fm:
                if fm.get('engineer') == old:
                    fm['engineer'] = new
                    changed += 1
    if changed:
        c.execute('UPDATE app_layout SET v=?,updated_at=? WHERE k=?',
                  (json.dumps(ws, ensure_ascii=False), now(), 'tv_workshops'))
    return changed


_DB_LOCAL = threading.local()
_CACHE_LOCK = threading.Lock()
_DATA_VER = 0
_API_CACHE = {}
_API_CACHE_MAX = 256
_STATIC_CACHE = {}
_STATIC_CACHE_LOCK = threading.Lock()
_COMPRESSIBLE_TYPES = (
    'text/', 'application/javascript', 'application/json',
    'image/svg+xml', 'application/xml',
)


def bump_data_version():
    """原子递增数据版本号并清空只读 API 内存缓存（写操作后立即可见）。"""
    global _DATA_VER
    with _CACHE_LOCK:
        _DATA_VER += 1
        _API_CACHE.clear()
    return _DATA_VER


class _PooledConn:
    """线程局部复用的 SQLite 连接代理：close() 归还连接而不销毁句柄，消除每请求建连与 PRAGMA 开销。"""
    __slots__ = ('_conn', '_path', '_ino')

    def __init__(self, conn, path, ino):
        self._conn = conn
        self._path = path
        self._ino = ino

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def close(self):
        try:
            if self._conn.in_transaction:
                self._conn.rollback()
        except Exception:
            pass

    def real_close(self):
        try:
            self._conn.close()
        except Exception:
            pass


def _open_raw_db():
    os.makedirs(STORAGE, exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA journal_mode=WAL')
    c.execute('PRAGMA synchronous=NORMAL')
    c.execute('PRAGMA temp_store=MEMORY')
    c.execute('PRAGMA busy_timeout=30000')
    c.execute('PRAGMA cache_size=-32000')
    c.execute('PRAGMA mmap_size=268435456')
    return c


def db():
    cur = getattr(_DB_LOCAL, 'pooled', None)
    try:
        st_ino = os.stat(DB_PATH).st_ino if os.path.exists(DB_PATH) else None
    except OSError:
        st_ino = None
    if cur is not None:
        if cur._path == DB_PATH and st_ino is not None and cur._ino == st_ino:
            try:
                if cur._conn.in_transaction:
                    cur._conn.rollback()
                return cur
            except Exception:
                pass
        cur.real_close()
        _DB_LOCAL.pooled = None
    raw = _open_raw_db()
    try:
        st_ino = os.stat(DB_PATH).st_ino
    except OSError:
        st_ino = None
    pooled = _PooledConn(raw, DB_PATH, st_ino)
    _DB_LOCAL.pooled = pooled
    return pooled


def _db_cache_token(c):
    try:
        st = os.stat(DB_PATH)
        db_sig = (st.st_ino, st.st_mtime_ns, st.st_size)
    except OSError:
        db_sig = None
    try:
        wst = os.stat(DB_PATH + '-wal')
        wal_sig = (wst.st_ino, wst.st_mtime_ns, wst.st_size)
    except OSError:
        wal_sig = None
    return (DB_PATH, db_sig, wal_sig, _DATA_VER, time.strftime('%Y-%m-%d'))


def init_db():
    c = db()
    c.executescript('''
CREATE TABLE IF NOT EXISTS batches(
 id TEXT PRIMARY KEY, name TEXT, workshop TEXT, status TEXT,
 creator TEXT, created_at TEXT, spec_version TEXT);
CREATE TABLE IF NOT EXISTS detail_rows(
 id INTEGER PRIMARY KEY AUTOINCREMENT, batch TEXT, device TEXT, raw_no TEXT,
 cut_no INTEGER, drawing TEXT, seg_len REAL, endpoint TEXT, orient TEXT,
 plan_start TEXT, plan_end TEXT);
CREATE TABLE IF NOT EXISTS reports(
 id INTEGER PRIMARY KEY AUTOINCREMENT, batch TEXT, rkey TEXT,
 actual_start TEXT, actual_end TEXT, sign TEXT, exception TEXT,
 operator TEXT, created_at TEXT, UNIQUE(batch, rkey));
CREATE TABLE IF NOT EXISTS remnants(
 id INTEGER PRIMARY KEY AUTOINCREMENT, batch TEXT, rkey TEXT,
 remnant_len REAL, remnant_no TEXT, operator TEXT, created_at TEXT,
 UNIQUE(batch, rkey));
CREATE TABLE IF NOT EXISTS params(
 batch TEXT, workshop TEXT, pkey TEXT, pvalue TEXT,
 operator TEXT, updated_at TEXT, UNIQUE(workshop, pkey));
CREATE TABLE IF NOT EXISTS imports(
 id INTEGER PRIMARY KEY AUTOINCREMENT, batch TEXT, source TEXT,
 filename TEXT, size INTEGER, path TEXT, operator TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS events(
 id INTEGER PRIMARY KEY AUTOINCREMENT, batch TEXT, type TEXT,
 summary TEXT, operator TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS stage_runs(
 id INTEGER PRIMARY KEY AUTOINCREMENT, batch TEXT, stage TEXT, engine TEXT,
 input_sha TEXT, spec_version TEXT, params_snapshot TEXT, seed TEXT,
 generations INTEGER, stop_cond TEXT, result TEXT, status TEXT,
 duration_ms INTEGER, created_at TEXT);
CREATE TABLE IF NOT EXISTS app_layout(
 k TEXT PRIMARY KEY, v TEXT NOT NULL, updated_at TEXT, updated_by TEXT);
''')
    dr_cols = [r[1] for r in c.execute('PRAGMA table_info(detail_rows)')]
    for col_name, col_type in (
        ('material', 'TEXT'), ('d', 'REAL'), ('mother_len', 'REAL'),
        ('left_end', 'TEXT'), ('right_end', 'TEXT'), ('remain_len', 'REAL'),
    ):
        if col_name not in dr_cols:
            c.execute('ALTER TABLE detail_rows ADD COLUMN %s %s' % (col_name, col_type))
    if not c.execute('SELECT 1 FROM batches LIMIT 1').fetchone():
        c.execute('INSERT INTO batches VALUES(?,?,?,?,?,?,?)',
                  ('F502-J001', 'F502 / J001', 'ws_carbon', 'active', '系统', now(), '1.0.0'))
    exc.init_exc_db(c)
    plan.init_plan_db(c)
    auth.init_auth_db(c)
    exc.migrate_legacy(c, os.path.join(ROOT, 'APS异常看板', 'data', 'exceptions.db'))
    c.executescript('''
CREATE INDEX IF NOT EXISTS idx_detail_rows_batch_dev ON detail_rows(batch, device, raw_no, cut_no);
CREATE INDEX IF NOT EXISTS idx_reports_batch ON reports(batch);
CREATE INDEX IF NOT EXISTS idx_remnants_batch ON remnants(batch);
CREATE INDEX IF NOT EXISTS idx_events_batch_id ON events(batch, id);
CREATE INDEX IF NOT EXISTS idx_stage_runs_batch_id ON stage_runs(batch, id);
CREATE INDEX IF NOT EXISTS idx_exceptions_solver_status ON exceptions(solver, status);
CREATE INDEX IF NOT EXISTS idx_exceptions_status_due ON exceptions(status, due_date);
CREATE INDEX IF NOT EXISTS idx_exceptions_pipe ON exceptions(pipe_no);
CREATE INDEX IF NOT EXISTS idx_plan_items_sup_date ON plan_items(supervisor, plan_date);
CREATE INDEX IF NOT EXISTS idx_plan_items_date_act ON plan_items(plan_date, actual_date);
CREATE INDEX IF NOT EXISTS idx_plan_items_pipe ON plan_items(pipe_no);
CREATE INDEX IF NOT EXISTS idx_weekly_plan_week ON weekly_plan_items(week_start, week_end);
CREATE INDEX IF NOT EXISTS idx_weekly_plan_prio ON weekly_plan_items(priority, week_start, week_end);
CREATE INDEX IF NOT EXISTS idx_weekly_plan_owner ON weekly_plan_items(owner, week_start, week_end);
CREATE INDEX IF NOT EXISTS idx_weekly_plan_pipe ON weekly_plan_items(pipe_no);
''')
    c.commit()
    c.close()
    bump_data_version()


def now():
    return time.strftime('%Y-%m-%d %H:%M:%S')


def sha(b):
    return hashlib.sha256(b).hexdigest()


def rows_of(c, sql, args=()):
    return [dict(x) for x in c.execute(sql, args).fetchall()]


def log_event(c, batch, typ, text, who='当前登录用户'):
    c.execute('INSERT INTO events(batch,type,summary,operator,created_at) VALUES(?,?,?,?,?)',
              (batch or '', typ, text, who, now()))


def seed_rows():
    """从 seed.js 载入默认示例 F502 派工明细，仅用于默认示例批次尚未落库时的回退。"""
    s = io.open(os.path.join(WEB, 'seed.js'), encoding='utf-8').read()
    d = json.loads(s[s.find('=') + 1:].strip().rstrip(';'))
    return d['派工明细']


_BATCH_LOCKS_GUARD = threading.Lock()
_BATCH_LOCKS = {}


def _batch_lock(batch):
    with _BATCH_LOCKS_GUARD:
        lk = _BATCH_LOCKS.get(batch)
        if lk is None:
            lk = threading.Lock()
            _BATCH_LOCKS[batch] = lk
        return lk


def _maybe_convert_xls(fp, work, is_tray):
    if not fp.lower().endswith('.xls'):
        return fp, None
    label = '托盘需求计划' if is_tray else '套料清单'
    out_dir = work or os.path.dirname(fp)
    base = os.path.splitext(os.path.basename(fp))[0]
    dst = os.path.join(out_dir, '_converted_%s.xlsx' % base)
    try:
        return xls_compat.convert_xls_to_xlsx(fp, dst), None
    except Exception as e:
        return None, '旧版 .xls 文件（%s）转换失败：%s' % (label, e)


def _resolve_import_file(c, batch, imp, kind, work=None):
    """按批次解析最新上传的套料清单(nesting)或托盘需求计划(tray)。

    返回 (path, error_msg)：
    - 优先按 SQLite imports 表中本批次最新上传记录匹配 source / 文件名；
    - 其次按 mtime 降序扫描 imports/<batch>/ 目录；
    - 若最新上传文件为旧版 .xls，自动通过 xlrd 转为 .xlsx 副本（损坏或不可读时返回 400）；
    - 若本批次未上传过该类文件：仅默认示例批次 F502-J001 允许回退根目录示例文件，
      其他新批次返回明确错误提示，避免静默混用 F502 样本数据。
    """
    is_tray = (kind == 'tray')
    tray_sources = {'tray', 'tray_demand', 'demand', '托盘需求计划'}
    nesting_sources = {'nesting', 'cutting', '套料清单', '切割计划'}

    def _matches(fn, src_tag=''):
        low = (fn or '').lower()
        if not (low.endswith('.xlsx') or low.endswith('.xls')):
            return False
        tag = (src_tag or '').strip().lower()
        if is_tray:
            return (tag in tray_sources) or ('托盘' in fn)
        return (tag in nesting_sources) or ('托盘' not in fn)

    # 1) 查本批次 imports 表最新记录
    imp_rows = c.execute(
        'SELECT source, filename, path FROM imports WHERE batch=? ORDER BY id DESC',
        (batch,),
    ).fetchall()
    for r in imp_rows:
        fp = r['path'] or os.path.join(imp, r['filename'] or '')
        fn = r['filename'] or os.path.basename(fp)
        if _matches(fn, r['source']) and os.path.isfile(fp):
            return _maybe_convert_xls(fp, work, is_tray)

    # 2) 扫描 imports/<batch>/ 目录（按 mtime 降序）
    if os.path.isdir(imp):
        cands = [os.path.join(imp, fn) for fn in os.listdir(imp) if _matches(fn)]
        cands.sort(key=lambda fp: (os.path.getmtime(fp), os.path.basename(fp)), reverse=True)
        if cands:
            return _maybe_convert_xls(cands[0], work, is_tray)

    # 3) 仅默认示例批次允许回退根目录 F502 样本
    if batch == 'F502-J001':
        default_name = 'F502托盘需求计划.xlsx' if is_tray else 'F502套料清单J001_列已准备.xlsx'
        fp = os.path.join(ROOT, default_name)
        if os.path.isfile(fp):
            return fp, None
    label = '托盘需求计划' if is_tray else '套料清单'
    return None, '批次「%s」尚未上传可用的%s文件（支持 .xlsx / .xls），请先在「导入」页上传' % (batch, label)


def _apply_workshop_params(c, batch, rules, ws_spec):
    """读取本批次所属车间在 SQLite params 表中保存的参数，覆盖 rules 与 ws_spec 副本并返回快照。"""
    row = c.execute('SELECT workshop FROM batches WHERE id=?', (batch,)).fetchone()
    ws_id = (row['workshop'] if row and row['workshop'] else 'ws_carbon')
    rows = c.execute('SELECT pkey, pvalue FROM params WHERE workshop=?', (ws_id,)).fetchall()
    saved = {}
    for r in rows:
        try:
            saved[r['pkey']] = json.loads(r['pvalue'])
        except Exception:
            saved[r['pkey']] = r['pvalue']

    eff_rules = copy.deepcopy(rules)
    eff_ws_spec = copy.deepcopy(ws_spec)
    ws_obj = next((w for w in eff_ws_spec.get('workshops', []) if w.get('id') == ws_id),
                  eff_ws_spec['workshops'][0])

    if not saved:
        return eff_rules, eff_ws_spec, ws_obj, {'workshop': ws_id, 'overrides': {}}

    applied = {}
    cal = eff_rules['aps']['calendar']
    solver = eff_rules['aps']['solver']
    cols = eff_rules['columns']
    parse = eff_rules['parse']

    def _num(v, cast=float):
        try:
            return cast(v)
        except Exception:
            return None

    if 'shift_hours' in saved:
        v = _num(saved['shift_hours'], float)
        if v is not None and v > 0:
            cal['shift_hours'] = v
            applied['shift_hours'] = v
    if 'shift_overtime' in saved:
        v = _num(saved['shift_overtime'], float)
        if v is not None and v >= 0:
            cal['overtime_hours'] = v
            applied['shift_overtime'] = v
    if 'shift_hours' in applied or 'shift_overtime' in applied:
        cal['daily_window_min'] = int(round((float(cal['shift_hours']) + float(cal['overtime_hours'])) * 60))
        applied['daily_window_min'] = cal['daily_window_min']
    if 'crew_total' in saved:
        v = _num(saved['crew_total'], int)
        if v is not None and v >= 1:
            eff_rules['aps']['crew_total'] = v
            applied['crew_total'] = v
    if 'time_granularity' in saved:
        v = _num(saved['time_granularity'], int)
        if v is not None and v >= 1:
            cal['time_granularity_min'] = v
            applied['time_granularity'] = v
    if 'kit_window_h' in saved:
        v = _num(saved['kit_window_h'], float)
        if v is not None and v > 0:
            eff_rules['aps']['kit_window_h'] = v
            applied['kit_window_h'] = v
    if 'schedule_date' in saved and str(saved['schedule_date'] or '').strip():
        eff_rules['aps']['schedule_date'] = str(saved['schedule_date']).strip()[:10]
        applied['schedule_date'] = eff_rules['aps']['schedule_date']
    if 'ga_generations' in saved:
        v = _num(saved['ga_generations'], int)
        if v is not None and v >= 1:
            solver['max_generations'] = v
            applied['ga_generations'] = v
    if 'ga_patience' in saved:
        v = _num(saved['ga_patience'], int)
        if v is not None and v >= 1:
            solver['patience'] = v
            applied['ga_patience'] = v
    if 'ga_population' in saved:
        v = _num(saved['ga_population'], int)
        if v is not None and v >= 4:
            solver['population'] = v
            applied['ga_population'] = v

    for k, target, cast in (
        ('sheet_cutting', cols, str), ('sheet_tray', cols, str),
        ('header_row', cols, int), ('data_row', cols, int),
        ('tray_prefix_len', parse, int), ('spool_separator', parse, str),
        ('spool_segment', parse, int), ('excel_epoch', parse, str),
    ):
        if k in saved and saved[k] not in (None, ''):
            v = _num(saved[k], cast) if cast is int else str(saved[k])
            if v is not None:
                target[k] = v
                applied[k] = v

    # 设备级覆盖：兼容前端 dev_saw|rate 与 API dev_saw.rate 两种键格式
    dev_map = {d.get('id'): d for d in ws_obj.get('devices', []) if d.get('id')}
    _dev_min = {'count': 0, 'dmin': 0.0, 'dmax': 0.0, 'rate': 1, 'crew': 1, 'pref': 1, 'changeover': 0}
    for k, val in saved.items():
        sep_ch = '|' if '|' in k else ('.' if '.' in k else '')
        if sep_ch:
            did, fld = k.split(sep_ch, 1)
            if did in dev_map and fld in dev_map[did].get('vals', {}):
                v = _num(val, float if fld in ('dmin', 'dmax') else int)
                if v is not None and v >= _dev_min.get(fld, 0):
                    dev_map[did]['vals'][fld] = v
                    applied[k] = v

    return eff_rules, eff_ws_spec, ws_obj, {'workshop': ws_id, 'overrides': applied}


def _sync_detail_rows(c, batch, result_path, rules):
    """将 aps_result.json 中的排程结果落库到 detail_rows（按 batch 原子替换）。"""
    data = json.load(io.open(result_path, encoding='utf-8'))
    rows = worker_sheet.build_detail_rows(data, rules)
    c.execute('DELETE FROM detail_rows WHERE batch=?', (batch,))
    c.executemany(
        'INSERT INTO detail_rows(batch,device,raw_no,cut_no,drawing,seg_len,endpoint,orient,'
        'plan_start,plan_end,material,d,mother_len,left_end,right_end,remain_len) '
        'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
        [(batch, r['device'], r['raw_no'], r['cut_no'], r['drawing'], r['seg_len'],
          r['endpoint'], r['orient'], r['plan_start'], r['plan_end'],
          r.get('material', ''), r.get('d', 0), r.get('mother_len', 0),
          r.get('left_end', ''), r.get('right_end', ''), r.get('remain_len', 0))
         for r in rows],
    )
    return data, len(rows)


def _completed_raws_of_batch(c, batch):
    """返回该批次所有刀次均已报工的母料编号集合（用于班中滚动重排冻结已完成母料）。"""
    drows = rows_of(c, 'SELECT device, raw_no, cut_no FROM detail_rows WHERE batch=?', (batch,))
    if not drows:
        return []
    rep_keys = set(
        r['rkey'] for r in rows_of(c, 'SELECT rkey FROM reports WHERE batch=?', (batch,))
        if r.get('rkey')
    )
    if not rep_keys:
        return []
    by_raw = {}
    for r in drows:
        k = '%s|%s|%s' % (r['device'], r['raw_no'], r['cut_no'])
        by_raw.setdefault(r['raw_no'], []).append(k)
    return sorted(raw_no for raw_no, keys in by_raw.items() if keys and all(k in rep_keys for k in keys))


_CONSTRAINT_DESC = [
    ('C0', '切割次数下限与最小端面配对'),
    ('C1', '母料单机整根加工不拆分'),
    ('C2', '设备管径能力匹配'),
    ('C3', '同管线/工序逻辑约束'),
    ('C4', '同台设备作业时段不重叠'),
    ('C5', '托盘齐套与时间窗口约束'),
    ('C6', '作业窗口与加班上限约束'),
    ('C7', '班组定员人数峰值约束'),
    ('C8', '单根母料工时与产能核算口径'),
]


def _build_dashboard_view(batch, rules):
    """从批次实时 aps_result.json 构建前端看板所需的汇总/设备负荷/托盘齐套/约束校验视图。"""
    rp = os.path.join(STORAGE, 'work', batch, 'aps_result.json')
    if not os.path.isfile(rp):
        return None
    try:
        data = json.load(io.open(rp, encoding='utf-8'))
    except Exception:
        return None
    raws = data.get('raws') or []
    raw_map = {r['no']: r for r in raws}
    assigns = data.get('assigns') or []
    daily_win = int(rules.get('aps', {}).get('calendar', {}).get('daily_window_min', 660))
    seg_cnt = sum(len(r.get('rows') or []) for r in raws)
    summary = {
        '原料数': len(raws),
        '下料段实例数': seg_cnt,
        '总切割次数': int(data.get('total_cuts') or 0),
        '总计算DIN': round(float(data.get('total_calc_din') or 0), 2),
        '总P预估DIN': round(float(data.get('total_p_estimated_din') or 0), 2),
        '计算DIN与P合计差异': round(float(data.get('diff') or 0), 2),
        '总加权逾期分钟': round(float(data.get('weighted_late') or 0), 1),
        '加权逾期托盘数': int(data.get('weighted_late_trays') or 0),
        '人员峰值': int(data.get('crew_peak') or 0),
        '总加班分钟': round(float(data.get('overtime_total_min') or 0), 1),
        '最大完工时间': str(data.get('max_finish') or ''),
        '排程天数': int(data.get('days_used') or 1),
        '已冻结母料数': int(data.get('frozen_count') or 0),
    }
    by_mach = {}
    for a in assigns:
        m = a.get('machine') or a.get('device') or ''
        st = float(a.get('start') or 0)
        ed = float(a.get('end') or 0)
        dur = float(a.get('dur') or max(0.0, ed - st))
        rec = by_mach.setdefault(m, {'dur': 0.0, 'raws': 0, 'din': 0.0, 'chg': 0, 'min_s': st, 'max_e': ed})
        rec['dur'] += dur
        rec['raws'] += 1
        rec['min_s'] = min(rec['min_s'], st)
        rec['max_e'] = max(rec['max_e'], ed)
        if a.get('changeover'):
            rec['chg'] += 1
        r_obj = raw_map.get(a.get('raw'))
        if r_obj:
            loads = r_obj.get('loads') or []
            for idx, z in enumerate(r_obj.get('rows') or []):
                ld = loads[idx] if idx < len(loads) else 0
                rec['din'] += float(z.get('d') or 0) * float(ld)
    dev_load = []
    for m, rec in sorted(by_mach.items()):
        avail = max(1, daily_win * max(1, summary['排程天数']))
        dev_load.append({
            '设备': m,
            '计划工时(分钟)': round(rec['dur'], 1),
            '可用工时(分钟/日)': daily_win,
            '利用率': round(rec['dur'] / avail, 4),
            '原料数': rec['raws'],
            '计算DIN合计': round(rec['din'], 2),
            '换模次数': rec['chg'],
            '并行时段': '%s ~ %s' % (
                aps_schedule.hhmm(rec['min_s'], daily_win),
                aps_schedule.hhmm(rec['max_e'], daily_win),
            ),
        })
    tray_details = data.get('tray_details')
    tray_rows = []
    if isinstance(tray_details, list) and tray_details:
        for td in tray_details:
            tray_rows.append({
                '托盘号': td.get('tray', ''),
                '权重': int(td.get('weight', 1)),
                '需求时间': td.get('due_date') or '-',
                '齐套时间': td.get('kit_time') or '-',
                '延误小时': round(float(td.get('late_hours') or 0), 2),
                '加权逾期分钟': round(float(td.get('weighted_late_min') or 0), 1),
                '是否超齐套窗': '是' if td.get('over_kit_window') else '否',
            })
    else:
        tray_kit = data.get('tray_kit') or {}
        tray_w = data.get('tray_weights') or {}
        for t, kit_time in sorted(tray_kit.items(), key=lambda kv: (-int(tray_w.get(kv[0], 0)), kv[0])):
            tray_rows.append({
                '托盘号': t,
                '权重': int(tray_w.get(t, 1)),
                '需求时间': '-',
                '齐套时间': kit_time,
                '延误小时': 0,
                '加权逾期分钟': 0,
                '是否超齐套窗': '否',
            })
    fails = data.get('constraint_fails') or {}
    fail_map = {}
    if isinstance(fails, dict):
        for k, v in fails.items():
            fail_map[str(k)] = [str(x) for x in (v if isinstance(v, list) else [v])]
    else:
        for f in fails:
            s = str(f)
            code = s.split(':', 1)[0].split(' ', 1)[0].strip()
            fail_map.setdefault(code, []).append(s)
    constraints = []
    for code, desc in _CONSTRAINT_DESC:
        hit = fail_map.get(code)
        constraints.append({
            '约束': code,
            '结果': '失败' if hit else '通过',
            '内容': desc,
            '失败位置/说明': '；'.join(hit) if hit else '无',
        })
    sep = rules.get('parse', {}).get('spool_separator', '-')
    sp_seg = int(rules.get('parse', {}).get('spool_segment', 2))
    raw_sched = []
    for a in sorted(assigns, key=lambda x: (float(x.get('start') or 0), str(x.get('raw') or ''))):
        rno = a.get('raw') or ''
        r_obj = raw_map.get(rno) or {}
        r_rows = r_obj.get('rows') or []
        order = r_obj.get('order') or list(range(len(r_rows)))
        loads = r_obj.get('loads') or []
        calc_din = 0.0
        for idx, z in enumerate(r_rows):
            ld = loads[idx] if idx < len(loads) else 0
            calc_din += float(z.get('d') or 0) * float(ld)
        trays = list(dict.fromkeys(str(z.get('tray') or '') for z in r_rows if z.get('tray')))
        spools = list(dict.fromkeys(
            sep.join(str(z.get('g') or '').split(sep)[:sp_seg]) for z in r_rows if z.get('g')
        ))
        seq_drawings = [str(r_rows[i].get('g') or '') for i in order if 0 <= i < len(r_rows)]
        raw_sched.append({
            '原料编号': rno,
            '设备': a.get('machine') or a.get('device') or '',
            '托盘号': trays[0] if trays else '',
            'd': r_obj.get('d', ''),
            '总切割次数': int(r_obj.get('cuts') or len(r_rows)),
            '总计算DIN': round(calc_din, 2),
            '开始': aps_schedule.hhmm(float(a.get('start') or 0), daily_win),
            '结束': aps_schedule.hhmm(float(a.get('end') or 0), daily_win),
            '优化后段序': ' → '.join(seq_drawings[:12]) + (' …' if len(seq_drawings) > 12 else ''),
            '成品管段号': '、'.join(spools),
        })
    return {
        'has_schedule': True,
        '汇总': summary,
        '设备负荷': dev_load,
        '托盘齐套': tray_rows,
        '约束校验': constraints,
        '原料级排程': raw_sched,
        'frozen_raws': data.get('frozen_raws') or [],
        'frozen_count': int(data.get('frozen_count') or 0),
    }


_LOG_LOCK = threading.Lock()
_ACCESS_LOG_MAX_BYTES = 10 * 1024 * 1024


def _write_access_log(entry):
    target = os.environ.get('APS_ACCESS_LOG')
    if target == 'off':
        return
    line = json.dumps(entry, ensure_ascii=False) + '\n'
    if target == 'stdout':
        with _LOG_LOCK:
            sys.stdout.write(line)
            sys.stdout.flush()
        return
    log_path = target or os.path.join(STORAGE, 'logs', 'access.log')
    with _LOG_LOCK:
        try:
            os.makedirs(os.path.dirname(log_path) or '.', exist_ok=True)
            if os.path.isfile(log_path) and os.path.getsize(log_path) >= _ACCESS_LOG_MAX_BYTES:
                for i in (2, 1):
                    src_f = '%s.%d' % (log_path, i)
                    dst_f = '%s.%d' % (log_path, i + 1)
                    if os.path.isfile(src_f):
                        os.replace(src_f, dst_f)
                os.replace(log_path, log_path + '.1')
            with io.open(log_path, 'a', encoding='utf-8') as f:
                f.write(line)
        except Exception:
            pass


def _paginate_rows(rows, q):
    """可选服务端分页：未传 page/limit 时全量返回（兼容旧前端），传入时按页切片。"""
    total = len(rows)
    raw_page = (q.get('page') or [''])[0].strip()
    raw_limit = (q.get('limit') or [''])[0].strip()
    if not raw_page and not raw_limit:
        return {'ok': True, 'rows': rows, 'total': total}
    try:
        page = max(1, int(raw_page or '1'))
        limit = max(1, min(1000, int(raw_limit or '100')))
    except ValueError:
        raise ValueError('分页参数 page/limit 必须是正整数')
    pages = max(1, (total + limit - 1) // limit)
    start = (page - 1) * limit
    return {
        'ok': True,
        'rows': rows[start:start + limit],
        'total': total,
        'page': page,
        'limit': limit,
        'pages': pages,
    }


class Handler(BaseHTTPRequestHandler):
    server_version = 'APSCloud/1.0'
    protocol_version = 'HTTP/1.1'
    disable_nagle_algorithm = True

    def handle_one_request(self):
        self._req_t0 = time.time()
        return super().handle_one_request()

    def log_request(self, code='-', size='-'):
        dur_ms = int((time.time() - getattr(self, '_req_t0', time.time())) * 1000)
        try:
            status = int(code)
        except Exception:
            status = str(code)
        _write_access_log({
            'ts': now(),
            'ip': self.client_address[0] if self.client_address else '',
            'method': getattr(self, 'command', ''),
            'path': getattr(self, 'path', ''),
            'status': status,
            'ms': dur_ms,
        })

    def log_message(self, *a):
        pass

    def _sec_headers(self):
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'same-origin')

    def _same_origin_ok(self):
        """CSRF 校验：证明写请求来自本应用的前端，而不是别站页面。

        不依赖部署域名——域名会变，Host 又会被平台网关改写（实测 127.0.0.1），
        任何「Origin 必须等于某个固定域名」的写法都会在换域名时全站失效。
        判定顺序：
          1) 无 Origin：非浏览器（curl/服务间调用）→ 放行；
          2) 带 X-APS-Client（前端 fetch 统一注入）→ 放行。跨站网页带自定义头
             必然触发 CORS 预检，本服务不返回任何 CORS 允许头，预检失败请求发不出去；
          3) Origin 主机名 ∈ 可选白名单 ∪ Host ∪ 反代头 → 放行（纵深兜底）；
          4) 其余拒绝。
        会话 Cookie 另有 HttpOnly + SameSite=Lax 兜底。
        """
        origin = self.headers.get('Origin')
        if not origin:
            return True
        if self.headers.get('X-APS-Client') == '1':
            return True
        oh = (urlparse(origin).hostname or '').lower()
        if not oh:
            return False
        if oh in PUBLIC_HOSTS:
            return True
        for h in (self.headers.get('Host'), self.headers.get('X-Forwarded-Host'),
                  self.headers.get('X-Original-Host')):
            if h and (urlparse('//' + h).hostname or '').lower() == oh:
                return True
        return False

    def _accepts_gzip(self):
        ae = self.headers.get('Accept-Encoding') or ''
        return 'gzip' in ae.lower()

    def _send_json_bytes(self, raw_b, gz_b=None, code=200, cookie=None, cache_hdr=None):
        self._last_status = code
        use_gz = bool(gz_b) and self._accepts_gzip()
        payload = gz_b if use_gz else raw_b
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        if use_gz:
            self.send_header('Content-Encoding', 'gzip')
        self.send_header('Vary', 'Accept-Encoding')
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Cache-Control', 'no-store')
        if cache_hdr:
            self.send_header('X-APS-Cache', cache_hdr)
        self._sec_headers()
        if cookie:
            self.send_header('Set-Cookie', cookie)
        self.end_headers()
        self.wfile.write(payload)

    def send_json(self, obj, code=200, cookie=None):
        raw_b = json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        gz_b = None
        if len(raw_b) > 512 and self._accepts_gzip():
            gz_c = gzip.compress(raw_b, compresslevel=6)
            if len(gz_c) < len(raw_b):
                gz_b = gz_c
        return self._send_json_bytes(raw_b, gz_b, code=code, cookie=cookie)

    def send_cached_json(self, cache_key, builder):
        with _CACHE_LOCK:
            hit = _API_CACHE.get(cache_key)
        if hit is not None:
            raw_b, gz_b = hit
            return self._send_json_bytes(raw_b, gz_b, code=200, cache_hdr='HIT')
        obj = builder()
        raw_b = json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        gz_b = None
        if len(raw_b) > 512:
            gz_c = gzip.compress(raw_b, compresslevel=6)
            if len(gz_c) < len(raw_b):
                gz_b = gz_c
        with _CACHE_LOCK:
            if len(_API_CACHE) >= _API_CACHE_MAX:
                _API_CACHE.pop(next(iter(_API_CACHE)))
            _API_CACHE[cache_key] = (raw_b, gz_b)
        return self._send_json_bytes(raw_b, gz_b, code=200, cache_hdr='MISS')

    def send_file(self, path):
        if not os.path.isfile(path):
            return self.send_json({'error': '文件不存在'}, 404)
        st = os.stat(path)
        sig = (st.st_mtime_ns, st.st_size)
        with _STATIC_CACHE_LOCK:
            ent = _STATIC_CACHE.get(path)
        if ent is None or ent[0] != sig:
            ct = mimetypes.guess_type(path)[0] or 'application/octet-stream'
            if ct.startswith('text/') or ct in ('application/javascript', 'application/json'):
                ct += '; charset=utf-8'
            raw_b = io.open(path, 'rb').read()
            etag = '"%s"' % hashlib.md5(raw_b).hexdigest()[:16]
            gz_b = None
            if len(raw_b) > 512 and any(ct.startswith(t) for t in _COMPRESSIBLE_TYPES):
                gz_c = gzip.compress(raw_b, compresslevel=6)
                if len(gz_c) < len(raw_b):
                    gz_b = gz_c
            ent = (sig, ct, etag, raw_b, gz_b)
            with _STATIC_CACHE_LOCK:
                if len(_STATIC_CACHE) > 256:
                    _STATIC_CACHE.clear()
                _STATIC_CACHE[path] = ent
        _, ct, etag, raw_b, gz_b = ent
        inm = (self.headers.get('If-None-Match') or '').strip()
        if inm and (inm == etag or inm == 'W/' + etag):
            self.send_response(304)
            self.send_header('ETag', etag)
            self.send_header('Cache-Control', 'public, max-age=60, must-revalidate')
            self.send_header('Vary', 'Accept-Encoding')
            self.send_header('Content-Length', '0')
            self._sec_headers()
            self.end_headers()
            return
        use_gz = bool(gz_b) and self._accepts_gzip()
        payload = gz_b if use_gz else raw_b
        self.send_response(200)
        self.send_header('Content-Type', ct)
        if use_gz:
            self.send_header('Content-Encoding', 'gzip')
        self.send_header('Vary', 'Accept-Encoding')
        self.send_header('ETag', etag)
        self.send_header('Cache-Control', 'public, max-age=60, must-revalidate')
        self.send_header('Content-Length', str(len(payload)))
        self._sec_headers()
        self.end_headers()
        self.wfile.write(payload)

    def body_json(self):
        n = int(self.headers.get('Content-Length') or 0)
        if n < 0 or n > MAX_JSON_BYTES:
            raise _PayloadTooLarge('请求体超过大小限制')
        return json.loads(self.rfile.read(n) or b'{}')

    # ---------- 认证与权限 ----------
    def sess_token(self):
        raw = self.headers.get('Cookie') or ''
        for part in raw.split(';'):
            k, _, v = part.strip().partition('=')
            if k == 'aps_session':
                return v
        return None

    def sess_user(self, c):
        return auth.user_of(c, self.sess_token())

    @staticmethod
    def user_can(user, key):
        """细粒度判权: 以 auth_users.perms 为唯一依据(游客/未登录恒 False)。"""
        return bool(user) and bool((user.get('perms') or {}).get(key))

    def _is_https(self):
        if os.environ.get('APS_COOKIE_SECURE') == '1':
            return True
        proto = (self.headers.get('X-Forwarded-Proto') or '').split(',')[0].strip().lower()
        return proto == 'https'

    def cookie_of(self, token):
        c = 'aps_session=%s; Path=/; Max-Age=%d; HttpOnly; SameSite=Lax' % (
            token, auth.SESSION_DAYS * 86400)
        return c + '; Secure' if self._is_https() else c

    def who(self):
        # 云端部署时由内置身份认证注入；本地开发回落为固定身份。
        # 登录态的显示名由调用方在拿到 db 连接后用 sess_user 覆盖。
        return self.headers.get('X-User-Name') or '当前登录用户'

    # ---------- 记录归属（待办）校验：非管理员只能操作自己的 ----------
    OWNER_LABEL = {'exc': '主管', 'plan': '主管'}

    @staticmethod
    def owner_guard(user, owners, kind='exc'):
        """owners: 目标记录的 解决人/主管 值列表。管理员放行，其余必须全部是自己。"""
        if not user or user.get('role') == 'admin':
            return None
        me = (user.get('name') or '').strip()
        if not me:
            return '账号未填写姓名，无法匹配待办归属：请联系管理员补姓名或代为处理'
        for o in owners:
            if (o or '').strip() != me:
                return '只能处理自己的待办：该记录的%s是「%s」，不是你；需要管理员处理' % (
                    Handler.OWNER_LABEL[kind], (o or '').strip() or '（空）')
        return None

    def exc_owners(self, c, ids):
        rows = c.execute('SELECT solver FROM exceptions WHERE id IN (%s)'
                         % ','.join('?' * len(ids)), ids).fetchall()
        return [r[0] for r in rows]

    def plan_owners(self, c, ids):
        rows = c.execute('SELECT supervisor FROM plan_items WHERE id IN (%s)'
                         % ','.join('?' * len(ids)), ids).fetchall()
        return [r[0] for r in rows]


    def do_GET(self):
        u = urlparse(self.path)
        p, q = u.path, parse_qs(u.query)
        if p.startswith('/api/exc/'):
            c = db()
            try:
                return self.exc_get(p, q, c)
            finally:
                c.close()
        if p == '/api/home/overview':
            c = db()
            try:
                user = self.sess_user(c)
                raw_b = (q.get('batch') or [''])[0].strip()
                bid = _safe_batch(raw_b) if raw_b else None
                proj = (q.get('project') or [''])[0].strip()
                ref_date = (q.get('ref_date') or [''])[0].strip() or None
                who_f = (q.get('who') or [''])[0].strip()
                ws_q = (q.get('workshop') or ['']).pop(0).strip().lower() if q.get('workshop') else ''
                ws_id = ''
                ws_name = ''
                ws_members = None
                if ws_q and ws_q != 'all':
                    ws_cfg_list, _, _ = load_tv_workshops(c)
                    for w in ws_cfg_list:
                        if str(w.get('id') or '').strip().lower() == ws_q:
                            ws_id = ws_q
                            ws_name = str(w.get('name') or '').strip()
                            sup = str(w.get('supervisor') or '').strip()
                            engs = [str(x).strip() for x in (w.get('engineers') or []) if str(x).strip()]
                            ws_members = set(([sup] if sup else []) + engs)
                            break
                u_key = (user.get('email'), user.get('role'), user.get('name')) if user else None
                ws_key = (ws_id, tuple(sorted(ws_members))) if ws_members is not None else None
                ck = ('/api/home/overview', bid, proj, ref_date, who_f, ws_key, u_key, _db_cache_token(c))
                return self.send_cached_json(ck, lambda: {
                    'ok': True,
                    **home.build_overview(
                        c, user=user, batch=bid, project=proj, ref_date=ref_date, who_filter=who_f,
                        workshop_id=ws_id, workshop_name=ws_name, workshop_members=ws_members,
                    ),
                })
            except ValueError as e:
                return self.send_json({'ok': False, 'error': str(e)}, 400)
            finally:
                c.close()
        if p.startswith('/api/plan/'):
            c = db()
            try:
                return self.plan_get(p, q, c)
            finally:
                c.close()
        if p.startswith('/api/auth/'):
            c = db()
            try:
                user = self.sess_user(c)
                if p == '/api/auth/me':
                    if user:
                        user = dict(user, using_default_password=auth.is_using_default_admin_password(c, user['email']))
                    return self.send_json({'ok': True, 'user': user})
                if p == '/api/auth/users':
                    if not self.user_can(user, 'users'):
                        return self.send_json({'error': '无「用户管理」权限'}, 403)
                    return self.send_json({'ok': True, 'rows': auth.list_users(c)})
            finally:
                c.close()
            return self.send_json({'error': '未知接口 ' + p}, 404)
        if p.startswith('/api/todo/'):
            c = db()
            try:
                user = self.sess_user(c)
                if not user:
                    return self.send_json({'error': '请先登录后查看待办', 'ok': False}, 401)
                if p == '/api/todo/list':
                    scope = (q.get('scope') or [None])[0] or None
                    u_key = (user.get('email'), user.get('role'), user.get('name'))
                    ck = ('/api/todo/list', scope, u_key, _db_cache_token(c))
                    return self.send_cached_json(ck, lambda: {
                        'ok': True,
                        'user': {'name': user.get('name'), 'role': user.get('role')},
                        **todo.collect(c, user, scope),
                    })
                if p == '/api/todo/export':
                    # 导出与页面同一口径：直接走 todo.collect，不另写筛选
                    scope = (q.get('scope') or [None])[0] or None
                    kind = (q.get('kind') or [''])[0]
                    data = todo.collect(c, user, scope)
                    items = [i for i in data['items'] if not kind or i['kind'] == kind]
                    return self.send_xlsx(todo.build_export_xlsx(items), '我的待办.xlsx')
                return self.send_json({'error': '未知接口 ' + p}, 404)
            finally:
                c.close()
        if p.startswith('/api/open/'):
            return self.open_get(p, q)
        if p == '/api/alerts':
            c = db()
            try:
                user = self.sess_user(c)
                if not user:
                    return self.send_json({'ok': False, 'error': '请先登录后查看预警'}, 401)
                raw_b = (q.get('batch') or [''])[0].strip()
                bid = _safe_batch(raw_b) if raw_b else None
                today_q = (q.get('today') or [''])[0].strip() or None
                data = integrations.collect_alerts(c, STORAGE, batch=bid, today=today_q)
                return self.send_json({'ok': True, **data})
            except ValueError as e:
                return self.send_json({'ok': False, 'error': str(e)}, 400)
            finally:
                c.close()
        if p.startswith('/api/'):
            return self.api_get(p, q)
        if p == '/': p = '/index.html'
        rel = unquote(p).lstrip('/')
        if rel.startswith('storage/deliverables/'):
            c = db()
            try:
                if not self.sess_user(c):
                    return self.send_json({'ok': False, 'error': '请先登录后下载交付文件'}, 401)
            finally:
                c.close()
            base = os.path.join(STORAGE, 'deliverables')
            sub = rel[len('storage/deliverables/'):]
            fp = os.path.realpath(os.path.join(base, sub))
        elif rel.startswith('storage/'):
            return self.send_json({'error': '禁止访问'}, 403)
        else:
            base = WEB
            fp = os.path.realpath(os.path.join(base, rel))
        if os.path.commonpath([fp, os.path.realpath(base)]) != os.path.realpath(base):
            return self.send_json({'error': '非法路径'}, 403)
        return self.send_file(fp)

    def do_POST(self):
        self._last_status = None
        try:
            return self._do_POST_inner()
        finally:
            st = getattr(self, '_last_status', None)
            p = urlparse(self.path).path
            if (
                st is not None
                and 200 <= st < 300
                and p not in ('/api/auth/login', '/api/auth/logout', '/api/auth/password')
                and not p.endswith(('/preview_xlsx', '/report_xlsx'))
            ):
                bump_data_version()

    def _do_POST_inner(self):
        u = urlparse(self.path)
        if u.path.startswith('/api/open/'):
            try:
                return self.open_post(u.path)
            except _PayloadTooLarge as e:
                return self.send_json({'error': str(e)}, 413)
            except (ValueError, json.JSONDecodeError) as e:
                return self.send_json({'error': str(e)}, 400)
        if not self._same_origin_ok():
            return self.send_json({'error': '跨站请求被拒绝'}, 403)
        try:
            if u.path == '/api/import':
                return self.api_import()
            if u.path.startswith('/api/auth/'):
                return self.auth_post(u.path, self.body_json())
            if u.path == '/api/layout':
                # 概览卡片布局写入：仅管理员（用户原话「管理员可以调整」），全站共享
                c = db()
                try:
                    user = self.sess_user(c)
                    if not user or user.get('role') != 'admin':
                        return self.send_json({'error': '仅管理员可调整看板布局'}, 403)
                    layout = norm_layout(self.body_json().get('layout'))
                    c.execute('INSERT INTO app_layout(k,v,updated_at,updated_by) VALUES(?,?,?,?) '
                              'ON CONFLICT(k) DO UPDATE SET v=excluded.v,updated_at=excluded.updated_at,updated_by=excluded.updated_by',
                              ('exc_overview', json.dumps(layout, ensure_ascii=False), now(), user.get('name') or user.get('email')))
                    c.commit()
                    log_event(c, '', '布局', '管理员调整异常概览卡片布局', user.get('name') or '管理员')
                    return self.send_json({'ok': True, 'layout': layout})
                except ValueError as e:
                    return self.send_json({'error': str(e)}, 400)
                finally:
                    c.close()
            if u.path == '/api/tv/workshops':
                # 电视大屏车间花名册写入：需具备「用户管理」权限（管理员可编辑，全站共享）
                c = db()
                try:
                    user = self.sess_user(c)
                    if not self.user_can(user, 'users'):
                        return self.send_json({'ok': False, 'error': '无「用户管理」权限'}, 403)
                    workshops = norm_tv_workshops(self.body_json().get('workshops'))
                    ts = now()
                    by = user.get('name') or user.get('email') or '管理员'
                    c.execute('INSERT INTO app_layout(k,v,updated_at,updated_by) VALUES(?,?,?,?) '
                              'ON CONFLICT(k) DO UPDATE SET v=excluded.v,updated_at=excluded.updated_at,updated_by=excluded.updated_by',
                              ('tv_workshops', json.dumps(workshops, ensure_ascii=False), ts, by))
                    log_event(c, '', '车间配置', '更新电视大屏车间花名册（%d 个车间）' % len(workshops), by)
                    c.commit()
                    bump_data_version()
                    return self.send_json({'ok': True, 'workshops': workshops, 'updated_at': ts, 'updated_by': by})
                except ValueError as e:
                    return self.send_json({'ok': False, 'error': str(e)}, 400)
                finally:
                    c.close()
            if u.path == '/api/tv/workshops/foreman':
                # 按定位键 (project_no, engineer) 单条更新/新增/清除班长（需具备「用户管理」权限）
                c = db()
                try:
                    user = self.sess_user(c)
                    if not self.user_can(user, 'users'):
                        return self.send_json({'ok': False, 'error': '无「用户管理」权限'}, 403)
                    body = self.body_json()
                    wid = str(body.get('workshop_id') or '').strip().lower()
                    pno = str(body.get('project_no') or '').strip()
                    eng = str(body.get('engineer') or '').strip()
                    fname = str(body.get('foreman') or '').strip()
                    if not wid or not pno or not eng:
                        return self.send_json({'ok': False, 'error': '车间、项目号、工程师均为必填定位键'}, 400)
                    workshops, _, _ = load_tv_workshops(c)
                    target = None
                    for w in workshops:
                        if w['id'] == wid:
                            target = w
                            break
                    if not target:
                        return self.send_json({'ok': False, 'error': '未找到对应车间：' + wid}, 404)
                    fms = [f for f in (target.get('foremen') or []) if not (f.get('project_no') == pno and f.get('engineer') == eng)]
                    if fname:
                        fms.append({'project_no': pno, 'engineer': eng, 'foreman': fname})
                    target['foremen'] = fms
                    workshops = norm_tv_workshops(workshops)
                    ts = now()
                    by = user.get('name') or user.get('email') or '管理员'
                    c.execute('INSERT INTO app_layout(k,v,updated_at,updated_by) VALUES(?,?,?,?) '
                              'ON CONFLICT(k) DO UPDATE SET v=excluded.v,updated_at=excluded.updated_at,updated_by=excluded.updated_by',
                              ('tv_workshops', json.dumps(workshops, ensure_ascii=False), ts, by))
                    log_event(c, '', '班长配置', '按 (%s, %s) %s班长：%s' % (pno, eng, '更新' if fname else '清除', fname or '空'), by)
                    c.commit()
                    bump_data_version()
                    return self.send_json({'ok': True, 'workshops': workshops, 'updated_at': ts, 'updated_by': by})
                except ValueError as e:
                    return self.send_json({'ok': False, 'error': str(e)}, 400)
                finally:
                    c.close()
            if u.path == '/api/exc/import_xlsx':
                return self.exc_import_xlsx()
            if u.path == '/api/plan/import_xlsx':
                return self.plan_import_xlsx()
            if u.path == '/api/plan/weekly_import_xlsx':
                return self.plan_weekly_import_xlsx()
            if u.path.startswith('/api/plan/'):
                c = db()
                try:
                    user = self.sess_user(c)
                    need = PLAN_WRITE_PERM.get(u.path)
                    if need and not self.user_can(user, need):
                        return self.send_json({'error': '无「%s」权限，请联系管理员开通' % auth.PERM_NAMES[need]}, 403)
                    return self.plan_post(u.path, self.body_json(), c,
                                          user['name'] if user else self.who(), user=user)
                except Exception as e:
                    traceback.print_exc()
                    return self.send_json({'error': str(e)}, 500)
                finally:
                    c.close()
            if u.path.startswith('/api/exc/'):
                c = db()
                try:
                    user = self.sess_user(c)
                    # 按权限类目逐接口设闸(回退批次详表渲染不需要权限)
                    need = EXC_WRITE_PERM.get(u.path)
                    if need and not self.user_can(user, need):
                        return self.send_json({'error': '无「%s」权限，请联系管理员开通' % auth.PERM_NAMES[need]}, 403)
                    return self.exc_post(u.path, self.body_json(), c,
                                         user['name'] if user else self.who(), user=user)
                except Exception as e:
                    traceback.print_exc()
                    return self.send_json({'error': str(e)}, 500)
                finally:
                    c.close()
            if u.path == '/api/todo/batch':
                c = db()
                try:
                    user = self.sess_user(c)
                    if not user:
                        return self.send_json({'ok': False, 'error': '请先登录后处理待办'}, 401)
                    b = self.body_json()
                    try:
                        r = todo.batch(c, user, b.get('action'), b.get('items') or [],
                                       b.get('value'), today=exc.now()[:10])
                    except ValueError as e:
                        return self.send_json({'ok': False, 'error': str(e)}, 400)
                    return self.send_json({'ok': True, **r})
                except Exception as e:
                    traceback.print_exc()
                    return self.send_json({'ok': False, 'error': str(e)}, 500)
                finally:
                    c.close()
            if u.path == '/api/alerts/push':
                c = db()
                try:
                    user = self.sess_user(c)
                    if not self.user_can(user, 'users'):
                        return self.send_json({'ok': False, 'error': '仅管理员可触发预警推送'}, 403)
                    b = self.body_json()
                    raw_b = (b.get('batch') or '').strip()
                    bid = _safe_batch(raw_b) if raw_b else None
                    alerts = integrations.collect_alerts(c, STORAGE, batch=bid, today=b.get('today'))
                    if b.get('dry_run'):
                        return self.send_json({'ok': True, 'dry_run': True, 'alerts': alerts})
                    url = (b.get('webhook_url') or os.environ.get('APS_WEBHOOK_URL') or '').strip()
                    kind = b.get('webhook_type') or os.environ.get('APS_WEBHOOK_TYPE') or 'auto'
                    res = integrations.dispatch_webhook(url, alerts, kind=kind)
                    log_event(c, bid or '', '预警推送', '推送 %d 条预警 (%s)' % (alerts['total_alerts'], res['kind']),
                              user['name'] if user else self.who())
                    c.commit()
                    return self.send_json({'ok': True, 'dispatch': res, 'alerts': alerts})
                except ValueError as e:
                    return self.send_json({'ok': False, 'error': str(e)}, 400)
                except Exception as e:
                    traceback.print_exc()
                    return self.send_json({'ok': False, 'error': '推送失败：' + str(e)}, 502)
                finally:
                    c.close()
            return self.api_post(u.path)
        except _PayloadTooLarge as e:
            return self.send_json({'error': str(e)}, 413)
        except (ValueError, json.JSONDecodeError) as e:
            return self.send_json({'error': str(e)}, 400)

    def auth_post(self, p, b):
        """注册/登录/登出/角色管理。注册登录开放，角色管理仅管理员。"""
        c = db()
        try:
            token = self.sess_token()
            user = self.sess_user(c)
            if p == '/api/auth/register':
                try:
                    auth.register(c, b.get('email'), b.get('password'), b.get('name') or '')
                except ValueError as e:
                    return self.send_json({'ok': False, 'error': str(e)}, 400)
                try:
                    token2, u = auth.login(c, b.get('email'), b.get('password'))
                    return self.send_json({'ok': True, 'user': u}, cookie=self.cookie_of(token2))
                except ValueError as e:
                    return self.send_json({'ok': True, 'user': None, 'error': str(e)}, 400)
            if p == '/api/auth/login':
                ip = self.client_address[0] if self.client_address else ''
                try:
                    token2, u = auth.login(c, b.get('email'), b.get('password'), client_ip=ip)
                except ValueError as e:
                    code = 429 if '过多' in str(e) else 401
                    return self.send_json({'ok': False, 'error': str(e)}, code)
                u = dict(u, using_default_password=auth.is_using_default_admin_password(c, u['email']))
                return self.send_json({'ok': True, 'user': u}, cookie=self.cookie_of(token2))
            if p == '/api/auth/logout':
                auth.logout(c, token)
                return self.send_json({'ok': True}, cookie='aps_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax' + ('; Secure' if self._is_https() else ''))
            if p == '/api/auth/password':
                if not user:
                    return self.send_json({'ok': False, 'error': '请先登录'}, 401)
                try:
                    auth.change_password(c, user['email'], b.get('old_password'), b.get('new_password'))
                    token2, u = auth.login(c, user['email'], b.get('new_password'),
                                           client_ip=(self.client_address[0] if self.client_address else ''))
                except ValueError as e:
                    return self.send_json({'ok': False, 'error': str(e)}, 400)
                return self.send_json({'ok': True, 'user': u}, cookie=self.cookie_of(token2))
            if p in ('/api/auth/role', '/api/auth/perms', '/api/auth/name', '/api/auth/reject'):
                if not self.user_can(user, 'users'):
                    return self.send_json({'ok': False, 'error': '无「用户管理」权限'}, 403)
                try:
                    if p == '/api/auth/role':
                        auth.set_role(c, b.get('email'), b.get('role'))
                    elif p == '/api/auth/perms':
                        auth.set_perms(c, b.get('email'), b.get('perms') or [])
                    elif p == '/api/auth/reject':
                        old_name = auth.reject_user(c, b.get('email'))
                        log_event(c, '', '用户审批', '拒绝并删除待审批账号：%s（%s）' % (b.get('email') or '', old_name or '无姓名'),
                                  user['name'] if user else self.who())
                        c.commit()
                        bump_data_version()
                    else:
                        # 改名会把「异常.解决人 / 异常.提出人 / 计划.主管」上的归属一并迁走，否则
                        # 该用户的待办、处理及自提删除权限会当场失联。
                        old, new = auth.set_name(c, b.get('email'), b.get('name'))
                        n_exc = n_exc_raiser = n_plan = 0
                        if old and old != new:
                            n_exc = c.execute(
                                'UPDATE exceptions SET solver=? WHERE TRIM(solver)=?',
                                (new, old)).rowcount
                            n_exc_raiser = c.execute(
                                'UPDATE exceptions SET raiser=? WHERE TRIM(raiser)=?',
                                (new, old)).rowcount
                            n_plan = c.execute(
                                'UPDATE plan_items SET supervisor=? WHERE TRIM(supervisor)=?',
                                (new, old)).rowcount
                            _migrate_tv_workshops_name(c, old, new)
                            log_event(c, '', '改名',
                                      '用户 %s 姓名「%s」→「%s」；迁移异常主管 %d 条、异常提出人 %d 条、计划主管 %d 条'
                                      % (b.get('email'), old, new, n_exc, n_exc_raiser, n_plan),
                                      user['name'] if user else self.who())
                        c.commit()
                        return self.send_json({'ok': True, 'old': old, 'name': new,
                                               'exc': n_exc, 'plan': n_plan})
                except ValueError as e:
                    return self.send_json({'ok': False, 'error': str(e)}, 400)
                return self.send_json({'ok': True})
            return self.send_json({'error': '未知接口 ' + p}, 404)
        finally:
            c.close()

    def send_xlsx(self, data, filename):
        from urllib.parse import quote
        b = data
        self.send_response(200)
        self.send_header('Content-Type', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        self.send_header('Content-Length', str(len(b)))
        self.send_header('Content-Disposition', "attachment; filename*=UTF-8''" + quote(filename))
        self.end_headers()
        self.wfile.write(b)

    def exc_import_xlsx(self):
        """上传填写后的异常 xlsx，按表头名解析并批量入库。口径复用 exc.bulk_insert。"""
        c0 = db()
        try:
            user = self.sess_user(c0)
        finally:
            c0.close()
        if not self.user_can(user, 'import'):
            return self.send_json({'error': '无「导入Excel」权限，请联系管理员开通'}, 403)
        parsed = self.parse_multipart()
        if parsed is None:
            return self.send_json({'error': '需要 multipart/form-data'}, 400)
        fields, files = parsed
        if 'file' not in files:
            return self.send_json({'error': '缺少 file 字段'}, 400)
        fn, data = files['file']
        try:
            head, rows, recs = exc.parse_xlsx(data)
        except Exception as e:
            traceback.print_exc()
            return self.send_json({'ok': False, 'error': 'xlsx 解析失败：' + str(e)}, 400)
        c = db()
        try:
            rbatch = 'import-' + exc.now().replace(' ', '_')
            skipped_rows = []
            ok, updated, fail, upd_rows = exc.bulk_insert(
                c, recs, user['name'], upsert=True, batch=rbatch, actor=user, skipped_rows=skipped_rows)
            log_event(c, '', '导入', '异常明细 xlsx：' + os.path.basename(fn) + '（新增 %d / 更新 %d / 跳过 %d / 失败 %d）' % (
                ok, updated, len(skipped_rows), len(fail)), user['name'])
            return self.send_json({'ok': True, 'total': len(recs), 'added': ok, 'updated': updated,
                                   'skipped': len(skipped_rows), 'failed': fail,
                                   'report': exc.build_report(head, rows, fail, upd_rows, skipped_rows), 'batch': rbatch})
        finally:
            c.close()

    def exc_get(self, p, q, c):
        if os.environ.get('APS_REQUIRE_AUTH_READ') == '1' and not self.sess_user(c):
            return self.send_json({'ok': False, 'error': '请先登录后查看数据'}, 401)
        if p == '/api/exc/meta':
            ck = ('/api/exc/meta', _db_cache_token(c))
            def _build_meta():
                rules, rule_on = exc.get_rules(c)
                proj_rules, proj_on = exc.get_project_rules(c)
                return {
                    'fields': exc.FIELDS, 'cats': exc.CAT1, 'statuses': exc.STATUS,
                    'rules_enabled': rule_on, 'rules_map': {a: sorted(bs) for a, bs in rules.items()},
                    'project_rules_enabled': proj_on, 'project_rules': proj_rules,
                }
            return self.send_cached_json(ck, _build_meta)
        if p == '/api/exc/list':
            kw = (q.get('q') or [''])[0]
            pg = (q.get('page') or [''])[0].strip()
            lm = (q.get('limit') or [''])[0].strip()
            ck = ('/api/exc/list', kw, pg, lm, _db_cache_token(c))
            try:
                return self.send_cached_json(ck, lambda: _paginate_rows(exc.all_rows(c, kw), q))
            except ValueError as e:
                return self.send_json({'ok': False, 'error': str(e)}, 400)
        if p == '/api/exc/rules':
            ck = ('/api/exc/rules', _db_cache_token(c))
            def _build_rules():
                rules, rule_on = exc.get_rules(c)
                proj_rules, proj_on = exc.get_project_rules(c)
                proj_types = exc.get_project_types(c)
                return {
                    'ok': True, 'enabled': rule_on,
                    'rules': sorted((a, b) for a, bs in rules.items() for b in bs),
                    'project_enabled': proj_on, 'projects': proj_rules,
                    'project_types': proj_types,
                    'project_items': [{'project_no': x, 'project_type': proj_types.get(x, '海工')} for x in proj_rules],
                }
            return self.send_cached_json(ck, _build_rules)
        if p == '/api/exc/changes':
            rid = (q.get('rec_id') or [''])[0]
            ck = ('/api/exc/changes', rid, _db_cache_token(c))
            return self.send_cached_json(ck, lambda: {'ok': True, 'rows': exc.list_changes(
                c, rec_id=int(rid) if rid.isdigit() else None)})
        if p == '/api/exc/export':
            if not self.sess_user(c):
                return self.send_json({'ok': False, 'error': '请先登录后导出异常明细'}, 401)
            return self.send_xlsx(exc.build_export_xlsx(exc.all_rows(c)), '异常明细.xlsx')
        if p == '/api/exc/template':
            return self.send_xlsx(exc.build_template_xlsx(c), '异常明细导入模板.xlsx')
        return self.send_json({'error': '未知接口 ' + p}, 404)

    def exc_post(self, p, b, c, who, user=None):
        # INSERT 列清单唯一来源在 exc.INS：新增字段时不再两处漏改
        INS = exc.INS
        if p == '/api/exc/rules':
            notes = []
            if 'rules' in b:
                try:
                    n = exc.set_rules(c, [tuple(x) for x in (b.get('rules') or [])])
                except ValueError as e:
                    return self.send_json({'ok': False, 'errs': [str(e)]}, 400)
                notes.append('已启用分类规范，新导入与编辑必须遵循；清空即可关闭校验' if n else '分类规范已清空，不再限制异常小类')
            if 'projects' in b:
                pn = exc.set_project_rules(c, b.get('projects') or [])
                notes.append('已启用项目号规范（共 %d 个），计划明细与异常明细同步校验' % pn if pn else '项目号规范已清空，不再限制项目号')
            rules, rule_on = exc.get_rules(c)
            proj_rules, proj_on = exc.get_project_rules(c)
            proj_types = exc.get_project_types(c)
            cnt = sum(len(bs) for bs in rules.values())
            return self.send_json({
                'ok': True, 'count': cnt, 'enabled': rule_on,
                'project_count': len(proj_rules), 'project_enabled': proj_on,
                'projects': proj_rules,
                'project_types': proj_types,
                'project_items': [{'project_no': x, 'project_type': proj_types.get(x, '海工')} for x in proj_rules],
                'note': '；'.join(notes) or '未作修改',
            })
        if p == '/api/exc/create':
            rec = exc.canon_rec(b.get('rec', {}))
            deny = exc.exc_create_guard(user, rec)
            if deny:
                return self.send_json({'ok': False, 'errs': [deny], 'error': deny}, 403)
            errs = exc.validate(rec, require_all=True)
            # 登记与导入同口径过填写规范（原先只有导入校验，手工建能绕过）
            errs.extend(exc.rule_errs(*exc.get_rules(c),
                                      rec.get('异常大类'), rec.get('异常小类')))
            errs.extend(exc.project_rule_errs(*exc.get_project_rules(c), rec.get('项目')))
            if not errs:
                # 单条登记与批量导入同口径：(管段号, 主管) 唯一，避免手工建出重复行
                errs = exc.dup_key_errs(c, rec.get('管段号'), rec.get('主管'))
            if errs:
                return self.send_json({'ok': False, 'errs': errs}, 400)
            rec = dict(rec); rec['creator'] = who
            exc.insert_row(c, rec)
            c.commit()
            return self.send_json({'ok': True})
        if p == '/api/exc/import':
            rbatch = 'import-' + exc.now().replace(' ', '_')
            skipped_rows = []
            ok, updated, fail, upd_rows = exc.bulk_insert(
                c, b.get('recs', []), who, upsert=True, batch=rbatch, actor=user, skipped_rows=skipped_rows)
            return self.send_json({'ok': True, 'added': ok, 'updated': updated, 'skipped': len(skipped_rows), 'failed': fail,
                                   'report': exc.build_report(b.get('head') or [], b.get('rows') or [], fail, upd_rows, skipped_rows),
                                   'batch': rbatch})
        if p == '/api/exc/revert':
            rbatch = exc.norm(b.get('batch'))
            if not rbatch:
                return self.send_json({'ok': False, 'errs': ['缺少批次号']}, 400)
            n_rec, n_fld, new_batch = exc.revert_batch(c, rbatch, who)
            log_event(c, '', '回退', '批次 %s：%d 条记录 %d 个字段已回退' % (rbatch, n_rec, n_fld), who)
            return self.send_json({'ok': True, 'records': n_rec, 'fields': n_fld,
                                   'revert_batch': new_batch})
        if p == '/api/exc/report_xlsx':
            return self.send_xlsx(exc.build_report_xlsx(b.get('report') or {}), '异常导入报错详表.xlsx')
        if p == '/api/exc/update':
            rid = exc.norm(b.get('id'))
            patch = exc.canon_rec(b.get('patch', {}))
            patch.pop('处理状态', None)
            errs = exc.validate(patch, partial=True)
            if errs:
                return self.send_json({'ok': False, 'errs': errs}, 400)
            r = c.execute('SELECT * FROM exceptions WHERE id=?', (rid,)).fetchone()
            if not r:
                return self.send_json({'ok': False, 'errs': ['记录不存在']}, 404)
            base = exc.row_to_dict(r)
            deny = exc.exc_update_guard(user, base, patch)
            if deny:
                return self.send_json({'ok': False, 'errs': [deny], 'error': deny}, 403)
            merged = {k: base.get(exc.F2K[k], '') for k in exc.FIELDS}
            merged.update(patch)
            merged['creator'] = base.get('creator', '')
            if '异常大类' in patch or '异常小类' in patch:
                # 改大类而小类未动时，也要按「新大类 + 原小类」这个真实组合判规范
                errs = exc.rule_errs(*exc.get_rules(c),
                                     merged.get('异常大类'), merged.get('异常小类'))
                if errs:
                    return self.send_json({'ok': False, 'errs': errs}, 400)
            if '项目' in patch:
                errs = exc.project_rule_errs(*exc.get_project_rules(c), merged.get('项目'))
                if errs:
                    return self.send_json({'ok': False, 'errs': errs}, 400)
            if '管段号' in patch or '主管' in patch:
                # 编辑改到定位列时同样查重（排除自身），否则会把唯一键改重
                errs = exc.dup_key_errs(c, merged.get('管段号'), merged.get('主管'), exclude_id=rid)
                if errs:
                    return self.send_json({'ok': False, 'errs': errs}, 400)
            exc.update_row(c, rid, patch, who, 'edit-' + exc.now().replace(' ', '_'))
            c.commit()
            return self.send_json({'ok': True})
        if p == '/api/exc/close':
            try:
                ids = _safe_int_ids(b.get('ids', []))
            except ValueError as e:
                return self.send_json({'ok': False, 'errs': [str(e)]}, 400)
            deny = self.owner_guard(user, self.exc_owners(c, ids), 'exc')
            if deny:
                return self.send_json({'ok': False, 'errs': [deny], 'error': deny}, 403)
            n = exc.close_rows(c, ids, who, exc.norm(b.get('done_date')),
                               note=b.get('note'), remark=b.get('remark'), owner=b.get('owner'))
            c.commit()
            return self.send_json({'ok': True, 'closed': n})
        if p == '/api/exc/delete':
            try:
                ids = _safe_int_ids(b.get('ids', []))
            except ValueError as e:
                return self.send_json({'ok': False, 'errs': [str(e)]}, 400)
            owners = c.execute('SELECT solver, raiser FROM exceptions WHERE id IN (%s)' % ','.join('?' * len(ids)), ids).fetchall()
            deny = exc.exc_delete_guard(user, owners)
            if deny:
                return self.send_json({'ok': False, 'errs': [deny], 'error': deny}, 403)
            cur = c.execute('DELETE FROM exceptions WHERE id IN (%s)' % ','.join('?' * len(ids)), ids)
            c.commit()
            return self.send_json({'ok': True, 'deleted': cur.rowcount})
        return self.send_json({'error': '未知接口 ' + p}, 404)


    def plan_import_xlsx(self):
        c0 = db()
        try:
            user = self.sess_user(c0)
        finally:
            c0.close()
        if not self.user_can(user, 'plan_edit'):
            return self.send_json({'error': '无「%s」权限，请联系管理员开通' % auth.PERM_NAMES['plan_edit']}, 403)
        parsed = self.parse_multipart()
        if parsed is None:
            return self.send_json({'error': '需要 multipart/form-data'}, 400)
        fields, files = parsed
        if 'file' not in files:
            return self.send_json({'error': '缺少 file 字段'}, 400)
        fn, data = files['file']
        try:
            head, rows, recs = plan.parse_xlsx(data)
        except Exception as e:
            traceback.print_exc()
            return self.send_json({'ok': False, 'error': 'xlsx 解析失败：' + str(e)}, 400)
        c = db()
        try:
            skipped_rows = []
            ok, updated, synced, fail, upd_rows = plan.bulk_insert(
                c, recs, user['name'], actor=user, skipped_rows=skipped_rows)
            log_event(c, '', '导入', '日计划明细 xlsx：' + os.path.basename(fn) +
                      '（新增 %d / 更新 %d / 跳过 %d / 转异常 %d / 失败 %d）' % (
                          ok, updated, len(skipped_rows), synced, len(fail)), user['name'])
            return self.send_json({
                'ok': True, 'total': len(recs), 'added': ok, 'updated': updated,
                'skipped': len(skipped_rows), 'synced_exc': synced, 'failed': fail,
                'report': exc.build_report(head, rows, fail, upd_rows, skipped_rows),
            })
        finally:
            c.close()

    def plan_weekly_import_xlsx(self):
        c0 = db()
        try:
            user = self.sess_user(c0)
        finally:
            c0.close()
        if not self.user_can(user, 'plan_edit'):
            return self.send_json({'error': '无「%s」权限，请联系管理员开通' % auth.PERM_NAMES['plan_edit']}, 403)
        parsed = self.parse_multipart()
        if parsed is None:
            return self.send_json({'error': '需要 multipart/form-data'}, 400)
        fields, files = parsed
        if 'file' not in files:
            return self.send_json({'error': '缺少 file 字段'}, 400)
        fn, data = files['file']
        try:
            head, recs = plan.parse_weekly_xlsx(data)
        except Exception as e:
            traceback.print_exc()
            return self.send_json({'ok': False, 'error': '周计划 xlsx 解析失败：' + str(e)}, 400)
        c = db()
        try:
            who = user['name'] if user else self.who()
            res = plan.import_weekly_items(c, recs, who=who, actor=user)
            audit = plan.run_weekly_audit(c, trigger_type='import', who=who, save=True)
            log_event(c, '', '导入', '周滚动计划 xlsx：' + os.path.basename(fn) +
                      '（新增 %d / 更新 %d / 失败 %d）' % (
                          res['added'], res['updated'], res['failed_count']), who)
            return self.send_json({'ok': True, **res, 'audit': audit})
        except Exception as e:
            traceback.print_exc()
            return self.send_json({'ok': False, 'error': str(e)}, 500)
        finally:
            c.close()

    def plan_get(self, p, q, c):
        if os.environ.get('APS_REQUIRE_AUTH_READ') == '1' and not self.sess_user(c):
            return self.send_json({'ok': False, 'error': '请先登录后查看数据'}, 401)
        if p == '/api/plan/meta':
            ck = ('/api/plan/meta', _db_cache_token(c))
            def _build_pmeta():
                rules, rule_on = exc.get_rules(c)
                proj_rules, proj_on = exc.get_project_rules(c)
                proj_types = exc.get_project_types(c)
                return {
                    'fields': plan.FIELDS,
                    'required': plan.REQUIRED,
                    'cats': exc.CAT1,
                    'rules_enabled': rule_on,
                    'rules_map': {a: sorted(bs) for a, bs in rules.items()},
                    'project_rules_enabled': proj_on,
                    'project_rules': proj_rules,
                    'project_types': proj_types,
                }
            return self.send_cached_json(ck, _build_pmeta)
        if p == '/api/plan/weekly_list':
            q_kw = (q.get('q') or [''])[0]
            cyc = (q.get('cycle') or ['current'])[0]
            st = (q.get('status') or ['all'])[0]
            ow = (q.get('owner') or [''])[0]
            pr = (q.get('priority') or [''])[0]
            ref_d = (q.get('date') or [''])[0] or None
            ck = ('/api/plan/weekly_list', q_kw, cyc, st, ow, pr, ref_d, _db_cache_token(c))
            return self.send_cached_json(ck, lambda: {'ok': True, **plan.list_weekly_items(c, q=q_kw, cycle=cyc, status=st, owner=ow, ref_date=ref_d, priority=pr)})
        if p == '/api/plan/weekly_template':
            return self.send_xlsx(plan.build_weekly_template_xlsx(c), '周计划明细导入模板.xlsx')
        if p == '/api/plan/weekly_priority_board':
            cyc = (q.get('cycle') or ['current'])[0]
            proj = (q.get('project') or [''])[0]
            ow = (q.get('owner') or [''])[0]
            ref_d = (q.get('date') or [''])[0] or None
            ck = ('/api/plan/weekly_priority_board', cyc, proj, ow, ref_d, _db_cache_token(c))
            return self.send_cached_json(ck, lambda: {'ok': True, **plan.get_weekly_priority_board(c, cycle=cyc, project=proj, owner=ow, ref_date=ref_d)})
        if p == '/api/plan/weekly_export':
            if not self.sess_user(c):
                return self.send_json({'ok': False, 'error': '请先登录后导出周计划明细'}, 401)
            q_kw = (q.get('q') or [''])[0]
            cyc = (q.get('cycle') or ['current'])[0]
            st = (q.get('status') or ['all'])[0]
            ow = (q.get('owner') or [''])[0]
            pr = (q.get('priority') or [''])[0]
            ref_d = (q.get('date') or [''])[0] or None
            data = plan.list_weekly_items(c, q=q_kw, cycle=cyc, status=st, owner=ow, ref_date=ref_d, priority=pr)
            act_cyc = data.get('active_cycle') or 'all'
            cyc_tag = '全部周期' if act_cyc == 'all' else act_cyc.replace('~', '至')
            pr_tag = '_高优先级' if pr.strip().lower() in ('high', '高', '1', 'true') else ''
            fname = '周计划明细_%s%s.xlsx' % (cyc_tag, pr_tag)
            return self.send_xlsx(plan.build_weekly_export_xlsx(data['rows']), fname)
        if p == '/api/plan/weekly_audit':
            ref_d = (q.get('date') or [''])[0] or None
            cyc = (q.get('cycle') or [''])[0].strip() or None
            ck = ('/api/plan/weekly_audit', ref_d, cyc, _db_cache_token(c))
            return self.send_cached_json(ck, lambda: {'ok': True, **plan.get_weekly_audit(c, ref_date=ref_d, cycle=cyc)})
        if p == '/api/plan/list':
            kw = (q.get('q') or [''])[0]
            pg = (q.get('page') or [''])[0].strip()
            lm = (q.get('limit') or [''])[0].strip()
            ck = ('/api/plan/list', kw, pg, lm, _db_cache_token(c))
            try:
                return self.send_cached_json(ck, lambda: _paginate_rows(plan.all_rows(c, kw), q))
            except ValueError as e:
                return self.send_json({'ok': False, 'error': str(e)}, 400)
        if p == '/api/plan/export':
            if not self.sess_user(c):
                return self.send_json({'ok': False, 'error': '请先登录后导出日计划明细'}, 401)
            return self.send_xlsx(plan.build_export_xlsx(plan.all_rows(c)), '日计划明细.xlsx')
        if p == '/api/plan/template':
            return self.send_xlsx(plan.build_template_xlsx(c), '日计划明细导入模板.xlsx')
        return self.send_json({'error': '未知接口 ' + p}, 404)

    def plan_post(self, p, b, c, who, user=None):
        if p == '/api/plan/create':
            rec = b.get('rec') or {}
            deny = plan.plan_create_guard(user, rec)
            if deny:
                return self.send_json({'ok': False, 'errs': [deny], 'error': deny}, 403)
            row, errs, act = plan.create_item(c, rec, who)
            if errs:
                return self.send_json({'ok': False, 'errs': errs, 'error': '、'.join(errs)}, 400)
            return self.send_json({'ok': True, 'row': row, 'exc_sync': act})
        if p == '/api/plan/update':
            pid = b.get('id')
            if isinstance(pid, bool) or not str(pid or '').isdigit():
                return self.send_json({'ok': False, 'error': '计划记录 ID 无效'}, 400)
            r0 = c.execute('SELECT ' + plan.SEL + ' FROM plan_items WHERE id=?', (int(pid),)).fetchone()
            if not r0:
                return self.send_json({'ok': False, 'errs': ['计划记录不存在'], 'error': '计划记录不存在'}, 404)
            deny = plan.plan_update_guard(user, plan.row_to_dict(r0), b.get('patch') or {})
            if deny:
                return self.send_json({'ok': False, 'errs': [deny], 'error': deny}, 403)
            row, errs, act = plan.update_item(
                c, int(pid), b.get('patch') or {}, who,
                allow_partial_exc=bool(b.get('inline', False)),
            )
            if errs:
                code = 404 if errs == ['计划记录不存在'] else 400
                return self.send_json({'ok': False, 'errs': errs, 'error': '、'.join(errs)}, code)
            return self.send_json({'ok': True, 'row': row, 'exc_sync': act})
        if p == '/api/plan/complete':
            try:
                ids = _safe_int_ids(b.get('ids', []))
            except ValueError as e:
                return self.send_json({'ok': False, 'error': str(e)}, 400)
            adate = exc.date10(b.get('actual_date')) or plan.now()[:10]
            deny = self.owner_guard(user, self.plan_owners(c, ids), 'plan')
            if deny:
                return self.send_json({'ok': False, 'errs': [deny], 'error': deny}, 403)
            n = plan.complete_rows(c, ids, who, adate)
            return self.send_json({'ok': True, 'completed': n, 'actual_date': adate})
        if p == '/api/plan/import':
            skipped_rows = []
            ok, updated, synced, fail, upd_rows = plan.bulk_insert(
                c, b.get('recs') or [], who, actor=user, skipped_rows=skipped_rows)
            return self.send_json({
                'ok': True, 'added': ok, 'updated': updated, 'skipped': len(skipped_rows),
                'synced_exc': synced, 'failed': fail,
                'report': exc.build_report(b.get('head') or [], b.get('rows') or [], fail, upd_rows, skipped_rows),
            })
        if p == '/api/plan/weekly_audit/run':
            ref_d = (b.get('date') or '').strip() or None
            audit = plan.run_weekly_audit(c, ref_date=ref_d, trigger_type='manual', who=who, save=True)
            return self.send_json({'ok': True, **audit})
        if p == '/api/plan/report_xlsx':
            return self.send_xlsx(exc.build_report_xlsx(b.get('report') or {}), '计划导入报错详表.xlsx')
        if p == '/api/plan/delete':
            try:
                ids = _safe_int_ids(b.get('ids', []), limit=10000)
            except ValueError as e:
                return self.send_json({'ok': False, 'error': str(e)}, 400)
            deny = self.owner_guard(user, self.plan_owners(c, ids), 'plan')
            if deny:
                return self.send_json({'ok': False, 'errs': [deny], 'error': deny}, 403)
            pdates = [r[0] for r in c.execute('SELECT plan_date FROM plan_items WHERE id IN (%s)' % ','.join('?' * len(ids)), ids).fetchall()]
            lock_deny = plan.plan_delete_lock_guard(user, pdates)
            if lock_deny:
                return self.send_json({'ok': False, 'errs': [lock_deny], 'error': lock_deny}, 403)
            c.execute('DELETE FROM plan_items WHERE id IN (%s)' % ','.join('?' * len(ids)), ids)
            c.commit()
            return self.send_json({'ok': True, 'deleted': len(ids)})
        if p == '/api/plan/weekly_delete':
            has_ids = 'ids' in b and b.get('ids') is not None
            has_filters = isinstance(b.get('filters'), dict)
            if not has_ids and not has_filters:
                return self.send_json({'ok': False, 'error': '缺少删除条件（ids 或 filters）'}, 400)
            try:
                ids_arg = _safe_int_ids(b.get('ids'), limit=10000) if has_ids else None
                exp_cnt = b.get('expected_count') if 'expected_count' in b else None
                res = plan.delete_weekly_items(
                    c,
                    ids=ids_arg,
                    filters=b.get('filters') if not has_ids else None,
                    actor=user,
                    who=who,
                    expected_count=exp_cnt,
                )
            except plan.WeeklyDeleteBlockedError as e:
                return self.send_json({'ok': False, 'errs': [str(e)], 'error': str(e), 'details': e.details}, 403)
            except PermissionError as e:
                return self.send_json({'ok': False, 'errs': [str(e)], 'error': str(e)}, 403)
            except plan.WeeklyDeleteConflictError as e:
                return self.send_json({'ok': False, 'error': str(e)}, 409)
            except ValueError as e:
                return self.send_json({'ok': False, 'error': str(e)}, 400)
            return self.send_json({'ok': True, **res})
        return self.send_json({'error': '未知接口 ' + p}, 404)

    def api_get(self, p, q):
        c = db()
        try:
            batch = _safe_batch((q.get('batch') or [''])[0])
            who = self.who()
            if p == '/api/health':
                c.execute('SELECT 1').fetchone()
                return self.send_json({'ok': True, 'db': 'ok', 'spec_version': load_spec()['spec_version']})
            if os.environ.get('APS_REQUIRE_AUTH_READ') == '1' and not self.sess_user(c):
                return self.send_json({'ok': False, 'error': '请先登录后查看数据'}, 401)
            if p == '/api/me':
                return self.send_json({'name': who, 'role': 'planner', 'workshop': 'ws_carbon'})
            if p == '/api/layout':
                # 概览卡片布局：全站共享，所有人可读；写入仅管理员（见 do_POST）
                ck = ('/api/layout', _db_cache_token(c))
                def _build_layout():
                    r = c.execute('SELECT v,updated_at,updated_by FROM app_layout WHERE k=?', ('exc_overview',)).fetchone()
                    return {'ok': True, 'layout': json.loads(r['v']) if r else None,
                            'updated_at': r['updated_at'] if r else None,
                            'updated_by': r['updated_by'] if r else None}
                return self.send_cached_json(ck, _build_layout)
            if p == '/api/tv/workshops':
                # 电视大屏车间花名册：全站可读，写入需「用户管理」权限（见 do_POST）
                ck = ('/api/tv/workshops', _db_cache_token(c))
                def _build_tv_ws():
                    ws, ts, by = load_tv_workshops(c)
                    return {'ok': True, 'workshops': ws, 'updated_at': ts, 'updated_by': by}
                return self.send_cached_json(ck, _build_tv_ws)
            if p == '/api/batches':
                inc = (q.get('include_archived') or [''])[0] == '1'
                ck = ('/api/batches', inc, _db_cache_token(c))
                sql = 'SELECT * FROM batches ORDER BY created_at DESC' if inc else "SELECT * FROM batches WHERE COALESCE(status,'active')!='archived' ORDER BY created_at DESC"
                return self.send_cached_json(ck, lambda: rows_of(c, sql))
            if p == '/api/reports/export':
                if not self.sess_user(c):
                    return self.send_json({'ok': False, 'error': '请先登录后导出报工与余料台账'}, 401)
                return self.send_reports_export(c, batch)
            if p == '/api/dashboard':
                ck = ('/api/dashboard', batch, _db_cache_token(c))
                return self.send_cached_json(ck, lambda: self.dashboard(c, batch))
            if p == '/api/rows':
                device = (q.get('device') or [''])[0]
                ck = ('/api/rows', batch, device, _db_cache_token(c))
                def _build_rows():
                    sql = 'SELECT * FROM detail_rows WHERE batch=?'
                    a = [batch]
                    if device:
                        sql += ' AND device=?'; a.append(device)
                    rs = rows_of(c, sql + ' ORDER BY device,raw_no,cut_no', a)
                    if not rs and batch == 'F502-J001':
                        rs = seed_rows()
                        if device:
                            rs = [r for r in rs if r.get('设备') == device]
                    return rs
                return self.send_cached_json(ck, _build_rows)
            if p == '/api/params':
                ws = (q.get('workshop') or ['ws_carbon'])[0]
                ck = ('/api/params', ws, _db_cache_token(c))
                return self.send_cached_json(ck, lambda: {x['pkey']: json.loads(x['pvalue']) for x in rows_of(c, 'SELECT pkey,pvalue FROM params WHERE workshop=?', (ws,))})
            if p == '/api/events':
                ck = ('/api/events', batch, _db_cache_token(c))
                return self.send_cached_json(ck, lambda: rows_of(c, 'SELECT * FROM events WHERE batch=? ORDER BY id DESC LIMIT 200', (batch,)))
            if p == '/api/deliverables':
                stage = (q.get('stage') or [''])[0]
                return self.send_json(self.deliverables(batch, stage))
            if p == '/api/calibration':
                return self.send_json(self.api_calibration(c, batch))
            if p == '/api/deliverables/zip':
                if not self.sess_user(c):
                    return self.send_json({'ok': False, 'error': '请先登录后打包下载交付文件'}, 401)
                return self.send_deliverables_zip(batch)
            if p == '/api/spec':
                r = load_spec()
                w = json.load(io.open(os.path.join(ROOT, 'spec', 'workshops.json'), encoding='utf-8'))
                return self.send_json({'spec_version': r['spec_version'],
                                       'locked_rules': w['workshops'][0]['locked_rules'],
                                       'stages': STAGES})
            return self.send_json({'error': '未知接口 ' + p}, 404)
        except ValueError as e:
            return self.send_json({'error': str(e)}, 400)
        except Exception as e:
            traceback.print_exc()
            return self.send_json({'error': str(e)}, 500)
        finally:
            c.close()

    def dashboard(self, c, batch):
        db_rows = rows_of(c, 'SELECT device, raw_no FROM detail_rows WHERE batch=?', (batch,))
        reps = rows_of(c, 'SELECT * FROM reports WHERE batch=?', (batch,))
        rems = rows_of(c, 'SELECT * FROM remnants WHERE batch=?', (batch,))
        devload = {}
        if db_rows:
            source = 'db'
            for r in db_rows:
                d = r['device']
                devload[d] = devload.get(d, 0) + 1
            raw_cnt = len(set(r['raw_no'] for r in db_rows))
            cut_cnt = len(db_rows)
        elif batch == 'F502-J001':
            source = 'seed'
            seed = seed_rows()
            for r in seed:
                d = r['设备']
                devload[d] = devload.get(d, 0) + 1
            raw_cnt = len(set(r['原料编号'] for r in seed))
            cut_cnt = len(seed)
        else:
            source = 'empty'
            raw_cnt = 0
            cut_cnt = 0
        rules = load_spec()
        view = _build_dashboard_view(batch, rules)
        return {'kpi': {'原料数': raw_cnt,
                        '刀次数': cut_cnt, '设备数': len(devload),
                        '已报工': len(reps), '已登记余料': len(rems)},
                'device_load': [{'设备': k, '刀次': v} for k, v in devload.items()],
                'reports': reps, 'remnants': rems,
                'view': view,
                'source': source,
                'batch': batch, 'spec_version': rules['spec_version']}

    def deliverables(self, batch, stage):
        base = os.path.join(STORAGE, 'deliverables', batch)
        os.makedirs(base, exist_ok=True)
        out = []
        for fn in sorted(os.listdir(base)):
            fp = os.path.join(base, fn)
            if not os.path.isfile(fp): continue
            if stage and stage not in fn: continue
            out.append({'name': fn, 'size': os.path.getsize(fp),
                        'url': '/storage/deliverables/' + batch + '/' + fn,
                        'stage': stage or '', 'updated_at': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(os.path.getmtime(fp)))})
        return out

    def send_deliverables_zip(self, batch):
        base = os.path.join(STORAGE, 'deliverables', batch)
        if not os.path.isdir(base):
            return self.send_json({'error': '当前批次尚无交付文件'}, 404)
        files = [fn for fn in sorted(os.listdir(base)) if os.path.isfile(os.path.join(base, fn))]
        if not files:
            return self.send_json({'error': '当前批次尚无交付文件'}, 404)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            for fn in files:
                zf.write(os.path.join(base, fn), arcname=fn)
        data = buf.getvalue()
        from urllib.parse import quote
        fname = batch + '_deliverables.zip'
        self.send_response(200)
        self.send_header('Content-Type', 'application/zip')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Content-Disposition', "attachment; filename*=UTF-8''" + quote(fname))
        self.end_headers()
        self.wfile.write(data)

    def send_reports_export(self, c, batch):
        """导出当前批次「刀次报工明细 + 余料入库清单」双子表 Excel 台账。"""
        import openpyxl
        from openpyxl.styles import Font, PatternFill, Alignment
        drows = rows_of(c, 'SELECT * FROM detail_rows WHERE batch=? ORDER BY device,raw_no,cut_no', (batch,))
        reps = {r['rkey']: r for r in rows_of(c, 'SELECT * FROM reports WHERE batch=?', (batch,))}
        rems = {r['rkey']: r for r in rows_of(c, 'SELECT * FROM remnants WHERE batch=?', (batch,))}

        wb = openpyxl.Workbook()
        wb.remove(wb.active)
        hdr_font = Font(name='Microsoft YaHei', size=10, bold=True, color='FFFFFF')
        hdr_fill = PatternFill('solid', fgColor='1F4E78')
        body_font = Font(name='Microsoft YaHei', size=10)
        center = Alignment(horizontal='center', vertical='center')

        def _sheet(title, headers, rows):
            ws = wb.create_sheet(title=title)
            ws.append(headers)
            for idx in range(1, len(headers) + 1):
                cell = ws.cell(row=1, column=idx)
                cell.font = hdr_font; cell.fill = hdr_fill; cell.alignment = center
            for r in rows:
                ws.append(r)
            for row in ws.iter_rows(min_row=2, max_row=ws.max_row):
                for cell in row:
                    cell.font = body_font
            ws.freeze_panes = 'A2'
            for col in ws.columns:
                w = max(len(str(cell.value or '')) for cell in col)
                ws.column_dimensions[col[0].column_letter].width = min(40, max(10, int(w * 1.35) + 3))

        cut_rows = []
        raw_groups = {}
        for r in drows:
            rk = '%s|%s|%s' % (r['device'], r['raw_no'], r['cut_no'])
            rep = reps.get(rk)
            cut_rows.append([
                r['device'], r['raw_no'], r['cut_no'], r['drawing'], r['seg_len'],
                r.get('endpoint') or '', r.get('orient') or '',
                r.get('plan_start') or '', r.get('plan_end') or '',
                rep['actual_start'] if rep else '', rep['actual_end'] if rep else '',
                rep['sign'] if rep else '', rep['exception'] if rep else '',
                '已报工' if rep else '待报工',
                rep['created_at'] if rep else '', rep['operator'] if rep else '',
            ])
            gk = '%s|%s' % (r['device'], r['raw_no'])
            g = raw_groups.setdefault(gk, {
                'device': r['device'], 'raw_no': r['raw_no'], 'material': r.get('material') or '',
                'd': r.get('d') or '', 'mother_len': r.get('mother_len') or 0,
                'cuts': 0, 'remain_len': 0,
            })
            g['cuts'] += 1
            g['remain_len'] = r.get('remain_len') or 0

        _sheet('刀次报工明细',
               ['设备', '原料编号', '刀次', '图号', '下料长度', '端面', '朝向', '计划开始', '计划结束',
                '实际开始', '实际结束', '完工签字', '异常记录', '报工状态', '报工时间', '操作人'],
               cut_rows)

        rem_rows = []
        for gk, g in raw_groups.items():
            rm = rems.get(gk)
            rem_rows.append([
                g['device'], g['raw_no'], g['material'], g['d'], g['mother_len'], g['cuts'],
                g['remain_len'], rm['remnant_no'] if rm else '',
                '已登记' if rm else '待登记',
                rm['created_at'] if rm else '', rm['operator'] if rm else '',
            ])
        _sheet('余料入库清单',
               ['设备', '原料编号', '材质', 'd', '母料长', '刀次数', '末刀剩余长度', '余料入库编号', '登记状态', '登记时间', '操作人'],
               rem_rows)

        buf = io.BytesIO()
        wb.save(buf)
        return self.send_xlsx(buf.getvalue(), batch + '_报工与余料台账.xlsx')

    def parse_multipart(self):
        """解析 multipart/form-data，返回 (fields, files: name->(filename, bytes))。
        非 multipart 返回 None。原始表导入与异常 xlsx 导入共用。"""
        ct = self.headers.get('Content-Type', '')
        if 'multipart/form-data' not in ct:
            return None
        n = int(self.headers.get('Content-Length') or 0)
        if n < 0 or n > MAX_UPLOAD_BYTES:
            raise _PayloadTooLarge('上传文件超过 32MB 限制')
        raw = self.rfile.read(n)
        msg = BytesParser(policy=email_policy).parsebytes(
            b'Content-Type: ' + ct.encode() + b'\r\nMIME-Version: 1.0\r\n\r\n' + raw)
        fields, files = {}, {}
        for part in msg.iter_parts():
            cd = part.get('Content-Disposition', '')
            name = ''
            for seg in cd.split(';'):
                seg = seg.strip()
                if seg.startswith('name='): name = seg[5:].strip('"')
            fn = part.get_filename()
            payload = part.get_payload(decode=True)
            if fn: files[name] = (fn, payload)
            else: fields[name] = payload.decode('utf-8', 'replace')
        return fields, files

    def api_import(self):
        c0 = db()
        try:
            user = self.sess_user(c0)
        finally:
            c0.close()
        if not self.user_can(user, 'cut_import'):
            return self.send_json({'error': '无「%s」权限，请联系管理员开通' % auth.PERM_NAMES['cut_import']}, 403)
        parsed = self.parse_multipart()
        if parsed is None:
            return self.send_json({'error': '需要 multipart/form-data'}, 400)
        fields, files = parsed
        if 'file' not in files:
            return self.send_json({'error': '缺少 file 字段'}, 400)
        batch = _safe_batch(fields.get('batch'))
        source = fields.get('source') or 'nesting'
        fn, data = files['file']
        d = os.path.join(STORAGE, 'imports', batch)
        os.makedirs(d, exist_ok=True)
        safe = os.path.basename(fn)
        path = os.path.join(d, safe)
        io.open(path, 'wb').write(data)
        who = user['name'] if user else self.who()
        c = db()
        try:
            c.execute('INSERT INTO imports(batch,source,filename,size,path,operator,created_at) VALUES(?,?,?,?,?,?,?)',
                      (batch, source, safe, len(data), path, who, now()))
            log_event(c, batch, '导入', source + '：' + safe, who)
            c.commit()
        finally:
            c.close()
        return self.send_json({'path': path, 'filename': safe, 'size': len(data), 'sha': sha(data)})

    def api_post(self, p):
        c = db()
        try:
            user = self.sess_user(c)
            need = CUT_WRITE_PERM.get(p)
            if need and not self.user_can(user, need):
                return self.send_json({'error': '无「%s」权限，请联系管理员开通' % auth.PERM_NAMES[need]}, 403)
            if p == '/api/events' and not user:
                return self.send_json({'error': '请先登录后再记录事件'}, 403)
            b = self.body_json()
            who = user['name'] if user else self.who()
            batch = _safe_batch(b.get('batch'))
            if p == '/api/batches':
                bid = _safe_batch(b.get('name') or ('批次-' + time.strftime('%Y%m%d%H%M%S')))
                if c.execute('SELECT 1 FROM batches WHERE id=?', (bid,)).fetchone():
                    return self.send_json({'error': '批次「%s」已存在，请更换批次名称' % bid}, 409)
                c.execute('INSERT INTO batches VALUES(?,?,?,?,?,?,?)',
                          (bid, bid, b.get('workshop', 'ws_carbon'), 'active', who, now(), '1.0.0'))
                log_event(c, bid, '批次', '创建批次 ' + bid, who)
                c.commit()
                return self.send_json({'id': bid})
            if p == '/api/batches/archive':
                bid = _safe_batch(b.get('batch') or b.get('id'))
                action = (b.get('action') or 'archive').strip().lower()
                if bid == 'F502-J001':
                    return self.send_json({'error': '默认示例批次 F502-J001 不允许归档或删除'}, 400)
                if not c.execute('SELECT 1 FROM batches WHERE id=?', (bid,)).fetchone():
                    return self.send_json({'error': '批次「%s」不存在' % bid}, 404)
                if action == 'delete':
                    for tbl in ('detail_rows', 'reports', 'remnants', 'imports', 'events', 'stage_runs'):
                        c.execute('DELETE FROM %s WHERE batch=?' % tbl, (bid,))
                    c.execute('DELETE FROM batches WHERE id=?', (bid,))
                    c.commit()
                    for sub in ('imports', 'work', 'deliverables'):
                        shutil.rmtree(os.path.join(STORAGE, sub, bid), ignore_errors=True)
                    return self.send_json({'ok': True, 'batch': bid, 'action': 'delete'})
                c.execute("UPDATE batches SET status='archived' WHERE id=?", (bid,))
                log_event(c, bid, '批次', '归档批次 ' + bid, who)
                c.commit()
                return self.send_json({'ok': True, 'batch': bid, 'action': 'archive'})
            if p == '/api/reports':
                c.execute('''INSERT INTO reports(batch,rkey,actual_start,actual_end,sign,exception,operator,created_at)
VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(batch,rkey) DO UPDATE SET
actual_start=excluded.actual_start,actual_end=excluded.actual_end,sign=excluded.sign,
exception=excluded.exception,operator=excluded.operator,created_at=excluded.created_at''',
                          (batch, b.get('key'), b.get('实际开始'), b.get('实际结束'),
                           b.get('完工签字'), b.get('异常记录'), who, now()))
                log_event(c, batch, '报工', '刀次 ' + str(b.get('key')), who)
                c.commit()
                return self.send_json({'ok': True})
            if p == '/api/remnants':
                c.execute('''INSERT INTO remnants(batch,rkey,remnant_len,remnant_no,operator,created_at)
VALUES(?,?,?,?,?,?) ON CONFLICT(batch,rkey) DO UPDATE SET
remnant_no=excluded.remnant_no,operator=excluded.operator,created_at=excluded.created_at''',
                          (batch, b.get('key'), b.get('余料长度'), b.get('余料入库编号'), who, now()))
                log_event(c, batch, '余料登记', str(b.get('key')) + '：' + str(b.get('余料入库编号')), who)
                c.commit()
                return self.send_json({'ok': True})
            if p == '/api/params':
                ws = b.get('workshop') or 'ws_carbon'
                if b.get('reset'):
                    c.execute('DELETE FROM params WHERE workshop=?', (ws,))
                    log_event(c, batch, '参数', '恢复车间 %s 默认参数' % ws, who)
                    c.commit()
                    return self.send_json({'ok': True, 'reset': True, 'count': 0})
                for k, v in (b.get('values') or {}).items():
                    c.execute('''INSERT INTO params(batch,workshop,pkey,pvalue,operator,updated_at)
VALUES(?,?,?,?,?,?) ON CONFLICT(workshop,pkey) DO UPDATE SET
pvalue=excluded.pvalue,operator=excluded.operator,updated_at=excluded.updated_at''',
                              (batch, ws, k, json.dumps(v, ensure_ascii=False), who, now()))
                log_event(c, batch, '参数', '保存 %d 项参数' % len(b.get('values') or {}), who)
                c.commit()
                return self.send_json({'ok': True, 'count': len(b.get('values') or {})})
            if p == '/api/events':
                log_event(c, batch, b.get('type') or '事件', b.get('text') or '', who)
                c.commit()
                return self.send_json({'ok': True})
            if p == '/api/run':
                return self.run_stage(c, batch, b.get('stage'), who, opts=b)
            if p == '/api/run-all':
                return self.run_all_stages(c, batch, who, opts=b)
            if p == '/api/reschedule':
                return self.api_reschedule(c, batch, b, who, user)
            if p == '/api/nesting/optimize':
                return self.api_nesting_optimize(c, batch, b, who)
            return self.send_json({'error': '未知接口 ' + p}, 404)
        except Exception as e:
            traceback.print_exc()
            return self.send_json({'error': str(e)}, 500)
        finally:
            c.close()

    def _execute_stage(self, c, batch, stage, who, opts=None):
        """在已持有批次锁的前提下执行单个阶段，返回 (http_code, payload_dict)。"""
        t0 = time.time()
        base_rules = load_spec()
        base_ws_spec = json.load(io.open(os.path.join(ROOT, 'spec', 'workshops.json'), encoding='utf-8'))
        rules, ws_spec, ws_obj, params_snap = _apply_workshop_params(c, batch, base_rules, base_ws_spec)
        imp = os.path.join(STORAGE, 'imports', batch)
        work = os.path.join(STORAGE, 'work', batch)
        out = os.path.join(STORAGE, 'deliverables', batch)
        for d in (work, out): os.makedirs(d, exist_ok=True)

        def default_of(name):
            local = os.path.join(imp, name)
            return local if os.path.isfile(local) else os.path.join(ROOT, name)

        gens = 0
        stop_cond = ''
        detail_synced = 0
        frozen_applied = []
        try:
            if stage in ('column-prep', 'aps-schedule'):
                tray, tray_err = _resolve_import_file(c, batch, imp, 'tray', work=work)
                if tray_err:
                    return 400, {'error': tray_err}
            else:
                tray = None

            if stage == 'column-prep':
                src, src_err = _resolve_import_file(c, batch, imp, 'nesting', work=work)
                if src_err:
                    return 400, {'error': src_err}
                dst = os.path.join(work, '列已准备.xlsx')
                shutil.copyfile(src, dst)
                column_prep.prepare(dst, tray, dst, rules)
                files = [dst]
            elif stage == 'din-calc':
                src = os.path.join(work, '列已准备.xlsx')
                if not os.path.isfile(src):
                    if batch == 'F502-J001':
                        src = default_of('F502套料清单J001_列已准备.xlsx')
                    else:
                        return 400, {'error': '请先执行列准备（column-prep）阶段'}
                dst = os.path.join(work, 'DIN已计算.xlsx')
                led = os.path.join(work, 'DIN核算清单.xlsx')
                din_calc.main(src, dst, led, rules)
                files = [dst, led]
            elif stage == 'aps-schedule':
                src = os.path.join(work, 'DIN已计算.xlsx')
                if not os.path.isfile(src):
                    if batch == 'F502-J001':
                        src = default_of('F502套料清单J001_DIN已计算_直切口径.xlsx')
                    else:
                        return 400, {'error': '请先执行 DIN 核算（din-calc）阶段'}
                dst = os.path.join(work, 'aps_result.json')
                aps_xlsx = os.path.join(work, 'APS排程复核底稿.xlsx')
                frozen_raws = _completed_raws_of_batch(c, batch) if (opts or {}).get('freeze_completed') else None
                aps_out = aps_schedule.main(src, tray, dst, rules=rules, ws_spec=ws_spec,
                                            workshop=ws_obj, batch_name=batch,
                                            frozen_raws=frozen_raws)
                aps_schedule.write_aps_workbook(aps_out, aps_xlsx, rules)
                gens = int(aps_out.get('generations') or 0)
                stop_cond = str(aps_out.get('stop') or '')
                _, detail_synced = _sync_detail_rows(c, batch, dst, rules)
                frozen_applied = aps_out.get('frozen_raws') or []
                files = [dst, aps_xlsx]
            else:
                src = os.path.join(work, 'aps_result.json')
                if not os.path.isfile(src):
                    return 400, {'error': '请先执行 APS 排程阶段'}
                dst = os.path.join(work, '工人版派工单.xlsx')
                worker_sheet.main(src, dst, rules)
                _, detail_synced = _sync_detail_rows(c, batch, src, rules)
                files = [dst]
            for f in files:
                shutil.copyfile(f, os.path.join(out, os.path.basename(f)))
            dur = int((time.time() - t0) * 1000)
            input_sha = sha(io.open(files[0], 'rb').read())
            summary = {'stage': stage, 'files': [os.path.basename(f) for f in files],
                       'batch': batch, 'duration_ms': dur}
            if detail_synced:
                summary['detail_rows'] = detail_synced
            c.execute('''INSERT INTO stage_runs(batch,stage,engine,input_sha,spec_version,params_snapshot,
seed,generations,stop_cond,result,status,duration_ms,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                      (batch, stage, 'python -m engine', input_sha, rules['spec_version'],
                       json.dumps(params_snap, ensure_ascii=False), '20261209', gens, stop_cond,
                       json.dumps(summary, ensure_ascii=False), 'success', dur, now()))
            log_event(c, batch, '执行', stage + ' 阶段计算完成，耗时 ' + str(dur) + ' ms', who)
            c.commit()
            return 200, {'ok': True, 'stage': stage, 'batch': batch,
                         'files': summary['files'], 'duration_ms': dur,
                         'detail_rows': detail_synced,
                         'frozen_raws': frozen_applied,
                         'frozen_count': len(frozen_applied)}
        except Exception as e:
            traceback.print_exc()
            dur = int((time.time() - t0) * 1000)
            c.execute('''INSERT INTO stage_runs(batch,stage,engine,input_sha,spec_version,params_snapshot,
seed,generations,stop_cond,result,status,duration_ms,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                      (batch, stage, 'python -m engine', '', rules['spec_version'],
                       json.dumps(params_snap, ensure_ascii=False), '', 0, '',
                       json.dumps({'error': str(e)}, ensure_ascii=False), 'failed', dur, now()))
            log_event(c, batch, '执行', stage + ' 阶段失败：' + str(e), who)
            c.commit()
            return 500, {'error': str(e)}

    def api_calibration(self, c, batch):
        """实测节拍自校准：聚合已报工实际起止与理论产能，输出指数平滑校准建议。"""
        ws_spec = json.load(io.open(os.path.join(ROOT, 'spec', 'workshops.json'), encoding='utf-8'))
        devs = {d['name']: d['vals']['rate'] for d in ws_spec['workshops'][0]['devices']}
        reps = rows_of(c, 'SELECT * FROM reports WHERE batch=?', (batch,))
        drows = rows_of(c, 'SELECT * FROM detail_rows WHERE batch=?', (batch,))
        row_map = {('%s|%s|%s' % (r.get('device'), r.get('raw_no'), r.get('cut_no'))): r for r in drows}

        def to_min(s):
            if not s or ':' not in str(s):
                return None
            parts = str(s).strip().split()[-1].split(':')
            try:
                return int(parts[0]) * 60 + int(parts[1])
            except (ValueError, IndexError):
                return None

        by_dev = {}
        for rep in reps:
            t1, t2 = to_min(rep.get('actual_start')), to_min(rep.get('actual_end'))
            if t1 is None or t2 is None or t2 <= t1:
                continue
            rkey = str(rep.get('rkey') or '')
            dr = row_map.get(rkey)
            dev = (dr.get('device') if dr else (rkey.split('|')[0] or '未知设备'))
            base_dev = str(dev).split('#')[0]
            obs = by_dev.setdefault(base_dev, {'samples': 0, 'total_min': 0, 'est_din': 0.0})
            obs['samples'] += 1
            obs['total_min'] += (t2 - t1)
            est = 2.0
            if dr:
                try:
                    est = float(dr.get('d') or 2.0)
                except (TypeError, ValueError):
                    est = 2.0
            obs['est_din'] += est

        alpha = 0.3
        items = []
        for dev, theo_rate in devs.items():
            obs = by_dev.get(dev)
            if obs and obs['total_min'] > 0:
                actual_8h = round(obs['est_din'] / (obs['total_min'] / 480.0), 1)
                smoothed = round((1 - alpha) * theo_rate + alpha * actual_8h, 1)
                drift_pct = round(100.0 * (actual_8h - theo_rate) / theo_rate, 1) if theo_rate else 0.0
            else:
                actual_8h, smoothed, drift_pct = None, theo_rate, 0.0
            items.append({
                'device': dev, 'theoretical_8h_din': theo_rate,
                'observed_samples': obs['samples'] if obs else 0,
                'observed_8h_din': actual_8h, 'recommended_8h_din': smoothed,
                'drift_pct': drift_pct,
            })
        return {'ok': True, 'batch': batch, 'alpha': alpha, 'devices': items}

    def api_nesting_optimize(self, c, batch, b, who):
        """余料库闭环 1D-CSP 联合套料优化接口（可选能力，缺 OR-Tools 时友好报错）。"""
        t0 = time.time()
        segs = b.get('segments') or []
        rems = b.get('remnants')
        if rems is None:
            db_rems = rows_of(c, 'SELECT * FROM remnants WHERE batch=?', (batch,))
            rems = [{'id': r.get('remnant_no') or r.get('rkey'),
                     'len_mm': float(r.get('remnant_len') or 0),
                     'd': float(b.get('default_d') or 3),
                     'mat': str(b.get('default_mat') or 'Smls')}
                    for r in db_rems if float(r.get('remnant_len') or 0) >= 500]
        try:
            res = remnant_nesting.optimize_batch(
                segs, remnants_all=rems,
                stock_length_mm=float(b.get('stock_length_mm') or 6000),
                kerf_mm=float(b.get('kerf_mm') or 3),
                min_reusable_mm=float(b.get('min_reusable_mm') or 500),
                tray_mix_penalty=float(b.get('tray_mix_penalty') or 500),
                time_limit_sec=float(b.get('time_limit_sec') or 3.0))
        except RuntimeError as e:
            return self.send_json({'ok': False, 'error': str(e)}, 503)
        dur = int((time.time() - t0) * 1000)
        log_event(c, batch, '余料套料', '1D-CSP 联合套料完成，节省新钢材 %.1f%% (%d ms)' %
                  (res.get('new_steel_saving_pct', 0), dur), who)
        c.commit()
        res['duration_ms'] = dur
        return self.send_json(res)

    def api_reschedule(self, c, batch, b, who, user=None):
        """异常驱动的 Rolling Horizon 滚动重排（caliber='exact'，缺 OR-Tools/超时自动回退默认路径）。"""
        lk = _batch_lock(batch)
        if not lk.acquire(blocking=False):
            return self.send_json({'error': '批次「%s」正在执行计算，请稍后重试' % batch}, 409)
        t0 = time.time()
        try:
            base_rules = load_spec()
            base_ws = json.load(io.open(os.path.join(ROOT, 'spec', 'workshops.json'), encoding='utf-8'))
            rules, ws_spec, ws_obj, _ = _apply_workshop_params(c, batch, base_rules, base_ws)
            imp = os.path.join(STORAGE, 'imports', batch)
            work = os.path.join(STORAGE, 'work', batch)
            os.makedirs(work, exist_ok=True)
            tray, tray_err = _resolve_import_file(c, batch, imp, 'tray', work=work)
            if tray_err:
                return self.send_json({'error': tray_err}, 400)
            src = os.path.join(work, 'DIN已计算.xlsx')
            if not os.path.isfile(src):
                if batch == 'F502-J001':
                    local = os.path.join(imp, 'F502套料清单J001_DIN已计算_直切口径.xlsx')
                    src = local if os.path.isfile(local) else os.path.join(
                        ROOT, 'F502套料清单J001_DIN已计算_直切口径.xlsx')
                else:
                    return self.send_json({'error': '请先执行 DIN 核算（din-calc）阶段'}, 400)
            dst = os.path.join(work, 'aps_result.json')
            prev_assigns = None
            if os.path.isfile(dst):
                try:
                    prev_assigns = json.load(io.open(dst, encoding='utf-8')).get('assigns')
                except Exception:
                    prev_assigns = None
            downtime = b.get('downtime_windows') or []
            frozen = _completed_raws_of_batch(c, batch) if b.get('freeze_completed') else None
            out = aps_schedule.main(
                src, tray, dst, rules=rules, ws_spec=ws_spec, workshop=ws_obj, batch_name=batch,
                frozen_raws=frozen, caliber='exact', plan_date=b.get('plan_date'),
                downtime_windows=downtime, previous_assigns=prev_assigns,
                time_limit_sec=float(b.get('time_limit_sec') or 3.0))

            dur = int((time.time() - t0) * 1000)
            detail_synced = 0
            if out.get('constraints_pass'):
                _, detail_synced = _sync_detail_rows(c, batch, dst, rules)
                aps_xlsx = os.path.join(work, 'APS排程复核底稿.xlsx')
                aps_schedule.write_aps_workbook(out, aps_xlsx, rules)
            log_event(c, batch, '滚动重排', 'CP-SAT 滚动重排(%s/%s)，停机窗 %d 个，耗时 %d ms' %
                      (out.get('caliber_used'), out.get('solver_status') or '-', len(downtime), dur), who)
            c.commit()
            reasons = out.get('infeasible_reasons') or []
            if not reasons and out.get('constraint_fails'):
                for k, v in out['constraint_fails'].items():
                    for x in (v if isinstance(v, list) else [v]):
                        reasons.append('%s: %s' % (k, x))
            tray_late = {td['tray']: td.get('late_min', 0) for td in (out.get('tray_details') or [])}
            return self.send_json({
                'ok': bool(out.get('constraints_pass')),
                'batch': batch,
                'caliber': out.get('caliber'), 'caliber_used': out.get('caliber_used'),
                'fallback_reason': out.get('fallback_reason'),
                'solver_status': out.get('solver_status'),
                'constraints_pass': out.get('constraints_pass'),
                'constraint_fails': out.get('constraint_fails') or {},
                'infeasible_reasons': reasons,
                'max_finish': out.get('max_finish'),
                'days_used': out.get('days_used'),
                'overtime_total_min': out.get('overtime_total_min'),
                'spool_total_wait_min': out.get('spool_total_wait_min'),
                'tray_kit': out.get('tray_kit'),
                'tray_late_min': tray_late,
                'detail_synced': detail_synced,
                'duration_ms': dur,
            })
        finally:
            lk.release()

    def run_stage(self, c, batch, stage, who, opts=None):
        if stage not in STAGES:
            return self.send_json({'error': '未知阶段 ' + str(stage)}, 400)
        lk = _batch_lock(batch)
        if not lk.acquire(blocking=False):
            return self.send_json({'error': '批次「%s」正在执行计算，请稍后重试' % batch}, 409)
        try:
            code, payload = self._execute_stage(c, batch, stage, who, opts=opts)
            return self.send_json(payload, code)
        finally:
            lk.release()

    def run_all_stages(self, c, batch, who, opts=None):
        lk = _batch_lock(batch)
        if not lk.acquire(blocking=False):
            return self.send_json({'error': '批次「%s」正在执行计算，请稍后重试' % batch}, 409)
        t0 = time.time()
        done = []
        try:
            for stg in STAGES:
                code, payload = self._execute_stage(c, batch, stg, who, opts=opts)
                if code != 200:
                    return self.send_json({
                        'ok': False, 'batch': batch, 'failed_stage': stg,
                        'error': payload.get('error', '阶段执行失败'),
                        'completed_stages': done,
                    }, code)
                done.append(payload)
            total_ms = int((time.time() - t0) * 1000)
            frozen_cnt = next((x.get('frozen_count', 0) for x in done if x.get('stage') == 'aps-schedule'), 0)
            return self.send_json({
                'ok': True, 'batch': batch, 'stages': done,
                'total_ms': total_ms, 'frozen_count': frozen_cnt,
            })
        finally:
            lk.release()


    def open_get(self, p, q):
        ok, code, err = integrations.verify_api_token(self.headers)
        if not ok:
            return self.send_json({'ok': False, 'error': err}, code)
        c = db()
        try:
            if p == '/api/open/batches':
                inc = (q.get('include_archived') or [''])[0] == '1'
                sql = 'SELECT * FROM batches ORDER BY created_at DESC' if inc else "SELECT * FROM batches WHERE COALESCE(status,'active')!='archived' ORDER BY created_at DESC"
                return self.send_json({'ok': True, 'batches': rows_of(c, sql)})
            batch = _safe_batch((q.get('batch') or [''])[0])
            if p == '/api/open/schedule':
                rules = load_spec()
                view = _build_dashboard_view(batch, rules)
                drows = rows_of(c, 'SELECT * FROM detail_rows WHERE batch=? ORDER BY device,raw_no,cut_no', (batch,))
                return self.send_json({'ok': True, 'batch': batch, 'view': view, 'detail_rows': drows})
            if p == '/api/open/reports':
                drows = rows_of(c, 'SELECT * FROM detail_rows WHERE batch=? ORDER BY device,raw_no,cut_no', (batch,))
                reps = rows_of(c, 'SELECT * FROM reports WHERE batch=? ORDER BY id DESC', (batch,))
                rems = rows_of(c, 'SELECT * FROM remnants WHERE batch=? ORDER BY id DESC', (batch,))
                return self.send_json({
                    'ok': True, 'batch': batch,
                    'total_cuts': len(drows), 'reported_cuts': len(reps),
                    'reports': reps, 'remnants': rems,
                })
            return self.send_json({'ok': False, 'error': '未知开放接口 ' + p}, 404)
        except ValueError as e:
            return self.send_json({'ok': False, 'error': str(e)}, 400)
        finally:
            c.close()

    def open_post(self, p):
        ok, code, err = integrations.verify_api_token(self.headers)
        if not ok:
            return self.send_json({'ok': False, 'error': err}, code)
        if p != '/api/open/reports':
            return self.send_json({'ok': False, 'error': '未知开放接口 ' + p}, 404)
        b = self.body_json()
        batch = _safe_batch(b.get('batch'))
        who = str(b.get('operator') or b.get('sign') or 'MES_API').strip() or 'MES_API'
        kind = (b.get('kind') or 'cut').strip().lower()
        c = db()
        try:
            if kind == 'remnant':
                rkey = (b.get('key') or '').strip()
                if not rkey and b.get('device') and b.get('raw_no'):
                    rkey = '%s|%s' % (b['device'], b['raw_no'])
                rem_no = str(b.get('remnant_no') or b.get('余料入库编号') or '').strip()
                if not rkey or not rem_no:
                    return self.send_json({'ok': False, 'error': '缺少 key(或 device+raw_no) 或 remnant_no'}, 400)
                rem_len = float(b.get('remnant_len') if b.get('remnant_len') is not None else (b.get('余料长度') or 0))
                c.execute('''INSERT INTO remnants(batch,rkey,remnant_len,remnant_no,operator,created_at)
VALUES(?,?,?,?,?,?) ON CONFLICT(batch,rkey) DO UPDATE SET
remnant_no=excluded.remnant_no,operator=excluded.operator,created_at=excluded.created_at''',
                          (batch, rkey, rem_len, rem_no, who, now()))
                log_event(c, batch, '余料登记', '[API] %s：%s' % (rkey, rem_no), who)
                c.commit()
                return self.send_json({'ok': True, 'kind': 'remnant', 'batch': batch, 'key': rkey})
            rkey = (b.get('key') or '').strip()
            if not rkey and b.get('device') and b.get('raw_no') and b.get('cut_no') is not None:
                rkey = '%s|%s|%s' % (b['device'], b['raw_no'], b['cut_no'])
            if not rkey:
                return self.send_json({'ok': False, 'error': '缺少 key 或 (device, raw_no, cut_no)'}, 400)
            a_start = str(b.get('actual_start') or b.get('实际开始') or '').strip()
            a_end = str(b.get('actual_end') or b.get('实际结束') or '').strip()
            sign = str(b.get('sign') or b.get('完工签字') or who).strip()
            exc_txt = str(b.get('exception') or b.get('异常记录') or '').strip()
            c.execute('''INSERT INTO reports(batch,rkey,actual_start,actual_end,sign,exception,operator,created_at)
VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(batch,rkey) DO UPDATE SET
actual_start=excluded.actual_start,actual_end=excluded.actual_end,sign=excluded.sign,
exception=excluded.exception,operator=excluded.operator,created_at=excluded.created_at''',
                      (batch, rkey, a_start, a_end, sign, exc_txt, who, now()))
            log_event(c, batch, '报工', '[API] 刀次 ' + rkey, who)
            c.commit()
            return self.send_json({'ok': True, 'kind': 'cut', 'batch': batch, 'key': rkey})
        finally:
            c.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--port', type=int, default=int(os.environ.get('PORT', '8787')))
    a = ap.parse_args()
    init_db()
    class _FastHTTPServer(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    srv = _FastHTTPServer(('0.0.0.0', a.port), Handler)

    stop_evt = threading.Event()
    integrations.start_background_scheduler(db, lambda: STORAGE, lambda: DB_PATH, stop_evt)

    def _graceful_stop(signum, _frame):
        print('收到退出信号 (%s)，等待在途计算完成后优雅停机...' % signum, flush=True)
        stop_evt.set()
        threading.Thread(target=srv.shutdown, daemon=True).start()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, _graceful_stop)
        except Exception:
            pass

    print('APS 云端后端已启动: http://0.0.0.0:%d' % a.port, flush=True)
    print('接口前缀 /api，契约 spec/cloud-contract.json，四阶段', STAGES, flush=True)
    try:
        srv.serve_forever()
    finally:
        stop_evt.set()
        with _BATCH_LOCKS_GUARD:
            active_locks = list(_BATCH_LOCKS.values())
        for lk in active_locks:
            if lk.acquire(timeout=30):
                lk.release()
        srv.server_close()
        print('APS 服务已安全停止', flush=True)


if __name__ == '__main__':
    main()
