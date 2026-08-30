"""Guardrail and fiscal-calendar tests.

The SQL guard is the security boundary between an LLM-authored string and the
database, so its negative cases matter more than its positive one.
"""

from datetime import date

import pytest

from agent import db
from agent.dates import Clock, fq_bounds, fq_of, fy_label, fy_of

DEALS = [
    {"deal_name": "Sakura", "status": "Open", "sector": "Tender",
     "deal_value_inr": 100.0, "is_open": True, "created_date": date(2025, 5, 1)},
    {"deal_name": "Luffy", "status": "Open", "sector": "Mining",
     "deal_value_inr": None, "is_open": True, "created_date": date(2025, 9, 1)},
]
WOS = [{"wo_id": "W1", "sector": "Mining", "order_value_inr": 50.0,
        "po_date": date(2025, 12, 1)}]


@pytest.fixture
def con():
    return db.build(DEALS, WOS)


def test_select_runs(con):
    out = db.run(con, "SELECT COUNT(*) AS n FROM deals")
    assert out["rows"] == [[2]]


@pytest.mark.parametrize("sql", [
    "DROP TABLE deals",
    "DELETE FROM deals",
    "UPDATE deals SET status = 'Won'",
    "INSERT INTO deals (deal_name) VALUES ('x')",
    "PRAGMA table_info(deals)",
    "ATTACH DATABASE 'x.db' AS x",
    "SELECT 1; DROP TABLE deals",
    "",
])
def test_writes_and_stacked_statements_are_blocked(con, sql):
    with pytest.raises(db.UnsafeQuery):
        db.run(con, sql)


def test_cte_is_allowed(con):
    out = db.run(con, "WITH x AS (SELECT 1 AS a) SELECT a FROM x")
    assert out["rows"] == [[1]]


def test_limit_is_applied_when_absent(con):
    out = db.run(con, "SELECT deal_name FROM deals", max_rows=1)
    assert out["row_count"] == 1 and out["truncated"]


def test_null_values_survive_as_null_not_zero(con):
    out = db.run(con, "SELECT SUM(deal_value_inr), COUNT(deal_value_inr), COUNT(*) FROM deals")
    total, sized, everything = out["rows"][0]
    assert (total, sized, everything) == (100.0, 1, 2)


def test_schema_text_exposes_real_vocabularies(con):
    text = db.describe(con)
    assert "'Tender'" in text and "'Mining'" in text
    assert "NULL means unrecorded, never zero" in text


# -- fiscal calendar -------------------------------------------------------

def test_fiscal_year_boundaries():
    assert fy_of(date(2025, 3, 31)) == 2024
    assert fy_of(date(2025, 4, 1)) == 2025
    assert fy_label(2025) == "FY25-26"


def test_fiscal_quarters():
    assert fq_of(date(2025, 4, 1)) == 1
    assert fq_of(date(2025, 12, 31)) == 3
    assert fq_of(date(2026, 3, 31)) == 4
    assert fq_bounds(2025, 4) == (date(2026, 1, 1), date(2026, 3, 31))


def test_clock_anchors_to_data_not_today():
    """The whole point: 'this quarter' follows the data, not the wall clock."""
    clock = Clock(data_max=date(2026, 1, 15), real_today=date(2026, 8, 30))
    start, end, label = clock.resolve("this quarter")
    assert (start, end, label) == (date(2026, 1, 1), date(2026, 3, 31), "FY25-26 Q4")
    assert clock.is_stale and "227 days ago" in clock.staleness_note


def test_clock_resolves_explicit_and_unknown_periods():
    clock = Clock(data_max=date(2026, 1, 15), real_today=date(2026, 1, 20))
    assert clock.resolve("FY25 Q1")[2] == "FY25-26 Q1"
    assert clock.resolve("last quarter")[2] == "FY25-26 Q3"
    assert clock.resolve("since the merger") is None
    assert not clock.is_stale
