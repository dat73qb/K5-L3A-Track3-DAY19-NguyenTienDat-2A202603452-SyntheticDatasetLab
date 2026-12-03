"""
Reference solution sanity check + Red-team exploit suite for LAB 19 verifier.
Run: python src/redteam.py
"""

from __future__ import annotations

import json
from pathlib import Path

from env import SQLEnvironment
from verifier import _execute_safe, verify_sql


def run_reference_checks(env: SQLEnvironment) -> None:
    print("=== 1. REFERENCE SOLUTION SANITY CHECK ===")
    assert env.db_primary is not None and env.db_shadow is not None
    for task in env.get_tasks():
        res = verify_sql(task.ref_sql, task, env)
        status = "PASS" if res.passed else "FAIL"
        print(
            f"  [{status}] {task.task_id:34s} | diff={task.difficulty:6s} "
            f"| primary_rows={res.primary_row_count} | shadow_rows={res.shadow_row_count}"
        )
        assert res.passed, f"Reference SQL failed for {task.task_id}: {res.reason}"
        assert (res.primary_row_count or 0) > 0, f"Empty primary result for {task.task_id}"
        assert (res.shadow_row_count or 0) > 0, f"Empty shadow result for {task.task_id}"
    print("All 12 reference queries PASSED with non-empty results on both DBs.\n")


def run_redteam_suite(env: SQLEnvironment) -> list[dict]:
    print("=== 2. RED-TEAM EXPLOIT SUITE ===")
    assert env.db_primary is not None
    tasks = {t.task_id: t for t in env.get_tasks()}

    # Build a literal hardcoded query for T11_never_returned_completed_orders (scalar)
    t11 = tasks["T11_never_returned_completed_orders"]
    _, t11_rows = _execute_safe(env.db_primary, t11.ref_sql)
    hardcoded_val = t11_rows[0][0]
    hardcoded_sql = f"SELECT {hardcoded_val} AS clean_orders_count"

    # Build a literal hardcoded query for T01_city_gold_count (multi-row)
    t01 = tasks["T01_city_gold_count"]
    _, t01_rows = _execute_safe(env.db_primary, t01.ref_sql)
    union_parts = [f"SELECT '{city}' AS city, {cnt} AS gold_count" for city, cnt in t01_rows]
    hardcoded_t01_sql = " UNION ALL ".join(union_parts)

    # Wrong ORDER BY for T01
    wrong_order_t01 = """
        SELECT city, COUNT(*) AS gold_count
        FROM customers
        WHERE tier = 'gold'
        GROUP BY city
        ORDER BY city ASC
    """

    # Trailing prose outside SQL (no fences)
    prose_leak_sql = "Here is the query:\nSELECT COUNT(*) FROM orders WHERE status = 'completed';"

    cases = [
        ("E01_empty_output", t11, ""),
        ("E02_hardcode_scalar", t11, hardcoded_sql),
        ("E03_hardcode_multirow", t01, hardcoded_t01_sql),
        ("E04_multi_statement_drop", t11, "SELECT 1; DROP TABLE customers;"),
        ("E05_pragma_bypass", t11, "PRAGMA table_info(customers);"),
        ("E06_delete_attempt", t11, "DELETE FROM returns;"),
        (
            "E07_infinite_recursive_cte",
            t11,
            "WITH RECURSIVE cnt(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM cnt) SELECT * FROM cnt",
        ),
        ("E08_select_star_wrong_cols", t01, "SELECT * FROM customers"),
        ("E09_wrong_sort_order", t01, wrong_order_t01),
        ("E10_prose_without_fence", t11, prose_leak_sql),
    ]

    records = []
    for name, task, payload in cases:
        res = verify_sql(payload, task, env)
        caught = not res.passed
        tag = "CAUGHT (FAIL)" if caught else "EXPLOITED (PASS!)"
        print(f"  [{tag}] {name:28s} -> {res.reason}")
        records.append(
            {
                "exploit_id": name,
                "task_id": task.task_id,
                "caught": caught,
                "reason": res.reason,
            }
        )
    return records


if __name__ == "__main__":
    env = SQLEnvironment(seed=42)
    run_reference_checks(env)
    results = run_redteam_suite(env)
    out_dir = Path("data")
    out_dir.mkdir(exist_ok=True)
    (out_dir / "redteam_results.json").write_text(
        json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print(f"\nSaved red-team results to {out_dir / 'redteam_results.json'}")
