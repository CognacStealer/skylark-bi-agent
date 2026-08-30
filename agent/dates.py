"""Fiscal calendar and relative-time resolution.

Two decisions live here, both of which change every date-filtered answer:

1. The fiscal year runs April-March (Indian convention, confirmed by the
   invoice numbering in the source: SDPL/FY25-26/916).
2. "Now" is the latest date present in the data, not the system clock. The
   boards were last updated months before this agent runs; anchoring to the
   real today makes every "this quarter" question return nothing and look
   like a broken agent rather than a stale board.
"""

from __future__ import annotations

import re
from datetime import date


def fy_of(d):
    """Fiscal year *starting* year: 2025-06-01 -> 2025 (i.e. FY25-26)."""
    return d.year if d.month >= 4 else d.year - 1


def fy_label(start_year):
    return "FY" + str(start_year % 100) + "-" + str((start_year + 1) % 100)


def fq_of(d):
    """Fiscal quarter 1-4, where Q1 is Apr-Jun."""
    return ((d.month - 4) % 12) // 3 + 1


def fq_bounds(start_year, q):
    """Inclusive (start, end) dates of a fiscal quarter."""
    m = 4 + (q - 1) * 3
    y = start_year + (0 if m <= 12 else 1)
    m = m if m <= 12 else m - 12
    start = date(y, m, 1)
    em = m + 2
    ey = y + (0 if em <= 12 else 1)
    em = em if em <= 12 else em - 12
    nm, ny = (em + 1, ey) if em < 12 else (1, ey + 1)
    end = date(ny, nm, 1).toordinal() - 1
    return start, date.fromordinal(end)


def fy_bounds(start_year):
    return date(start_year, 4, 1), date(start_year + 1, 3, 31)


def label_for(d):
    return fy_label(fy_of(d)) + " Q" + str(fq_of(d))


class Clock:
    """Resolves relative time expressions against the data's own horizon."""

    def __init__(self, data_max, real_today=None):
        self.data_max = data_max
        self.real_today = real_today or date.today()

    @property
    def is_stale(self):
        return (self.real_today - self.data_max).days > 45

    @property
    def staleness_note(self):
        if not self.is_stale:
            return ""
        days = (self.real_today - self.data_max).days
        return ("The boards were last updated " + str(days) + " days ago ("
                + str(self.data_max) + "). Relative periods such as "
                "'this quarter' are resolved against that date, not today.")

    def resolve(self, phrase):
        """Map a phrase onto (start, end, label). Returns None if not a period.

        Deliberately small and explicit: these five shapes cover almost every
        founder question, and anything else is better handled by the model
        writing an explicit date range than by guessing here.
        """
        p = (phrase or "").strip().lower()
        anchor = self.data_max
        y, q = fy_of(anchor), fq_of(anchor)

        if p in ("this quarter", "current quarter", "the quarter", "qtd"):
            s, e = fq_bounds(y, q)
            return s, e, fy_label(y) + " Q" + str(q)

        if p in ("last quarter", "previous quarter", "prior quarter"):
            pq, py = (q - 1, y) if q > 1 else (4, y - 1)
            s, e = fq_bounds(py, pq)
            return s, e, fy_label(py) + " Q" + str(pq)

        if p in ("this year", "this fy", "current fy", "ytd", "this fiscal year"):
            s, e = fy_bounds(y)
            return s, e, fy_label(y)

        if p in ("last year", "previous fy", "last fy"):
            s, e = fy_bounds(y - 1)
            return s, e, fy_label(y - 1)

        m = re.match(r"^(?:fy)?\s*(\d{2,4})[\s\-]*(?:\d{2})?\s*q([1-4])$", p)
        if m:
            yy = int(m.group(1))
            yy += 2000 if yy < 100 else 0
            s, e = fq_bounds(yy, int(m.group(2)))
            return s, e, fy_label(yy) + " Q" + m.group(2)

        return None


def build_clock(deals, work_orders, real_today=None):
    """Latest real date across both boards, ignoring forward-looking forecasts.

    Forecast fields (expected close, probable end) run years into the future
    and would push the anchor past the data's actual currency, so only fields
    that record something that has already happened are considered.
    """
    seen = []
    for d in deals:
        seen += [d.get("created_date"), d.get("actual_close_date")]
    for w in work_orders:
        seen += [w.get("po_date"), w.get("last_invoice_date"), w.get("data_delivery_date")]
    real = [d for d in seen if d]
    return Clock(max(real) if real else date.today(), real_today)
