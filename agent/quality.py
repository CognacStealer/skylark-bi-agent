"""Data-quality accounting.

The quality report is a product feature, not a debug artifact. A compact
rendering of it is injected into the agent's system prompt on every turn,
which is what lets the agent say "based on 47 of the 62 matching deals"
without any per-question special-casing.
"""

from __future__ import annotations

from collections import Counter, defaultdict


class QualityReport:
    """Accumulates per-table findings while normalisation runs."""

    def __init__(self):
        self.tables = {}

    def table(self, name):
        if name not in self.tables:
            self.tables[name] = {
                "rows_in": 0,
                "rows_out": 0,
                "rows_dropped": defaultdict(int),
                "missing": Counter(),       # field -> blank in source
                "unparsed": Counter(),      # field -> present but not understood
                "unparsed_examples": defaultdict(list),
                "notes": Counter(),         # parser note -> count
                "anomalies": [],            # human-readable, surfaced to the user
                "sparse_by_design": [],
            }
        return self.tables[name]

    # -- recording ---------------------------------------------------------

    def field(self, table, name, parsed):
        t = self.table(table)
        if parsed.missing:
            t["missing"][name] += 1
        elif not parsed.ok:
            t["unparsed"][name] += 1
            if len(t["unparsed_examples"][name]) < 5:
                t["unparsed_examples"][name].append(parsed.raw)
        for note in parsed.notes:
            t["notes"][name + ": " + note] += 1

    def dropped(self, table, reason):
        self.table(table)["rows_dropped"][reason] += 1

    def anomaly(self, table, text):
        self.table(table)["anomalies"].append(text)

    # -- reading -----------------------------------------------------------

    def coverage(self, table, field_name):
        """Return (n_usable, n_total) for a field."""
        t = self.table(table)
        total = t["rows_out"]
        bad = t["missing"][field_name] + t["unparsed"][field_name]
        return total - bad, total

    def to_prompt_block(self, max_chars=2200):
        """Compact summary for injection into the agent's system prompt."""
        out = []
        for name, t in self.tables.items():
            out.append("## " + name + " (" + str(t["rows_out"]) + " usable rows"
                       + (", " + str(t["rows_in"] - t["rows_out"]) + " dropped" if t["rows_in"] != t["rows_out"] else "")
                       + ")")
            gaps = []
            for f, n in t["missing"].most_common():
                if n == 0:
                    continue
                pct = round(100 * n / max(t["rows_out"], 1))
                if pct >= 10:
                    tag = " [sparse by design]" if f in t["sparse_by_design"] else ""
                    gaps.append("  - " + f + ": " + str(n) + " missing (" + str(pct) + "%)" + tag)
            if gaps:
                out.append("Coverage gaps:")
                out.extend(gaps[:10])
            if t["unparsed"]:
                for f, n in t["unparsed"].most_common(5):
                    ex = ", ".join(repr(e) for e in t["unparsed_examples"][f][:3])
                    out.append("  - " + f + ": " + str(n) + " unreadable, e.g. " + ex)
            for a in t["anomalies"][:8]:
                out.append("  ! " + a)
            out.append("")
        text = "\n".join(out)
        return text[:max_chars]

    def to_dict(self):
        return {
            name: {
                "rows_in": t["rows_in"],
                "rows_out": t["rows_out"],
                "rows_dropped": dict(t["rows_dropped"]),
                "missing": dict(t["missing"]),
                "unparsed": dict(t["unparsed"]),
                "unparsed_examples": {k: v for k, v in t["unparsed_examples"].items()},
                "notes": dict(t["notes"]),
                "anomalies": t["anomalies"],
            }
            for name, t in self.tables.items()
        }
