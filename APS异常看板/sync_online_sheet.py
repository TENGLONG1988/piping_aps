import os
import sys
import re
import json
import sqlite3
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

BASE = os.environ.get('APS_BOARD_DIR') or str(Path(__file__).resolve().parent)
DB = os.path.join(BASE, 'data', 'exceptions.db')
DOCID = os.environ.get('WECOM_DOCID', '')
SHEET = os.environ.get('WECOM_SHEET', '000001')
FIELDS = ['提出日期', '提出人', '管段号', '异常大类', '异常小类', '异常描述',
          '解决人', '要求完成日期', '处理状态', '实际完成日期', '解决天数', '进展', '备注']
COLS = ['raise_date', 'raiser', 'pipe_no', 'cat1', 'cat2', 'descr', 'solver',
        'due_date', 'status', 'done_date', 'solve_days', 'progress', 'note']
CAT1 = ['人', '机', '料', '法', '环', '测', '预警']
IMPORT_REQUIRED = ['提出日期', '提出人', '管段号', '异常大类', '异常小类',
                   '异常描述', '解决人', '要求完成日期']
EXPORT_DIR = os.path.join(BASE, 'data', 'sync')
os.makedirs(EXPORT_DIR, exist_ok=True)
LOG = os.path.join(EXPORT_DIR, 'last_sync.json')


def now():
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def txt(v):
    if v is None:
        return ''
    if isinstance(v, dict):
        v = v.get('value', '')
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def excel_date(v):
    if v is None or v == '':
        return ''
    if isinstance(v, dict):
        v = v.get('value', '')
    if isinstance(v, datetime):
        return v.strftime('%Y-%m-%d')
    if isinstance(v, (int, float)) and 20000 < float(v) < 80000:
        return (datetime(1899, 12, 30) + timedelta(days=float(v))).strftime('%Y-%m-%d')
    if isinstance(v, str) and re.fullmatch(r'\d{5}(?:\.\d+)?', v.strip()):
        return (datetime(1899, 12, 30) + timedelta(days=float(v.strip()))).strftime('%Y-%m-%d')
    s = str(v).strip().replace('/', '-')
    for fmt in ('%Y-%m-%d', '%Y-%m-%d %H:%M:%S'):
        try:
            return datetime.strptime(s, fmt).strftime('%Y-%m-%d')
        except ValueError:
            pass
    m = re.fullmatch(r'(\d{1,2})\s*月\s*(\d{1,2})\s*日?', s)
    if not m:
        m = re.fullmatch(r'(\d{1,2})-(\d{1,2})', s)
    if m:
        mo, da = int(m.group(1)), int(m.group(2))
        yr = datetime.now().year
        try:
            return datetime(yr, mo, da).strftime('%Y-%m-%d')
        except ValueError:
            return ''
    return ''


def cell_value(cell):
    if isinstance(cell, dict):
        return cell.get('value', '')
    return cell


def read_rows():
    if not DOCID:
        raise RuntimeError('缺少环境变量 WECOM_DOCID，请设置后重试')
    try:
        from wecom_export import file_export
        buf = file_export(docid=DOCID, target_type='xlsx')
        path = os.path.join(EXPORT_DIR, 'online.xlsx')
        with open(path, 'wb') as f:
            f.write(buf.getvalue() if hasattr(buf, 'getvalue') else buf.read())
        from openpyxl import load_workbook
        wb = load_workbook(path, data_only=True, read_only=True)
        ws = wb['异常登记'] if '异常登记' in wb.sheetnames else wb.worksheets[0]
        out = []
        for row in ws.iter_rows(min_row=2, min_col=1, max_col=13, values_only=True):
            out.append([cell_value(x) for x in row])
        wb.close()
        return out, 'wecom_export'
    except Exception:
        pass
    import subprocess
    raw = []
    head = None
    for start in range(1, 2000, 300):
        end = min(start + 299, 1969)
        rng = 'A%d:M%d' % (start, end)
        p = subprocess.run(['wecom', 'sheet', 'cells', 'get', '--json',
                            json.dumps({'docid': DOCID, 'sheet': SHEET, 'range': rng, 'csv': True},
                                       ensure_ascii=False)],
                           capture_output=True, text=True, encoding='utf-8')
        if p.returncode != 0:
            raise RuntimeError((p.stderr or p.stdout or '读取失败').strip())
        obj = json.loads(p.stdout)
        if obj.get('truncated'):
            raise RuntimeError('在线表格读取被截断：' + rng)
        import csv
        import io as _io
        rows = list(csv.reader(_io.StringIO(obj.get('csv_data', ''))))
        if start == 1:
            head = rows[0] if rows else []
            rows = rows[1:]
        raw.extend(rows)
        if end >= 1969:
            break
    if head is None or head[:13] != FIELDS:
        raise RuntimeError('在线表格表头与看板 13 列不一致')
    return raw, 'cells_get'


