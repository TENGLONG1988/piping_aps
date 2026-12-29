# -*- coding: utf-8 -*-
"""项目看板扩展模块：
1. 管段需求计划导入与按「安装需求日期」升序排序（管段明细 / 托盘聚合 / 导出）；
2. 分段结构制作状态推导（按需求计划 5 列实际日期取最新节点，未命中托盘时按同项目分段号兜底）；
3. 托盘聚合各工序展示「累计未完成数量」（未配齐/未开料/未下料/未组对/未焊接/未放行/未交接），支持点击下钻对应未完成管段；
4. 管段明细增加「材料配齐」「已开料」列及关联「异常管理 → 异常明细」未关闭异常三列（异常大类/异常小类/异常描述）；
5. 管段台账实时关联「计划管理 → 日计划明细」(plan_items)，支持状态展示、多条历史弹窗、日计划状态筛选与托盘/分段覆盖统计。
"""
import hashlib
import json
import io
import os
import re
import sqlite3
import traceback
from datetime import datetime, date, timedelta
from pathlib import Path
from urllib.parse import urlparse, parse_qs

import openpyxl

from . import project as pj
from . import project_offshore as _pjo
from . import project_offshore_io as _pio

# 补齐 VLCC 管段状态表「材料齐全」表头别名，确保与「材料配齐」同等解析
if hasattr(pj, 'HEADER_ALIASES') and isinstance(pj.HEADER_ALIASES, dict):
    pj.HEADER_ALIASES.setdefault('材料齐全', 'mat_ready_date')


DEMAND_HEADER_ALIASES = {
    '分段号': 'block_no', '分段': 'block_no', '分段编号': 'block_no', '分段号/片体号': 'block_no',
    '预制托盘号': 'fab_pallet', '制作托盘号': 'fab_pallet', '托盘号(制作)': 'fab_pallet', '托盘号': 'fab_pallet',
    '项目计划开始日期': 'proj_plan_start', '计划开始日期': 'proj_plan_start',
    '项目计划完成日期': 'proj_plan_end', '计划完成日期': 'proj_plan_end',
    '安装需求日期': 'install_req_date', '需求日期': 'install_req_date', '托盘需求日期': 'install_req_date', '安装日期': 'install_req_date',
    '安装场地': 'install_site', '场地': 'install_site',
    '切割开始': 'cut_start', '切割开始日期': 'cut_start',
    '小组预制完成': 'sub_fab_end', '小组预制完成日期': 'sub_fab_end',
    '大组上胎': 'grand_jig_start', '大组上胎日期': 'grand_jig_start',
    '分段下胎': 'block_off_jig', '分段下胎日期': 'block_off_jig',
    '分段涂装开始': 'block_paint_start', '分段涂装开始日期': 'block_paint_start',
}
DEMAND_DATE_FIELDS = {
    'proj_plan_start', 'proj_plan_end', 'install_req_date',
    'cut_start', 'sub_fab_end', 'grand_jig_start', 'block_off_jig', 'block_paint_start',
}
DEMAND_ALL_FIELDS = (
    'block_no', 'fab_pallet', 'proj_plan_start', 'proj_plan_end', 'install_req_date',
    'install_site', 'cut_start', 'sub_fab_end', 'grand_jig_start', 'block_off_jig', 'block_paint_start',
)

# 分段结构制作 5 节点（按时间先后顺序，表中均为实际完成日期）
STRUCT_STAGES = (
    ('cut_start', '切割开始', 1),
    ('sub_fab_end', '小组预制完成', 2),
    ('grand_jig_start', '大组上胎', 3),
    ('block_off_jig', '分段下胎', 4),
    ('block_paint_start', '分段涂装开始', 5),
)


def _to_date_str(v):
    if v is None or isinstance(v, bool):
        return ''
    if isinstance(v, datetime):
        return v.strftime('%Y-%m-%d')
    if isinstance(v, date):
        return v.strftime('%Y-%m-%d')
    if isinstance(v, (int, float)) and 25000 <= v <= 70000:
        return (date(1899, 12, 30) + timedelta(days=int(v))).strftime('%Y-%m-%d')
    s = str(v).strip()
    if not s or s in ('-', '--', '/', 'NaT', 'None', 'nan'):
        return ''
    m = re.match(r'^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})', s)
    if m:
        return f'{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}'
    if re.match(r'^\d{8}$', s):
        return f'{s[:4]}-{s[4:6]}-{s[6:8]}'
    if re.match(r'^\d{5}(?:\.0+)?$', s):
        num = int(float(s))
        if 25000 <= num <= 70000:
            return (date(1899, 12, 30) + timedelta(days=num)).strftime('%Y-%m-%d')
    return ''


def init_demand_db(c):
    c.executescript("""
CREATE TABLE IF NOT EXISTS project_demand_plans(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 project_no TEXT NOT NULL,
 fab_pallet TEXT NOT NULL,
 block_no TEXT DEFAULT '',
 proj_plan_start TEXT DEFAULT '',
 proj_plan_end TEXT DEFAULT '',
 install_req_date TEXT DEFAULT '',
 install_site TEXT DEFAULT '',
 cut_start TEXT DEFAULT '',
 sub_fab_end TEXT DEFAULT '',
 grand_jig_start TEXT DEFAULT '',
 block_off_jig TEXT DEFAULT '',
 block_paint_start TEXT DEFAULT '',
 batch_id INTEGER DEFAULT 0,
 updated_by TEXT DEFAULT '',
 updated_at TEXT DEFAULT '',
 UNIQUE(project_no, fab_pallet)
);
CREATE INDEX IF NOT EXISTS idx_proj_demand_proj_date ON project_demand_plans(project_no, install_req_date, fab_pallet);

CREATE TABLE IF NOT EXISTS project_demand_batches(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 project_no TEXT NOT NULL,
 filename TEXT DEFAULT '',
 file_sha256 TEXT DEFAULT '',
 imported_by TEXT DEFAULT '',
 imported_at TEXT DEFAULT '',
 import_mode TEXT DEFAULT 'merge',
 total_rows INTEGER DEFAULT 0,
 with_date_cnt INTEGER DEFAULT 0,
 matched_pallets INTEGER DEFAULT 0,
 matched_spools INTEGER DEFAULT 0,
 unmatched_pallets INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_proj_demand_batches ON project_demand_batches(project_no, id DESC);
""")
    try:
        cols = {r[1] for r in c.execute('PRAGMA table_info(project_spools)').fetchall()}
        if cols:
            for col_name, col_def in (('mat_ready_date', "TEXT DEFAULT ''"), ('open_date', "TEXT DEFAULT ''")):
                if col_name not in cols:
                    c.execute(f'ALTER TABLE project_spools ADD COLUMN {col_name} {col_def}')
    except sqlite3.OperationalError:
        pass
    _pio.init_offshore_columns(c)
    c.commit()


def parse_demand_plan_xlsx(data):
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    ws = wb.active
    rows_iter = ws.iter_rows(values_only=True)
    header_row = None
    header_idx = 0
    for idx, row in enumerate(rows_iter, start=1):
        norms = [pj._norm_header(v) for v in row]
        mapped = {DEMAND_HEADER_ALIASES[n] for n in norms if n in DEMAND_HEADER_ALIASES}
        if 'fab_pallet' in mapped:
            header_row = norms
            header_idx = idx
            break
        if idx >= 10:
            break

    if not header_row:
        wb.close()
        raise ValueError('未在前 10 行找到「预制托盘号」或「托盘号」表头列，请确认上传的是管段/托盘需求计划表')

    col_map = {}
    for ci, h in enumerate(header_row):
        if not h:
            continue
        field = DEMAND_HEADER_ALIASES.get(h)
        if field and field not in col_map:
            col_map[field] = ci

    if 'fab_pallet' not in col_map:
        wb.close()
        raise ValueError('缺少必填列「预制托盘号」')
    if 'install_req_date' not in col_map:
        wb.close()
        raise ValueError('缺少必填列「安装需求日期」')

    by_pallet = {}
    dup_merged_cnt = 0
    for row in rows_iter:
        if not row:
            continue
        ci_pal = col_map['fab_pallet']
        fab_pallet = pj._to_str(row[ci_pal]) if ci_pal < len(row) else ''
        if not fab_pallet:
            continue

        rec = {}
        for field in DEMAND_ALL_FIELDS:
            ci = col_map.get(field)
            raw = row[ci] if (ci is not None and ci < len(row)) else None
            rec[field] = _to_date_str(raw) if field in DEMAND_DATE_FIELDS else pj._to_str(raw)
        rec['fab_pallet'] = fab_pallet

        if fab_pallet in by_pallet:
            dup_merged_cnt += 1
            prev = by_pallet[fab_pallet]
            if rec['install_req_date'] and (not prev['install_req_date'] or rec['install_req_date'] < prev['install_req_date']):
                prev['install_req_date'] = rec['install_req_date']
            for f in DEMAND_ALL_FIELDS:
                if f in ('fab_pallet', 'install_req_date'):
                    continue
                if not prev[f] and rec[f]:
                    prev[f] = rec[f]
        else:
            by_pallet[fab_pallet] = rec

    wb.close()
    recs = list(by_pallet.values())
    if not recs:
        raise ValueError('未解析到有效需求计划行（请确认表头下方存在托盘需求数据）')

    dates = sorted(r['install_req_date'] for r in recs if r['install_req_date'])
    return recs, {
        'header_row': header_idx,
        'matched_cols': len(col_map),
        'dup_merged_cnt': dup_merged_cnt,
        'with_date_cnt': len(dates),
        'date_min': dates[0] if dates else '',
        'date_max': dates[-1] if dates else '',
    }


