# -*- coding: utf-8 -*-
"""「项目」字段端到端验证：老库迁移 → 登记/读回 → 模板/导出表头与顺序
→ xlsx 重导更新 → 字段级留痕与按批次回退。任一步不成立即红。"""
import os, sys, tempfile, sqlite3

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from server import exc

n = 0
def check(name, cond):
    global n
    print(('PASS ' if cond else 'FAIL ') + name)
    if not cond:
        sys.exit(1)
    n += 1

db = tempfile.mkdtemp() + '/t.db'
c = sqlite3.connect(db)
c.row_factory = sqlite3.Row

# 老库：没有 project 列，且已有一条历史数据
c.executescript('''CREATE TABLE exceptions(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 raise_date TEXT, raiser TEXT, pipe_no TEXT, cat1 TEXT, cat2 TEXT, descr TEXT,
 solver TEXT, due_date TEXT, status TEXT, done_date TEXT, solve_days TEXT,
 progress TEXT, note TEXT, creator TEXT, created_at TEXT, updated_at TEXT);
INSERT INTO exceptions(raise_date,raiser,pipe_no,cat1,cat2,descr,solver,due_date,status,
 done_date,solve_days,progress,note,creator,created_at,updated_at)
 VALUES('2026-01-01','旧用户','OLD-1','人','前道工序','旧记录','旧解决人','2026-01-09',
 '已关闭','2026-01-05','4','','','legacy','2026-01-01','2026-01-05');''')
c.commit()
exc.init_exc_db(c)  # 应补列且不动旧数据
cols = [r[1] for r in c.execute('PRAGMA table_info(exceptions)')]
check('老库补出 project 列', 'project' in cols)
old = exc.row_to_dict(c.execute('SELECT * FROM exceptions WHERE pipe_no=?', ('OLD-1',)).fetchone())
check('旧数据保留且项目为空', old['descr'] == '旧记录' and exc.norm(old['project']) == '')

base = {'提出日期': '2026-12-01', '提出人': '张三', '管段号': 'P001',
        '异常大类': '人', '异常小类': '前道工序', '异常描述': '法兰偏差',
        '解决人': '李四', '要求完成日期': '2026-12-10'}
rec = dict(base, **{'项目': '项目A'})
added, updated, fail, _ = exc.bulk_insert(c, [rec], 'tester')
check('带项目登记成功', added == 1 and not fail, )
row = exc.row_to_dict(c.execute('SELECT * FROM exceptions WHERE pipe_no=?', ('P001',)).fetchone())
check('项目读回正确', row['project'] == '项目A')

# 导出表头/值顺序：序号、项目、提出日期 …
xlsx = exc.build_export_xlsx([dict(row, seq=1)])
head, raw, recs = exc.parse_xlsx(xlsx)
check('导出表头 序号+字段+记录ID，项目在提出前',
      head[:3] == ['序号', '项目', '提出日期'] and head[-1] == '记录ID'
      and len(head) == 1 + len(exc.FIELDS) + 1)
check('导出值顺序对齐表头', raw[0][1] == '项目A' and recs[0]['项目'] == '项目A')
tpl = exc.build_template_xlsx(c)
theads, _, _ = exc.parse_xlsx(tpl)
check('导入模板含项目列且零数据行', theads[:3] == ['序号', '项目', '提出日期']
      and len(theads) == 1 + len(exc.FIELDS))

# 导出→改项目→重新导入更新（定位列 管段号+解决人 不变）
changed = dict(recs[0], **{'项目': '项目B'})
added2, updated2, fail2, urows = exc.bulk_insert(c, [changed], 'tester', upsert=True, batch='batch-project')
check('重导更新项目而不新增', added2 == 0 and updated2 == 1 and not fail2 and urows == [1])
row2 = exc.row_to_dict(c.execute('SELECT * FROM exceptions WHERE pipe_no=?', ('P001',)).fetchone())
check('导入更新后项目已变', row2['project'] == '项目B')
changes = [dict(r) for r in c.execute("SELECT field,old,new FROM exc_changes WHERE batch='batch-project'")]
check('项目变更被字段级留痕', any(x['field'] == '项目' and x['old'] == '项目A' and x['new'] == '项目B' for x in changes))

# 回退项目
n_rec, n_fld, rbatch = exc.revert_batch(c, 'batch-project', 'tester')
row3 = exc.row_to_dict(c.execute('SELECT * FROM exceptions WHERE pipe_no=?', ('P001',)).fetchone())
check('按批次回退项目成功', row3['project'] == '项目A' and n_rec == 1 and n_fld >= 1)

# 单条编辑改项目也留痕
cnt = exc.update_row(c, row['id'], {'项目': '项目C'}, 'tester', 'batch-edit')
check('单条编辑改项目留痕', cnt == 1 and
      c.execute("SELECT 1 FROM exc_changes WHERE batch='batch-edit' AND field='项目'").fetchone() is not None)

print('RESULT OK %d/%d' % (n, n))
