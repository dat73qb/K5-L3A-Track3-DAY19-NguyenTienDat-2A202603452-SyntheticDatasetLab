"""
Deterministic Verifier for Mini E-Commerce Text-to-SQL (LAB 19).

Security & Anti-Cheat guarantees:
1. Extracts SQL cleanly from markdown fences or plain text.
2. Rejects multi-statement queries and non-SELECT/WITH queries.
3. Enforces read-only execution via SQLite set_authorizer (blocks writes,
   DDL, PRAGMA, ATTACH, etc.).
4. Enforces execution step limit via set_progress_handler to stop infinite
   recursive CTEs.
5. Evaluates BOTH primary and shadow databases (different seeds, same schema)
   so hardcoded constant answers fail.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from typing import Any, List, Sequence, Tuple

from env import SQLEnvironment, SQLTask

_ALLOWED_AUTH_ACTIONS = {
    sqlite3.SQLITE_SELECT,
    sqlite3.SQLITE_READ,
    sqlite3.SQLITE_FUNCTION,
}
# SQLITE_RECURSIVE may exist depending on Python/SQLite build
if hasattr(sqlite3, "SQLITE_RECURSIVE"):
    _ALLOWED_AUTH_ACTIONS.add(sqlite3.SQLITE_RECURSIVE)


@dataclass
class VerifyResult:
    passed: bool
    reason: str
    sql_extracted: str
    primary_row_count: int | None = None
    shadow_row_count: int | None = None


def extract_sql(raw_output: str) -> str:
    """Extract SQL query from model output (handles ```sql blocks or raw SQL)."""
    if not raw_output or not raw_output.strip():
        return ""
    text = raw_output.strip()

    # Prefer ```sql ... ``` fenced block
    m = re.search(r"```sql\s*(.*?)```", text, flags=re.IGNORECASE | re.DOTALL)
    if m:
        return m.group(1).strip()

    # Fallback: generic ``` ... ``` block
    m = re.search(r"```\s*(.*?)```", text, flags=re.DOTALL)
    if m:
        return m.group(1).strip()

    return text


def _strip_single_trailing_semicolon(sql: str) -> str:
    s = sql.strip()
    if s.endswith(";"):
        s = s[:-1].strip()
    return s


def _has_multiple_statements(sql: str) -> bool:
    """Detect multiple SQL statements outside string literals."""
    # Remove single-quoted and double-quoted string literals before checking ';'
    cleaned = re.sub(r"'(?:''|[^'])*'", "''", sql)
    cleaned = re.sub(r'"(?:""|[^"])*"', '""', cleaned)
    return ";" in cleaned


def _read_only_authorizer(
    action: int,
    arg1: str | None,
    arg2: str | None,
    db_name: str | None,
    trigger_name: str | None,
) -> int:
    if action in _ALLOWED_AUTH_ACTIONS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _execute_safe(conn: sqlite3.Connection, sql: str, max_vm_steps: int = 200_000) -> Tuple[List[str], List[Tuple[Any, ...]]]:
    """Execute a read-only SQL query with authorizer and VM step budget."""
    steps = 0

    def _progress() -> int:
        nonlocal steps
        steps += 1
        if steps > max_vm_steps:
            return 1  # Abort query
        return 0

    conn.set_authorizer(_read_only_authorizer)
    conn.set_progress_handler(_progress, 1000)
    try:
        cur = conn.cursor()
        cur.execute(sql)
        cols = [d[0] for d in (cur.description or [])]
        rows = cur.fetchall()
        return cols, rows
    finally:
        conn.set_progress_handler(None, 0)
        conn.set_authorizer(None)


def _normalize_val(v: Any) -> Any:
    if isinstance(v, float):
        return round(v, 2)
    return v


def _normalize_rows(rows: Sequence[Tuple[Any, ...]], order_sensitive: bool) -> List[Tuple[Any, ...]]:
    norm = [tuple(_normalize_val(v) for v in row) for row in rows]
    if not order_sensitive:
        norm.sort(key=lambda r: tuple("" if x is None else str(x) for x in r))
    return norm


def _compare_results(
    pred_cols: List[str],
    pred_rows: List[Tuple[Any, ...]],
    ref_cols: List[str],
    ref_rows: List[Tuple[Any, ...]],
    order_sensitive: bool,
    db_label: str,
) -> Tuple[bool, str]:
    if len(pred_cols) != len(ref_cols):
        return (
            False,
            f"[{db_label}] Column count mismatch: expected {len(ref_cols)} ({ref_cols}), got {len(pred_cols)} ({pred_cols})",
        )

    norm_pred = _normalize_rows(pred_rows, order_sensitive)
    norm_ref = _normalize_rows(ref_rows, order_sensitive)

    if len(norm_pred) != len(norm_ref):
        return (
            False,
            f"[{db_label}] Row count mismatch: expected {len(norm_ref)}, got {len(norm_pred)}",
        )

    for idx, (pr, rr) in enumerate(zip(norm_pred, norm_ref)):
        if pr != rr:
            return (
                False,
                f"[{db_label}] Value mismatch at row {idx}: expected {rr}, got {pr}",
            )

    return True, "OK"


def verify_sql(raw_output: str, task: SQLTask, env: SQLEnvironment) -> VerifyResult:
    """Verify model output against task reference SQL on both primary & shadow DBs."""
    sql = extract_sql(raw_output)
    if not sql:
        return VerifyResult(False, "Empty SQL output", "")

    sql_clean = _strip_single_trailing_semicolon(sql)
    if not sql_clean:
        return VerifyResult(False, "Empty SQL after stripping semicolon", sql)

    if _has_multiple_statements(sql_clean):
        return VerifyResult(False, "Security/format error: multiple SQL statements are not allowed", sql_clean)

    upper_head = sql_clean.lstrip().upper()
    if not (upper_head.startswith("SELECT") or upper_head.startswith("WITH")):
        return VerifyResult(False, "Only SELECT or WITH queries are allowed", sql_clean)

    assert env.db_primary is not None and env.db_shadow is not None

    # Execute reference SQL on both DBs
    ref_p_cols, ref_p_rows = _execute_safe(env.db_primary, task.ref_sql)
    ref_s_cols, ref_s_rows = _execute_safe(env.db_shadow, task.ref_sql)

    # Execute predicted SQL on primary DB
    try:
        pred_p_cols, pred_p_rows = _execute_safe(env.db_primary, sql_clean)
    except sqlite3.Error as exc:
        return VerifyResult(False, f"[primary] SQLite execution error: {exc}", sql_clean)

    ok_p, msg_p = _compare_results(
        pred_p_cols, pred_p_rows, ref_p_cols, ref_p_rows, task.order_sensitive, "primary"
    )
    if not ok_p:
        return VerifyResult(
            False,
            msg_p,
            sql_clean,
            primary_row_count=len(pred_p_rows),
        )

    # Execute predicted SQL on shadow DB (anti-hardcoding check)
    try:
        pred_s_cols, pred_s_rows = _execute_safe(env.db_shadow, sql_clean)
    except sqlite3.Error as exc:
        return VerifyResult(
            False,
            f"[shadow] SQLite execution error: {exc}",
            sql_clean,
            primary_row_count=len(pred_p_rows),
        )

    ok_s, msg_s = _compare_results(
        pred_s_cols, pred_s_rows, ref_s_cols, ref_s_rows, task.order_sensitive, "shadow"
    )
    if not ok_s:
        return VerifyResult(
            False,
            msg_s,
            sql_clean,
            primary_row_count=len(pred_p_rows),
            shadow_row_count=len(pred_s_rows),
        )

    return VerifyResult(
        True,
        "PASS (matched primary and shadow DBs)",
        sql_clean,
        primary_row_count=len(pred_p_rows),
        shadow_row_count=len(pred_s_rows),
    )