def _match_demand_stats(c, project_no, recs):
    pal_spool_cnt = {}
    cur = c.execute(
        'SELECT fab_pallet, COUNT(*) FROM project_spools '
        'WHERE project_no=? AND is_active=1 AND is_excluded=0 AND fab_pallet!="" '
        'GROUP BY fab_pallet',
        (project_no,),
    )
    for pal, cnt in cur.fetchall():
        pal_spool_cnt[pal] = cnt

    matched_pallets = 0
    matched_spools = 0
    unmatched = []
    for r in recs:
        pal = r['fab_pallet']
        if pal in pal_spool_cnt:
            matched_pallets += 1
            matched_spools += pal_spool_cnt[pal]
        else:
            unmatched.append(pal)
    return matched_pallets, matched_spools, unmatched


def preview_demand_plan_import(c, project_no, filename, data):
    init_demand_db(c)
    project_no = pj._to_str(project_no)
    if not project_no:
        raise ValueError('请指定项目号（如 S416-1）')
    recs, meta = parse_demand_plan_xlsx(data)
    matched_pallets, matched_spools, unmatched = _match_demand_stats(c, project_no, recs)
    existing_cnt = c.execute(
        'SELECT COUNT(*) FROM project_demand_plans WHERE project_no=?',
        (project_no,),
    ).fetchone()[0]
    return {
        'project_no': project_no,
        'filename': os.path.basename(filename or ''),
        'file_sha256': hashlib.sha256(data).hexdigest()[:16],
        'total_rows': len(recs),
        'with_date_cnt': meta['with_date_cnt'],
        'dup_merged_cnt': meta['dup_merged_cnt'],
        'existing_cnt': existing_cnt,
        'matched_pallets': matched_pallets,
        'matched_spools': matched_spools,
        'unmatched_pallets': len(unmatched),
        'unmatched_samples': unmatched[:10],
        'date_min': meta['date_min'],
        'date_max': meta['date_max'],
    }


def execute_demand_plan_import(c, project_no, filename, data, who='', replace=False):
    init_demand_db(c)
    project_no = pj._to_str(project_no)
    if not project_no:
        raise ValueError('请指定项目号（如 S416-1）')
    recs, meta = parse_demand_plan_xlsx(data)
    matched_pallets, matched_spools, unmatched = _match_demand_stats(c, project_no, recs)
    ts = pj.now_ts()
    file_sha = hashlib.sha256(data).hexdigest()[:16]
    mode = 'replace' if replace else 'merge'

    cur_b = c.execute("""
INSERT INTO project_demand_batches(
 project_no, filename, file_sha256, imported_by, imported_at, import_mode,
 total_rows, with_date_cnt, matched_pallets, matched_spools, unmatched_pallets
) VALUES(?,?,?,?,?,?,?,?,?,?,?)
""", (
        project_no, os.path.basename(filename or ''), file_sha, who, ts, mode,
        len(recs), meta['with_date_cnt'], matched_pallets, matched_spools, len(unmatched),
    ))
    batch_id = cur_b.lastrowid

    if replace:
        c.execute('DELETE FROM project_demand_plans WHERE project_no=?', (project_no,))

    rows_to_upsert = [
        (
            project_no, r['fab_pallet'], r['block_no'],
            r['proj_plan_start'], r['proj_plan_end'], r['install_req_date'], r['install_site'],
            r['cut_start'], r['sub_fab_end'], r['grand_jig_start'], r['block_off_jig'], r['block_paint_start'],
            batch_id, who, ts,
        )
        for r in recs
    ]
    c.executemany("""
INSERT INTO project_demand_plans(
 project_no, fab_pallet, block_no,
 proj_plan_start, proj_plan_end, install_req_date, install_site,
 cut_start, sub_fab_end, grand_jig_start, block_off_jig, block_paint_start,
 batch_id, updated_by, updated_at
) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
ON CONFLICT(project_no, fab_pallet) DO UPDATE SET
 block_no=CASE WHEN excluded.block_no!='' THEN excluded.block_no ELSE project_demand_plans.block_no END,
 proj_plan_start=CASE WHEN excluded.proj_plan_start!='' THEN excluded.proj_plan_start ELSE project_demand_plans.proj_plan_start END,
 proj_plan_end=CASE WHEN excluded.proj_plan_end!='' THEN excluded.proj_plan_end ELSE project_demand_plans.proj_plan_end END,
 install_req_date=excluded.install_req_date,
 install_site=CASE WHEN excluded.install_site!='' THEN excluded.install_site ELSE project_demand_plans.install_site END,
 cut_start=CASE WHEN excluded.cut_start!='' THEN excluded.cut_start ELSE project_demand_plans.cut_start END,
 sub_fab_end=CASE WHEN excluded.sub_fab_end!='' THEN excluded.sub_fab_end ELSE project_demand_plans.sub_fab_end END,
 grand_jig_start=CASE WHEN excluded.grand_jig_start!='' THEN excluded.grand_jig_start ELSE project_demand_plans.grand_jig_start END,
 block_off_jig=CASE WHEN excluded.block_off_jig!='' THEN excluded.block_off_jig ELSE project_demand_plans.block_off_jig END,
 block_paint_start=CASE WHEN excluded.block_paint_start!='' THEN excluded.block_paint_start ELSE project_demand_plans.block_paint_start END,
 batch_id=excluded.batch_id,
 updated_by=excluded.updated_by,
 updated_at=excluded.updated_at
""", rows_to_upsert)
    c.commit()
    return {
        'batch_id': batch_id,
        'project_no': project_no,
        'filename': os.path.basename(filename or ''),
        'import_mode': mode,
        'total_rows': len(recs),
        'with_date_cnt': meta['with_date_cnt'],
        'dup_merged_cnt': meta['dup_merged_cnt'],
        'matched_pallets': matched_pallets,
        'matched_spools': matched_spools,
        'unmatched_pallets': len(unmatched),
        'date_min': meta['date_min'],
        'date_max': meta['date_max'],
    }


# ---------------------------------------------------------------------------
# 分段结构制作状态 & 现场异常明细匹配辅助
# ---------------------------------------------------------------------------

def _load_struct_maps(c, project_no):
    """加载需求计划中的 5 列结构实际日期，构建按托盘与按分段简码的查找表。"""
    by_pallet = {}
    by_block = {}
    rows = c.execute("""
SELECT fab_pallet, block_no, cut_start, sub_fab_end, grand_jig_start, block_off_jig, block_paint_start
FROM project_demand_plans
WHERE project_no=?
""", (project_no,)).fetchall()
    for pal, blk, d1, d2, d3, d4, d5 in rows:
        dates = {
            'cut_start': d1 or '',
            'sub_fab_end': d2 or '',
            'grand_jig_start': d3 or '',
            'block_off_jig': d4 or '',
            'block_paint_start': d5 or '',
        }
        if pal:
            by_pallet[pal] = dates
        sb = pj._short_block(blk)
        if sb:
            cur = by_block.setdefault(sb, {k: '' for k, _, _ in STRUCT_STAGES})
            for k, _, _ in STRUCT_STAGES:
                if dates[k] and (not cur[k] or dates[k] > cur[k]):
                    cur[k] = dates[k]
    return by_pallet, by_block


def _resolve_struct_status(fab_pallet, block_no, by_pallet, by_block):
    """按 5 列实际日期取最靠后的非空节点；若托盘未填结构日期，按同项目分段简码兜底。"""
    sb = pj._short_block(block_no)
    p_dates = by_pallet.get(fab_pallet)
    b_dates = by_block.get(sb) if sb else None
    if not p_dates and not b_dates:
        return {'struct_status': '', 'struct_date': '', 'struct_step': -1, 'struct_detail': ''}

    p_has_any = bool(p_dates and any(p_dates.get(k) for k, _, _ in STRUCT_STAGES))
    src_dates = p_dates if p_has_any else (b_dates or p_dates or {})
    merged = {k: (src_dates.get(k) or '') for k, _, _ in STRUCT_STAGES}

    status = '未开工'
    st_date = ''
    step = 0
    for k, lbl, idx in reversed(STRUCT_STAGES):
        if merged[k]:
            status = lbl
            st_date = merged[k]
            step = idx
            break
    detail = ' / '.join(f'{lbl}: {merged[k] or "—"}' for k, lbl, _ in STRUCT_STAGES)
    return {
        'struct_status': status,
        'struct_date': st_date,
        'struct_step': step,
        'struct_detail': detail,
    }


