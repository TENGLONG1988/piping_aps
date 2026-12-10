# -*- coding: utf-8 -*-
"""APS 云端后端服务：实现 spec/cloud-contract.json 的 14 个接口。

本地开发用 SQLite（标准库），部署到带后端的应用时可把 DB 层换成 PostgreSQL，
接口契约与引擎调用不变。RLS 以 SQL 显式定义，见 schema.sql。

启动: python -m server --port 8787
网页 aps_web/index.html 由本服务同源托管，/api 与前端同域，无需跨域配置。
"""
import os, sys, json, io, sqlite3, hashlib, time, shutil, argparse, traceback, mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
from email.parser import BytesParser
from email.policy import default as email_policy

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, 'aps_web')
STORAGE = os.path.join(ROOT, 'storage')
DB_PATH = os.path.join(STORAGE, 'aps.db')
sys.path.insert(0, ROOT)

from engine import column_prep, din_calc, aps_schedule, worker_sheet, remnant_nesting, load_spec
from engine import __main__ as engine_main
from server import exc

CONTRACT = json.load(io.open(os.path.join(ROOT, 'spec', 'cloud-contract.json'), encoding='utf-8'))
STAGES = [s['id'] for s in json.load(io.open(os.path.join(ROOT, 'spec', 'pipeline.json'), encoding='utf-8'))['stages']]


