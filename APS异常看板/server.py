import os
import re
import io
import sys
import json
import zipfile
import sqlite3
import threading
import hmac
import subprocess
from datetime import datetime
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, quote
from pathlib import Path
from xml.sax.saxutils import escape

BASE = os.environ.get('APS_BOARD_DIR') or str(Path(__file__).resolve().parent)
DB = os.path.join(BASE, 'data', 'exceptions.db')
os.makedirs(os.path.dirname(DB), exist_ok=True)

FIELDS = ['提出日期', '提出人', '管段号', '异常大类', '异常小类', '异常描述',
          '解决人', '要求完成日期', '处理状态', '实际完成日期', '解决天数', '进展', '备注']
COLS = ['raise_date', 'raiser', 'pipe_no', 'cat1', 'cat2', 'descr',
        'solver', 'due_date', 'status', 'done_date', 'solve_days', 'progress', 'note']
STATUS = ['待处理', '已关闭', '已延期']
CAT1 = ['人', '机', '料', '法', '环', '测', '预警']
IMPORT_REQUIRED = ['提出日期', '提出人', '管段号', '异常大类', '异常小类',
                   '异常描述', '解决人', '要求完成日期']
LOCK = threading.Lock()

XLSX_WIDTHS = {'提出日期': 13, '提出人': 11, '管段号': 16, '异常大类': 11,
               '异常小类': 14, '异常描述': 30, '解决人': 11, '要求完成日期': 14,
               '处理状态': 11, '实际完成日期': 14, '解决天数': 11,
               '进展': 30, '备注': 24}


def col_letter(n):
    s = ''
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def xml_cell(ref, value, style=1):
    if value is None or value == '':
        return '<c r="%s" s="%d"/>' % (ref, style)
    text = escape(str(value))
    return '<c r="%s" s="%d" t="inlineStr"><is><t xml:space="preserve">%s</t></is></c>' % (ref, style, text)


def sheet_xml(head, rows, widths, freeze='A2', autofilter=None, hint_row=0, dv_col=None, dv_items=None):
    cols = ''.join('<col min="%d" max="%d" width="%s" customWidth="1"/>' % (i, i, widths.get(h, 14))
                   for i, h in enumerate(head, start=1))
    body = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
            '<sheetViews><sheetView workbookViewId="0"><pane %s activePane="bottomRight" state="frozen"/><selection pane="bottomRight"/></sheetView></sheetViews>' %
            ('ySplit="1" topLeftCell="A2"' if '2' in freeze else 'xSplit="1" topLeftCell="B1"'),
            '<cols>%s</cols>' % cols, '<sheetData>']
    body.append('<row r="1" ht="28" customHeight="1">%s</row>' %
                ''.join(xml_cell(col_letter(j) + '1', h, 2) for j, h in enumerate(head, start=1)))
    for i, vals in enumerate(rows, start=2):
        st = 3 if hint_row == i else 1
        body.append('<row r="%d" ht="%s" customHeight="1">%s</row>' %
                    (i, '30' if st == 3 else '22',
                     ''.join(xml_cell(col_letter(j) + str(i), v, st)
                             for j, v in enumerate(vals, start=1))))
    body.append('</sheetData>')
    if autofilter:
        body.append('<autoFilter ref="%s"/>' % autofilter)
    if dv_col and dv_items:
        body.append('<dataValidations count="1"><dataValidation type="list" allowBlank="1" showInputMessage="1" showErrorMessage="1" sqref="%s2:%s1000" errorTitle="枚举不合法" error="异常大类限：%s" promptTitle="异常大类" prompt="请从下拉中选择"><formula1>"%s"</formula1></dataValidation></dataValidations>' %
                    (dv_col, dv_col, escape(' / '.join(dv_items)), escape(','.join(dv_items))))
    body.append('<pageMargins left="0.7" right="0.7" top="0.75" bottom="0.75" header="0.3" footer="0.3"/>')
    body.append('</worksheet>')
    return ''.join(body).encode('utf-8')