def _load_open_exceptions_map(c, project_no):
    """从同库「异常管理 → 异常明细」(exceptions 表) 加载未关闭异常。
    按 (project_no, spool_no) 精确匹配，并对历史未填 project 的异常按 spool_no 兜底。
    """
    by_proj_pipe = {}
    by_pipe_empty_proj = {}
    try:
        rows = c.execute("""
SELECT id, COALESCE(project, ''), COALESCE(pipe_no, ''),
       COALESCE(cat1, ''), COALESCE(cat2, ''), COALESCE(descr, '')
FROM exceptions
WHERE COALESCE(status, '') != '已关闭' AND COALESCE(done_date, '') = ''
ORDER BY id DESC
""").fetchall()
    except sqlite3.OperationalError:
        return by_proj_pipe, by_pipe_empty_proj

    pno_norm = (project_no or '').strip()
    for eid, eproj, epipe, c1, c2, dsc in rows:
        ep = epipe.strip()
        if not ep:
            continue
        pr = eproj.strip()
        item = {'id': eid, 'cat1': c1.strip(), 'cat2': c2.strip(), 'descr': dsc.strip()}
        if pr == pno_norm:
            by_proj_pipe.setdefault(ep, []).append(item)
        elif not pr:
            by_pipe_empty_proj.setdefault(ep, []).append(item)
    return by_proj_pipe, by_pipe_empty_proj


def _resolve_spool_exc(spool_no, by_proj_pipe, by_pipe_empty_proj):
    hits = by_proj_pipe.get(spool_no) or by_pipe_empty_proj.get(spool_no) or []
    if not hits:
        return {'exc_cat1': '', 'exc_cat2': '', 'exc_descr': '', 'exc_count': 0, 'exc_tooltip': ''}
    top = hits[0]
    if len(hits) == 1:
        tip = f'{top["cat1"]} / {top["cat2"]}：{top["descr"]}'
    else:
        tip = '\n'.join(f'{i}. [{h["cat1"]}/{h["cat2"]}] {h["descr"]}' for i, h in enumerate(hits, start=1))
    return {
        'exc_cat1': top['cat1'],
        'exc_cat2': top['cat2'],
        'exc_descr': top['descr'],
        'exc_count': len(hits),
        'exc_tooltip': tip,
    }


def _norm_pipe_key(s):
    return (s or '').strip().upper()


def _load_daily_plan_map(c, project_no):
    """从同库「计划管理 → 日计划明细」(plan_items 表) 加载该项目日计划。
    按 (project_no, pipe_no) 去空格+大写匹配，对历史未填 project_no 的记录按 pipe_no 兜底。
    每根管段按 plan_date DESC, id DESC 排序，hits[0] 即最新一条日计划。
    """
    by_proj_pipe = {}
    by_pipe_empty_proj = {}
    try:
        rows = c.execute("""
SELECT id, COALESCE(project_no, ''), COALESCE(pipe_no, ''),
       COALESCE(plan_date, ''), COALESCE(actual_date, ''),
       COALESCE(supervisor, ''), COALESCE(cat1, ''), COALESCE(cat2, ''), COALESCE(descr, '')
FROM plan_items
ORDER BY plan_date DESC, id DESC
""").fetchall()
    except sqlite3.OperationalError:
        return by_proj_pipe, by_pipe_empty_proj

    pno_norm = _norm_pipe_key(project_no)
    for pid, pproj, ppipe, pdt, adt, sup, c1, c2, dsc in rows:
        pk = _norm_pipe_key(ppipe)
        if not pk:
            continue
        pr = _norm_pipe_key(pproj)
        item = {
            'id': pid,
            'plan_date': (pdt or '').strip()[:10],
            'actual_date': (adt or '').strip()[:10],
            'supervisor': (sup or '').strip(),
            'cat1': (c1 or '').strip(),
            'cat2': (c2 or '').strip(),
            'descr': (dsc or '').strip(),
        }
        if pr == pno_norm:
            by_proj_pipe.setdefault(pk, []).append(item)
        elif not pr:
            by_pipe_empty_proj.setdefault(pk, []).append(item)
    return by_proj_pipe, by_pipe_empty_proj


def _daily_plan_item_status(item, today_d):
    adt = item.get('actual_date') or ''
    pdt = item.get('plan_date') or ''
    if adt:
        return 'done', '已落实', 0
    if pdt and pdt < today_d:
        od = pj._days_between(pdt, today_d) or 0
        return 'overdue', (f'已逾期{od}天' if od > 0 else '已逾期'), od
    return 'planned', '计划中', 0


def _resolve_spool_daily_plan(spool_no, by_proj_pipe, by_pipe_empty_proj, today_d):
    pk = _norm_pipe_key(spool_no)
    hits = by_proj_pipe.get(pk) or by_pipe_empty_proj.get(pk) or []
    if not hits:
        return {
            'dp_status': 'none',
            'dp_status_label': '未排计划',
            'dp_supervisor': '',
            'dp_plan_date': '',
            'dp_actual_date': '',
            'dp_overdue_days': 0,
            'dp_count': 0,
            'dp_tooltip': '',
            'dp_history': [],
        }
    top = hits[0]
    st, lbl, od = _daily_plan_item_status(top, today_d)
    hist = []
    tip_lines = []
    for idx, h in enumerate(hits[:8], start=1):
        hst, hlbl, _ = _daily_plan_item_status(h, today_d)
        hist.append({
            'id': h['id'],
            'plan_date': h['plan_date'],
            'actual_date': h['actual_date'],
            'supervisor': h['supervisor'],
            'status': hst,
            'status_label': hlbl,
            'cat1': h['cat1'],
            'cat2': h['cat2'],
            'descr': h['descr'],
        })
        dt_part = f"{h['plan_date']} → 实际 {h['actual_date']}" if h['actual_date'] else (h['plan_date'] or '—')
        extra = f"（{h['descr']}）" if h['descr'] else ''
        tip_lines.append(f"{idx}. [{hlbl}] {dt_part} · {h['supervisor'] or '未填主管'}{extra}")
    if len(hits) > 8:
        tip_lines.append(f"...共 {len(hits)} 条日计划记录")
    return {
        'dp_status': st,
        'dp_status_label': lbl,
        'dp_supervisor': top['supervisor'],
        'dp_plan_date': top['plan_date'],
        'dp_actual_date': top['actual_date'],
        'dp_overdue_days': od,
        'dp_count': len(hits),
        'dp_tooltip': '\n'.join(tip_lines),
        'dp_history': hist,
    }


def _match_daily_plan_filter(dp_status, daily_plan_flt):
    if not daily_plan_flt or daily_plan_flt == 'all':
        return True
    if daily_plan_flt == 'has':
        return dp_status != 'none'
    return dp_status == daily_plan_flt


def _compute_group_daily_plan_stats(c, where, params, group_col, group_keys, dp_proj_pipe, dp_empty_proj, today_d):
    """针对当前页的托盘/分段列表，统计每组的日计划覆盖/落实/逾期管段数。"""
    stats = {k: {'dp_planned': 0, 'dp_done': 0, 'dp_overdue': 0} for k in group_keys}
    if not group_keys or (not dp_proj_pipe and not dp_empty_proj):
        return stats
    placeholders = ','.join(['?'] * len(group_keys))
    rows = c.execute(
        f'SELECT s.{group_col}, s.spool_no FROM project_spools s '
        f'WHERE {where} AND s.{group_col} IN ({placeholders})',
        list(params) + list(group_keys),
    ).fetchall()
    for gkey, sp_no in rows:
        bucket = stats.get(gkey)
        if bucket is None:
            continue
        pk = _norm_pipe_key(sp_no)
        hits = dp_proj_pipe.get(pk) or dp_empty_proj.get(pk)
        if not hits:
            continue
        bucket['dp_planned'] += 1
        st, _, _ = _daily_plan_item_status(hits[0], today_d)
        if st == 'done':
            bucket['dp_done'] += 1
        elif st == 'overdue':
            bucket['dp_overdue'] += 1
    return stats