def db():
    os.makedirs(STORAGE, exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA journal_mode=WAL')
    return c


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
''')
    if not c.execute('SELECT 1 FROM batches LIMIT 1').fetchone():
        c.execute('INSERT INTO batches VALUES(?,?,?,?,?,?,?)',
                  ('F502-J001', 'F502 / J001', 'ws_carbon', 'active', '系统', now(), '1.0.0'))
    exc.init_exc_db(c)
    exc.migrate_legacy(c, os.path.join(ROOT, 'APS异常看板', 'data', 'exceptions.db'))
    c.commit()
    c.close()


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
    """从 seed.js 载入派工明细，用于报工表与看板。"""
    s = io.open(os.path.join(WEB, 'seed.js'), encoding='utf-8').read()
    d = json.loads(s[s.find('=') + 1:].strip().rstrip(';'))
    return d['派工明细']


class Handler(BaseHTTPRequestHandler):
    server_version = 'APSCloud/1.0'

    def log_message(self, *a):
        pass

    def send_json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(b)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(b)

    def send_file(self, path):
        if not os.path.isfile(path):
            return self.send_json({'error': '文件不存在'}, 404)
        ct = mimetypes.guess_type(path)[0] or 'application/octet-stream'
        if ct.startswith('text/') or ct in ('application/javascript', 'application/json'):
            ct += '; charset=utf-8'
        b = io.open(path, 'rb').read()
        self.send_response(200)
        self.send_header('Content-Type', ct)
        self.send_header('Content-Length', str(len(b)))
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.wfile.write(b)

    def body_json(self):
        n = int(self.headers.get('Content-Length') or 0)
        return json.loads(self.rfile.read(n) or b'{}')

    def who(self):
        # 云端部署时由内置身份认证注入；本地开发回落为固定身份
        return self.headers.get('X-User-Name') or '当前登录用户'

    def do_GET(self):
        u = urlparse(self.path)
        p, q = u.path, parse_qs(u.query)
        if p.startswith('/api/exc/'):
            c = db()
            try:
                return self.exc_get(p, q, c)
            finally:
                c.close()
        if p.startswith('/api/'):
            return self.api_get(p, q)
        if p == '/': p = '/index.html'
        rel = p.lstrip('/')
        if rel.startswith('storage/'):
            return self.send_file(os.path.join(ROOT, rel))
        return self.send_file(os.path.join(WEB, rel))

    def do_POST(self):
        u = urlparse(self.path)
        if u.path == '/api/import':
            return self.api_import()
        if u.path.startswith('/api/exc/'):
            c = db()
            try:
                return self.exc_post(u.path, self.body_json(), c, self.who())
            except Exception as e:
                traceback.print_exc()
                return self.send_json({'error': str(e)}, 500)
            finally:
                c.close()
        return self.api_post(u.path)

    def send_xlsx(self, data, filename):
        from urllib.parse import quote
        b = data
        self.send_response(200)
        self.send_header('Content-Type', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        self.send_header('Content-Length', str(len(b)))
        self.send_header('Content-Disposition', "attachment; filename*=UTF-8''" + quote(filename))
        self.end_headers()
        self.wfile.write(b)

    def exc_get(self, p, q, c):
        if p == '/api/exc/meta':
            return self.send_json({'fields': exc.FIELDS, 'cats': exc.CAT1, 'statuses': exc.STATUS})
        if p == '/api/exc/list':
            return self.send_json({'ok': True, 'rows': exc.all_rows(c, (q.get('q') or [''])[0])})
        if p == '/api/exc/export':
            return self.send_xlsx(exc.build_export_xlsx(exc.all_rows(c)), '异常明细.xlsx')
        if p == '/api/exc/template':
            return self.send_xlsx(exc.build_template_xlsx(), '异常导入表头模板.xlsx')
        if p == '/api/exc/sync_status':
            return self.send_json({'summary': {'ok': True, 'time': '', 'added': 0,
                                               'updated': 0, 'unchanged': 0, 'total': 0}, 'failed': []})
        return self.send_json({'error': '未知接口 ' + p}, 404)

    def exc_post(self, p, b, c, who):
        INS = 'INSERT INTO exceptions(raise_date,raiser,pipe_no,cat1,cat2,descr,solver,due_date,status,done_date,solve_days,progress,note,creator,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)'
        UPD = 'UPDATE exceptions SET raise_date=?,raiser=?,pipe_no=?,cat1=?,cat2=?,descr=?,solver=?,due_date=?,status=?,done_date=?,solve_days=?,progress=?,note=?,creator=?,created_at=?,updated_at=? WHERE id=?'
        if p == '/api/exc/create':
            rec = b.get('rec', {})
            errs = exc.validate(rec, require_all=True)
            if errs:
                return self.send_json({'ok': False, 'errs': errs}, 400)
            rec = dict(rec); rec['creator'] = who
            c.execute(INS, exc.to_row(rec))
            c.commit()
            return self.send_json({'ok': True})
        if p == '/api/exc/import':
            ok, fail = 0, []
            for i, rec in enumerate(b.get('recs', []), start=1):
                errs = exc.validate(rec, require_all=True)
                if errs:
                    fail.append({'row': i, 'pipe_no': exc.norm(rec.get('管段号')),
                                 'raise_date': exc.date10(rec.get('提出日期')), 'errs': errs})
                    continue
                rec = dict(rec); rec['creator'] = who
                try:
                    c.execute(INS, exc.to_row(rec)); ok += 1
                except Exception as e:
                    fail.append({'row': i, 'pipe_no': exc.norm(rec.get('管段号')), 'errs': [str(e)]})
            c.commit()
            return self.send_json({'ok': True, 'added': ok, 'failed': fail})
        if p == '/api/exc/update':
            rid = exc.norm(b.get('id'))
            patch = dict(b.get('patch', {}))
            patch.pop('处理状态', None)
            errs = exc.validate(patch, partial=True)
            if errs:
                return self.send_json({'ok': False, 'errs': errs}, 400)
            r = c.execute('SELECT * FROM exceptions WHERE id=?', (rid,)).fetchone()
            if not r:
                return self.send_json({'ok': False, 'errs': ['记录不存在']}, 404)
            base = exc.row_to_dict(r)
            merged = {k: base.get(k, '') for k in exc.FIELDS}
            merged.update(patch)
            merged['creator'] = base.get('creator', '')
            c.execute(UPD, exc.to_row(merged, base=base) + (rid,))
            c.commit()
            return self.send_json({'ok': True})
        if p == '/api/exc/close':
            ids = b.get('ids', [])
            note, solver = exc.norm(b.get('note')), exc.norm(b.get('owner'))
            if not ids:
                return self.send_json({'ok': False, 'errs': ['未选择记录']}, 400)
            qs = ','.join('?' * len(ids))
            rows = c.execute('SELECT * FROM exceptions WHERE id IN (%s)' % qs, ids).fetchall()
            n = 0
            for r in rows:
                base = exc.row_to_dict(r)
                if base.get('done_date'):
                    continue
                merged = {k: base.get(k, '') for k in exc.FIELDS}
                merged['实际完成日期'] = exc.now()[:10]
                if note:
                    merged['进展'] = (exc.norm(merged.get('进展')) + '；' + note).strip('；')
                if solver:
                    merged['解决人'] = solver
                merged['creator'] = base.get('creator', '')
                c.execute(UPD, exc.to_row(merged, base=base) + (r[0],))
                n += 1
            c.commit()
            return self.send_json({'ok': True, 'closed': n})
        if p == '/api/exc/delete':
            ids = b.get('ids', [])
            if not ids:
                return self.send_json({'ok': False, 'errs': ['未选择记录']}, 400)
            c.execute('DELETE FROM exceptions WHERE id IN (%s)' % ','.join('?' * len(ids)), ids)
            c.commit()
            return self.send_json({'ok': True, 'deleted': len(ids)})
        if p == '/api/exc/sync_online':
            return self.send_json({'ok': True, 'added': 0, 'updated': 0,
                                   'unchanged': 0, 'total': 0, 'failed': [],
                                   'note': '云端部署后由应用侧定时同步在线表格'})
        return self.send_json({'error': '未知接口 ' + p}, 404)

    def api_get(self, p, q):
        c = db()
        try:
            batch = (q.get('batch') or [''])[0] or 'F502-J001'
            who = self.who()
            if p == '/api/me':
                return self.send_json({'name': who, 'role': 'planner', 'workshop': 'ws_carbon'})
            if p == '/api/batches':
                return self.send_json(rows_of(c, 'SELECT * FROM batches ORDER BY created_at DESC'))
            if p == '/api/dashboard':
                return self.send_json(self.dashboard(c, batch))
            if p == '/api/rows':
                device = (q.get('device') or [''])[0]
                sql = 'SELECT * FROM detail_rows WHERE batch=?'
                a = [batch]
                if device:
                    sql += ' AND device=?'; a.append(device)
                rs = rows_of(c, sql + ' ORDER BY device,raw_no,cut_no', a)
                if not rs:
                    rs = seed_rows()
                return self.send_json(rs)
            if p == '/api/params':
                ws = (q.get('workshop') or ['ws_carbon'])[0]
                rs = rows_of(c, 'SELECT pkey,pvalue FROM params WHERE workshop=?', (ws,))
                return self.send_json({x['pkey']: json.loads(x['pvalue']) for x in rs})
            if p == '/api/events':
                return self.send_json(rows_of(c, 'SELECT * FROM events WHERE batch=? ORDER BY id DESC LIMIT 200', (batch,)))
            if p == '/api/deliverables':
                stage = (q.get('stage') or [''])[0]
                return self.send_json(self.deliverables(batch, stage))
            if p == '/api/calibration':
                return self.send_json(self.api_calibration(c, batch))
            if p == '/api/spec':
                r = load_spec()
                w = json.load(io.open(os.path.join(ROOT, 'spec', 'workshops.json'), encoding='utf-8'))
                return self.send_json({'spec_version': r['spec_version'],
                                       'locked_rules': w['workshops'][0]['locked_rules'],
                                       'stages': STAGES})
            return self.send_json({'error': '未知接口 ' + p}, 404)
        except Exception as e:
            traceback.print_exc()
            return self.send_json({'error': str(e)}, 500)
        finally:
            c.close()

    def dashboard(self, c, batch):
        db_rows = rows_of(c, 'SELECT * FROM detail_rows WHERE batch=?', (batch,))
        if db_rows:
            rows = [{'设备': r['device'], '原料编号': r['raw_no']} for r in db_rows]
            source_mode = 'database'
        elif batch == 'F502-J001':
            rows = seed_rows()
            source_mode = 'seed_fallback'
        else:
            rows = []
            source_mode = 'database'
        reps = rows_of(c, 'SELECT * FROM reports WHERE batch=?', (batch,))
        rems = rows_of(c, 'SELECT * FROM remnants WHERE batch=?', (batch,))
        devload = {}
        for r in rows:
            d = r['设备']
            devload[d] = devload.get(d, 0) + 1
        return {'kpi': {'原料数': len(set(r['原料编号'] for r in rows)),
                        '刀次数': len(rows), '设备数': len(devload),
                        '已报工': len(reps), '已登记余料': len(rems)},
                'device_load': [{'设备': k, '刀次': v} for k, v in devload.items()],
                'reports': reps, 'remnants': rems,
                'data_source': source_mode,
                'batch': batch, 'spec_version': load_spec()['spec_version']}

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

    def api_import(self):
        ct = self.headers.get('Content-Type', '')
        if 'multipart/form-data' not in ct:
            return self.send_json({'error': '需要 multipart/form-data'}, 400)
        n = int(self.headers.get('Content-Length') or 0)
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
        if 'file' not in files:
            return self.send_json({'error': '缺少 file 字段'}, 400)
        batch = fields.get('batch') or 'F502-J001'
        source = fields.get('source') or 'nesting'
        fn, data = files['file']
        d = os.path.join(STORAGE, 'imports', batch)
        os.makedirs(d, exist_ok=True)
        safe = os.path.basename(fn)
        path = os.path.join(d, safe)
        io.open(path, 'wb').write(data)
        c = db()
        try:
            c.execute('INSERT INTO imports(batch,source,filename,size,path,operator,created_at) VALUES(?,?,?,?,?,?,?)',
                      (batch, source, safe, len(data), path, self.who(), now()))
            log_event(c, batch, '导入', source + '：' + safe, self.who())
            c.commit()
        finally:
            c.close()
        return self.send_json({'path': path, 'filename': safe, 'size': len(data), 'sha': sha(data)})

    def api_post(self, p):
        c = db()
        try:
            b = self.body_json()
            who = self.who()
            batch = b.get('batch') or 'F502-J001'
            if p == '/api/batches':
                bid = b.get('name') or ('批次-' + time.strftime('%Y%m%d%H%M%S'))
                c.execute('INSERT INTO batches VALUES(?,?,?,?,?,?,?)',
                          (bid, bid, b.get('workshop', 'ws_carbon'), 'active', who, now(), '1.0.0'))
                c.commit()
                return self.send_json({'id': bid})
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
                return self.run_stage(c, batch, b.get('stage'), who)
            if p == '/api/reschedule':
                return self.api_reschedule(c, batch, b, who)
            if p == '/api/nesting/optimize':
                return self.api_nesting_optimize(c, batch, b, who)
            return self.send_json({'error': '未知接口 ' + p}, 404)
        except Exception as e:
            traceback.print_exc()
            return self.send_json({'error': str(e)}, 500)
        finally:
            c.close()



    def api_calibration(self, c, batch):
        """实测节拍自校准：聚合已报工 actual_start/actual_end 与理论产能，输出指数平滑校准建议。"""
        ws_spec = json.load(io.open(os.path.join(ROOT, 'spec', 'workshops.json'), encoding='utf-8'))
        devs = {d['name']: d['vals']['rate'] for d in ws_spec['workshops'][0]['devices']}
        reps = rows_of(c, 'SELECT * FROM reports WHERE batch=?', (batch,))
        drows = rows_of(c, 'SELECT * FROM detail_rows WHERE batch=?', (batch,))
        row_map = {('%s|%s|%s' % (r['device'], r['raw_no'], r['cut_no'])): r for r in drows}

        def to_min(s):
            if not s or ':' not in str(s): return None
            parts = str(s).strip().split()[-1].split(':')
            try: return int(parts[0]) * 60 + int(parts[1])
            except Exception: return None

        by_dev = {}
        for rep in reps:
            t1, t2 = to_min(rep.get('actual_start')), to_min(rep.get('actual_end'))
            if t1 is None or t2 is None or t2 <= t1:
                continue
            dr = row_map.get(rep.get('rkey') or '')
            dev = dr['device'] if dr else (str(rep.get('rkey') or '').split('|')[0] or '未知设备')
            base_dev = dev.split('#')[0]
            obs = by_dev.setdefault(base_dev, {'samples': 0, 'total_min': 0, 'est_din': 0.0})
            obs['samples'] += 1
            obs['total_min'] += (t2 - t1)
            obs['est_din'] += float(rep.get('din') or 2.0)

        alpha = 0.3
        items = []
        for dev, theo_rate in devs.items():
            obs = by_dev.get(dev)
            if obs and obs['total_min'] > 0:
                actual_8h = round(obs['est_din'] / (obs['total_min'] / 480.0), 1)
                smoothed = round((1 - alpha) * theo_rate + alpha * actual_8h, 1)
                drift_pct = round(100.0 * (actual_8h - theo_rate) / theo_rate, 1)
            else:
                actual_8h, smoothed, drift_pct = None, theo_rate, 0.0
            items.append({
                'device': dev, 'theoretical_8h_din': theo_rate,
                'observed_samples': obs['samples'] if obs else 0,
                'observed_8h_din': actual_8h, 'recommended_8h_din': smoothed,
                'drift_pct': drift_pct,
            })
        return {'batch': batch, 'alpha': alpha, 'devices': items}

    def api_nesting_optimize(self, c, batch, b, who):
        """余料库闭环 1D-CSP 联合套料优化接口。"""
        t0 = time.time()
        segs = b.get('segments') or []
        rems = b.get('remnants')
        if rems is None:
            # 默认读取数据库已登记余料库
            db_rems = rows_of(c, 'SELECT * FROM remnants WHERE batch=?', (batch,))
            rems = [{'id': r.get('remnant_no') or r.get('rkey'), 'len_mm': float(r.get('remnant_len') or 0),
                     'd': float(b.get('default_d') or 3), 'mat': str(b.get('default_mat') or 'Smls')}
                    for r in db_rems if float(r.get('remnant_len') or 0) >= 500]
        res = remnant_nesting.optimize_batch(
            segs, remnants_all=rems,
            stock_length_mm=float(b.get('stock_length_mm') or 6000),
            kerf_mm=float(b.get('kerf_mm') or 3),
            min_reusable_mm=float(b.get('min_reusable_mm') or 500),
            tray_mix_penalty=float(b.get('tray_mix_penalty') or 500),
            time_limit_sec=float(b.get('time_limit_sec') or 3.0),
        )
        dur = int((time.time() - t0) * 1000)
        log_event(c, batch, '余料套料', '1D-CSP 联合套料完成，节省新钢材 %.1f%% (%d ms)' %
                  (res.get('new_steel_saving_pct', 0), dur), who)
        c.commit()
        res['duration_ms'] = dur
        return self.send_json(res)

    def _persist_detail_rows(self, c, batch, aps_out, rules):
        detail = worker_sheet.build_detail_rows(aps_out, rules)
        c.execute('DELETE FROM detail_rows WHERE batch=?', (batch,))
        for r in detail:
            c.execute('''INSERT INTO detail_rows(batch,device,raw_no,cut_no,drawing,seg_len,endpoint,orient,plan_start,plan_end)
VALUES(?,?,?,?,?,?,?,?,?,?)''', (
                batch, r['设备'], r['原料编号'], r['刀次'], r['图号'],
                r['下料长度'], '%s-%s' % (r['左端'], r['右端']), r['朝向'],
                r['计划开始'], r['计划结束']
            ))

    def api_reschedule(self, c, batch, b, who):
        """异常驱动的 Rolling Horizon 滚动重排接口（接入 CP-SAT 停机窗）。"""
        t0 = time.time()
        rules = load_spec()
        work = os.path.join(STORAGE, 'work', batch)
        os.makedirs(work, exist_ok=True)
        src = os.path.join(work, 'DIN已计算.xlsx')
        if not os.path.isfile(src):
            src = os.path.join(ROOT, 'engine', '_run', 'verify_DIN已计算.xlsx')
        tray = os.path.join(STORAGE, 'imports', batch, 'F502托盘需求计划.xlsx')
        if not os.path.isfile(tray):
            tray = os.path.join(ROOT, 'F502托盘需求计划.xlsx')
        dst = os.path.join(work, 'aps_result.json')
        prev_assigns = None
        if os.path.isfile(dst):
            try:
                prev_assigns = json.load(io.open(dst, encoding='utf-8')).get('assigns')
            except Exception:
                prev_assigns = None
        downtime = b.get('downtime_windows') or []
        out = aps_schedule.main(
            src, tray, dst, rules=rules,
            workshop_id=b.get('workshop') or 'ws_carbon',
            plan_date=b.get('plan_date'),
            downtime_windows=downtime,
            previous_assigns=prev_assigns,
            time_limit_sec=float(b.get('time_limit_sec') or 3.0),
        )
        if out.get('constraints_pass'):
            self._persist_detail_rows(c, batch, out, rules)
        dur = int((time.time() - t0) * 1000)
        log_event(c, batch, '滚动重排', 'CP-SAT 滚动重排(%s)，停机窗 %d 个，耗时 %d ms' %
                  (out.get('solver_status'), len(downtime), dur), who)
        c.commit()
        return self.send_json({
            'ok': bool(out.get('constraints_pass')),
            'batch': batch,
            'solver_status': out.get('solver_status'),
            'constraints_pass': out.get('constraints_pass'),
            'infeasible_reasons': out.get('infeasible_reasons', []),
            'max_finish': out.get('max_finish'),
            'spool_total_wait_min': out.get('spool_total_wait_min'),
            'tray_kit': out.get('tray_kit'),
            'tray_late_min': out.get('tray_late_min', {}),
            'duration_ms': dur,
        })

    def run_stage(self, c, batch, stage, who):
        if stage not in STAGES:
            return self.send_json({'error': '未知阶段 ' + str(stage)}, 400)
        t0 = time.time()
        rules = load_spec()
        imp = os.path.join(STORAGE, 'imports', batch)
        work = os.path.join(STORAGE, 'work', batch)
        out = os.path.join(STORAGE, 'deliverables', batch)
        for d in (work, out): os.makedirs(d, exist_ok=True)
        tray = os.path.join(imp, 'F502托盘需求计划.xlsx')
        if not os.path.isfile(tray):
            tray = os.path.join(ROOT, 'F502托盘需求计划.xlsx')

        def default_of(name):
            local = os.path.join(imp, name)
            return local if os.path.isfile(local) else os.path.join(ROOT, name)

        try:
            if stage == 'column-prep':
                src = default_of('F502套料清单J001.xls')
                x = default_of('F502套料清单J001_列已准备.xlsx')
                if not os.path.isfile(src): src = x
                if src.lower().endswith('.xls'): src = x
                dst = os.path.join(work, '列已准备.xlsx')
                shutil.copyfile(src, dst)
                column_prep.prepare(dst, tray, dst, rules)
                files = [dst]
            elif stage == 'din-calc':
                src = os.path.join(work, '列已准备.xlsx')
                if not os.path.isfile(src): src = default_of('F502套料清单J001_列已准备.xlsx')
                dst = os.path.join(work, 'DIN已计算.xlsx')
                led = os.path.join(work, 'DIN核算清单.xlsx')
                din_calc.main(src, dst, led, rules)
                files = [dst, led]
            elif stage == 'aps-schedule':
                src = os.path.join(work, 'DIN已计算.xlsx')
                if not os.path.isfile(src): src = default_of('F502套料清单J001_DIN已计算_直切口径.xlsx')
                dst = os.path.join(work, 'aps_result.json')
                aps_out = aps_schedule.main(src, tray, dst, rules=rules)
                self._persist_detail_rows(c, batch, aps_out, rules)
                files = [dst]
            else:
                src = os.path.join(work, 'aps_result.json')
                if not os.path.isfile(src):
                    return self.send_json({'error': '请先执行 APS 排程阶段'}, 400)
                dst = os.path.join(work, '工人版派工单.xlsx')
                worker_sheet.main(src, dst, rules)
                files = [dst]
            for f in files:
                shutil.copyfile(f, os.path.join(out, os.path.basename(f)))
            dur = int((time.time() - t0) * 1000)
            input_sha = sha(io.open(files[0], 'rb').read())
            summary = {'stage': stage, 'files': [os.path.basename(f) for f in files],
                       'batch': batch, 'duration_ms': dur}
            c.execute('''INSERT INTO stage_runs(batch,stage,engine,input_sha,spec_version,params_snapshot,
seed,generations,stop_cond,result,status,duration_ms,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                      (batch, stage, 'python -m engine', input_sha, rules['spec_version'],
                       json.dumps({}, ensure_ascii=False), '20261209', 0, '',
                       json.dumps(summary, ensure_ascii=False), 'success', dur, now()))
            log_event(c, batch, '执行', stage + ' 阶段计算完成，耗时 ' + str(dur) + ' ms', who)
            c.commit()
            return self.send_json({'ok': True, 'stage': stage, 'batch': batch,
                                   'files': summary['files'], 'duration_ms': dur})
        except Exception as e:
            traceback.print_exc()
            dur = int((time.time() - t0) * 1000)
            c.execute('''INSERT INTO stage_runs(batch,stage,engine,input_sha,spec_version,params_snapshot,
seed,generations,stop_cond,result,status,duration_ms,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                      (batch, stage, 'python -m engine', '', rules['spec_version'], '{}', '', 0, '',
                       json.dumps({'error': str(e)}, ensure_ascii=False), 'failed', dur, now()))
            log_event(c, batch, '执行', stage + ' 阶段失败：' + str(e), who)
            c.commit()
            return self.send_json({'error': str(e)}, 500)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--port', type=int, default=8787)
    a = ap.parse_args()
    init_db()
    srv = ThreadingHTTPServer(('127.0.0.1', a.port), Handler)
    print('APS 云端后端已启动: http://127.0.0.1:%d' % a.port)
    print('接口前缀 /api，契约 spec/cloud-contract.json，四阶段', STAGES)
    srv.serve_forever()


if __name__ == '__main__':
    main()
