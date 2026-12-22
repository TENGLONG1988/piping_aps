# -*- coding: utf-8 -*-
"""异常管理模块：把「作业异常登记与关闭看板」的口径并入同一云端后端。

字段 14 列 + 序号，处理状态由日期自动推导，8 列导入必填，导出与模板为 xlsx。
口径来源：APS异常看板/使用说明.md，原 server.py 实现迁移而来，不改动业务规则。
"""
import os, io, re, json, sqlite3, threading, zipfile, time
from datetime import datetime, date, timedelta
from xml.sax.saxutils import escape

FIELDS = ['项目', '提出日期', '提出人', '管段号', '异常大类', '异常小类', '异常描述',
          '主管', '要求完成日期', '处理状态', '实际完成日期', '解决天数', '进展', '备注']
COLS = ['project', 'raise_date', 'raiser', 'pipe_no', 'cat1', 'cat2', 'descr',
        'solver', 'due_date', 'status', 'done_date', 'solve_days', 'progress', 'note']
# 兼容历史「解决人」表头与旧接口入参：统一归一为「主管」
FIELD_ALIASES = {'解决人': '主管', '工程师': '主管'}
STATUS = ['待处理', '已关闭', '已延期']
CAT1 = ['人', '机', '料', '法', '环', '测', '预警']
IMPORT_REQUIRED = ['提出日期', '提出人', '管段号', '异常大类', '异常小类',
                   '异常描述', '主管', '要求完成日期']
RULE_OWNER = '管理员'  # 填写规范维护人：导入被规范拦截时报错提示联系人
PROJECT_TYPES = ('海工', '商船')  # 项目类型：海工按寸径统计、商船按重量统计


def norm_project_type(v):
    s = norm(v).lower()
    if s in ('商船', 'merchant', 'ship', 'vessel', '重量'):
        return '商船'
    return '海工'
F2K = dict(zip(FIELDS, COLS))
LOCK = threading.Lock()

XLSX_WIDTHS = {'项目': 16, '提出日期': 13, '提出人': 11, '管段号': 16, '异常大类': 11,
               '异常小类': 14, '异常描述': 30, '主管': 11, '要求完成日期': 14,
               '处理状态': 11, '实际完成日期': 14, '解决天数': 11,
               '进展': 30, '备注': 24}


def canon_field(k):
    return FIELD_ALIASES.get(k, k)


def canon_rec(rec):
    if not isinstance(rec, dict):
        return {}
    out = {}
    for k, v in rec.items():
        ck = canon_field(k)
        if ck not in out or not norm(out[ck]):
            out[ck] = v
    return out


def norm(v):
    return '' if v is None else str(v).strip()


def now():
    return time.strftime('%Y-%m-%d %H:%M:%S')


def date10(v):
    """把多种日期写法归一为 YYYY-MM-DD，含 Excel 日期序列号。
    Excel 用 1900 日期系统（含闰年 bug），序列号 1 = 1900-01-01，故基准 1899-12-30。
    范围 20000-80000（约 1954-2119）避免把普通编号误当日期。"""
    s = norm(v)
    if not s:
        return ''
    m = re.match(r'^(\d{4,6})(?:\.0+)?$', s)
    if m:
        n = int(m.group(1))
        if 20000 <= n <= 80000:
            try:
                return (date(1899, 12, 30) + timedelta(days=n)).isoformat()
            except (ValueError, OverflowError):
                return ''
        return ''
    s = s.replace('年', '-').replace('月', '-').replace('日', '').replace('/', '-').strip('-')
    m = re.match(r'^(\d{4})-(\d{1,2})-(\d{1,2})$', s)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
        except ValueError:
            return ''
    m = re.match(r'^(\d{1,2})-(\d{1,2})$', s)
    if m:
        # 不带年份：由调用方按提出日期年份补全，这里退回当年
        try:
            return date(date.today().year, int(m.group(1)), int(m.group(2))).isoformat()
        except ValueError:
            return ''
    return ''


def calc_days(a, b):
    if not a or not b:
        return ''
    try:
        return (date.fromisoformat(b) - date.fromisoformat(a)).days
    except ValueError:
        return ''


def ref_year(s):
    m = re.match(r'^(\d{4})-', norm(s))
    return int(m.group(1)) if m else date.today().year


def ref_month(s):
    m = re.match(r'^\d{4}-(\d{2})-', norm(s))
    return int(m.group(1)) if m else date.today().month


def derive_status(due, done):
    if norm(done):
        return '已关闭'
    if norm(due) and due < date.today().isoformat():
        return '已延期'
    return '待处理'


def row_to_dict(r):
    # 按列名取值，不按位置 zip：存量库 ALTER 出来的 project 在表末尾，
    # 位置映射会把全部字段错位（导入更新、留痕、回退全部会写错列）。
    d = dict(r)
    return {k: d.get(k, '') for k in ['id'] + COLS + ['creator', 'created_at', 'updated_at']}


def validate(rec, require_all=False, partial=False):
    rec = canon_rec(rec)
    errs = []
    keys = IMPORT_REQUIRED if require_all else (IMPORT_REQUIRED if not partial else [k for k in IMPORT_REQUIRED if k in rec])
    for k in keys:
        if not norm(rec.get(k)):
            errs.append(k + ' 不能为空')
    if '异常大类' in rec and norm(rec.get('异常大类')) and norm(rec['异常大类']) not in CAT1:
        errs.append('异常大类限：' + ' / '.join(CAT1))
    for k in ('提出日期', '要求完成日期', '实际完成日期'):
        if k in rec and norm(rec.get(k)) and not date10(rec[k]):
            errs.append(k + ' 不是合法日期')
    if '处理状态' in rec and norm(rec.get('处理状态')) and norm(rec['处理状态']) not in STATUS:
        errs.append('处理状态限：' + ' / '.join(STATUS))
    return errs


DUP_KEY_MSG = '管段号「%s」+主管「%s」组合已存在，不能重复录入'