def _build_spool_where_aliased(project_no, area1='', area2='', block='', pallet='', stage='',
                               team='', material='', dn_band='', wip_overdue='', excluded='0', q='', alias='s'):
    pfx = f'{alias}.' if alias else ''
    where = [f'{pfx}project_no=?', f'{pfx}is_active=1']
    params = [project_no]
    if excluded == '0':
        where.append(f'{pfx}is_excluded=0')
    elif excluded == '1':
        where.append(f'{pfx}is_excluded=1')
    if area1 and area1 != 'all':
        where.append(f'{pfx}area1=?')
        params.append(area1)
    if area2 and area2 != 'all':
        where.append(f'{pfx}area2=?')
        params.append(area2)
    if block and block != 'all':
        where.append(f'({pfx}block_no=? OR {pfx}block_no LIKE ?)')
        params.extend([block, f'%/{block}'])
    if pallet and pallet != 'all':
        where.append(f'{pfx}fab_pallet=?')
        params.append(pallet)
    if stage and stage != 'all':
        if stage == 'issued':
            pass
        elif stage == 'mat_ready':
            where.append(f"COALESCE({pfx}mat_ready_date, '') != ''")
        elif stage == 'open':
            where.append(f"COALESCE({pfx}open_date, '') != ''")
        elif stage == 'paint_in':
            where.append(f"COALESCE({pfx}paint_in_date, '') != ''")
        elif stage == 'paint_out':
            where.append(f"COALESCE({pfx}paint_out_date, '') != ''")
        elif stage == 'wip':
            where.append(f"{pfx}current_stage IN ('cut','fit','weld','release')")
        elif stage in ('unfinished', 'un_handover'):
            where.append(f"{pfx}current_stage != 'handover'")
        elif stage == 'un_mat_ready':
            where.append(f"COALESCE({pfx}mat_ready_date, '') = '' AND COALESCE({pfx}open_date, '') = '' AND {pfx}current_stage = 'not_started'")
        elif stage == 'un_open':
            where.append(f"COALESCE({pfx}open_date, '') = '' AND {pfx}current_stage = 'not_started'")
        elif stage == 'un_cut':
            where.append(f"{pfx}current_stage = 'not_started'")
        elif stage == 'un_fit':
            where.append(f"{pfx}current_stage IN ('not_started','cut')")
        elif stage == 'un_weld':
            where.append(f"{pfx}current_stage IN ('not_started','cut','fit')")
        elif stage == 'un_release':
            where.append(f"{pfx}current_stage IN ('not_started','cut','fit','weld')")
        elif stage == 'ndt':
            where.append(f"COALESCE({pfx}ndt_date, '') != ''")
        elif stage == 'test':
            where.append(f"COALESCE({pfx}test_date, '') != ''")
        elif stage == 'hoist':
            where.append(f"COALESCE({pfx}hoist_date, '') != ''")
        elif stage == 'install_done':
            where.append(f"COALESCE({pfx}install_done_date, '') != ''")
        elif stage == 'un_hoist':
            where.append(f"COALESCE({pfx}hoist_date, '') = ''")
        elif stage == 'un_install':
            where.append(f"COALESCE({pfx}install_done_date, '') = ''")
        elif stage == 'has_dcr':
            where.append(f"COALESCE({pfx}dcr_no, '') != ''")
        else:
            where.append(f'{pfx}current_stage=?')
            params.append(stage)
    if team and team != 'all':
        where.append(f'{pfx}assigned_team=?')
        params.append(team)
    if material and material != 'all':
        if material == 'SS_ALL':
            where.append(f"({pfx}material IN ('SS','DSS','SDSS') OR {pfx}material LIKE '%316%' OR {pfx}material LIKE '%304%' OR {pfx}material LIKE '%SS%')")
        else:
            where.append(f'{pfx}material=?')
            params.append(material)
    if dn_band and dn_band != 'all':
        if dn_band == 'small':
            where.append(f'{pfx}dn_mm <= 50')
        elif dn_band == 'medium':
            where.append(f'{pfx}dn_mm > 50 AND {pfx}dn_mm <= 150')
        elif dn_band == 'large':
            where.append(f'{pfx}dn_mm > 150 AND {pfx}dn_mm <= 300')
        elif dn_band == 'xlarge':
            where.append(f'{pfx}dn_mm > 300')
    q = (q or '').strip()
    if q:
        where.append(f"({pfx}spool_no LIKE ? OR {pfx}fab_pallet LIKE ? OR {pfx}block_no LIKE ? OR {pfx}process_system LIKE ? OR COALESCE({pfx}dcr_no,'') LIKE ? OR COALESCE({pfx}install_team,'') LIKE ?)")
        lk = f'%{q}%'
        params.extend([lk, lk, lk, lk, lk, lk])
    return ' AND '.join(where), params


def _detect_spools_capabilities(c, project_no):
    row = c.execute("""
SELECT COUNT(*),
       SUM(CASE WHEN COALESCE(fab_pallet,'')!='' THEN 1 ELSE 0 END),
       SUM(CASE WHEN COALESCE(inch_dia,0)>0 THEN 1 ELSE 0 END),
       SUM(CASE WHEN COALESCE(hoist_date,'')!='' OR COALESCE(install_done_date,'')!='' OR COALESCE(install_team,'')!='' THEN 1 ELSE 0 END),
       SUM(CASE WHEN COALESCE(dcr_no,'')!='' THEN 1 ELSE 0 END),
       SUM(CASE WHEN COALESCE(test_report,'')!='' OR COALESCE(release_report,'')!='' THEN 1 ELSE 0 END)
FROM project_spools
WHERE project_no=? AND is_active=1 AND is_excluded=0
""", (project_no,)).fetchone()
    tot = row[0] or 0
    return {
        'has_pallet': bool(row[1]) if tot > 0 else True,
        'has_inch_dia': bool(row[2]),
        'has_field_data': bool(row[3]),
        'has_dcr_data': bool(row[4]),
        'has_report_data': bool(row[5]),
    }


def _spool_row_with_demand(r, ref_date, by_pallet, by_block, exc_proj_pipe, exc_empty_proj,
                           dwell_override=None, dp_proj_pipe=None, dp_empty_proj=None, today_d=None):
    d = pj._spool_row_to_dict(r, ref_date, dwell_override)
    d['install_req_date'] = r[22] if len(r) > 22 else ''
    d['mat_ready_date'] = r[23] if len(r) > 23 else ''
    d['open_date'] = r[24] if len(r) > 24 else ''
    d['inch_dia'] = round(float(r[25] or 0), 2) if len(r) > 25 else 0.0
    d['revision'] = r[26] if len(r) > 26 else ''
    d['dcr_no'] = r[27] if len(r) > 27 else ''
    d['test_date'] = r[28] if len(r) > 28 else ''
    d['test_pressure_actual'] = r[29] if len(r) > 29 else ''
    d['test_report'] = r[30] if len(r) > 30 else ''
    d['release_report'] = r[31] if len(r) > 31 else ''
    d['hoist_date'] = r[32] if len(r) > 32 else ''
    d['install_team'] = r[33] if len(r) > 33 else ''
    d['install_done_date'] = r[34] if len(r) > 34 else ''
    d.update(_resolve_struct_status(d['fab_pallet'], r[2], by_pallet, by_block))
    d.update(_resolve_spool_exc(d['spool_no'], exc_proj_pipe, exc_empty_proj))
    d.update(_resolve_spool_daily_plan(
        d['spool_no'],
        dp_proj_pipe or {},
        dp_empty_proj or {},
        today_d or pj.today_str(),
    ))
    return d



_COL_NUM_RE = re.compile(r'^-?\d+(?:\.\d+)?$')


def _parse_col_filters(raw):
    """解析前端传来的 Excel 表头多列筛选 JSON -> {col_key: set(str)}（键名有序，顺序无关）。"""
    if not raw:
        return {}
    if isinstance(raw, dict):
        obj = raw
    else:
        try:
            obj = json.loads(str(raw))
        except Exception:
            return {}
    if not isinstance(obj, dict):
        return {}
    out = {}
    for k in sorted(obj.keys()):
        if not isinstance(k, str) or not k.strip():
            continue
        v = obj[k]
        if isinstance(v, (list, tuple, set)):
            vals = {str(x) for x in v if x is not None}
            if vals:
                out[k.strip()] = vals
    return out


def canonical_col_filters_str(raw):
    """将 col_filters 归一化为键与值均升序排列的标准 JSON，消除顺序差异对缓存键的影响。"""
    cf = _parse_col_filters(raw)
    if not cf:
        return ''
    norm = {k: sorted(cf[k]) for k in sorted(cf.keys())}
    return json.dumps(norm, ensure_ascii=False, separators=(',', ':'))


def _sort_facet_vals(vals):
    """按 Excel 习惯排序：数字升序、字符串自然序、空值/— 置底。"""
    def _key(v):
        s = str(v or '')
        if s in ('', '—', '(空白)'):
            return (2, 0.0, s)
        cleaned = re.sub(r'[% ,t天根]+$', '', s)
        if _COL_NUM_RE.match(cleaned):
            try:
                return (0, float(cleaned), s)
            except ValueError:
                pass
        return (1, 0.0, s)
    return sorted(vals, key=_key)


def _group_dp_summary(item):
    planned = int(item.get('dp_planned') or 0)
    done = int(item.get('dp_done') or 0)
    ov = int(item.get('dp_overdue') or 0)
    if planned <= 0:
        return '0'
    return f'{done}/{planned}' + (f'逾{ov}' if ov > 0 else '')


def _spool_dp_label(item):
    st = item.get('dp_status') or 'none'
    cnt = int(item.get('dp_count') or 0)
    if st == 'none' or not cnt:
        return '未排计划'
    if st == 'done':
        return '已落实'
    if st == 'overdue':
        od = int(item.get('dp_overdue_days') or 0)
        return f'逾{od}天' if od > 0 else '已逾期'
    return '计划中'


def _pallet_col_val(item, col_key):
    if col_key == 'fab_pallet':
        return str(item.get('fab_pallet') or '')
    if col_key == 'block':
        return str(item.get('block') or '')
    if col_key == 'area1':
        return str(item.get('area1') or '')
    if col_key == 'area_block':
        return f"{item.get('area1') or ''}/{item.get('block') or ''}"
    if col_key == 'install_req_date':
        return str(item.get('install_req_date') or '') or '—'
    if col_key == 'install_site':
        return str(item.get('install_site') or '') or '—'
    if col_key == 'struct_status':
        return str(item.get('struct_status') or '') or '未关联'
    if col_key == 'total':
        return str(int(item.get('total') or 0))
    if col_key == 'total_inch':
        return f"{float(item.get('total_inch') or 0):.1f}"
    if col_key == 'wt_t':
        return f"{float(item.get('wt_t') or 0):.2f}"
    if col_key in ('un_mat_ready', 'un_open', 'un_cut', 'un_fit', 'un_weld', 'un_release', 'cut', 'fit', 'weld', 'release', 'handover', 'remaining'):
        return str(int(item.get(col_key) or 0))
    if col_key == 'un_handover':
        n = int(item.get('un_handover') or 0)
        return '齐套' if n == 0 else str(n)
    if col_key == 'hoist':
        return f"{int(item.get('hoist') or 0)} ({round(float(item.get('hoist_pct') or 0))}%)"
    if col_key == 'install_done':
        return f"{int(item.get('install_done') or 0)} ({round(float(item.get('install_pct') or 0))}%)"
    if col_key == 'dp_summary':
        return _group_dp_summary(item)
    if col_key == 'handover_pct':
        return f"{float(item.get('handover_pct') or 0):.1f}%"
    return str(item.get(col_key) or '')


