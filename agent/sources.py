"""Row sources.

Both sources emit the same shape -- a list of dicts keyed by column title with
every value a string -- so the normaliser cannot tell them apart. That is the
point: monday.com is the production source, while the spreadsheet source lets
the cleaning rules be developed and regression-tested offline without burning
API calls or requiring a live board.
"""

from __future__ import annotations

import os
import time

import requests

MONDAY_URL = "https://api.monday.com/v2"
API_VERSION = "2024-10"

ITEMS_QUERY = """
query ($boardId: ID!, $cursor: String) {
  boards(ids: [$boardId]) {
    name
    columns { id title type }
    items_page(limit: 500, cursor: $cursor) {
      cursor
      items { id name column_values { id text } }
    }
  }
}
"""


class MondayError(RuntimeError):
    pass


class MondaySource:
    """Read-only monday.com board reader."""

    def __init__(self, token=None, timeout=30, max_retries=3):
        self.token = token or os.environ.get("MONDAY_API_TOKEN")
        if not self.token:
            raise MondayError("MONDAY_API_TOKEN is not set")
        self.timeout = timeout
        self.max_retries = max_retries

    def _post(self, query, variables):
        """POST with retry. monday.com returns HTTP 200 for GraphQL errors, so
        the body must be inspected even on success."""
        last = None
        for attempt in range(self.max_retries):
            try:
                r = requests.post(
                    MONDAY_URL,
                    json={"query": query, "variables": variables},
                    headers={"Authorization": self.token,
                             "API-Version": API_VERSION,
                             "Content-Type": "application/json"},
                    timeout=self.timeout,
                )
            except requests.RequestException as e:
                last = e
                time.sleep(2 ** attempt)
                continue

            if r.status_code in (429, 500, 502, 503, 504):
                last = MondayError("HTTP " + str(r.status_code))
                time.sleep(2 ** attempt)
                continue
            if r.status_code != 200:
                raise MondayError("HTTP " + str(r.status_code) + ": " + r.text[:300])

            body = r.json()
            if body.get("errors"):
                msg = "; ".join(e.get("message", "?") for e in body["errors"])
                # Complexity budget exhaustion is transient; everything else is not.
                if "complexity" in msg.lower() or "rate" in msg.lower():
                    last = MondayError(msg)
                    time.sleep(2 ** attempt * 5)
                    continue
                raise MondayError("GraphQL error: " + msg)
            return body["data"]

        raise MondayError("giving up after " + str(self.max_retries) + " attempts: " + str(last))

    def fetch_board(self, board_id):
        """Return every item on a board as {column title: text}."""
        rows, cursor, titles = [], None, None
        while True:
            data = self._post(ITEMS_QUERY, {"boardId": str(board_id), "cursor": cursor})
            boards = data.get("boards") or []
            if not boards:
                raise MondayError("board " + str(board_id) + " not found or not visible to this token")
            board = boards[0]
            if titles is None:
                titles = {c["id"]: c["title"] for c in board["columns"]}
            page = board["items_page"]
            for item in page["items"]:
                row = {"Name": item["name"]}
                for cv in item["column_values"]:
                    row[titles.get(cv["id"], cv["id"])] = cv.get("text") or ""
                rows.append(row)
            cursor = page.get("cursor")
            if not cursor:
                return rows


class ExcelSource:
    """Offline stand-in used for developing and testing the cleaning rules."""

    def __init__(self, path, header_row=0):
        self.path = path
        self.header_row = header_row

    def fetch_board(self, _board_id=None):
        import pandas as pd
        df = pd.read_excel(self.path, sheet_name=0, header=self.header_row, dtype=object)
        rows = []
        for _, r in df.iterrows():
            rows.append({
                str(k): ("" if pd.isna(v) else str(v))
                for k, v in r.items()
                if not str(k).startswith("Unnamed:")
            })
        return rows