def make_xlsx(sheets):
    """sheets: [(name, head, rows, widths, freeze, autofilter, hint_row, dv_col, dv_items)]"""
    ct = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
          '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
          '<Default Extension="xml" ContentType="application/xml"/>',
          '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
          '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>']
    for i in range(1, len(sheets) + 1):
        ct.append('<Override PartName="/xl/worksheets/sheet%d.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' % i)
    ct.append('</Types>')
    wb = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
          '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>']
    for i, s in enumerate(sheets, start=1):
        wb.append('<sheet name="%s" sheetId="%d" r:id="rId%d"/>' % (escape(s[0]), i, i))
    wb.append('</sheets></workbook>')
    rels = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">']
    for i in range(1, len(sheets) + 1):
        rels.append('<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet%d.xml"/>' % (i, i))
    rels.append('<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>' % (len(sheets) + 1))
    rels.append('</Relationships>')
    styles = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
              '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
              '<fonts count="3">'
              '<font><sz val="10"/><name val="微软雅黑"/><color rgb="FF1F2329"/></font>'
              '<font><b/><sz val="10"/><name val="微软雅黑"/><color rgb="FFFFFFFF"/></font>'
              '<font><sz val="9"/><name val="微软雅黑"/><color rgb="FF86909C"/></font>'
              '</fonts>'
              '<fills count="4">'
              '<fill><patternFill patternType="none"/></fill>'
              '<fill><patternFill patternType="gray125"/></fill>'
              '<fill><patternFill patternType="solid"><fgColor rgb="FF2B7FFF"/><bgColor indexed="64"/></patternFill></fill>'
              '<fill><patternFill patternType="solid"><fgColor rgb="FFF2F4F7"/><bgColor indexed="64"/></patternFill></fill>'
              '</fills>'
              '<borders count="2">'
              '<border><left/><right/><top/><bottom/><diagonal/></border>'
              '<border><left style="thin"><color rgb="FFE5E6EB"/></left><right style="thin"><color rgb="FFE5E6EB"/></right><top style="thin"><color rgb="FFE5E6EB"/></top><bottom style="thin"><color rgb="FFE5E6EB"/></bottom><diagonal/></border>'
              '</borders>'
              '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
              '<cellXfs count="4">'
              '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf>'
              '<xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center" horizontal="center" wrapText="1"/></xf>'
              '<xf numFmtId="0" fontId="2" fillId="3" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf>'
              '</cellXfs>'
              '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
              '</styleSheet>').encode('utf-8')
    bio = io.BytesIO()
    with zipfile.ZipFile(bio, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml', ''.join(ct).encode('utf-8'))
        z.writestr('_rels/.rels', ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                                  '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                                  '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                                  '</Relationships>').encode('utf-8'))
        z.writestr('xl/workbook.xml', ''.join(wb).encode('utf-8'))
        z.writestr('xl/_rels/workbook.xml.rels', ''.join(rels).encode('utf-8'))
        z.writestr('xl/styles.xml', styles)
        for i, s in enumerate(sheets, start=1):
            name, head, rows, widths, freeze, af, hint, dvc, dvi = s
            z.writestr('xl/worksheets/sheet%d.xml' % i,
                       sheet_xml(head, rows, widths, freeze, af, hint, dvc, dvi))
    return bio.getvalue()