def _spool_col_val(item, col_key):
    if col_key == 'spool_no':
        return str(item.get('spool_no') or '')
    if col_key == 'area_block':
        return f"{item.get('area1') or ''}/{item.get('block') or ''}"
    if col_key == 'fab_pallet':
        return str(item.get('fab_pallet') or '')
    if col_key == 'install_req_date':
        return str(item.get('install_req_date') or '') or '—'
    if col_key == 'struct_status':
        return str(item.get('struct_status') or '') or '未关联'
    if col_key == 'assigned_team':
        return str(item.get('assigned_team') or '') or '—'
    if col_key == 'mat_dn':
        return f"{item.get('material') or ''} · DN{round(float(item.get('dn_mm') or 0))}"
    if col_key == 'mat_inch_dn':
        return f"{item.get('material') or ''} · {float(item.get('inch_dia') or 0):.2f}\" (DN{round(float(item.get('dn_mm') or 0))})"
    if col_key == 'weight_kg':
        return f"{float(item.get('weight_kg') or 0):.1f}"
    if col_key == 'stage_label':
        return str(item.get('stage_label') or '')
    if col_key == 'dwell_days':
        dw = item.get('dwell_days')
        return f"{dw}天" if dw is not None else '—'
    if col_key == 'dp_status_label':
        return _spool_dp_label(item)
    if col_key in ('mat_ready_date', 'open_date', 'cut_date', 'fit_date', 'weld_date',
                   'test_date', 'release_date', 'handover_date', 'hoist_date',
                   'install_team', 'install_done_date', 'exc_cat1', 'exc_cat2', 'exc_descr'):
        return str(item.get(col_key) or '') or '—'
    if col_key == 'dcr_rev':
        dcr = str(item.get('dcr_no') or '').strip()
        rev = str(item.get('revision') or '').strip()
        if dcr:
            return dcr + (f' v{rev}' if rev else '')
        return f'v{rev}' if rev else '—'
    return str(item.get(col_key) or '')


def _anomaly_col_val(item, col_key):
    if col_key == 'severity':
        return str(item.get('severity') or '')
    if col_key == 'anomaly_name':
        return str(item.get('anomaly_name') or '')
    if col_key == 'spool_area_pal':
        return f"{item.get('spool_no') or ''} · {item.get('area1') or ''}/{item.get('block_no') or ''} · {item.get('fab_pallet') or ''}"
    if col_key == 'assigned_team':
        return str(item.get('assigned_team') or '') or '—'
    if col_key == 'detail':
        return str(item.get('detail') or '') or '—'
    if col_key == 'status_label':
        return str(item.get('status_label') or '')
    if col_key == 'assignee_due':
        who = str(item.get('assignee') or '') or '—'
        due = str(item.get('due_date') or '')
        return f'{who} (截止 {due})' if due else who
    return str(item.get(col_key) or '')


def _apply_col_filters(items, col_filters, val_fn, skip_col=None):
    if not col_filters:
        return items
    active = [(ck, allowed) for ck, allowed in col_filters.items() if ck != skip_col and allowed]
    if not active:
        return items
    out = []
    for it in items:
        ok = True
        for ck, allowed in active:
            if val_fn(it, ck) not in allowed:
                ok = False
                break
        if ok:
            out.append(it)
    return out


def _build_facets_result(items, col_key, col_filters, val_fn, limit=1000):
    base = _apply_col_filters(items, col_filters, val_fn, skip_col=col_key)
    vals = _sort_facet_vals({val_fn(it, col_key) for it in base})
    total_distinct = len(vals)
    return {
        'col': col_key,
        'values': vals[:limit],
        'total_distinct': total_distinct,
        'truncated': total_distinct > limit,
    }