def dup_key_errs(c, pipe_no, solver, exclude_id=None):
    """单条登记/编辑的唯一键查重，口径同批量导入 (管段号, 解决人)。
    编辑时传 exclude_id=自身 id，避免把自己当成重复。"""
    pipe_no, solver = norm(pipe_no), norm(solver)
    if not (pipe_no and solver):
        return []
    sql = 'SELECT COUNT(*) FROM exceptions WHERE pipe_no=? AND solver=?'
    args = [pipe_no, solver]
    if exclude_id not in (None, ''):
        sql += ' AND id<>?'
        args.append(exclude_id)
    if c.execute(sql, args).fetchone()[0]:
        return [DUP_KEY_MSG % (pipe_no, solver)]
    return []


def to_row(rec, base=None):
    """字段行 → 入库参数元组。新增与更新共用；统一返回 tuple，
    调用方需要拼接 WHERE id 时可直接 (..., rid)。"""
    rec = canon_rec(rec)
    b = base or {}
    d = {k: norm(rec.get(k, b.get(k, ''))) for k in FIELDS}
    d['提出日期'] = date10(d['提出日期']) or d['提出日期']
    d['要求完成日期'] = date10(d['要求完成日期']) or d['要求完成日期']
    d['实际完成日期'] = date10(d['实际完成日期']) or d['实际完成日期']
    d['处理状态'] = derive_status(d['要求完成日期'], d['实际完成日期'])
    d['解决天数'] = calc_days(d['提出日期'], d['实际完成日期'])
    out = [d[k] for k in FIELDS]
    if not base:
        return tuple(out + [norm(rec.get('creator', b.get('creator', ''))), now(), now()])
    return tuple(out + [b.get('creator', ''), b.get('created_at', now()), now()])


def migrate_serial_dates(c):
    """幂等修复历史入库的 Excel 日期序列号（如 46366 → 2026-12-10）。
    用 update_row 走正常留痕链路，可按批次回退；转换后不再是纯数字，不会重复处理。"""
    rows = c.execute('SELECT id, raise_date, due_date, done_date FROM exceptions').fetchall()
    batch = 'migrate-excel-date-' + now().replace(' ', '_').replace(':', '-')
    fixed = 0
    for r in rows:
        patch = {}
        for cn, col in (('提出日期', 'raise_date'), ('要求完成日期', 'due_date'), ('实际完成日期', 'done_date')):
            old = norm(r[col])
            if not re.match(r'^\d{4,6}(?:\.0+)?$', old):
                continue
            new = date10(old)
            if new and new != old:
                patch[cn] = new
        if patch:
            update_row(c, r['id'], patch, '系统迁移', batch)
            fixed += 1
    if fixed:
        c.commit()
    return fixed


def init_exc_db(c):
    c.executescript('''
CREATE TABLE IF NOT EXISTS exceptions(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 project TEXT, raise_date TEXT, raiser TEXT, pipe_no TEXT, cat1 TEXT, cat2 TEXT, descr TEXT,
 solver TEXT, due_date TEXT, status TEXT, done_date TEXT, solve_days TEXT,
 progress TEXT, note TEXT, creator TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS exc_rules(
 cat1 TEXT NOT NULL, cat2 TEXT NOT NULL, PRIMARY KEY(cat1, cat2));
CREATE TABLE IF NOT EXISTS project_rules(
 project_no TEXT PRIMARY KEY,
 project_type TEXT NOT NULL DEFAULT '海工');
CREATE TABLE IF NOT EXISTS exc_changes(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 batch TEXT NOT NULL, rec_id INTEGER NOT NULL, field TEXT NOT NULL,
 old TEXT, new TEXT, who TEXT, created_at TEXT);
CREATE INDEX IF NOT EXISTS idx_changes_batch ON exc_changes(batch);
CREATE INDEX IF NOT EXISTS idx_changes_rec ON exc_changes(rec_id);
''')
    # 存量库补「项目」列：老数据该项目为空，不猜测、不回填（用户未给映射口径）
    if 'project' not in [r[1] for r in c.execute('PRAGMA table_info(exceptions)')]:
        c.execute('ALTER TABLE exceptions ADD COLUMN project TEXT')
    if 'project_type' not in [r[1] for r in c.execute('PRAGMA table_info(project_rules)')]:
        c.execute("ALTER TABLE project_rules ADD COLUMN project_type TEXT NOT NULL DEFAULT '海工'")
    c.commit()
    migrate_serial_dates(c)  # 幂等修复历史 Excel 日期序列号，启动时自动执行


def get_rules(c):
    """填写规范：异常大类→允许的异常小类。表为空返回 ({}, False) 表示未启用。"""
    pairs = c.execute('SELECT cat1, cat2 FROM exc_rules ORDER BY cat1, cat2').fetchall()
    if not pairs:
        return {}, False
    d = {}
    for a, b in pairs:
        d.setdefault(a, set()).add(b)
    return d, True


def rule_errs(rules, rule_on, cat1, cat2):
    """填写规范的唯一实现：小类必须属于大类。规范未启用（表为空）时放行。
    导入、单条登记、编辑三处共用，避免同一约束三份实现漂移。
    未填分类（两者都空）不算违规——「填就得填对」而不是「必须填」，
    是否必须填由各自的必填/三项齐全规则管，别在这里重复设门槛。"""
    if not rule_on or not norm(cat1) or not norm(cat2):
        return []
    if norm(cat2) in rules.get(norm(cat1), set()):
        return []
    return ['异常小类「%s」不属于异常大类「%s」的填写规范，请联系%s在填写规范设置中添加'
            % (norm(cat2) or '(空)', norm(cat1) or '(空)', RULE_OWNER)]


def set_rules(c, pairs):
    """全量替换规范。pairs: [(cat1, cat2)]，cat1 必须属于 CAT1。"""
    seen, clean = set(), []
    for a, b in pairs:
        a, b = norm(a), norm(b)
        if not a or not b or (a, b) in seen:
            continue
        if a not in CAT1:
            raise ValueError('异常大类「%s」不在系统范围内：%s' % (a, ' / '.join(CAT1)))
        seen.add((a, b))
        clean.append((a, b))
    c.execute('DELETE FROM exc_rules')
    c.executemany('INSERT INTO exc_rules(cat1, cat2) VALUES(?,?)', clean)
    c.commit()
    return len(clean)


