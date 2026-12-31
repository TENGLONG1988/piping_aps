#!/usr/bin/env python3
"""Regression tests for weekly plan batch delete consolidation & hardening."""
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))

import app as aps_app
import plan


def make_db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    c = sqlite3.connect(path)
    plan.init_plan_db(c)
    return c, path


def insert_weekly(c, pipe_no, owner, plan_date, project_no="S416-1"):
    ws, we = plan.fri_thu_cycle(plan_date)
    cur = c.execute(
        "INSERT INTO weekly_plan_items (project_no, pipe_no, owner, plan_date, week_start, week_end) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (project_no, pipe_no, owner, plan_date, ws, we),
    )
    c.commit()
    return cur.lastrowid


def test_safe_int_ids():
    # Empty list gives clear message
    try:
        aps_app._safe_int_ids([])
        assert False, "empty list should fail"
    except ValueError as e:
        assert "请至少选择一条记录" in str(e), str(e)

    # Allows >1000 when limit=10000 (previously failed silently with '记录 ID 列表无效')
    big = list(range(1, 1205))
    out = aps_app._safe_int_ids(big, limit=10000)
    assert len(out) == 1204

    # Exceeding limit gives explicit cap message
    try:
        aps_app._safe_int_ids(list(range(1, 1002)), limit=1000)
        assert False, "over limit should fail"
    except ValueError as e:
        assert "单次最多处理 1000 条" in str(e) and "1001" in str(e), str(e)


def test_delete_weekly_items_stale_ids():
    c, path = make_db()
    try:
        id1 = insert_weekly(c, "P-001", "Alice", "2026-12-30")
        id2 = insert_weekly(c, "P-002", "Alice", "2026-12-30")
        # Pass one stale/non-existent ID (999999) along with real ones
        res = plan.delete_weekly_items(c, ids=[id1, 999999, id2], actor={"role": "admin", "name": "Admin"}, who="Admin")
        assert res["deleted"] == 2, res
        assert res["skipped_missing"] == 1, res
        assert set(res["ids"]) == {id1, id2}
    finally:
        c.close()
        os.unlink(path)


def test_delete_weekly_items_filters_and_expected_count_conflict():
    c, path = make_db()
    try:
        insert_weekly(c, "P-010", "Bob", "2026-12-30")
        insert_weekly(c, "P-011", "Bob", "2026-12-30")

        # expected_count mismatch aborts without deleting anything
        try:
            plan.delete_weekly_items(
                c,
                filters={"cycle": "all", "owner": "Bob", "ref_date": "2026-12-30"},
                actor={"role": "admin", "name": "Admin"},
                who="Admin",
                expected_count=1,
            )
            assert False, "expected_count mismatch should raise WeeklyDeleteConflictError"
        except plan.WeeklyDeleteConflictError as e:
            assert "预期删除 1 条" in str(e) and "实际匹配 2 条" in str(e), str(e)

        cnt = c.execute("SELECT COUNT(*) FROM weekly_plan_items").fetchone()[0]
        assert cnt == 2, cnt

        # Matching expected_count deletes cleanly (backward-compatible filters branch)
        res = plan.delete_weekly_items(
            c,
            filters={"cycle": "all", "owner": "Bob", "ref_date": "2026-12-30"},
            actor={"role": "admin", "name": "Admin"},
            who="Admin",
            expected_count=2,
        )
        assert res["deleted"] == 2, res
    finally:
        c.close()
        os.unlink(path)


def test_delete_weekly_items_non_admin_aggregated_diagnostics():
    c, path = make_db()
    try:
        # 2 deletable (Alice, current cycle), 2 other owners (Bob, Carol), 1 locked (Alice, old cycle)
        id_ok1 = insert_weekly(c, "P-1", "Alice", "2026-12-30")
        id_ok2 = insert_weekly(c, "P-2", "Alice", "2026-12-30")
        id_bob = insert_weekly(c, "P-3", "Bob", "2026-12-30")
        id_carol = insert_weekly(c, "P-4", "Carol", "2026-12-30")
        id_locked = insert_weekly(c, "P-5", "Alice", "2026-12-10")

        # Temporarily force ref_date via monkeypatch on is_date_locked for deterministic check
        orig_locked = plan.is_date_locked
        plan.is_date_locked = lambda d, ref_date=None: orig_locked(d, ref_date="2026-12-30")
        try:
            try:
                plan.delete_weekly_items(
                    c,
                    ids=[id_ok1, id_ok2, id_bob, id_carol, id_locked],
                    actor={"role": "user", "name": "Alice"},
                    who="Alice",
                )
                assert False, "should raise WeeklyDeleteBlockedError"
            except plan.WeeklyDeleteBlockedError as e:
                msg = str(e)
                assert "共命中 5 条" in msg, msg
                assert "可删除 2 条" in msg, msg
                assert "属于他人 2 条" in msg, msg
                assert "Bob×1" in msg and "Carol×1" in msg, msg
                assert "已锁定周期 1 条" in msg, msg
                assert "2026-12-10" in msg, msg
                assert e.details["deletable_count"] == 2
                assert e.details["other_owner_count"] == 2
                assert e.details["locked_count"] == 1
        finally:
            plan.is_date_locked = orig_locked
    finally:
        c.close()
        os.unlink(path)


def test_frontend_consolidation_and_hardening_static():
    html = (ROOT / "aps_web" / "index.html").read_text(encoding="utf-8")
    plan_js = (ROOT / "aps_web" / "plan.js").read_text(encoding="utf-8")
    ui_pro_js = (ROOT / "aps_web" / "ui_pro.js").read_text(encoding="utf-8")
    exc_js = (ROOT / "aps_web" / "exc.js").read_text(encoding="utf-8")

    # Redundant button cleanly removed
    assert "planBtnWeeklyDelFiltered" not in html
    assert "planBtnWeeklyDelFiltered" not in plan_js
    assert "planBtnWeeklyDelFiltered" not in ui_pro_js
    assert "按筛选批量删除" not in html

    # Single consolidated button kept
    assert 'id="planBtnWeeklyDelSel"' in html
    assert "删除所选" in html

    # Safety modal features
    assert "planWeeklyDelSafeChk" in plan_js
    assert "包含未展开渲染的隐藏记录" in plan_js

    # permLocked unified (no display:none hiding for plan_delete)
    assert "!!b.dataset.permLocked" in plan_js
    assert "b.dataset.permLocked = '1'" in plan_js

    # Stale selection pruning present in daily plan & exc sibling modules
    assert "const alive = new Set(ST.rows.map(r => String(r.id)));" in plan_js
    assert "const alive = new Set(ST.rows.map(r => String(r.id)));" in exc_js


if __name__ == "__main__":
    test_safe_int_ids()
    test_delete_weekly_items_stale_ids()
    test_delete_weekly_items_filters_and_expected_count_conflict()
    test_delete_weekly_items_non_admin_aggregated_diagnostics()
    test_frontend_consolidation_and_hardening_static()
    print("OK: all weekly delete hardening tests passed")