def send_xlsx(self, data, filename):
    self.send_response(200)
    self.send_header('Content-Type', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    self.send_header('Content-Disposition', "attachment; filename*=UTF-8''" + quote(filename))
    self.send_header('Content-Length', str(len(data)))
    self.send_header('Cache-Control', 'no-store')
    self.end_headers()
    self.wfile.write(data)


def build_export_xlsx(rows):
    head = ['序号'] + FIELDS
    data = [[r['seq']] + [norm(r.get(k)).replace('\t', ' ').replace('\n', ' ') for k in COLS]
            for r in rows]
    af = 'A1:%s%d' % (col_letter(len(head)), max(2, len(data) + 1))
    return make_xlsx([('异常明细', head, data, dict(XLSX_WIDTHS, 序号=8), 'B2', af, 0, None, None)])


def build_template_xlsx():
    head = list(FIELDS)
    sample = {'提出日期': '2026-11-23', '提出人': '张三', '管段号': 'E433-34-SP2',
              '异常大类': '机', '异常小类': '刀具磨损', '异常描述': '坡口机刀具磨损导致坡口超差',
              '解决人': '李四', '要求完成日期': '2026-11-30'}
    tpl_rows = [[sample.get(h, '') for h in head]] + [[''] * len(head) for _ in range(30)]
    notes = [
        ('导入方式', '在「导入模板」页填好数据，选中含表头的数据区域，复制后粘贴到看板「粘贴 Excel 批量导入」弹窗；请勿改动第 1 行表头名称与顺序。'),
        ('不允许为空', '、'.join(IMPORT_REQUIRED) + '，共 8 列；缺任意一列整行不导入并进入失败清单。'),
        ('示例行', '第 2 行灰色示例数据仅供参考，正式导入前请删除，或整块复制时不要把示例行带进去。'),
        ('可留空', '处理状态、实际完成日期、解决天数、进展、备注。处理状态由要求完成日期与实际完成日期自动推导，解决天数自动计算。'),
        ('异常大类', '限 ' + ' / '.join(CAT1) + '；模板已设置下拉，尽量从下拉里选。'),
        ('日期格式', 'YYYY-MM-DD、YYYY/M/D、11月30日、12/10 均可；不带年份按提出日期年份补全，要求完成月份早于提出月份按次年。'),
        ('只读提醒', '「处理状态」「解决天数」即使填了也会被系统按规则重算，建议留空。'),
    ]
    note_head = ['项目', '说明']
    return make_xlsx([
        ('导入模板', head, tpl_rows, XLSX_WIDTHS, 'A2', 'A1:%s1' % col_letter(len(head)), 2, 'D', CAT1),
        ('填写说明', note_head, [list(x) for x in notes], {'项目': 18, '说明': 100}, 'A2', None, 0, None, None),
    ])



def init_db():
    with sqlite3.connect(DB) as c:
        cols = c.execute("PRAGMA table_info(exc)").fetchall()
        names = [x[1] for x in cols]
        if names and 'raise_date' not in names:
            c.execute('DROP TABLE exc')
        c.execute('''CREATE TABLE IF NOT EXISTS exc (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            raise_date TEXT NOT NULL,
            raiser TEXT,
            pipe_no TEXT,
            cat1 TEXT,
            cat2 TEXT,
            descr TEXT,
            solver TEXT,
            due_date TEXT,
            status TEXT NOT NULL,
            done_date TEXT,
            solve_days REAL,
            progress TEXT,
            note TEXT,
            creator TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )''')
        c.commit()


def now():
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def norm(v, default=''):
    return '' if v is None else str(v).strip()


def date10(v, ref_year=None, ref_month=None):
    """统一解析日期，返回 YYYY-MM-DD；无法解析时返回空串。

    支持：YYYY-MM-DD、YYYY/M/D、M月D日、M/D。
    不带年份的中文月日等写法按 ref_year 补全年份；若该月份明显早于参考月份
    （例如 10 月提出的记录要求 1 月完成），按次年处理，避免把跨年计划误判成已延期。
    """
    s = norm(v)
    if not s:
        return ''
    s = s.replace('/', '-').strip()
    try:
        return datetime.strptime(s, '%Y-%m-%d').strftime('%Y-%m-%d')
    except ValueError:
        pass
    m = re.fullmatch(r'(\d{1,2})\s*月\s*(\d{1,2})\s*日?', s)
    if not m:
        m = re.fullmatch(r'(\d{1,2})-(\d{1,2})', s)
    if m:
        mo, da = int(m.group(1)), int(m.group(2))
        yr = int(ref_year) if ref_year else datetime.now().year
        if ref_month and mo < int(ref_month):
            yr += 1
        try:
            return datetime(yr, mo, da).strftime('%Y-%m-%d')
        except ValueError:
            return ''
    return ''


def calc_days(r, d, ref_year=None, ref_month=None):
    r, d = date10(r, ref_year, ref_month), date10(d, ref_year, ref_month)
    if not r or not d:
        return ''
    try:
        return (datetime.strptime(d, '%Y-%m-%d') - datetime.strptime(r, '%Y-%m-%d')).days
    except ValueError:
        return ''


def ref_year(*vals):
    for v in vals:
        d = date10(v)
        if d:
            return int(d[:4])
    return datetime.now().year


def ref_month(*vals):
    for v in vals:
        d = date10(v)
        if d:
            return int(d[5:7])
    return None


def derive_status(due, done, today=None, year=None, month=None):
    if date10(done, year, month):
        return '已关闭'
    due = date10(due, year, month)
    if due and due < (today or now()[:10]):
        return '已延期'
    return '待处理'


def row_to_dict(row):
    keys = ['id', 'raise_date', 'raiser', 'pipe_no', 'cat1', 'cat2', 'descr', 'solver',
            'due_date', 'status', 'done_date', 'solve_days', 'progress', 'note',
            'creator', 'created_at', 'updated_at']
    d = dict(zip(keys, row))
    d['id'] = str(d['id'])
    return d


def validate(rec, partial=False, require_all=False):
    e = []
    def has(k):
        return (not partial) or (k in rec)
    def empty(k):
        v = rec.get(k)
        return not date10(v, ref_year(rec.get('提出日期')), ref_month(rec.get('提出日期'))) if k in ('提出日期', '要求完成日期') else not norm(v)
    if has('提出日期') and not date10(rec.get('提出日期')):
        e.append('提出日期不能为空')
    if has('提出人') and not norm(rec.get('提出人')):
        e.append('提出人不能为空')
    if has('管段号') and not norm(rec.get('管段号')):
        e.append('管段号不能为空')
    if has('异常大类') and norm(rec.get('异常大类')) not in CAT1:
        e.append('异常大类应在枚举内：' + ' / '.join(CAT1))
    # 导入与单条登记必须齐备 8 列；单元格局部编辑若把必填列清空也要拦住
    for k in IMPORT_REQUIRED:
        if require_all or (partial and k in rec):
            if empty(k) and (k + '不能为空') not in e and not any(k in x for x in e if k in ('提出日期', '提出人', '管段号', '异常大类')):
                e.append(k + '不能为空')
    if not partial and '处理状态' in rec and norm(rec.get('处理状态')) not in STATUS:
        e.append('处理状态应为留空或：' + ' / '.join(STATUS))
    yr = ref_year(rec.get('提出日期'))
    mo = ref_month(rec.get('提出日期'))
    if has('要求完成日期') and norm(rec.get('要求完成日期')) and not date10(rec.get('要求完成日期'), yr, mo):
        e.append('要求完成日期格式应为 YYYY-MM-DD、YYYY/M/D 或 M月D日')
    if has('实际完成日期') and norm(rec.get('实际完成日期')) and not date10(rec.get('实际完成日期'), yr, mo):
        e.append('实际完成日期格式应为 YYYY-MM-DD、YYYY/M/D 或 M月D日')
    return e


def to_row(rec, base=None):
    b = base or {}
    def p(k, d=''):
        return norm(rec.get(k, b.get(k, d)))
    rd = date10(p('提出日期'))
    yr = ref_year(p('提出日期'), b.get('raise_date'))
    mo = ref_month(p('提出日期'), b.get('raise_date'))
    dd = date10(p('实际完成日期'), yr, mo)
    due = date10(p('要求完成日期'), yr, mo)
    st = derive_status(due, dd, year=yr, month=mo)
    days = calc_days(rd, dd, yr, mo) if dd else ''
    return (rd, p('提出人'), p('管段号'), p('异常大类'), p('异常小类'), p('异常描述'),
            p('解决人'), due, st, dd, days, p('进展'), p('备注'),
            p('登记人') or p('creator'), p('created_at') or now(), now())


BOARD_HOST = (os.environ.get('APS_BOARD_HOST') or '127.0.0.1').strip()
BOARD_TOKEN = (os.environ.get('APS_BOARD_TOKEN') or '').strip()


def _is_loopback(addr):
    return addr in ('127.0.0.1', '::1', '::ffff:127.0.0.1')


def _board_write_allowed(handler, query=None):
    """默认仅本机回环可写/触发同步；若配置了 APS_BOARD_TOKEN 或非回环访问，需校验 X-Board-Token。"""
    client_ip = (handler.client_address[0] if handler.client_address else '')
    if BOARD_TOKEN:
        tok = (handler.headers.get('X-Board-Token') or '').strip()
        if not tok and query:
            tok = ((query.get('token') or [''])[0] or '').strip()
        return bool(tok) and hmac.compare_digest(tok, BOARD_TOKEN)
    return _is_loopback(client_ip)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path, ctype):
        try:
            with open(path, 'rb') as f:
                body = f.read()
        except OSError:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def read_body(self):
        n = int(self.headers.get('Content-Length', 0))
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode('utf-8'))
        except Exception:
            return {}

    def all_rows(self, q=''):
        with sqlite3.connect(DB) as c:
            if q:
                sql = '''SELECT * FROM exc WHERE pipe_no LIKE ? OR descr LIKE ? OR raiser LIKE ?
                    OR solver LIKE ? OR cat1 LIKE ? OR cat2 LIKE ? OR note LIKE ?
                    ORDER BY id ASC'''
                rows = c.execute(sql, ['%' + q + '%'] * 7).fetchall()
            else:
                rows = c.execute('SELECT * FROM exc ORDER BY id ASC').fetchall()
        out = []
        today = now()[:10]
        for i, r in enumerate(rows, start=1):
            d = row_to_dict(r)
            d['seq'] = i
            yr = ref_year(d['raise_date'])
            mo = ref_month(d['raise_date'])
            d['raise_date'] = date10(d['raise_date'], yr, mo)
            d['due_date'] = date10(d['due_date'], yr, mo)
            d['done_date'] = date10(d['done_date'], yr, mo)
            d['status'] = derive_status(d['due_date'], d['done_date'], today, yr, mo)
            d['solve_days'] = calc_days(d['raise_date'], d['done_date'], yr, mo) if d['done_date'] else ''
            out.append(d)
        return out

    def do_GET(self):
        u = urlparse(self.path)
        if u.path in ('/', '/index.html'):
            return self.send_file(os.path.join(BASE, 'index.html'), 'text/html; charset=utf-8')
        if u.path == '/api/meta':
            return self.send_json({'fields': FIELDS, 'cats': CAT1, 'statuses': STATUS})
        if u.path == '/api/list':
            q = parse_qs(u.query).get('q', [''])[0]
            return self.send_json({'ok': True, 'rows': self.all_rows(q)})
        if u.path == '/api/export':
            rows = self.all_rows()
            return send_xlsx(self, build_export_xlsx(rows), '异常明细.xlsx')
        if u.path == '/api/template':
            return send_xlsx(self, build_template_xlsx(), '异常导入表头模板.xlsx')
        if u.path == '/api/sync_status':
            p = os.path.join(BASE, 'data', 'sync', 'last_sync.json')
            try:
                with open(p, 'r', encoding='utf-8') as f:
                    return self.send_json(json.load(f))
            except OSError:
                return self.send_json({'summary': {'ok': True, 'time': '', 'added': 0, 'updated': 0, 'unchanged': 0, 'total': 0}, 'failed': []})
        self.send_error(404)

    def do_POST(self):
        u = urlparse(self.path)
        body = self.read_body()
        INS = '''INSERT INTO exc (raise_date,raiser,pipe_no,cat1,cat2,descr,solver,due_date,
            status,done_date,solve_days,progress,note,creator,created_at,updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)'''
        UPD = '''UPDATE exc SET raise_date=?,raiser=?,pipe_no=?,cat1=?,cat2=?,descr=?,solver=?,
            due_date=?,status=?,done_date=?,solve_days=?,progress=?,note=?,creator=?,
            created_at=?,updated_at=? WHERE id=?'''

        if u.path == '/api/create':
            rec = body.get('rec', {})
            errs = validate(rec, require_all=True)
            if errs:
                return self.send_json({'ok': False, 'errs': errs}, 400)
            with LOCK, sqlite3.connect(DB) as c:
                c.execute(INS, to_row(rec))
                c.commit()
            return self.send_json({'ok': True})

        if u.path == '/api/import':
            recs = body.get('recs', [])
            ok, fail = 0, []
            with LOCK, sqlite3.connect(DB) as c:
                for i, rec in enumerate(recs, start=1):
                    errs = validate(rec, require_all=True)
                    if errs:
                        fail.append({'row': i, 'pipe_no': norm(rec.get('管段号')),
                                     'raise_date': date10(rec.get('提出日期')),
                                     'errs': errs})
                        continue
                    try:
                        c.execute(INS, to_row(rec))
                        ok += 1
                    except sqlite3.Error as ex:
                        fail.append({'row': i, 'pipe_no': norm(rec.get('管段号')),
                                     'raise_date': date10(rec.get('提出日期')),
                                     'errs': [str(ex)]})
                c.commit()
            return self.send_json({'ok': True, 'added': ok, 'failed': fail})

        if u.path == '/api/update':
            rid = norm(body.get('id'))
            patch = body.get('patch', {})
            if not rid:
                return self.send_json({'ok': False, 'errs': ['缺少记录标识']}, 400)
            patch.pop('处理状态', None)
            errs = validate(patch, partial=True)
            if errs:
                return self.send_json({'ok': False, 'errs': errs}, 400)
            with LOCK, sqlite3.connect(DB) as c:
                r = c.execute('SELECT * FROM exc WHERE id=?', (rid,)).fetchone()
                if not r:
                    return self.send_json({'ok': False, 'errs': ['记录不存在']}, 404)
                b = row_to_dict(r)
                merged = dict(zip(FIELDS, [b.get(k) for k in COLS]))
                merged.update(patch)
                c.execute(UPD, to_row(merged, base=dict(zip(COLS, [b.get(k) for k in COLS]))) + (rid,))
                c.commit()
            return self.send_json({'ok': True})

        if u.path == '/api/close':
            ids = body.get('ids', [])
            note = norm(body.get('note'))
            solver = norm(body.get('owner'))
            if not ids:
                return self.send_json({'ok': False, 'errs': ['未选择记录']}, 400)
            ts, d = now(), now()[:10]
            with LOCK, sqlite3.connect(DB) as c:
                qs = ','.join('?' * len(ids))
                rows = c.execute(f'SELECT * FROM exc WHERE id IN ({qs})', ids).fetchall()
                n = 0
                for r in rows:
                    b = row_to_dict(r)
                    if b.get('done_date'):
                        continue
                    merged = dict(zip(FIELDS, [b.get(k) for k in COLS]))
                    merged['实际完成日期'] = d
                    if note:
                        merged['进展'] = (norm(merged.get('进展')) + '；' + note).strip('；')
                    if solver:
                        merged['解决人'] = solver
                    c.execute(UPD, to_row(merged, base=dict(zip(COLS, [b.get(k) for k in COLS]))) + (r[0],))
                    n += 1
                c.commit()
            return self.send_json({'ok': True, 'closed': n})

        if u.path == '/api/delete':
            if not _board_write_allowed(self):
                return self.send_json({'ok': False, 'errs': ['禁止非本机或未携带有效 X-Board-Token 的删除操作']}, 403)
            ids = body.get('ids', [])
            if not ids:
                return self.send_json({'ok': False, 'errs': ['未选择记录']}, 400)
            with LOCK, sqlite3.connect(DB) as c:
                c.execute(
                    'CREATE TABLE IF NOT EXISTS exc_deleted_archive ('
                    'archive_id INTEGER PRIMARY KEY AUTOINCREMENT, '
                    'orig_id INTEGER, payload TEXT NOT NULL, deleted_at TEXT NOT NULL)'
                )
                qs = ','.join('?' * len(ids))
                rows = c.execute(f'SELECT * FROM exc WHERE id IN ({qs})', ids).fetchall()
                ts_del = now()
                for r in rows:
                    c.execute(
                        'INSERT INTO exc_deleted_archive(orig_id, payload, deleted_at) VALUES(?,?,?)',
                        (r[0], json.dumps(row_to_dict(r), ensure_ascii=False), ts_del),
                    )
                c.execute(f'DELETE FROM exc WHERE id IN ({qs})', ids)
                c.commit()
            return self.send_json({'ok': True, 'deleted': len(rows), 'archived': len(rows)})

        if u.path == '/api/sync_online':
            if not _board_write_allowed(self):
                return self.send_json({'ok': False, 'errs': ['禁止非本机或未携带有效 X-Board-Token 触发在线同步']}, 403)
            script = os.path.join(BASE, 'sync_online_sheet.py')
            p = subprocess.run([sys.executable, '-u', script], cwd=BASE,
                               capture_output=True, text=True, encoding='utf-8', timeout=180)
            if p.returncode != 0:
                return self.send_json({'ok': False, 'errs': [(p.stderr or p.stdout or '同步失败').strip()]}, 500)
            try:
                result = json.loads(p.stdout.strip().splitlines()[-1])
            except Exception:
                return self.send_json({'ok': False, 'errs': [p.stdout.strip() or '同步结果解析失败']}, 500)
            return self.send_json(result)

        self.send_error(404)


if __name__ == '__main__':
    import sys
    init_db()
    port = int(os.environ.get('APS_BOARD_PORT') or '8765')
    try:
        httpd = ThreadingHTTPServer((BOARD_HOST, port), Handler)
    except OSError as ex:
        print('[ERROR] Cannot bind port %s: %s' % (port, ex), flush=True)
        print('Another instance may already be running. Close it first, or change port.', flush=True)
        sys.exit(2)
    print(f'APS Exception Board READY: http://127.0.0.1:{port}', flush=True)
    print(f'LAN: http://<YOUR-IP>:{port}', flush=True)
    print(f'DB: {DB}', flush=True)
    print('Keep this window open. Press Ctrl+C to stop.', flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print('\nService stopped.', flush=True)