def get_project_rules(c):
    """项目号填写规范（计划明细与异常明细共用）。表为空返回 ([], False) 表示未启用。"""
    rows = c.execute('SELECT project_no FROM project_rules ORDER BY project_no').fetchall()
    if not rows:
        return [], False
    return [r[0] for r in rows], True


def get_project_types(c):
    """返回 {project_no: '海工' | '商船'} 映射。"""
    rows = c.execute('SELECT project_no, project_type FROM project_rules ORDER BY project_no').fetchall()
    return {r[0]: norm_project_type(r[1]) for r in rows}


def project_rule_errs(projects, proj_on, project_no):
    """项目号填写规范校验：规范启用且项目号非空时，必须在允许清单内。
    是否必填由各表 REQUIRED 管，此处只管「填就得填对」。"""
    val = norm(project_no)
    if not proj_on or not val:
        return []
    if val in set(projects):
        return []
    return ['项目号「%s」不在项目号填写规范内，请联系%s在「填写设置」中添加'
            % (val, RULE_OWNER)]


def set_project_rules(c, projects):
    """全量替换项目号填写规范。
    兼容两种入参：
    - ['F502HULL', 'S416-1']（缺省类型为海工，若库中原先已配置类型则保留）
    - [{'project_no': 'F502HULL', 'project_type': '海工'}, ...] 或 [('S416-1', '商船'), ...]
    """
    existing_types = get_project_types(c)
    seen, clean = set(), []
    for x in (projects or []):
        if isinstance(x, dict):
            v = norm(x.get('project_no') or x.get('project') or x.get('name'))
            raw_t = x.get('project_type') or x.get('type')
            pt = norm_project_type(raw_t) if norm(raw_t) else existing_types.get(v, '海工')
        elif isinstance(x, (list, tuple)) and len(x) >= 1:
            v = norm(x[0])
            pt = norm_project_type(x[1]) if len(x) >= 2 and norm(x[1]) else existing_types.get(v, '海工')
        else:
            v = norm(x)
            pt = existing_types.get(v, '海工')
        if not v or v in seen:
            continue
        seen.add(v)
        clean.append((v, pt))
    c.execute('DELETE FROM project_rules')
    c.executemany('INSERT INTO project_rules(project_no, project_type) VALUES(?,?)', clean)
    c.commit()
    return len(clean)


def migrate_legacy(c, legacy_path):
    """首次合并时把原异常看板库的数据一次性并入云端库，避免重复。"""
    if not os.path.isfile(legacy_path):
        return 0
    if c.execute('SELECT COUNT(*) FROM exceptions').fetchone()[0]:
        return 0
    try:
        src = sqlite3.connect(legacy_path)
        rows = src.execute('SELECT * FROM exc ORDER BY id').fetchall()
        cols = [r[1] for r in src.execute('PRAGMA table_info(exc)').fetchall()]
        src.close()
    except sqlite3.Error:
        return 0
    want = ['id'] + COLS + ['creator', 'created_at', 'updated_at']
    idx = [cols.index(k) if k in cols else -1 for k in want]
    # 显式列名：存量库 ALTER 出来的列顺序与建表顺序不同，不再依赖 VALUES 位置
    sql = 'INSERT INTO exceptions(%s) VALUES(%s)' % (','.join(want), ','.join('?' * len(want)))
    n = 0
    for r in rows:
        vals = [r[i] if 0 <= i < len(r) else '' for i in idx]
        c.execute(sql, vals)
        n += 1
    return n


def all_rows(c, q=''):
    rs = [row_to_dict(r) for r in c.execute('SELECT * FROM exceptions ORDER BY id').fetchall()]
    for i, r in enumerate(rs, start=1):
        r['seq'] = i
        r['status'] = derive_status(r['due_date'], r['done_date'])
        r['solve_days'] = calc_days(r['raise_date'], r['done_date'])
    if q:
        ql = q.lower()
        rs = [r for r in rs if any(ql in norm(r.get(k)).lower()
                                   for k in ('pipe_no', 'descr', 'raiser', 'solver', 'cat2', 'note'))]
    return rs


# ---------- xlsx ----------
def col_letter(n):
    s = ''
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def xml_cell(ref, value, style=1):
    if value is None or value == '':
        return '<c r="%s" s="%d"/>' % (ref, style)
    return '<c r="%s" s="%d" t="inlineStr"><is><t xml:space="preserve">%s</t></is></c>' % (ref, style, escape(str(value)))


def sheet_xml(head, rows, widths, freeze='A2', autofilter=None, hint_row=0, dv_col=None, dv_items=None, dvs=None):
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
                     ''.join(xml_cell(col_letter(j) + str(i), v, st) for j, v in enumerate(vals, start=1))))
    body.append('</sheetData>')
    if autofilter:
        body.append('<autoFilter ref="%s"/>' % autofilter)
    all_dvs = list(dvs or [])
    if dv_col and dv_items:
        all_dvs.append((dv_col, dv_items))
    valid_dvs = [(col, items) for col, items in all_dvs
                 if col and items and len(','.join(str(x) for x in items)) <= 250]
    if valid_dvs:
        dv_xml = ''.join(
            '<dataValidation type="list" allowBlank="1" sqref="%s2:%s1000"><formula1>"%s"</formula1></dataValidation>'
            % (col, col, escape(','.join(str(x) for x in items)))
            for col, items in valid_dvs)
        body.append('<dataValidations count="%d">%s</dataValidations>' % (len(valid_dvs), dv_xml))
    body.append('</worksheet>')
    return ''.join(body)