def query_anomalies_with_col_filters(c, project_no, category='all', code='all', severity='all',
                                     status='active', team='all', q='', page=1, page_size=50,
                                     col_filters='', col_facets=''):
    cf = _parse_col_filters(col_filters)
    cf_col = (col_facets or '').strip()
    if not cf and not cf_col:
        return pj.build_anomalies_board(
            c, project_no, category=category, code=code, severity=severity,
            status=status, team=team, q=q, page=page, page_size=page_size,
        )
    # 复用基础看板 KPI/趋势/字典，再对全量异常行执行 Excel 多列联动筛选与重算分页
    base = pj.build_anomalies_board(
        c, project_no, category=category, code=code, severity=severity,
        status=status, team=team, q=q, page=1, page_size=10,
    )
    where, params = pj._build_anomaly_where(project_no, category, code, severity, status, team, q)
    cur_r = c.execute(f"""
SELECT id, spool_no, anomaly_code, category, anomaly_name, severity, dept, detail,
       area1, block_no, fab_pallet, assigned_team, status, assignee, due_date,
       forward_note, forwarded_by, forwarded_at, closed_at, closed_by, is_active, updated_at
FROM project_anomalies
WHERE {where}
ORDER BY CASE severity WHEN 'P0' THEN 0 WHEN 'P1' THEN 1 ELSE 2 END,
         CASE status WHEN 'open' THEN 0 WHEN 'forwarded' THEN 1 ELSE 2 END,
         id ASC
""", params)
    cols = [d[0] for d in cur_r.description]
    all_items = []
    for r in cur_r.fetchall():
        d = dict(zip(cols, r))
        d['category_label'] = pj.CATEGORY_LABELS.get(d['category'], d['category'])
        d['status_label'] = pj.STATUS_LABELS.get(d['status'], d['status'])
        all_items.append(d)
    if cf_col:
        return _build_facets_result(all_items, cf_col, cf, _anomaly_col_val)
    filtered = _apply_col_filters(all_items, cf, _anomaly_col_val)
    total_filtered = len(filtered)
    page_size = min(200, max(10, int(page_size or 50)))
    max_pg = max(1, (total_filtered + page_size - 1) // page_size)
    page = min(max(1, int(page or 1)), max_pg)
    sliced = filtered[(page - 1) * page_size: page * page_size]
    base['total_filtered'] = total_filtered
    base['page'] = page
    base['page_size'] = page_size
    base['items'] = sliced
    return base


def query_spools_with_demand(c, project_no, mode='spool', page=1, page_size=50, **flt):
    init_demand_db(c)
    today_d = pj.today_str()
    b = c.execute('SELECT ref_date FROM project_import_batches WHERE project_no=? ORDER BY id DESC LIMIT 1', (project_no,)).fetchone()
    ref_date = (b[0] if b and b[0] else today_d)
    daily_plan_flt = (flt.pop('daily_plan', '') or '').strip().lower()
    col_filters = _parse_col_filters(flt.pop('col_filters', ''))
    col_facets = (flt.pop('col_facets', '') or '').strip()
    where, params = _build_spool_where_aliased(project_no, alias='s', **flt)
    by_pallet, by_block = _load_struct_maps(c, project_no)
    dp_proj_pipe, dp_empty_proj = _load_daily_plan_map(c, project_no)
    caps = _detect_spools_capabilities(c, project_no)
    flt_opts = pj._project_filter_options(c, project_no)

    if mode == 'pallet':
        # 与 mode='spool' 保持完全一致：支持 wip_overdue 与 daily_plan 工具栏筛选
        wip_over_p = flt.get('wip_overdue') or ''
        has_dp_p = daily_plan_flt in ('none', 'planned', 'overdue', 'done', 'has')
        pal_where = where
        pal_params = list(params)
        if wip_over_p in ('7', '14') or has_dp_p:
            extra_pw = " AND s.current_stage IN ('cut','fit','weld','release')" if wip_over_p in ('7', '14') else ''
            cand_rows = c.execute(
                f"SELECT s.id, s.spool_no, s.current_stage, s.cut_date, s.fit_date, s.weld_date, s.release_date "
                f"FROM project_spools s WHERE {where}{extra_pw}",
                params,
            ).fetchall()
            thr_p = int(wip_over_p) if wip_over_p in ('7', '14') else None
            matched_ids = []
            for cr in cand_rows:
                if thr_p is not None:
                    st_dt = {'cut': cr[3], 'fit': cr[4], 'weld': cr[5], 'release': cr[6]}[cr[2]]
                    age = pj._days_between(st_dt, ref_date) or 0
                    if age <= thr_p:
                        continue
                if has_dp_p:
                    pk = _norm_pipe_key(cr[1])
                    hits = dp_proj_pipe.get(pk) or dp_empty_proj.get(pk)
                    dp_st = _daily_plan_item_status(hits[0], today_d)[0] if hits else 'none'
                    if not _match_daily_plan_filter(dp_st, daily_plan_flt):
                        continue
                matched_ids.append(int(cr[0]))
            if not matched_ids:
                if col_facets:
                    return {'col': col_facets, 'values': [], 'total_distinct': 0, 'truncated': False}
                return {
                    'mode': 'pallet', 'group_by_block': not caps['has_pallet'],
                    'capabilities': caps, 'filter_options': flt_opts,
                    'total': 0, 'page': 1, 'page_size': min(200, max(10, int(page_size or 50))),
                    'items': [], 'ref_date': ref_date,
                }
            id_csv = ','.join(str(x) for x in matched_ids)
            pal_where = f"({where}) AND s.id IN ({id_csv})"

        need_all_dp = bool(col_facets == 'dp_summary' or 'dp_summary' in col_filters)
        if not caps['has_pallet']:
            # 无制作托盘号项目（如海工 F502HULL）：自动降级为「分段聚合」
            rows = c.execute(f"""
SELECT s.block_no, MAX(s.area1),
       COUNT(*), ROUND(SUM(s.weight_kg)/1000.0, 2), ROUND(SUM(COALESCE(s.inch_dia, 0)), 1),
       SUM(CASE WHEN s.current_stage='not_started' THEN 1 ELSE 0 END) AS un_cut,
       SUM(CASE WHEN s.current_stage IN ('not_started','cut') THEN 1 ELSE 0 END) AS un_fit,
       SUM(CASE WHEN s.current_stage IN ('not_started','cut','fit') THEN 1 ELSE 0 END) AS un_weld,
       SUM(CASE WHEN s.current_stage IN ('not_started','cut','fit','weld') THEN 1 ELSE 0 END) AS un_release,
       SUM(CASE WHEN s.current_stage!='handover' THEN 1 ELSE 0 END) AS un_handover,
       SUM(CASE WHEN s.cut_date!='' THEN 1 ELSE 0 END) AS cut_cnt,
       SUM(CASE WHEN s.fit_date!='' THEN 1 ELSE 0 END) AS fit_cnt,
       SUM(CASE WHEN s.weld_date!='' THEN 1 ELSE 0 END) AS weld_cnt,
       SUM(CASE WHEN s.release_date!='' THEN 1 ELSE 0 END) AS release_cnt,
       SUM(CASE WHEN s.handover_date!='' THEN 1 ELSE 0 END) AS handover_cnt,
       SUM(CASE WHEN COALESCE(s.hoist_date,'')!='' THEN 1 ELSE 0 END) AS hoist_cnt,
       SUM(CASE WHEN COALESCE(s.install_done_date,'')!='' THEN 1 ELSE 0 END) AS install_done_cnt
FROM project_spools s
WHERE {pal_where}
GROUP BY s.block_no
ORDER BY CASE WHEN SUM(CASE WHEN s.current_stage!='handover' THEN 1 ELSE 0 END) = 0 THEN 1 ELSE 0 END ASC,
         SUM(CASE WHEN s.current_stage!='handover' THEN 1 ELSE 0 END) ASC,
         s.block_no ASC
""", pal_params).fetchall()
            dp_all_blk = (
                _compute_group_daily_plan_stats(
                    c, pal_where, pal_params, 'block_no', [r[0] for r in rows], dp_proj_pipe, dp_empty_proj, today_d
                ) if need_all_dp else None
            )

            def _build_blk_item(r, dp_map):
                tot = r[2]
                un_hand = r[9]
                done_hand = tot - un_hand
                blk_short = pj._short_block(r[0]) or r[0]
                dp_st = (dp_map or {}).get(r[0], {'dp_planned': 0, 'dp_done': 0, 'dp_overdue': 0})
                return {
                    'fab_pallet': '', 'area1': r[1], 'block': blk_short, 'block_raw': r[0],
                    **dp_st,
                    'install_req_date': '',
                    'install_site': '',
                    'struct_status': '', 'struct_date': '', 'struct_step': -1, 'struct_detail': '',
                    'total': tot, 'wt_t': r[3], 'total_inch': r[4],
                    'un_mat_ready': 0, 'un_open': 0,
                    'un_cut': r[5], 'un_fit': r[6], 'un_weld': r[7], 'un_release': r[8], 'un_handover': un_hand,
                    'cut': r[10], 'fit': r[11], 'weld': r[12], 'release': r[13], 'handover': r[14],
                    'hoist': r[15], 'install_done': r[16],
                    'remaining': un_hand,
                    'handover_pct': round(done_hand * 100.0 / tot, 1) if tot else 0.0,
                    'hoist_pct': round(r[15] * 100.0 / tot, 1) if tot else 0.0,
                    'install_pct': round(r[16] * 100.0 / tot, 1) if tot else 0.0,
                }

            if col_facets or col_filters:
                all_items = [_build_blk_item(r, dp_all_blk) for r in rows]
                if col_facets:
                    return _build_facets_result(all_items, col_facets, col_filters, _pallet_col_val)
                filtered_items = _apply_col_filters(all_items, col_filters, _pallet_col_val)
                total = len(filtered_items)
                page_size = min(200, max(10, int(page_size or 50)))
                max_pg = max(1, (total + page_size - 1) // page_size)
                page = min(max(1, int(page or 1)), max_pg)
                items = filtered_items[(page - 1) * page_size: page * page_size]
                if not need_all_dp and items:
                    dp_page = _compute_group_daily_plan_stats(
                        c, pal_where, pal_params, 'block_no', [it['block_raw'] for it in items], dp_proj_pipe, dp_empty_proj, today_d
                    )
                    for it in items:
                        it.update(dp_page.get(it['block_raw'], {'dp_planned': 0, 'dp_done': 0, 'dp_overdue': 0}))
                return {
                    'mode': 'pallet', 'group_by_block': True, 'capabilities': caps, 'filter_options': flt_opts,
                    'total': total, 'page': page, 'page_size': page_size, 'items': items, 'ref_date': ref_date,
                }

            total = len(rows)
            page = max(1, int(page or 1))
            page_size = min(200, max(10, int(page_size or 50)))
            sliced = rows[(page - 1) * page_size: page * page_size]
            dp_blk_stats = _compute_group_daily_plan_stats(
                c, pal_where, pal_params, 'block_no', [r[0] for r in sliced], dp_proj_pipe, dp_empty_proj, today_d
            )
            items = [_build_blk_item(r, dp_blk_stats) for r in sliced]
            return {
                'mode': 'pallet', 'group_by_block': True, 'capabilities': caps, 'filter_options': flt_opts,
                'total': total, 'page': page, 'page_size': page_size, 'items': items, 'ref_date': ref_date,
            }

        rows = c.execute(f"""
SELECT s.fab_pallet, MAX(s.area1), MAX(s.block_no),
       COALESCE(MAX(d.install_req_date), '') AS install_req_date,
       COUNT(*), ROUND(SUM(s.weight_kg)/1000.0, 2),
       SUM(CASE WHEN COALESCE(s.mat_ready_date,'')='' AND COALESCE(s.open_date,'')='' AND s.current_stage='not_started' THEN 1 ELSE 0 END) AS un_mat_ready,
       SUM(CASE WHEN COALESCE(s.open_date,'')='' AND s.current_stage='not_started' THEN 1 ELSE 0 END) AS un_open,
       SUM(CASE WHEN s.current_stage='not_started' THEN 1 ELSE 0 END) AS un_cut,
       SUM(CASE WHEN s.current_stage IN ('not_started','cut') THEN 1 ELSE 0 END) AS un_fit,
       SUM(CASE WHEN s.current_stage IN ('not_started','cut','fit') THEN 1 ELSE 0 END) AS un_weld,
       SUM(CASE WHEN s.current_stage IN ('not_started','cut','fit','weld') THEN 1 ELSE 0 END) AS un_release,
       SUM(CASE WHEN s.current_stage!='handover' THEN 1 ELSE 0 END) AS un_handover,
       SUM(CASE WHEN s.cut_date!='' THEN 1 ELSE 0 END) AS cut_cnt,
       SUM(CASE WHEN s.fit_date!='' THEN 1 ELSE 0 END) AS fit_cnt,
       SUM(CASE WHEN s.weld_date!='' THEN 1 ELSE 0 END) AS weld_cnt,
       SUM(CASE WHEN s.release_date!='' THEN 1 ELSE 0 END) AS release_cnt,
       SUM(CASE WHEN s.handover_date!='' THEN 1 ELSE 0 END) AS handover_cnt,
       COALESCE(MAX(d.install_site), '') AS install_site
FROM project_spools s
LEFT JOIN project_demand_plans d
  ON d.project_no = s.project_no AND d.fab_pallet = s.fab_pallet
WHERE {pal_where}
GROUP BY s.fab_pallet
ORDER BY CASE WHEN COALESCE(MAX(d.install_req_date), '') = '' THEN 1 ELSE 0 END ASC,
         COALESCE(MAX(d.install_req_date), '') ASC,
         SUM(CASE WHEN s.current_stage!='handover' THEN 1 ELSE 0 END) ASC,
         s.fab_pallet ASC
""", pal_params).fetchall()
        dp_all_pal = (
            _compute_group_daily_plan_stats(
                c, pal_where, pal_params, 'fab_pallet', [r[0] for r in rows], dp_proj_pipe, dp_empty_proj, today_d
            ) if need_all_dp else None
        )

        def _build_pal_item(r, dp_map):
            tot = r[4]
            un_hand = r[12]
            done_hand = tot - un_hand
            st_info = _resolve_struct_status(r[0], r[2], by_pallet, by_block)
            dp_st = (dp_map or {}).get(r[0], {'dp_planned': 0, 'dp_done': 0, 'dp_overdue': 0})
            return {
                'fab_pallet': r[0], 'area1': r[1], 'block': pj._short_block(r[2]),
                **dp_st,
                'install_req_date': r[3],
                'install_site': r[18],
                **st_info,
                'total': tot, 'wt_t': r[5],
                'un_mat_ready': r[6], 'un_open': r[7], 'un_cut': r[8],
                'un_fit': r[9], 'un_weld': r[10], 'un_release': r[11], 'un_handover': un_hand,
                'cut': r[13], 'fit': r[14], 'weld': r[15], 'release': r[16], 'handover': r[17],
                'remaining': un_hand,
                'handover_pct': round(done_hand * 100.0 / tot, 1) if tot else 0.0,
            }

        if col_facets or col_filters:
            all_items = [_build_pal_item(r, dp_all_pal) for r in rows]
            if col_facets:
                return _build_facets_result(all_items, col_facets, col_filters, _pallet_col_val)
            filtered_items = _apply_col_filters(all_items, col_filters, _pallet_col_val)
            total = len(filtered_items)
            page_size = min(200, max(10, int(page_size or 50)))
            max_pg = max(1, (total + page_size - 1) // page_size)
            page = min(max(1, int(page or 1)), max_pg)
            items = filtered_items[(page - 1) * page_size: page * page_size]
            if not need_all_dp and items:
                dp_page = _compute_group_daily_plan_stats(
                    c, pal_where, pal_params, 'fab_pallet', [it['fab_pallet'] for it in items], dp_proj_pipe, dp_empty_proj, today_d
                )
                for it in items:
                    it.update(dp_page.get(it['fab_pallet'], {'dp_planned': 0, 'dp_done': 0, 'dp_overdue': 0}))
            return {
                'mode': 'pallet', 'group_by_block': False, 'capabilities': caps, 'filter_options': flt_opts,
                'total': total, 'page': page, 'page_size': page_size, 'items': items, 'ref_date': ref_date,
            }

        total = len(rows)
        page = max(1, int(page or 1))
        page_size = min(200, max(10, int(page_size or 50)))
        sliced = rows[(page - 1) * page_size: page * page_size]
        dp_pal_stats = _compute_group_daily_plan_stats(
            c, pal_where, pal_params, 'fab_pallet', [r[0] for r in sliced], dp_proj_pipe, dp_empty_proj, today_d
        )
        items = [_build_pal_item(r, dp_pal_stats) for r in sliced]
        return {
            'mode': 'pallet', 'group_by_block': False, 'capabilities': caps, 'filter_options': flt_opts,
            'total': total, 'page': page, 'page_size': page_size, 'items': items, 'ref_date': ref_date,
        }

    exc_proj_pipe, exc_empty_proj = _load_open_exceptions_map(c, project_no)

    spool_cols_sql = """
SELECT s.spool_no, s.area1, s.block_no, s.fab_pallet, s.material, s.dn_mm, s.length_mm, s.weight_kg,
       s.process_system, s.pipe_grade, s.working_stage, s.surface_route, s.assigned_team, s.current_stage,
       s.cut_date, s.fit_date, s.weld_date, s.release_date, s.handover_date, s.is_excluded, s.exclude_reason, s.remark,
       COALESCE(d.install_req_date, '') AS install_req_date,
       COALESCE(s.mat_ready_date, '') AS mat_ready_date,
       COALESCE(s.open_date, '') AS open_date,
       COALESCE(s.inch_dia, 0) AS inch_dia,
       COALESCE(s.revision, '') AS revision,
       COALESCE(s.dcr_no, '') AS dcr_no,
       COALESCE(s.test_date, '') AS test_date,
       COALESCE(s.test_pressure_actual, '') AS test_pressure_actual,
       COALESCE(s.test_report, '') AS test_report,
       COALESCE(s.release_report, '') AS release_report,
       COALESCE(s.hoist_date, '') AS hoist_date,
       COALESCE(s.install_team, '') AS install_team,
       COALESCE(s.install_done_date, '') AS install_done_date
FROM project_spools s
LEFT JOIN project_demand_plans d
  ON d.project_no = s.project_no AND d.fab_pallet = s.fab_pallet
"""

    wip_over = flt.get('wip_overdue') or ''
    has_dp_filter = daily_plan_flt in ('none', 'planned', 'overdue', 'done', 'has')
    if wip_over in ('7', '14') or has_dp_filter or col_filters or col_facets:
        extra_w = " AND s.current_stage IN ('cut','fit','weld','release')" if wip_over in ('7', '14') else ''
        all_rows = c.execute(
            f"{spool_cols_sql} WHERE {where}{extra_w} "
            "ORDER BY CASE WHEN COALESCE(d.install_req_date, '') = '' THEN 1 ELSE 0 END ASC, "
            "COALESCE(d.install_req_date, '') ASC, s.area1 ASC, s.block_no ASC, s.fab_pallet ASC, s.spool_no ASC",
            params,
        ).fetchall()
        thr = int(wip_over) if wip_over in ('7', '14') else None
        filtered = []
        for r in all_rows:
            age = None
            if thr is not None:
                st = r[13]
                st_dt = {'cut': r[14], 'fit': r[15], 'weld': r[16], 'release': r[17]}[st]
                age = pj._days_between(st_dt, ref_date) or 0
                if age <= thr:
                    continue
            if has_dp_filter:
                pk = _norm_pipe_key(r[0])
                hits = dp_proj_pipe.get(pk) or dp_empty_proj.get(pk)
                dp_st = _daily_plan_item_status(hits[0], today_d)[0] if hits else 'none'
                if not _match_daily_plan_filter(dp_st, daily_plan_flt):
                    continue
            filtered.append((age, r))
        if thr is not None:
            filtered.sort(key=lambda x: (1 if not x[1][22] else 0, x[1][22] or '', -(x[0] or 0), x[1][0]))

        if col_facets or col_filters:
            all_items = [
                _spool_row_with_demand(
                    r, ref_date, by_pallet, by_block, exc_proj_pipe, exc_empty_proj,
                    age, dp_proj_pipe, dp_empty_proj, today_d,
                )
                for age, r in filtered
            ]
            if col_facets:
                return _build_facets_result(all_items, col_facets, col_filters, _spool_col_val)
            matched = _apply_col_filters(all_items, col_filters, _spool_col_val)
            total = len(matched)
            page_size = min(200, max(10, int(page_size or 50)))
            max_pg = max(1, (total + page_size - 1) // page_size)
            page = min(max(1, int(page or 1)), max_pg)
            items = matched[(page - 1) * page_size: page * page_size]
            return {
                'mode': 'spool', 'capabilities': caps, 'filter_options': flt_opts,
                'total': total, 'page': page, 'page_size': page_size, 'items': items, 'ref_date': ref_date,
            }

        total = len(filtered)
        page = max(1, int(page or 1))
        page_size = min(200, max(10, int(page_size or 50)))
        sliced = filtered[(page - 1) * page_size: page * page_size]
        items = [
            _spool_row_with_demand(
                r, ref_date, by_pallet, by_block, exc_proj_pipe, exc_empty_proj,
                age, dp_proj_pipe, dp_empty_proj, today_d,
            )
            for age, r in sliced
        ]
        return {
            'mode': 'spool', 'capabilities': caps, 'filter_options': flt_opts,
            'total': total, 'page': page, 'page_size': page_size, 'items': items, 'ref_date': ref_date,
        }

    total = c.execute(f'SELECT COUNT(*) FROM project_spools s WHERE {where}', params).fetchone()[0]
    page = max(1, int(page or 1))
    page_size = min(200, max(10, int(page_size or 50)))
    offset = (page - 1) * page_size
    cur = c.execute(f"""
{spool_cols_sql}
WHERE {where}
ORDER BY CASE WHEN COALESCE(d.install_req_date, '') = '' THEN 1 ELSE 0 END ASC,
         COALESCE(d.install_req_date, '') ASC,
         s.area1 ASC, s.block_no ASC, s.fab_pallet ASC, s.spool_no ASC
LIMIT ? OFFSET ?
""", params + [page_size, offset])
    items = [
        _spool_row_with_demand(
            r, ref_date, by_pallet, by_block, exc_proj_pipe, exc_empty_proj,
            None, dp_proj_pipe, dp_empty_proj, today_d,
        )
        for r in cur.fetchall()
    ]
    return {
        'mode': 'spool', 'capabilities': caps, 'filter_options': flt_opts,
        'total': total, 'page': page, 'page_size': page_size, 'items': items, 'ref_date': ref_date,
    }

def export_spools_with_demand(c, project_no, **flt):
    init_demand_db(c)
    today_d = pj.today_str()
    daily_plan_flt = (flt.pop('daily_plan', '') or '').strip().lower()
    where, params = _build_spool_where_aliased(project_no, alias='s', **flt)
    by_pallet, by_block = _load_struct_maps(c, project_no)
    exc_proj_pipe, exc_empty_proj = _load_open_exceptions_map(c, project_no)
    dp_proj_pipe, dp_empty_proj = _load_daily_plan_map(c, project_no)
    caps = _detect_spools_capabilities(c, project_no)
    has_offshore = caps['has_inch_dia'] or caps['has_field_data'] or caps['has_dcr_data'] or caps['has_report_data']

    rows = c.execute(f"""
SELECT s.spool_no, s.area1, s.block_no, s.fab_pallet,
       COALESCE(d.install_req_date, '') AS install_req_date,
       s.assigned_team, s.material, s.dn_mm, s.length_mm, s.weight_kg,
       s.process_system, s.pipe_grade, s.working_stage, s.surface_route, s.current_stage,
       COALESCE(s.mat_ready_date, ''), COALESCE(s.open_date, ''),
       s.cut_date, s.fit_date, s.weld_date, s.release_date, s.handover_date, s.remark,
       COALESCE(s.inch_dia, 0), COALESCE(s.revision, ''), COALESCE(s.dcr_no, ''),
       COALESCE(s.test_date, ''), COALESCE(s.test_pressure_actual, ''),
       COALESCE(s.test_report, ''), COALESCE(s.release_report, ''),
       COALESCE(s.hoist_date, ''), COALESCE(s.install_team, ''), COALESCE(s.install_done_date, '')
FROM project_spools s
LEFT JOIN project_demand_plans d
  ON d.project_no = s.project_no AND d.fab_pallet = s.fab_pallet
WHERE {where}
ORDER BY CASE WHEN COALESCE(d.install_req_date, '') = '' THEN 1 ELSE 0 END ASC,
         COALESCE(d.install_req_date, '') ASC,
         s.area1 ASC, s.block_no ASC, s.fab_pallet ASC, s.spool_no ASC
""", params).fetchall()

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = f'{project_no}_管段台账'
    headers = [
        '管段号', '一级区域', '分段', '制作托盘号', '安装需求日期', '结构制作状态',
        '应属班组', '材质', '通径(DN)', '长度(mm)', '重量(kg)',
        '工艺系统', '管道级别', '作业阶段', '工艺路线', '当前阶段',
        '材料配齐', '已开料', '下料日期', '组对日期', '焊接日期', '放行日期', '交接集配',
        '日计划状态', '责任工程师', '日计划日期', '实际完成日',
        '异常大类', '异常小类', '异常描述', '备注',
    ]
    widths = [28, 9, 9, 26, 13, 14, 11, 8, 9, 10, 10, 10, 9, 12, 10, 14, 12, 12, 12, 12, 12, 12, 12, 13, 11, 12, 12, 14, 16, 30, 16]
    if has_offshore:
        headers.extend(['寸径', '管段版本', '变更单号', '试压日期', '实际试压压力', '试压报告', '预制放行报告', '吊装日期', '安装班组', '安装完成日期'])
        widths.extend([8, 9, 26, 12, 12, 22, 22, 12, 18, 12])
    pj._apply_sheet_header(ws, headers, widths)
    for r in rows:
        dp_info = _resolve_spool_daily_plan(r[0], dp_proj_pipe, dp_empty_proj, today_d)
        if not _match_daily_plan_filter(dp_info['dp_status'], daily_plan_flt):
            continue
        st_info = _resolve_struct_status(r[3], r[2], by_pallet, by_block)
        st_text = st_info['struct_status'] + (f'({st_info["struct_date"]})' if st_info['struct_date'] else '')
        ex_info = _resolve_spool_exc(r[0], exc_proj_pipe, exc_empty_proj)
        row_out = [
            r[0], r[1], pj._short_block(r[2]), r[3], r[4], st_text,
            r[5], r[6], r[7], r[8], r[9],
            r[10], r[11], r[12], r[13], pj.STAGE_LABEL.get(r[14], r[14]),
            r[15], r[16], r[17], r[18], r[19], r[20], r[21],
            dp_info['dp_status_label'], dp_info['dp_supervisor'], dp_info['dp_plan_date'], dp_info['dp_actual_date'],
            ex_info['exc_cat1'], ex_info['exc_cat2'], ex_info['exc_descr'], r[22],
        ]
        if has_offshore:
            row_out.extend([r[23], r[24], r[25], r[26], r[27], r[28], r[29], r[30], r[31], r[32]])
        ws.append(row_out)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


_DEMAND_CLOUD_LOADER_SNIPPET = """
/* 项目看板需求计划扩展模块按需挂载（project_demand.js） */
(function () {
  if (typeof document === 'undefined' || document.getElementById('apsProjectDemandJs')) return;
  var sc = document.createElement('script');
  sc.id = 'apsProjectDemandJs';
  sc.defer = true;
  sc.src = 'project_demand.js';
  document.head.appendChild(sc);
})();
"""


def install_routes(app_mod):
    if getattr(app_mod, '_project_demand_routes_installed', False):
        return
    app_mod._project_demand_routes_installed = True

    if hasattr(pj, 'HEADER_ALIASES') and isinstance(pj.HEADER_ALIASES, dict):
        pj.HEADER_ALIASES.setdefault('材料齐全', 'mat_ready_date')

    orig_init_project_db = pj.init_project_db

    def _wrapped_init_project_db(c):
        orig_init_project_db(c)
        init_demand_db(c)

    pj.init_project_db = _wrapped_init_project_db
    pj.query_spools = query_spools_with_demand
    pj.export_spools_xlsx = export_spools_with_demand

    Handler = app_mod.Handler
    orig_do_get = Handler.do_GET
    orig_post_inner = Handler._do_POST_inner
    cloud_js_path = Path(__file__).resolve().parent.parent / 'aps_web' / 'cloud.js'

    def _demand_do_get(self):
        u = urlparse(self.path)
        if u.path == '/cloud.js' and cloud_js_path.is_file():
            try:
                raw = cloud_js_path.read_text(encoding='utf-8')
                if 'apsProjectCss' not in raw:
                    raw = raw + '\n' + pj._CLOUD_LOADER_SNIPPET
                if 'apsProjectDemandJs' not in raw:
                    raw = raw + '\n' + _DEMAND_CLOUD_LOADER_SNIPPET
                body = raw.encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/javascript; charset=utf-8')
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Cache-Control', 'no-cache')
                self.end_headers()
                self.wfile.write(body)
                return
            except Exception:
                return orig_do_get(self)
        if u.path == '/api/project/spools/export':
            q = parse_qs(u.query)
            dp_val = (q.get('daily_plan') or [''])[0].strip()
            if dp_val:
                proj = (q.get('project') or [''])[0].strip()
                if not proj:
                    return self.send_json({'error': '请先选择项目'}, 400)
                c = app_mod.db()
                try:
                    if not self.sess_user(c):
                        return self.send_json({'ok': False, 'error': '请先登录后导出管段台账'}, 401)
                    pj.init_project_db(c)
                    data = export_spools_with_demand(
                        c, proj,
                        area1=(q.get('area1') or [''])[0],
                        area2=(q.get('area2') or [''])[0],
                        block=(q.get('block') or [''])[0],
                        pallet=(q.get('pallet') or [''])[0],
                        stage=(q.get('stage') or [''])[0],
                        team=(q.get('team') or [''])[0],
                        material=(q.get('material') or [''])[0],
                        dn_band=(q.get('dn_band') or [''])[0],
                        excluded=(q.get('excluded') or ['0'])[0],
                        q=(q.get('q') or [''])[0],
                        daily_plan=dp_val,
                    )
                    return self.send_xlsx(data, f'{proj}_管段台账.xlsx')
                finally:
                    c.close()
        return orig_do_get(self)

    def _demand_post_inner(self):
        u = urlparse(self.path)
        if u.path not in ('/api/project/demand/preview_xlsx', '/api/project/demand/import_xlsx'):
            return orig_post_inner(self)
        if not self._same_origin_ok():
            return self.send_json({'error': '跨站请求被拒绝'}, 403)
        c = app_mod.db()
        try:
            pj.init_project_db(c)
            user = self.sess_user(c)
            if not pj._can_project_perm(self, user, 'project_demand_import'):
                from server import auth as _auth
                return self.send_json(
                    {'error': '无「%s」权限，请联系管理员开通' % _auth.PERM_NAMES.get('project_demand_import', '需求计划导入')},
                    403,
                )
            who = user['name'] if user else self.who()

            parsed = self.parse_multipart()
            if parsed is None:
                return self.send_json({'error': '需要 multipart/form-data'}, 400)
            fields, files = parsed
            if 'file' not in files:
                return self.send_json({'error': '缺少 file 字段'}, 400)
            fn, data = files['file']
            proj = pj._to_str(fields.get('project_no')) or 'S416-1'

            if u.path == '/api/project/demand/preview_xlsx':
                res = preview_demand_plan_import(c, proj, fn, data)
                return self.send_json({'ok': True, **res})

            replace_mode = str(fields.get('replace') or '').lower() in ('1', 'true', 'yes')
            res = execute_demand_plan_import(c, proj, fn, data, who=who, replace=replace_mode)
            app_mod.log_event(
                c, '', '需求计划导入',
                f'{proj} 导入需求计划 {os.path.basename(fn)}（托盘 {res["total_rows"]} / 匹配托盘 {res["matched_pallets"]} / 覆盖管段 {res["matched_spools"]}）',
                who,
            )
            return self.send_json({'ok': True, **res})
        except ValueError as e:
            return self.send_json({'ok': False, 'error': str(e)}, 400)
        except Exception as e:
            traceback.print_exc()
            return self.send_json({'ok': False, 'error': str(e)}, 500)
        finally:
            c.close()

    Handler.do_GET = _demand_do_get
    Handler._do_POST_inner = _demand_post_inner
