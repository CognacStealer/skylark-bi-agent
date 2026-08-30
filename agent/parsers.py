"""Field-level parsers.

Every parser returns a Parsed: a value plus enough provenance to explain
itself later. Nothing is ever silently coerced or dropped -- if we cannot
understand an input we keep the raw string and say so, because a founder
being told "15 deals have no value recorded" is far more useful than a
total that quietly treats those 15 as zero.

Input is always assumed to be a *string*: monday.com returns every cell as
text via column_values.text, regardless of the column's configured type.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from dateutil import parser as dtparser


@dataclass
class Parsed:
    value: Any = None
    raw: str = ""
    ok: bool = False
    notes: list = field(default_factory=list)

    @property
    def missing(self) -> bool:
        """True when the source was genuinely blank (vs. present but unparseable)."""
        return self.raw.strip() == ""


NULL_TOKENS = {
    "", "-", "--", "n/a", "na", "nil", "none", "null", "tbd", "tba",
    "?", "??", "not available", "not applicable", "#n/a", "nan", "nat",
}


def _clean(raw):
    if raw is None:
        return ""
    s = str(raw).replace(" ", " ").strip()
    return "" if s.lower() in NULL_TOKENS else s


# --------------------------------------------------------------------------
# dates
# --------------------------------------------------------------------------

_MONTH_ONLY = re.compile(r"^([A-Za-z]{3,9})[\s\-/,]+(\d{2,4})$")
_YEAR_ONLY = re.compile(r"^(19|20)\d{2}$")
_QUARTER = re.compile(r"^(?:FY\s*\d{2,4}\s*)?Q([1-4])(?:\s*(?:FY)?\s*(\d{2,4}))?$", re.I)

# Explicit formats tried before handing off to dateutil, so the common
# unambiguous shapes never depend on heuristics.
_FORMATS = [
    "%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y/%m/%d",
    "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y",
    "%d-%b-%Y", "%d %b %Y", "%d-%B-%Y", "%d %B %Y",
    "%b %d, %Y", "%B %d, %Y",
    "%d-%m-%y", "%d/%m/%y",
]


def parse_date(raw):
    """Parse a date, recording precision and any day/month ambiguity.

    Day-first is assumed for ambiguous numeric dates (03/04/2025 -> 3 April).
    Skylark is an Indian company and the unambiguous rows in both boards are
    ISO or day-first; see DECISIONS.md. Rows where the assumption actually
    changed the outcome are flagged so the agent can caveat them.
    """
    s = _clean(raw)
    p = Parsed(raw=s)
    if not s:
        return p

    for fmt in _FORMATS:
        try:
            p.value = datetime.strptime(s, fmt).date()
            p.ok = True
            break
        except ValueError:
            continue

    if not p.ok:
        m = _MONTH_ONLY.match(s)
        if m:
            try:
                y = int(m.group(2))
                y += 2000 if y < 100 else 0
                p.value = dtparser.parse(m.group(1) + " 1 " + str(y)).date()
                p.ok = True
                p.notes.append("month-only date; snapped to 1st")
            except (ValueError, OverflowError):
                pass

    if not p.ok and _YEAR_ONLY.match(s):
        p.value = date(int(s), 1, 1)
        p.ok = True
        p.notes.append("year-only date; snapped to Jan 1")

    if not p.ok and _QUARTER.match(s):
        p.notes.append("quarter label, not a date; left unparsed")
        return p

    if not p.ok:
        try:
            p.value = dtparser.parse(s, dayfirst=True, fuzzy=True).date()
            p.ok = True
            p.notes.append("loose parse")
        except (ValueError, OverflowError, TypeError):
            p.notes.append("unrecognised date format")
            return p

    # Did the day-first assumption actually matter for this value?
    nums = re.findall(r"\d+", s)
    if len(nums) >= 2 and int(nums[0]) <= 12 and int(nums[1]) <= 12 and nums[0] != nums[1]:
        p.notes.append("ambiguous DD/MM vs MM/DD; assumed day-first")

    if p.ok and not (1990 <= p.value.year <= 2100):
        p.notes.append("implausible year " + str(p.value.year))
        p.ok = False
    return p


# --------------------------------------------------------------------------
# money
# --------------------------------------------------------------------------

_CURRENCY = [("₹", "INR"), ("rs.", "INR"), ("rs", "INR"), ("inr", "INR"),
             ("$", "USD"), ("usd", "USD"), ("€", "EUR"), ("eur", "EUR")]

# Ordered longest-first so "crore" wins over "cr", "lakh" over "l".
_MULTIPLIERS = [
    ("crores", 1e7), ("crore", 1e7), ("cr", 1e7),
    ("lakhs", 1e5), ("lakh", 1e5), ("lacs", 1e5), ("lac", 1e5), ("l", 1e5),
    ("million", 1e6), ("mn", 1e6), ("m", 1e6),
    ("thousand", 1e3), ("k", 1e3),
]


def parse_money(raw):
    """Parse a monetary amount into rupees.

    Handles Rs 12,00,000 / 1.2M / 50k / 12.5 lakh / 2 Cr / (5,000) / floats.
    Currency is recorded but never converted -- an invented FX rate is worse
    than an explicit per-currency answer.
    """
    s = _clean(raw)
    p = Parsed(raw=s)
    if not s:
        return p

    work = s.lower()
    currency = None
    for token, code in _CURRENCY:
        if token in work:
            currency = code
            work = work.replace(token, " ")
            break

    negative = False
    if work.strip().startswith("(") and work.strip().endswith(")"):
        negative = True
        work = work.strip()[1:-1]

    multiplier = 1.0
    for suffix, mult in _MULTIPLIERS:
        if re.search(r"(?<![a-z])" + re.escape(suffix) + r"\b", work):
            multiplier = mult
            work = re.sub(r"(?<![a-z])" + re.escape(suffix) + r"\b", " ", work, count=1)
            break

    work = work.replace(",", "").replace("+", "").strip()
    nums = re.findall(r"-?\d*\.?\d+", work)
    if not nums:
        p.notes.append("no numeric content")
        return p
    if len(nums) > 1:
        p.notes.append("multiple numbers found; used the first (" + nums[0] + ")")

    try:
        amount = float(nums[0]) * multiplier
    except ValueError:
        p.notes.append("unparseable number")
        return p

    if negative:
        amount = -amount
    p.value, p.ok = amount, True

    if currency and currency != "INR":
        p.notes.append("currency " + currency + "; NOT converted to INR")
    if multiplier != 1.0:
        p.notes.append("applied x{:,.0f} suffix".format(multiplier))
    if amount < 0:
        p.notes.append("negative amount")
    return p


# --------------------------------------------------------------------------
# quantities (value and unit share one column in the source)
# --------------------------------------------------------------------------

_UNIT_ALIASES = {
    "ha": "HA", "hectare": "HA", "hectares": "HA",
    "acre": "ACRE", "acres": "ACRE", "acers": "ACRE", "acr": "ACRE", "acers.": "ACRE",
    "rkm": "RKM", "sites": "SITE", "site": "SITE", "location": "SITE", "locations": "SITE",
    "km": "KM", "kms": "KM", "sqkm": "SQKM",
    "nos": "COUNT", "no": "COUNT", "units": "COUNT", "unit": "COUNT",
    "visits": "VISIT", "visit": "VISIT",
    "mw": "MW", "tower": "COUNT", "towers": "COUNT",
}


def parse_quantity(raw):
    """Split '5360 HA' into {'qty': 5360.0, 'unit': 'HA'}.

    Quantities in the work-order board mix hectares, tower counts and visit
    counts in one column, so a magnitude is only meaningful next to its unit.
    Bare numbers get unit=None and must never be summed across rows.
    """
    s = _clean(raw)
    p = Parsed(raw=s)
    if not s:
        return p

    m = re.match(r"^\s*(-?[\d,]*\.?\d+)\s*([A-Za-z][A-Za-z\s\.]*)?\s*$", s)
    if not m:
        p.notes.append("unrecognised quantity format")
        return p

    try:
        qty = float(m.group(1).replace(",", ""))
    except ValueError:
        p.notes.append("unparseable quantity")
        return p

    unit_raw = (m.group(2) or "").strip().lower().rstrip(".")
    unit = _UNIT_ALIASES.get(unit_raw)
    if unit_raw and unit is None:
        unit = unit_raw.upper()
        p.notes.append("unknown unit '" + unit_raw + "'")
    if not unit_raw:
        p.notes.append("no unit given; not comparable across rows")

    p.value, p.ok = {"qty": qty, "unit": unit}, True
    return p


# --------------------------------------------------------------------------
# categories
# --------------------------------------------------------------------------

def canonicalise(raw, alias_map, label="value"):
    """Map free text onto a canonical category via an explicit alias map.

    Deliberately exact-match-after-normalisation rather than fuzzy: with ~12
    known categories a hand-written map is complete, and a wrong bucket is a
    silently wrong answer whereas 'Unknown' is a visible one. Unmapped values
    keep their raw text so the agent can name them to the user.
    """
    s = _clean(raw)
    p = Parsed(raw=s)
    if not s:
        return p

    key = re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()
    if key in alias_map:
        p.value, p.ok = alias_map[key], True
        if alias_map[key].lower() != s.lower():
            p.notes.append("normalised from '" + s + "'")
        return p

    p.value = "Unknown"
    p.notes.append("unmapped " + label + ": '" + s + "'")
    return p