def make_xlsx(sheets):
    """sheets: [(name, sheet_xml_str)]"""
    buf = io.BytesIO()
    ct = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
          '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
          '<Default Extension="xml" ContentType="application/xml"/>',
          '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
          '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>']
    for i in range(len(sheets)):
        ct.append('<Override PartName="/xl/worksheets/sheet%d.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' % (i + 1))
    ct.append('</Types>')
    wb = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
          '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>']
    for i, (name, _) in enumerate(sheets):
        wb.append('<sheet name="%s" sheetId="%d" r:id="rId%d"/>' % (escape(name), i + 1, i + 1))
    wb.append('</sheets></workbook>')
    rels = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
            '<Relationships xmlns="http://schemas.openxmlformats.org/officeDocument/2006/relationships">']
    for i in range(len(sheets)):
        rels.append('<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet%d.xml"/>' % (i + 1, i + 1))
    rels.append('<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>' % (len(sheets) + 1))
    rels.append('</Relationships>')
    styles = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
              '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
              '<fonts count="3"><font><sz val="11"/><name val="Calibri"/></font>'
              '<font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font>'
              '<font><sz val="10"/><color rgb="FF86909C"/><name val="Calibri"/></font></fonts>'
              '<fills count="3"><fill><patternFill patternType="none"/></fill>'
              '<fill><patternFill patternType="gray125"/></fill>'
              '<fill><patternFill patternType="solid"><fgColor rgb="FF2B7FFF"/><bgColor indexed="64"/></patternFill></fill></fills>'
              '<borders count="2"><border><left/><right/><top/><bottom/><diagonal/></border>'
              '<border><left style="thin"><color rgb="FFE5E6EB"/></left><right style="thin"><color rgb="FFE5E6EB"/></right>'
              '<top style="thin"><color rgb="FFE5E6EB"/></top><bottom style="thin"><color rgb="FFE5E6EB"/></bottom><diagonal/></border></borders>'
              '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
              '<cellXfs count="4"><xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0"/>'
              '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0"/>'
              '<xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1"/>'
              '<xf numFmtId="0" fontId="2" fillId="0" borderId="1" xfId="0" applyFont="1"/></cellXfs>'
              '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>')
    root_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                 '<Relationships xmlns="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                 '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                 '</Relationships>')
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml', ''.join(ct))
        z.writestr('_rels/.rels', root_rels)
        z.writestr('xl/workbook.xml', ''.join(wb))
        z.writestr('xl/_rels/workbook.xml.rels', ''.join(rels))
        z.writestr('xl/styles.xml', styles)
        for i, (_, xml) in enumerate(sheets):
            z.writestr('xl/worksheets/sheet%d.xml' % (i + 1), xml)
    return buf.getvalue()


def _safe_xlsx_cell(v):
    if isinstance(v, str) and v and v[0] in ('=', '+', '-', '@', '\t', '\r'):
        return "'" + v
    return v


def build_export_xlsx(rows):
    head = ['序号'] + FIELDS + ['记录ID']
    # 值顺序必须与 FIELDS 一致：项目在序号之后、提出日期之前；末尾附记录ID供重导精准定位
    keys = ['seq', 'project', 'raise_date', 'raiser', 'pipe_no', 'cat1', 'cat2', 'descr',
            'solver', 'due_date', 'status', 'done_date', 'solve_days', 'progress', 'note', 'id']
    vals = [[_safe_xlsx_cell(r.get(k, '')) for k in keys] for r in rows]
    widths = dict(XLSX_WIDTHS, **{'序号': 8, '记录ID': 10})
    last_col = chr(64 + len(head))  # A=65+序号列; 列数随字段定义变化, 不写死
    xml = sheet_xml(head, vals, widths, autofilter='A1:%s%d' % (last_col, len(vals) + 1))
    return make_xlsx([('异常明细', xml)])


def build_template_xlsx(c=None):
    """全表头空表：表头与「异常明细」导出完全一致（序号 + 13 字段），零数据行。
    填写后可用「粘贴」或「上传填写好的 xlsx」回填；列宽、单选、筛选与明细一致。
    传入 c 时把当前填写规范（大类→小类）写入填写说明，让线下填写即对齐口径。"""
    head = ['序号'] + FIELDS
    # 列位置随字段定义派生：A=序号，异常大类的下拉校验列因此是 66+index
    dvs = [(chr(66 + FIELDS.index('异常大类')), CAT1)]
    notes = [['用法', '在「异常明细」表填数据行；表头 15 列，勿增删或改名'],
             ['异常大类', '限 ' + ' / '.join(CAT1)],
             ['导入必填', ' / '.join(IMPORT_REQUIRED)],
             ['处理状态', '按日期自动推导，不需填写'],
             ['解决天数', '实际完成日期减提出日期，自动计算，不需填写'],
             ['序号', '留空即可，导出明细时自动补'],
             ['回填方式', '填写后上传本文件，或复制含表头区域粘贴到导入弹窗']]
    if c is not None:
        proj_rules, proj_on = get_project_rules(c)
        if proj_on:
            dvs.append((chr(66 + FIELDS.index('项目')), proj_rules))
            notes.append(['规范·项目号', '项目号限：' + ' / '.join(proj_rules)])
        rules, rule_on = get_rules(c)
        if rule_on:
            for a in sorted(rules):
                notes.append(['规范·%s' % a, '异常小类限：' + ' / '.join(sorted(rules[a]))])
        if proj_on or rule_on:
            notes.append(['规范拦截', '不在上述规范内的项目号或分类组合无法导入；如需新增请联系%s在系统「填写设置」中添加' % RULE_OWNER])
    xml = sheet_xml(head, [], XLSX_WIDTHS,
                    autofilter='A1:%s1' % chr(64 + len(head)), dvs=dvs)
    note = sheet_xml(['项目', '说明'], notes, {'项目': 16, '说明': 64})
    return make_xlsx([('异常明细', xml), ('填写说明', note)])


