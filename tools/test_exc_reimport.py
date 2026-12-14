# -*- coding: utf-8 -*-
"""导出→改人→重导 的定位口径验证（Bug 回归：修改解决人后重导被当成新记录）。

三条定位路径都必须原地更新，且组合唯一性仍被拦：
 1 导出表带「记录ID」→ 按 id 精准定位（解决人、管段号同时改也能跟上）
 2 无记录ID、定位键未变 → 按 (管段号, 解决人) 定位
 3 无记录ID、定位键已变 → 四元组 (管段号, 提出日期, 提出人, 异常描述) 唯一命中时原地更新
另验证：改成已存在的组合被拒，且原记录不动。任一步不成立即红。
"""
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
exc.init_exc_db(c)

base = {'项目': '项目A', '提出日期': '2026-12-01', '提出人': '张三', '管段号': 'P001',
        '异常大类': '人', '异常小类': '前道工序', '异常描述': '法兰偏差',
        '解决人': '李四', '要求完成日期': '2026-12-10'}
added, updated, fail, _ = exc.bulk_insert(c, [dict(base)], 'tester')
check('初始登记 1 条', added == 1 and not fail)
rid = c.execute("SELECT id FROM exceptions WHERE pipe_no='P001'").fetchone()[0]

# 路径 1：带记录ID，同时改解决人与管段号
xlsx = exc.build_export_xlsx([dict(exc.row_to_dict(
    c.execute('SELECT * FROM exceptions WHERE id=?', (rid,)).fetchone()), seq=1)])
head, rows, recs = exc.parse_xlsx(xlsx)
check('导出带记录ID列且值即主键', head[-1] == '记录ID' and str(recs[0].get('记录ID')) == str(rid))

moved = dict(recs[0], **{'解决人': '王五', '管段号': 'P002'})
a2, u2, f2, urows = exc.bulk_insert(c, [moved], 'tester', upsert=True, batch='b1')
row = exc.row_to_dict(c.execute('SELECT * FROM exceptions WHERE id=?', (rid,)).fetchone())
check('改解决人+管段号后重导：更新而非新增',
      a2 == 0 and u2 == 1 and not f2 and urows == [1])
check('原记录被就地改写', row['solver'] == '王五' and row['pipe_no'] == 'P002')
check('总行数仍为 1', c.execute('SELECT COUNT(*) FROM exceptions').fetchone()[0] == 1)

# 路径 2：无记录ID、定位键未变（旧客户端只传业务列）
legacy = dict(base, **{'管段号': 'P002', '解决人': '王五', '项目': '项目B'})
a3, u3, f3, _ = exc.bulk_insert(c, [legacy], 'tester', upsert=True, batch='b2')
check('无记录ID但定位键未变：按管段号+解决人更新', a3 == 0 and u3 == 1 and not f3)

# 路径 3：无记录ID、定位键已变，四元组唯一命中
legacy2 = dict(base, **{'管段号': 'P002', '解决人': '赵六', '项目': '项目C'})
a4, u4, f4, _ = exc.bulk_insert(c, [legacy2], 'tester', upsert=True, batch='b3')
row = exc.row_to_dict(c.execute('SELECT * FROM exceptions WHERE id=?', (rid,)).fetchone())
check('无记录ID且改了解决人：四元组唯一命中原地更新', a4 == 0 and u4 == 1 and not f4)
check('解决人改为赵六且未新增行',
      row['solver'] == '赵六' and c.execute('SELECT COUNT(*) FROM exceptions').fetchone()[0] == 1)

# 组合唯一性仍被拦：改成与他人已存在的组合
other = dict(base, **{'管段号': 'P900', '解决人': '孙七', '异常描述': '另一条'})
exc.bulk_insert(c, [other], 'tester')
dup = dict(base, **{'记录ID': str(rid), '管段号': 'P900', '解决人': '孙七', '项目': '项目D'})
a5, u5, f5, _ = exc.bulk_insert(c, [dup], 'tester', upsert=True, batch='b4')
row = exc.row_to_dict(c.execute('SELECT * FROM exceptions WHERE id=?', (rid,)).fetchone())
check('改成已存在组合被拒', a5 == 0 and u5 == 0 and f5 and any('已存在' in e for e in f5[0]['errs']))
check('被拒的记录保持原样', row['pipe_no'] == 'P002' and row['solver'] == '赵六' and row['project'] == '项目C')

print('RESULT OK %d/%d' % (n, n))