def normalize(rec):
    rec = dict(rec)
    for k in ('提出日期', '要求完成日期', '实际完成日期'):
        rec[k] = excel_date(rec.get(k))
    for k in ('处理状态', '解决天数'):
        rec[k] = ''
    return rec


def valid(rec):
    errs = []
    for k in IMPORT_REQUIRED:
        if not txt(rec.get(k)):
            errs.append(k + '不能为空')
    if txt(rec.get('异常大类')) not in CAT1:
        errs.append('异常大类应在枚举内：' + ' / '.join(CAT1))
    return errs


def key(rec):
    return (txt(rec.get('管段号')), txt(rec.get('提出日期')), txt(rec.get('异常描述')))


def upsert(recs, source):
    init_db()
    ok, changed, failed, unchanged = 0, 0, [], 0
    seen = set()
    today = datetime.now().strftime('%Y-%m-%d')
    with sqlite3.connect(DB) as c:
        existing = {}
        for r in c.execute('SELECT id,raise_date,pipe_no,descr,done_date,solve_days,creator,created_at FROM exc').fetchall():
            existing[(txt(r[2]), excel_date(r[1]), txt(r[3]))] = {
                'id': r[0], 'done_date': excel_date(r[4]), 'solve_days': txt(r[5]),
                'creator': txt(r[6]), 'created_at': txt(r[7])}
        for i, raw in enumerate(recs, start=2):
            vals = (list(raw) + [''] * 13)[:13]
            rec = normalize(dict(zip(FIELDS, vals)))
            if not any(txt(x) for x in vals):
                continue
            k = key(rec)
            if k in seen:
                continue
            seen.add(k)
            errs = valid(rec)
            if errs:
                failed.append({'row': i, 'pipe_no': txt(rec.get('管段号')),
                               'raise_date': txt(rec.get('提出日期')), 'errs': errs})
                continue
            rd, due, done = rec['提出日期'], rec['要求完成日期'], rec['实际完成日期']
            st = '已关闭' if done else ('已延期' if due and due < today else '待处理')
            days = ''
            if done and rd:
                days = (datetime.strptime(done, '%Y-%m-%d') - datetime.strptime(rd, '%Y-%m-%d')).days
            base = existing.get(k)
            vals_db = (rd, txt(rec.get('提出人')), txt(rec.get('管段号')), txt(rec.get('异常大类')),
                       txt(rec.get('异常小类')), txt(rec.get('异常描述')), txt(rec.get('解决人')),
                       due, st, done, days, txt(rec.get('进展')), txt(rec.get('备注')),
                       base['creator'] if base else '在线表格同步',
                       base['created_at'] if base else now(), now())
            if base:
                old = c.execute('SELECT raise_date,raiser,pipe_no,cat1,cat2,descr,solver,due_date,done_date,progress,note FROM exc WHERE id=?', (base['id'],)).fetchone()
                newcmp = (rd, txt(rec.get('提出人')), txt(rec.get('管段号')), txt(rec.get('异常大类')),
                          txt(rec.get('异常小类')), txt(rec.get('异常描述')), txt(rec.get('解决人')),
                          due, done, txt(rec.get('进展')), txt(rec.get('备注')))
                oldcmp = tuple(txt(x) for x in old[:8]) + (txt(old[8]), txt(old[9]), txt(old[10]))
                if oldcmp == newcmp:
                    unchanged += 1
                else:
                    c.execute('''UPDATE exc SET raise_date=?,raiser=?,pipe_no=?,cat1=?,cat2=?,descr=?,solver=?,
                        due_date=?,status=?,done_date=?,solve_days=?,progress=?,note=?,creator=?,created_at=?,updated_at=?
                        WHERE id=?''', vals_db + (base['id'],))
                    changed += 1
            else:
                c.execute('''INSERT INTO exc (raise_date,raiser,pipe_no,cat1,cat2,descr,solver,due_date,
                    status,done_date,solve_days,progress,note,creator,created_at,updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''', vals_db)
                ok += 1
        c.commit()
    return {'ok': True, 'source': source, 'added': ok, 'updated': changed,
            'unchanged': unchanged, 'failed': failed, 'total': len(seen), 'time': now()}


def init_db():
    with sqlite3.connect(DB) as c:
        c.execute('''CREATE TABLE IF NOT EXISTS exc (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            raise_date TEXT NOT NULL,
            raiser TEXT, pipe_no TEXT, cat1 TEXT, cat2 TEXT, descr TEXT,
            solver TEXT, due_date TEXT, status TEXT NOT NULL, done_date TEXT,
            solve_days REAL, progress TEXT, note TEXT, creator TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL)''')
        c.commit()


def run():
    rows, source = read_rows()
    result = upsert(rows, source)
    with open(LOG, 'w', encoding='utf-8') as f:
        json.dump({'summary': result, 'failed': result['failed'][:1000]}, f, ensure_ascii=False, indent=2)
    return result


if __name__ == '__main__':
    print(json.dumps(run(), ensure_ascii=False))
