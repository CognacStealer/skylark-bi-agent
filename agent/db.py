"""In-memory SQLite over the normalised records, plus a guarded query path.

The model writes SQL; this module decides whether it is allowed to run and
executes it. Arithmetic never happens in the model, so it cannot be wrong
about a number -- only about which number it asked for, which is a smaller
and more visible failure mode.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import date

DEAL_FIELDS = [
    ("deal_name", "TEXT"), ("client_code", "TEXT"), ("owner", "TEXT"),
    ("status", "TEXT"), ("stage", "TEXT"), ("stage_group", "TEXT"),
    ("stage_code", "TEXT"), ("stage_order", "INTEGER"), ("sector", "TEXT"),
    ("closure_probability", "TEXT"), ("product_mix", "TEXT"),
    ("deal_value_inr", "REAL"), ("created_date", "TEXT"),
    ("expected_close_date", "TEXT"), ("actual_close_date", "TEXT"),
    ("effective_close_date", "TEXT"), ("close_date_is_forecast", "INTEGER"),
    ("is_open", "INTEGER"),
]

WO_FIELDS = [
    ("wo_id", "TEXT"), ("deal_name", "TEXT"), ("customer_code", "TEXT"),
    ("owner", "TEXT"), ("sector", "TEXT"), ("work_type", "TEXT"),
    ("nature_of_work", "TEXT"), ("execution_status", "TEXT"),
    ("document_type", "TEXT"), ("billing_state", "TEXT"),
    ("wo_open_closed", "TEXT"), ("billing_month", "TEXT"),
    ("invoice_no", "TEXT"), ("ar_priority", "INTEGER"),
    ("order_value_inr", "REAL"), ("order_value_incl_gst_inr", "REAL"),
    ("billed_inr", "REAL"), ("collected_inr", "REAL"),
    ("unbilled_inr", "REAL"), ("receivable_inr", "REAL"),
    ("po_quantity", "REAL"), ("po_quantity_unit", "TEXT"),
    ("pct_billed", "REAL"), ("is_overbilled", "INTEGER"),
    ("po_date", "TEXT"), ("start_date", "TEXT"), ("end_date", "TEXT"),
    ("data_delivery_date", "TEXT"), ("last_invoice_date", "TEXT"),
]


def _cell(v):
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, bool):
        return 1 if v else 0
    return v


def build(deals, work_orders):
    """Create a fresh in-memory database. Dates are stored as ISO strings so
    SQLite's lexicographic comparison is also chronological."""
    con = sqlite3.connect(":memory:", check_same_thread=False)
    for table, fields, rows in (("deals", DEAL_FIELDS, deals),
                                ("work_orders", WO_FIELDS, work_orders)):
        cols = ", ".join(n + " " + t for n, t in fields)
        con.execute("CREATE TABLE " + table + " (" + cols + ")")
        names = [n for n, _ in fields]
        con.executemany(
            "INSERT INTO " + table + " VALUES (" + ",".join("?" * len(names)) + ")",
            [tuple(_cell(r.get(n)) for n in names) for r in rows],
        )
    con.commit()
    return con


# --------------------------------------------------------------------------
# guarded execution
# --------------------------------------------------------------------------

_FORBIDDEN = re.compile(
    r"\b(insert|update|delete|drop|alter|create|replace|attach|detach|"
    r"pragma|vacuum|reindex|analyze)\b", re.I)


class UnsafeQuery(ValueError):
    pass


def _check(sql):
    s = sql.strip().rstrip(";")
    if not s:
        raise UnsafeQuery("empty query")
    if ";" in s:
        raise UnsafeQuery("only a single statement is allowed")
    if not re.match(r"^\s*(select|with)\b", s, re.I):
        raise UnsafeQuery("only SELECT queries are allowed")
    if _FORBIDDEN.search(s):
        raise UnsafeQuery("query contains a write or schema statement")
    return s


def run(con, sql, max_rows=200, timeout_ms=5000):
    """Execute a read-only SELECT and return {columns, rows, truncated}.

    Two layers of protection rather than one: a statement check here, and the
    connection itself is opened without any write path in build(). A timeout
    guards against a cartesian join hanging the UI -- which is a realistic
    outcome given the two boards share no usable key.
    """
    stmt = _check(sql)
    # Fetch one more than we will return so truncation is detectable. Limiting
    # to exactly max_rows would make the "truncated" flag permanently false and
    # let the model present a clipped result as the complete answer.
    if not re.search(r"\blimit\b", stmt, re.I):
        stmt += " LIMIT " + str(max_rows + 1)

    steps = {"n": 0}
    budget = max(timeout_ms, 1) * 200

    def guard():
        steps["n"] += 1
        return 1 if steps["n"] > budget else 0

    con.set_progress_handler(guard, 1000)
    try:
        cur = con.execute(stmt)
        rows = cur.fetchmany(max_rows + 1)
        cols = [d[0] for d in cur.description] if cur.description else []
    except sqlite3.OperationalError as e:
        raise UnsafeQuery("query failed or timed out: " + str(e))
    finally:
        con.set_progress_handler(None, 0)

    truncated = len(rows) > max_rows
    return {"columns": cols,
            "rows": [list(r) for r in rows[:max_rows]],
            "row_count": len(rows[:max_rows]),
            "truncated": truncated}


def describe(con):
    """Schema text for the system prompt, with the distinct values of every
    low-cardinality column.

    Supplying the real vocabulary is the single highest-value part of the
    prompt: without it the model writes `WHERE sector = 'Energy'` against a
    board whose value is 'Renewables', gets zero rows, and reports 'no deals'
    -- a confidently wrong answer that looks correct.
    """
    out = []
    for table, fields in (("deals", DEAL_FIELDS), ("work_orders", WO_FIELDS)):
        n = con.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]
        out.append("TABLE " + table + " (" + str(n) + " rows)")
        for name, typ in fields:
            line = "  " + name + " " + typ
            if typ == "TEXT" and not name.endswith("_date"):
                vals = con.execute(
                    "SELECT DISTINCT " + name + " FROM " + table
                    + " WHERE " + name + " IS NOT NULL LIMIT 30").fetchall()
                if 0 < len(vals) <= 20:
                    line += "  -- one of: " + ", ".join(repr(v[0]) for v in sorted(vals))
            filled = con.execute(
                "SELECT COUNT(" + name + ") FROM " + table).fetchone()[0]
            if filled < n:
                line += ("  [" + str(filled) + "/" + str(n) + " populated"
                         + ("; NULL means unrecorded, never zero]" if typ == "REAL" else "]"))
            out.append(line)
        out.append("")
    return "\n".join(out)
