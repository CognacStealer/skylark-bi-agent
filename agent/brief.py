"""The leadership brief.

Interpretation of "help prepare data for leadership updates": a board-ready
weekly summary the founder can paste into an update unedited. Every number is
computed here in SQL, not by the model, so the brief is reproducible and
identical between runs against the same data.

The design rule throughout is that medians sit beside totals. In this dataset
one open deal is 44% of the pipeline and one sector is 77% of it, so a bare
total is actively misleading and a mean is meaningless.
"""

from __future__ import annotations

from .normalise import fmt_inr


def _scalar(con, sql, default=0):
    row = con.execute(sql).fetchone()
    return (row[0] if row and row[0] is not None else default)


def _median(values):
    v = sorted(x for x in values if x is not None)
    if not v:
        return None
    mid = len(v) // 2
    return v[mid] if len(v) % 2 else (v[mid - 1] + v[mid]) / 2


def generate(snapshot, top_n=5):
    """Return the brief as markdown."""
    con = snapshot.con
    clock = snapshot.clock
    out = []

    out.append("# Leadership Brief")
    out.append("")
    out.append("*Source: " + snapshot.source + ". Data through **"
               + str(clock.data_max) + "** (" + __label(clock) + ").*")
    if clock.is_stale:
        out.append("")
        out.append("> **" + clock.staleness_note + "**")
    if snapshot.warning:
        out.append("")
        out.append("> " + snapshot.warning)

    # -- 1. pipeline -------------------------------------------------------
    out.append("")
    out.append("## 1. Pipeline")
    n_open = _scalar(con, "SELECT COUNT(*) FROM deals WHERE is_open = 1")
    n_valued = _scalar(con, "SELECT COUNT(deal_value_inr) FROM deals WHERE is_open = 1")
    total = _scalar(con, "SELECT SUM(deal_value_inr) FROM deals WHERE is_open = 1")
    vals = [r[0] for r in con.execute(
        "SELECT deal_value_inr FROM deals WHERE is_open = 1 AND deal_value_inr IS NOT NULL")]
    med = _median(vals)
    biggest = max(vals) if vals else 0

    out.append("")
    out.append("| Metric | Value |")
    out.append("|---|---|")
    out.append("| Open deals | " + str(n_open) + " |")
    out.append("| Open pipeline value | " + fmt_inr(total) + " |")
    out.append("| Median open deal | " + fmt_inr(med) + " |")
    out.append("| Value coverage | " + str(n_valued) + " of " + str(n_open) + " deals sized |")
    if total and biggest / total > 0.25:
        out.append("")
        out.append("**Concentration risk:** the single largest open deal is "
                   + fmt_inr(biggest) + " — " + str(round(100 * biggest / total))
                   + "% of the open pipeline. Treat the total as one deal plus a tail.")

    out.append("")
    out.append("**By stage group**")
    out.append("")
    out.append("| Stage group | Deals | Sized | Value |")
    out.append("|---|---|---|---|")
    for g, c, sized, v in con.execute(
            "SELECT stage_group, COUNT(*), COUNT(deal_value_inr), SUM(deal_value_inr) "
            "FROM deals WHERE is_open = 1 GROUP BY stage_group "
            "ORDER BY SUM(deal_value_inr) DESC NULLS LAST"):
        out.append("| " + str(g or "Unknown") + " | " + str(c) + " | " + str(sized)
                   + " | " + fmt_inr(v) + " |")

    out.append("")
    out.append("**By sector**")
    out.append("")
    out.append("| Sector | Deals | Value | Share |")
    out.append("|---|---|---|---|")
    for s, c, v in con.execute(
            "SELECT sector, COUNT(*), SUM(deal_value_inr) FROM deals "
            "WHERE is_open = 1 GROUP BY sector ORDER BY SUM(deal_value_inr) DESC NULLS LAST"):
        share = (str(round(100 * v / total)) + "%") if (v and total) else "—"
        out.append("| " + str(s or "Unknown") + " | " + str(c) + " | " + fmt_inr(v)
                   + " | " + share + " |")

    # -- 2. execution ------------------------------------------------------
    out.append("")
    out.append("## 2. Execution and cash")
    ob = _scalar(con, "SELECT SUM(order_value_inr) FROM work_orders")
    billed = _scalar(con, "SELECT SUM(billed_inr) FROM work_orders")
    recv = _scalar(con, "SELECT SUM(receivable_inr) FROM work_orders")
    unbilled = _scalar(con, "SELECT SUM(unbilled_inr) FROM work_orders")
    n_wo = _scalar(con, "SELECT COUNT(*) FROM work_orders")

    out.append("")
    out.append("| Metric | Value |")
    out.append("|---|---|")
    out.append("| Work orders | " + str(n_wo) + " |")
    out.append("| Order book (excl. GST) | " + fmt_inr(ob) + " |")
    out.append("| Billed to date | " + fmt_inr(billed)
               + (" (" + str(round(100 * billed / ob)) + "% of order book)" if ob else "") + " |")
    out.append("| Yet to bill | " + fmt_inr(unbilled) + " |")
    out.append("| Receivable | " + fmt_inr(recv) + " |")

    out.append("")
    out.append("**Execution status**")
    out.append("")
    out.append("| Status | Work orders | Order value |")
    out.append("|---|---|---|")
    for st, c, v in con.execute(
            "SELECT execution_status, COUNT(*), SUM(order_value_inr) FROM work_orders "
            "GROUP BY execution_status ORDER BY COUNT(*) DESC"):
        out.append("| " + str(st or "Unknown") + " | " + str(c) + " | " + fmt_inr(v) + " |")

    # -- 3. attention ------------------------------------------------------
    out.append("")
    out.append("## 3. Needs attention")
    items = []

    stalled = con.execute(
        "SELECT COUNT(*), SUM(order_value_inr) FROM work_orders "
        "WHERE execution_status IN ('Not Started','Paused','Blocked on client')").fetchone()
    if stalled and stalled[0]:
        items.append("**" + str(stalled[0]) + " work orders are not moving** ("
                     + fmt_inr(stalled[1]) + " of order value) — not started, paused, "
                     "or blocked on the client.")

    over = con.execute("SELECT COUNT(*), MIN(unbilled_inr) FROM work_orders "
                       "WHERE is_overbilled = 1").fetchone()
    if over and over[0]:
        items.append("**" + str(over[0]) + " work orders are billed above their order value** "
                     "(largest overrun " + fmt_inr(abs(over[1] or 0)) + ") — likely scope "
                     "changes never reflected in the PO.")

    ar = con.execute("SELECT COUNT(*), SUM(receivable_inr) FROM work_orders "
                     "WHERE ar_priority = 1").fetchone()
    if ar and ar[0]:
        items.append("**" + str(ar[0]) + " AR-priority accounts** carrying "
                     + fmt_inr(ar[1]) + " in receivables.")

    # Restricted to live deals: the Stalled stage group also contains long-dead
    # rows, and counting those here would contradict the pipeline table above.
    onhold = _scalar(con, "SELECT COUNT(*) FROM deals WHERE stage_group = 'Stalled' "
                          "AND status IN ('Open','On Hold')")
    if onhold:
        items.append("**" + str(onhold) + " live deals are on hold or parked** — worth a "
                     "decision either way rather than carrying them in the funnel.")

    for i, line in enumerate(items, 1):
        out.append("")
        out.append(str(i) + ". " + line)
    if not items:
        out.append("")
        out.append("Nothing flagged this period.")

    out.append("")
    out.append("**Largest open deals**")
    out.append("")
    out.append("| Deal | Sector | Stage | Value |")
    out.append("|---|---|---|---|")
    for name, sec, stage, v in con.execute(
            "SELECT deal_name, sector, stage, deal_value_inr FROM deals "
            "WHERE is_open = 1 AND deal_value_inr IS NOT NULL "
            "ORDER BY deal_value_inr DESC LIMIT " + str(top_n)):
        out.append("| " + str(name) + " | " + str(sec) + " | " + str(stage)
                   + " | " + fmt_inr(v) + " |")

    # -- 4. sector view ----------------------------------------------------
    out.append("")
    out.append("## 4. Sector view: pipeline vs execution")
    out.append("")
    out.append("*Compared on sector only. The two boards share no reliable key, so "
               "these are independent aggregates side by side, not a join.*")
    out.append("")
    out.append("| Sector | Open deals | Open value | Work orders | Order book |")
    out.append("|---|---|---|---|---|")
    pipe = {r[0]: (r[1], r[2]) for r in con.execute(
        "SELECT sector, COUNT(*), SUM(deal_value_inr) FROM deals "
        "WHERE is_open = 1 GROUP BY sector")}
    exe = {r[0]: (r[1], r[2]) for r in con.execute(
        "SELECT sector, COUNT(*), SUM(order_value_inr) FROM work_orders GROUP BY sector")}
    for sec in sorted(set(pipe) | set(exe), key=lambda s: -(exe.get(s, (0, 0))[1] or 0)):
        p, e = pipe.get(sec, (0, None)), exe.get(sec, (0, None))
        out.append("| " + str(sec) + " | " + str(p[0]) + " | " + fmt_inr(p[1])
                   + " | " + str(e[0]) + " | " + fmt_inr(e[1]) + " |")

    # Sectors can be None (blank in the source), so sort defensively.
    orphan = sorted((s for s in set(pipe) - set(exe) if s), key=str)
    if orphan:
        out.append("")
        out.append("Sectors with pipeline but no execution history: **"
                   + ", ".join(str(o) for o in orphan) + "**.")

    # -- 5. data quality ---------------------------------------------------
    out.append("")
    out.append("## 5. What these numbers do not cover")
    out.append("")
    out.append("```")
    out.append(snapshot.report.to_prompt_block(3000).strip())
    out.append("```")
    return "\n".join(out)


def __label(clock):
    from .dates import label_for
    return label_for(clock.data_max)