def parse_xlsx(data, sheet_name='异常明细'):
    """解析填写后的 xlsx，返回 (head, rows, recs)。
    head/rows 保留用户原始填写（含序号列、未知列），recs 按表头名映射供入库。
    三者逐行对齐、跳过全空行；日期单元格归一为 YYYY-MM-DD。"""
    import openpyxl
    from datetime import datetime as _dt, date as _date
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        ws = wb[sheet_name] if sheet_name in wb.sheetnames else wb.active
        it = ws.iter_rows(values_only=True)
        head = [norm(x) for x in next(it, ())]
        def cell(v):
            if v is None:
                return ''
            if isinstance(v, _dt):
                return v.date().isoformat()
            if isinstance(v, _date):
                return v.isoformat()
            return norm(v)
        rows, recs = [], []
        for r in it:
            cells = [cell(v) for v in r]
            rec = {canon_field(h): cells[i] for i, h in enumerate(head) if canon_field(h) in F2K or h == '记录ID'}
            if any(rec.get(k) for k in F2K):
                rows.append(cells)
                recs.append(rec)
        return head, rows, recs
    finally:
        wb.close()


def parse_xlsx_records(data, sheet_name='异常明细'):
    """兼容旧调用：只取入库记录。"""
    return parse_xlsx(data, sheet_name)[2]


UPD = 'UPDATE exceptions SET project=?,raise_date=?,raiser=?,pipe_no=?,cat1=?,cat2=?,descr=?,solver=?,due_date=?,status=?,done_date=?,solve_days=?,progress=?,note=?,creator=?,created_at=?,updated_at=? WHERE id=?'
# 单条登记与批量导入共用同一条 INSERT，避免两处列清单漂移
INS = ('INSERT INTO exceptions(project,raise_date,raiser,pipe_no,cat1,cat2,descr,solver,'
       'due_date,status,done_date,solve_days,progress,note,creator,created_at,updated_at) '
       'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)')

# 留痕字段 = 用户可编辑列; 处理状态/解决天数为日期推导值, 由日期变更隐含, 不单独留痕
TRACK_FIELDS = ['项目', '提出日期', '提出人', '管段号', '异常大类', '异常小类', '异常描述',
                '主管', '要求完成日期', '实际完成日期', '进展', '备注']
# 重新导入更新时可覆盖的字段 = 全部可编辑列（含管段号与解决人）
UPSERT_FIELDS = ['项目', '提出日期', '提出人', '管段号', '异常大类', '异常小类', '异常描述',
                 '主管', '要求完成日期', '实际完成日期', '进展', '备注']

def log_change(c, batch, rid, field, old, new, who):
    c.execute('INSERT INTO exc_changes(batch,rec_id,field,old,new,who,created_at) '
              'VALUES(?,?,?,?,?,?,?)', (batch, rid, field, old or '', new or '', who, now()))

def sync_to_plan(c, exc_row, touched=None):
    """异常明细 → 计划明细反向同步：按定位键 (管段号, 主管) 自动同步
    实际完成日期、异常大类、异常小类、异常描述，并补绑 exc_id。
    仅直接写 plan_items，不回写 exceptions，避免循环触发。"""
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='plan_items'").fetchone():
        return 0
    pipe_no = norm(exc_row.get('pipe_no'))
    solver = norm(exc_row.get('solver'))
    eid = exc_row.get('id')
    if not (pipe_no and solver):
        return 0
    # 仅回写最新/未完工的一条绑定计划，避免历史周期同 exc_id 记录被连带污染
    hits = c.execute(
        "SELECT id, actual_date, cat1, cat2, descr, exc_id FROM plan_items "
        "WHERE exc_id=? "
        "ORDER BY CASE WHEN COALESCE(actual_date, '') = '' THEN 0 ELSE 1 END, plan_date DESC, id DESC LIMIT 1",
        (eid,)).fetchall() if eid is not None else []
    if not hits:
        if touched is None:
            # 新建异常首次绑定时，只挂接尚未完工且未绑定其他异常的最新计划行，不污染历史已完工记录
            hits = c.execute(
                "SELECT id, actual_date, cat1, cat2, descr, exc_id FROM plan_items "
                "WHERE pipe_no=? AND supervisor=? AND COALESCE(actual_date, '') = '' "
                "AND (exc_id IS NULL OR exc_id=?) "
                "ORDER BY plan_date DESC, id DESC LIMIT 1",
                (pipe_no, solver, eid)).fetchall()
        else:
            hits = c.execute(
                "SELECT id, actual_date, cat1, cat2, descr, exc_id FROM plan_items "
                "WHERE pipe_no=? AND supervisor=? AND (exc_id IS NULL OR exc_id=?) "
                "ORDER BY CASE WHEN COALESCE(actual_date, '') = '' THEN 0 ELSE 1 END, plan_date DESC, id DESC LIMIT 1",
                (pipe_no, solver, eid)).fetchall()
    if not hits:
        return 0
    done_date = date10(exc_row.get('done_date')) if norm(exc_row.get('done_date')) else ''
    cat1 = norm(exc_row.get('cat1'))
    cat2 = norm(exc_row.get('cat2'))
    descr = norm(exc_row.get('descr'))
    rules, rule_on = get_rules(c)
    ts = now()
    synced = 0
    for h in hits:
        pid = h[0]
        cur_adate, cur_c1, cur_c2, cur_ds, cur_eid = norm(h[1]), norm(h[2]), norm(h[3]), norm(h[4]), h[5]
        new_adate, new_c1, new_c2, new_ds = cur_adate, cur_c1, cur_c2, cur_ds
        if touched is None:
            if done_date:
                new_adate = done_date
            if cat1 and cat1 in CAT1:
                new_c1 = cat1
            if cat2:
                new_c2 = cat2
            if descr:
                new_ds = descr
        else:
            if '实际完成日期' in touched:
                new_adate = done_date
            if '异常大类' in touched and (not cat1 or cat1 in CAT1):
                new_c1 = cat1
            if '异常小类' in touched:
                new_c2 = cat2
            if '异常描述' in touched:
                new_ds = descr
        # 遵守填写规范：若分类组合不合规范则保留计划侧原分类，不把非法组合写入计划表
        if rule_on and new_c1 and new_c2 and new_c2 not in rules.get(new_c1, set()):
            new_c1, new_c2 = cur_c1, cur_c2
        new_eid = cur_eid or eid
        if (new_adate != cur_adate or new_c1 != cur_c1 or new_c2 != cur_c2
                or new_ds != cur_ds or new_eid != cur_eid):
            c.execute(
                'UPDATE plan_items SET actual_date=?, cat1=?, cat2=?, descr=?, exc_id=?, exc_synced_at=?, updated_at=? WHERE id=?',
                (new_adate, new_c1, new_c2, new_ds, new_eid, ts, ts, pid))
            synced += 1
    return synced


