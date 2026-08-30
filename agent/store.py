"""Fetch, normalise, and cache both boards.

The agent never queries monday.com per message. It pulls both boards, rebuilds
the database, and reuses that snapshot for a short TTL. This is still dynamic
querying -- no CSV is bundled, and the data is whatever the boards currently
hold -- but it keeps question latency low and stays inside monday.com's
complexity budget.

On a fetch failure a previous snapshot is served with an explicit warning
rather than raising, because a founder is better served by five-minute-old
numbers plus a caveat than by an error page.
"""

from __future__ import annotations

import os
import threading
import time
from datetime import datetime

from . import db
from .dates import build_clock
from .normalise import normalise_all
from .sources import ExcelSource, MondayError, MondaySource


class Snapshot:
    def __init__(self, deals, work_orders, report, connection, clock, fetched_at, source):
        self.deals = deals
        self.work_orders = work_orders
        self.report = report
        self.con = connection
        self.clock = clock
        self.fetched_at = fetched_at
        self.source = source
        self.warning = ""

    @property
    def age_seconds(self):
        return time.time() - self.fetched_at

    def schema_text(self):
        return db.describe(self.con)

    def query(self, sql, max_rows=200):
        return db.run(self.con, sql, max_rows=max_rows)


class Store:
    """Thread-safe TTL cache around a pair of boards."""

    def __init__(self, ttl_seconds=300):
        self.ttl = ttl_seconds
        self._snap = None
        self._lock = threading.Lock()

    # -- source selection --------------------------------------------------

    def _fetch_rows(self):
        """Prefer monday.com; fall back to the bundled workbooks only when the
        board IDs are absent, which is what makes the demo runnable without a
        monday.com account."""
        deals_board = os.environ.get("MONDAY_DEALS_BOARD_ID")
        wo_board = os.environ.get("MONDAY_WORK_ORDERS_BOARD_ID")

        if deals_board and wo_board and os.environ.get("MONDAY_API_TOKEN"):
            src = MondaySource()
            return src.fetch_board(deals_board), src.fetch_board(wo_board), "monday.com"

        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        # Real workbooks if present locally, otherwise the committed synthetic
        # demo set -- which is what a public deployment reads before monday.com
        # is configured, since the real data is not ours to redistribute.
        for folder, label in ((root, "local workbook (offline mode)"),
                              (os.path.join(root, "demo"), "synthetic demo data")):
            deals_path = os.environ.get("DEALS_XLSX", os.path.join(folder, "deals.xlsx"))
            wo_path = os.environ.get("WORK_ORDERS_XLSX",
                                     os.path.join(folder, "workorders.xlsx"))
            if os.path.exists(deals_path) and os.path.exists(wo_path):
                return (ExcelSource(deals_path, header_row=0).fetch_board(),
                        ExcelSource(wo_path, header_row=1).fetch_board(), label)
        raise MondayError(
            "No data source available. Set MONDAY_API_TOKEN plus "
            "MONDAY_DEALS_BOARD_ID and MONDAY_WORK_ORDERS_BOARD_ID, or place "
            "deals.xlsx and workorders.xlsx in the project root."
        )

    # -- public ------------------------------------------------------------

    def get(self, force=False):
        with self._lock:
            fresh = self._snap is not None and self._snap.age_seconds < self.ttl
            if fresh and not force:
                return self._snap
            try:
                deal_rows, wo_rows, source = self._fetch_rows()
                deals, wos, report = normalise_all(deal_rows, wo_rows)
                con = db.build(deals, wos)
                self._snap = Snapshot(deals, wos, report, con,
                                      build_clock(deals, wos), time.time(), source)
                return self._snap
            except Exception as e:
                if self._snap is not None:
                    self._snap.warning = (
                        "Could not refresh from " + type(e).__name__ + ": " + str(e)[:200]
                        + ". Answering from the snapshot taken "
                        + str(int(self._snap.age_seconds // 60)) + " minutes ago.")
                    return self._snap
                raise

    def status(self):
        s = self._snap
        if s is None:
            return "no data loaded"
        return (s.source + ", fetched "
                + datetime.fromtimestamp(s.fetched_at).strftime("%H:%M:%S")
                + ", " + str(len(s.deals)) + " deals / "
                + str(len(s.work_orders)) + " work orders")
