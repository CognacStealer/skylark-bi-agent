"""Parser regression tests.

The spreadsheet happens to store most values as native floats/datetimes, but
monday.com returns every cell as a *string* -- so these cases are what the
parsers will actually face in production, and none of them appear verbatim in
the sample data.
"""

from datetime import date

from agent.parsers import parse_date, parse_money, parse_quantity, canonicalise
from agent.schema import SECTOR_ALIASES


def test_money_formats():
    cases = {
        "1200000": 1200000, "12,00,000": 1200000, "₹12,00,000": 1200000,
        "Rs. 12,00,000": 1200000, "1.2M": 1200000, "50k": 50000,
        "12.5 lakh": 1250000, "2 Cr": 20000000, "2.5 crore": 25000000,
        "264398.08": 264398.08, "(5,000)": -5000, "-82907.29608": -82907.29608,
    }
    for raw, expected in cases.items():
        p = parse_money(raw)
        assert p.ok, raw
        assert abs(p.value - expected) < 0.01, (raw, p.value, expected)


def test_money_rejects_junk():
    for raw in ["", "TBD", "N/A", "-", "to be confirmed", None]:
        assert not parse_money(raw).ok, raw


def test_money_flags_foreign_currency():
    p = parse_money("$50,000")
    assert p.ok and p.value == 50000
    assert any("NOT converted" in n for n in p.notes)


def test_date_formats():
    assert parse_date("2025-09-27 00:00:00").value == date(2025, 9, 27)
    assert parse_date("2025-09-27").value == date(2025, 9, 27)
    assert parse_date("27/09/2025").value == date(2025, 9, 27)
    assert parse_date("27-Sep-2025").value == date(2025, 9, 27)
    assert parse_date("Sep 27, 2025").value == date(2025, 9, 27)


def test_date_dayfirst_is_flagged_only_when_it_matters():
    ambiguous = parse_date("03/04/2025")
    assert ambiguous.value == date(2025, 4, 3)
    assert any("day-first" in n for n in ambiguous.notes)

    unambiguous = parse_date("27/09/2025")
    assert not any("day-first" in n for n in unambiguous.notes)


def test_partial_dates_record_their_precision():
    p = parse_date("Mar 2024")
    assert p.value == date(2024, 3, 1)
    assert any("snapped" in n for n in p.notes)


def test_quantity_splits_unit_from_magnitude():
    p = parse_quantity("5360 HA")
    assert p.value == {"qty": 5360.0, "unit": "HA"}

    bare = parse_quantity("3000")
    assert bare.value["qty"] == 3000.0 and bare.value["unit"] is None
    assert any("not comparable" in n for n in bare.notes)

    # Three spellings of acre in the real board must collapse to one unit.
    assert parse_quantity("12 Acres").value["unit"] == "ACRE"
    assert parse_quantity("12 Acers").value["unit"] == "ACRE"
    assert parse_quantity("12 Acr").value["unit"] == "ACRE"


def test_quantity_rejects_prose():
    assert not parse_quantity("Rate based on MW slabs").ok
    assert not parse_quantity("3 Quarter (Till Dec)").ok


def test_unmapped_category_becomes_visible_unknown():
    p = canonicalise("Fintech", SECTOR_ALIASES, "sector")
    assert p.value == "Unknown" and not p.ok
    assert any("unmapped sector" in n for n in p.notes)

    ok = canonicalise("  renewable ENERGY ", SECTOR_ALIASES, "sector")
    assert ok.ok and ok.value == "Renewables"