def insert_row(c, rec, sync_plan=True):
    """单条写入异常记录（与 bulk_insert / /api/exc/create 共用），写入后按定位键同步计划明细。"""
    cur = c.execute(INS, to_row(rec))
    eid = cur.lastrowid
    if sync_plan:
        r = c.execute('SELECT * FROM exceptions WHERE id=?', (eid,)).fetchone()
        if r:
            sync_to_plan(c, row_to_dict(r), touched=None)
    return eid


def update_row(c, rid, patch, who, batch, log=True, sync_plan=True):
    """按 id 更新一条记录(中文键 patch, 值为最终值), 字段级留痕。
    只留痕 TRACK_FIELDS 中实际发生变化的字段; 返回变更字段数, 记录不存在返回 -1。
    log=False 用于 revert_batch(回退留痕由其自身显式写入, 避免重复)。
    sync_plan=True 时按定位键 (管段号, 主管) 自动同步计划明细的同表头列。"""
    patch = canon_rec(patch)
    r = c.execute('SELECT * FROM exceptions WHERE id=?', (rid,)).fetchone()
    if not r:
        return -1
    base = row_to_dict(r)
    merged = {k: base.get(F2K[k], '') for k in FIELDS}
    merged.update(patch)
    merged['creator'] = base.get('creator', '')
    n = 0
    for k in TRACK_FIELDS:
        if k not in patch:
            continue  # 只对本次提交涉及的字段留痕; 状态/解决天数是推导值, 由日期变更隐含
        old, new = norm(base.get(F2K[k], '')), norm(merged.get(k, ''))
        if old != new and log:
            log_change(c, batch, rid, k, old, new, who)
            n += 1
    c.execute(UPD, to_row(merged, base=base) + (rid,))
    if sync_plan and any(k in patch for k in ('实际完成日期', '异常大类', '异常小类', '异常描述', '管段号', '主管')):
        r2 = c.execute('SELECT * FROM exceptions WHERE id=?', (rid,)).fetchone()
        if r2:
            sync_to_plan(c, row_to_dict(r2), touched=set(patch))
    return n

def close_rows(c, ids, who, done_date='', note='', remark='', owner=''):
    """关闭一批异常，返回实际关闭条数（已有关闭日期的跳过，不覆盖历史）。

    单一实现：/api/exc/close 与待办批量完成都走这里，避免两处口径漂移。
    note 追加到「进展」、remark 追加到「备注」、owner 改「解决人」，均用分号续写。
    不提交事务，由调用方统一 commit。
    """
    ids = [int(i) for i in ids]
    if not ids:
        return 0
    qs = ','.join('?' * len(ids))
    rows = c.execute('SELECT * FROM exceptions WHERE id IN (%s)' % qs, ids).fetchall()
    done_date = norm(done_date) or now()[:10]
    note, remark, owner = norm(note), norm(remark), norm(owner)
    n = 0
    rbatch = 'close-' + now().replace(' ', '_')
    for r in rows:
        base = row_to_dict(r)
        if base.get('done_date'):
            continue
        patch = {'实际完成日期': done_date}
        if note:
            patch['进展'] = (norm(base.get('progress', '')) + '；' + note).strip('；')
        if remark:
            patch['备注'] = (norm(base.get('note', '')) + '；' + remark).strip('；')
        if owner:
            patch['主管'] = owner
        update_row(c, r[0], patch, who, rbatch)
        n += 1
    return n


def revert_batch(c, batch, who):
    """按批次回退: 每条记录的每个字段回到该批次内最早的 old 值。
    回退动作本身以新批次 revert-<ts> 留痕, 可再次撤销。
    返回 (回退记录数, 回退字段数, 新批次号)。"""
    rows = c.execute(
        'SELECT rec_id, field, old FROM exc_changes WHERE batch=? AND id IN '
        '(SELECT MIN(id) FROM exc_changes WHERE batch=? GROUP BY rec_id, field)',
        (batch, batch)).fetchall()
    if not rows:
        return 0, 0, ''
    rbatch = 'revert-' + now().replace(' ', '_')
    by_rec = {}
    for rid, field, old in rows:
        cf = canon_field(field)
        if cf in TRACK_FIELDS:
            by_rec.setdefault(rid, {})[cf] = old
    n_rec = n_fld = 0
    for rid, patch in by_rec.items():
        # 回退留痕: old=当前值, new=回退目标值
        r = c.execute('SELECT * FROM exceptions WHERE id=?', (rid,)).fetchone()
        if not r:
            continue
        base = row_to_dict(r)
        for field, old in patch.items():
            cur = norm(base.get(F2K.get(field, ''), ''))
            if cur != norm(old):
                log_change(c, rbatch, rid, field, cur, old, who)
                n_fld += 1
        update_row(c, rid, patch, who, rbatch, log=False)
        n_rec += 1
    c.commit()
    return n_rec, n_fld, rbatch

def list_changes(c, limit=200, rec_id=None):
    """最近变更(新在前), 可按记录过滤。记录标识拼 管段号+解决人 便于阅读。"""
    q = ('SELECT ch.id, ch.batch, ch.rec_id, ch.field, ch.old, ch.new, ch.who, ch.created_at, '
         'e.pipe_no, e.solver FROM exc_changes ch LEFT JOIN exceptions e ON e.id=ch.rec_id ')
    args = []
    if rec_id:
        q += 'WHERE ch.rec_id=? '
        args.append(rec_id)
    q += 'ORDER BY ch.id DESC LIMIT ?'
    args.append(limit)
    return [dict(zip(['id', 'batch', 'rec_id', 'field', 'old', 'new', 'who', 'created_at',
                      'pipe_no', 'solver'], r)) for r in c.execute(q, args).fetchall()]


def _actor_info(actor):
    """返回 (is_restricted, me)。actor 为 None 或管理员时不限制归属。"""
    if not actor or actor.get('role') == 'admin':
        return False, ''
    return True, norm(actor.get('name'))


def exc_create_guard(actor, rec):
    """非管理员登记/导入新增异常：主管或提出人至少其一须为本人（允许本人提出并任命任意主管）。"""
    restricted, me = _actor_info(actor)
    if not restricted:
        return None
    if not me:
        return '账号未填写姓名，无法校验归属，请联系管理员补全姓名'
    rec = canon_rec(rec)
    if norm(rec.get('主管')) == me or norm(rec.get('提出人')) == me:
        return None
    return '仅允许登记或导入「主管」或「提出人」为本人的异常（当前主管「%s」、提出人「%s」）' % (
        norm(rec.get('主管')) or '（空）', norm(rec.get('提出人')) or '（空）')


def exc_update_guard(actor, base, patch):
    """非管理员修改/覆盖已有异常：
    - 库中原记录提出人 == 本人：可修改任意字段，包括任命/修改处理主管；
    - 库中原记录主管 == 本人：可修改业务字段，但不可擅自把主管改派给他人；
    - 两者皆非本人：禁止修改。"""
    restricted, me = _actor_info(actor)
    if not restricted:
        return None
    if not me:
        return '账号未填写姓名，无法校验归属，请联系管理员补全姓名'
    base_solver = norm(base.get('solver'))
    base_raiser = norm(base.get('raiser'))
    is_raiser = (base_raiser == me)
    is_solver = (base_solver == me)
    if not is_raiser and not is_solver:
        return '无权修改他人异常：该记录主管为「%s」、提出人为「%s」' % (
            base_solver or '（空）', base_raiser or '（空）')
    if '主管' in patch:
        new_solver = norm(patch.get('主管'))
        if new_solver != base_solver and not is_raiser:
            return '仅提出人或管理员可修改处理主管（该异常提出人为「%s」）' % (base_raiser or '（空）')
    return None


def exc_delete_guard(actor, rows):
    """非管理员删除异常：每条记录的主管或提出人须为本人。"""
    restricted, me = _actor_info(actor)
    if not restricted:
        return None
    if not me:
        return '账号未填写姓名，无法校验归属，请联系管理员补全姓名'
    for solver, raiser in rows:
        if norm(solver) != me and norm(raiser) != me:
            return '仅允许删除主管或提出人为本人的异常（存在他人记录：主管「%s」、提出人「%s」）' % (
                norm(solver) or '（空）', norm(raiser) or '（空）')
    return None


def _exc_patch_has_diff(base, patch):
    """判断非空 patch 相对库中原记录是否确有字段变化（用于导出全表重导时智能跳过他人未改动行）。"""
    for f, v in patch.items():
        if f not in F2K:
            continue
        k = F2K[f]
        nv = date10(v) if f in ('提出日期', '要求完成日期', '实际完成日期') else norm(v)
        ov = norm(base.get(k))
        if nv != ov:
            return True
    return False


def bulk_insert(c, recs, creator, upsert=False, batch=None, actor=None, skipped_rows=None):
    """批量入库单一实现：校验、推导、写入口径与粘贴导入完全一致。
    返回 (added, updated, failed, updated_rows)。
    - 填写规范：exc_rules 非空时，(异常大类, 异常小类) 必须在规范内；
    - 防重：(管段号, 解决人) 与库中已有记录或本批次内不允许重复；
    - upsert=True（导出明细→批量改→重新导入场景）：(管段号, 解决人) 命中库中
      已有记录时不报错，改为更新该记录（定位列之外全部字段，非空才覆盖），
      改动大类/小类时同样过填写规范校验，状态与解决天数按日期自动重推；
      全部字段级变更以 batch 留痕，可按批次回退。"""
    rules, rule_on = get_rules(c)
    proj_rules, proj_on = get_project_rules(c)
    ok, updated, fail = 0, 0, []
    updated_rows = []  # 1-based 行号, 报告中区分「导入更新」
    rbatch = batch or ('import-' + now().replace(' ', '_'))
    seen = {}  # (pipe_no, solver) -> 本批次内首次出现的行号
    for i, rec in enumerate(recs, start=1):
        rec = canon_rec(rec)
        key = (norm(rec.get('管段号')), norm(rec.get('主管')))
        rid = None
        if upsert:
            # 1) 优先按导出表自带的「记录ID」精准定位（支持修改解决人、管段号等任意字段）
            raw_id = norm(rec.get('记录ID') or rec.get('_id'))
            if raw_id.isdigit():
                hit = c.execute('SELECT id FROM exceptions WHERE id=?', (int(raw_id),)).fetchone()
                if hit:
                    rid = hit[0]
            # 2) 无记录ID时按 (管段号, 解决人) 定位
            if rid is None and all(key):
                hit = c.execute('SELECT id FROM exceptions WHERE pipe_no=? AND solver=?',
                                key).fetchone()
                if hit:
                    rid = hit[0]
            # 3) 兼容旧版导出表（无记录ID列）修改解决人后重导：唯一命中 (管段号, 提出日期, 提出人, 异常描述) 时原地更新
            if rid is None and key[0]:
                rd, rs, ds = date10(rec.get('提出日期')), norm(rec.get('提出人')), norm(rec.get('异常描述'))
                if rd and rs and ds:
                    hits = c.execute(
                        'SELECT id FROM exceptions WHERE pipe_no=? AND raise_date=? AND raiser=? AND descr=?',
                        (key[0], rd, rs, ds)).fetchall()
                    if len(hits) == 1:
                        rid = hits[0][0]
        if rid is not None:
            # 更新分支: 全部可编辑字段（含解决人/管段号）非空才覆盖; 过归属、规范与唯一性校验
            patch = {k: norm(rec.get(k)) for k in UPSERT_FIELDS if norm(rec.get(k))}
            base = row_to_dict(c.execute('SELECT * FROM exceptions WHERE id=?', (rid,)).fetchone())
            deny = exc_update_guard(actor, base, patch)
            if deny:
                if not _exc_patch_has_diff(base, patch):
                    if skipped_rows is not None:
                        skipped_rows.append(i)
                    continue
                fail.append({'row': i, 'pipe_no': norm(base.get('pipe_no')) or key[0],
                             'raise_date': date10(rec.get('提出日期')), 'errs': [deny]})
                continue
            # 与新增分支同口径：更新前校验日期，杜绝非法值绕过校验原样入库
            errs = validate({k: v for k, v in patch.items()
                             if k in ('提出日期', '要求完成日期', '实际完成日期')}, partial=True)
            if '异常大类' in patch or '异常小类' in patch:
                errs.extend(rule_errs(rules, rule_on,
                                      patch.get('异常大类') or base.get('cat1'),
                                      patch.get('异常小类') or base.get('cat2')))
            if '项目' in patch:
                errs.extend(project_rule_errs(proj_rules, proj_on, patch.get('项目')))
            # 解决人/管段号可被改写，改后组合仍须唯一
            new_key = (patch.get('管段号') or norm(base.get('pipe_no')),
                       patch.get('主管') or norm(base.get('solver')))
            if not errs and all(new_key):
                clash = c.execute(
                    'SELECT id FROM exceptions WHERE pipe_no=? AND solver=? AND id<>?',
                    (new_key[0], new_key[1], rid)).fetchone()
                if clash:
                    errs.append('管段号「%s」+主管「%s」组合已存在，不能重复' % new_key)
                elif new_key in seen and seen[new_key] != i:
                    errs.append('管段号「%s」+主管「%s」与本次导入第 %d 行重复'
                                % (new_key[0], new_key[1], seen[new_key]))
            if errs:
                fail.append({'row': i, 'pipe_no': new_key[0] or key[0],
                             'raise_date': date10(rec.get('提出日期')), 'errs': errs})
                continue
            if all(new_key):
                seen[new_key] = i
            n = update_row(c, rid, patch, creator, rbatch)
            if n >= 0:
                updated += 1; updated_rows.append(i)
            else:
                fail.append({'row': i, 'pipe_no': key[0], 'errs': ['记录不存在']})
            continue
        deny = exc_create_guard(actor, rec)
        if deny:
            fail.append({'row': i, 'pipe_no': norm(rec.get('管段号')),
                         'raise_date': date10(rec.get('提出日期')), 'errs': [deny]})
            continue
        errs = validate(rec, require_all=True)
        errs.extend(rule_errs(rules, rule_on, rec.get('异常大类'), rec.get('异常小类')))
        errs.extend(project_rule_errs(proj_rules, proj_on, rec.get('项目')))
        if not errs:
            dup = c.execute('SELECT COUNT(*) FROM exceptions WHERE pipe_no=? AND solver=?',
                            key).fetchone()[0]
            if dup:
                errs.append('管段号「%s」+主管「%s」组合已存在，不能重复导入'
                            % (key[0], key[1]))
            elif key in seen:
                errs.append('管段号「%s」+主管「%s」与本次导入第 %d 行重复'
                            % (key[0], key[1], seen[key]))
            else:
                seen[key] = i
        if errs:
            fail.append({'row': i, 'pipe_no': norm(rec.get('管段号')),
                         'raise_date': date10(rec.get('提出日期')), 'errs': errs})
            continue
        rec = dict(rec); rec['creator'] = creator
        try:
            insert_row(c, rec); ok += 1
        except Exception as e:
            fail.append({'row': i, 'pipe_no': norm(rec.get('管段号')), 'errs': [str(e)]})
    c.commit()
    return ok, updated, fail, updated_rows


def build_report(head, rows, fail, updated_rows=None, skipped_rows=None):
    """构造报错详表数据：导入原表头 + 「导入结果」列。
    失败行填校验原因；其余行按 updated_rows / skipped_rows（1-based）区分
    「导入更新」「跳过（他人记录未改动）」「导入成功」。"""
    reasons = {f['row']: '、'.join(f.get('errs', [])) for f in fail}
    upd = set(updated_rows or [])
    skip = set(skipped_rows or [])
    out_head = list(head) + ['导入结果']
    out_rows = []
    for i, cells in enumerate(rows, start=1):
        reason = reasons.get(i)
        if reason:
            result = '失败：' + reason
        elif i in upd:
            result = '导入更新'
        elif i in skip:
            result = '跳过（他人记录未改动）'
        else:
            result = '导入成功'
        out_rows.append(list(cells) + [result])
    fail_idx = [i - 1 for i in sorted(reasons)]  # 0-based 数据行索引
    skip_idx = [i - 1 for i in sorted(skip)]
    return {'head': out_head, 'rows': out_rows, 'fail_idx': fail_idx, 'skip_idx': skip_idx}


def build_report_xlsx(report):
    """用 openpyxl 生成报错详表：失败行的「导入结果」单元格红字，成功绿字。"""
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = '导入报错详表'
    head = report.get('head') or []
    ws.append(head)
    fail_idx = set(report.get('fail_idx') or [])
    skip_idx = set(report.get('skip_idx') or [])
    for c in ws[1]:
        c.font = Font(bold=True, color='FFFFFFFF')
        c.fill = PatternFill('solid', fgColor='FF2B7FFF')
    for i, row in enumerate(report.get('rows') or []):
        ws.append(row)
        cell = ws.cell(row=i + 2, column=len(head))
        if i in fail_idx:
            cell.font = Font(color='FFF53F3F', bold=True)
        elif i in skip_idx:
            cell.font = Font(color='FF86909C')
        else:
            cell.font = Font(color='FF00B42A')
        cell.alignment = Alignment(wrap_text=True, vertical='top')
    for j, h in enumerate(head, start=1):
        ws.column_dimensions[col_letter(j)].width = XLSX_WIDTHS.get(h, 20)
    ws.freeze_panes = 'A2'
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
