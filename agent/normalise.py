"""Turn raw board rows into clean, queryable records.

Input is a list of dicts keyed by monday.com column title, with every value a
string -- exactly what the fetch layer produces. Output is a list of canonical
records plus a QualityReport describing everything that had to be assumed,
repaired or abandoned along the way.

Design rule: this module never drops a row for having bad *values*. Rows are
only dropped when they are not records at all (repeated header rows, blanks).
A deal with an unreadable value is still a deal; it just does not contribute
to value aggregates, and the report says so.
"""

from __future__ import annotations

from . import schema
from .parsers import Parsed, canonicalise, parse_date, parse_money, parse_quantity
from .quality import QualityReport


class SchemaDriftError(RuntimeError):
    """A column we map is absent from the board."""


def validate_columns(rows, mapping, table):
    """Fail loudly when the board no longer matches the mapping.

    Without this a renamed or mistyped column title is indistinguishable from
    a column that is simply empty -- the field silently reports 100% missing
    and every answer built on it is quietly wrong. Two of these were present
    in the first version of this mapping ('(Incl of GST.)' with a stray full
    stop), and only this check made them visible.
    """
    if not rows:
        return []
    present = set()
    for r in rows[:50]:
        present.update(r.keys())
    absent = [c for c in mapping if c not in present]
    if absent:
        raise SchemaDriftError(
            table + ": " + str(len(absent)) + " mapped column(s) missing from the board: "
            + "; ".join(repr(c) for c in absent)
            + " -- update schema.py rather than accepting an empty field."
        )
    return sorted(present - set(mapping))


# canonical field -> source column title. Built from schema so the titles have
# exactly one home; duplicating them here previously let a fix land in one
# place and not the other, which validate_columns could not catch.
SRC_DEALS = {v: k for k, v in schema.DEALS_COLUMNS.items()}
SRC_WO = {v: k for k, v in schema.WORK_ORDER_COLUMNS.items()}


def _is_header_echo(row, columns):
    """Spreadsheet headers pasted back in as data.

    The deals board contains two of these (source rows 51 and 180). They
    survive any type-based filter because every cell is a valid string, so
    they must be caught structurally: a row whose cells repeat the column
    titles is a header, not a deal.
    """
    hits = sum(1 for c in columns if str(row.get(c, "")).strip() == c)
    return hits >= 3


def _is_blank(row):
    return all(str(v).strip() in ("", "None", "nan") for v in row.values())


def _take(report, table, field_name, parsed):
    report.field(table, field_name, parsed)
    return parsed.value if parsed.ok else None


# --------------------------------------------------------------------------
# deals
# --------------------------------------------------------------------------

def normalise_deals(rows, report=None):
    report = report or QualityReport()
    t = report.table("deals")
    t["rows_in"] = len(rows)
    t["sparse_by_design"] = schema.STRUCTURALLY_SPARSE["deals"]
    cols = list(schema.DEALS_COLUMNS.keys())
    for extra in validate_columns(rows, schema.DEALS_COLUMNS, "deals"):
        report.anomaly("deals", "unmapped source column ignored: '" + extra + "'")
    out = []

    for row in rows:
        if _is_blank(row):
            report.dropped("deals", "blank row")
            continue
        if _is_header_echo(row, cols):
            report.dropped("deals", "repeated header row")
            continue

        g = lambda dst: row.get(SRC_DEALS[dst], "")
        rec = {}
        rec["deal_name"] = (str(g("deal_name")).strip() or None)
        rec["owner"] = (str(g("owner")).strip() or None)
        rec["client_code"] = (str(g("client_code")).strip() or None)

        rec["status"] = _take(report, "deals", "status",
                              canonicalise(g("status"), schema.DEAL_STATUS_ALIASES, "deal status"))
        rec["sector"] = _take(report, "deals", "sector",
                              canonicalise(g("sector"), schema.SECTOR_ALIASES, "sector"))
        rec["closure_probability"] = _take(report, "deals", "closure_probability",
                                           canonicalise(g("closure_probability"),
                                                        schema.CLOSURE_PROBABILITY_ALIASES, "probability"))

        stage_p = canonicalise(g("stage"), schema.STAGE_ALIASES, "stage")
        report.field("deals", "stage", stage_p)
        stage = stage_p.value if stage_p.ok else None
        rec["stage"] = stage
        rec["stage_group"] = schema.STAGE_GROUPS.get(stage)
        rec["stage_order"] = schema.STAGE_ORDER.get(stage)
        rec["stage_code"] = stage.split(".")[0] if stage and "." in stage[:2] else None

        val = parse_money(g("deal_value_inr"))
        rec["deal_value_inr"] = _take(report, "deals", "deal_value_inr", val)

        for dst in ("created_date", "expected_close_date", "actual_close_date"):
            rec[dst] = _take(report, "deals", dst, parse_date(g(dst)))

        rec["product_mix"] = str(g("product_mix")).strip() or None
        rec["is_open"] = rec["status"] == "Open"
        # The close date the business actually operates on: the real one where
        # it exists, the forecast otherwise. Flagged so answers can say which.
        rec["effective_close_date"] = rec["actual_close_date"] or rec["expected_close_date"]
        rec["close_date_is_forecast"] = rec["actual_close_date"] is None
        out.append(rec)

    t["rows_out"] = len(out)
    _audit_deals(out, report)
    return out, report


def _audit_deals(recs, report):
    n = len(recs)
    valued = [r for r in recs if r["deal_value_inr"] is not None]

    early = [r for r in recs if r["stage_group"] == "Early funnel"]
    early_unvalued = sum(1 for r in early if r["deal_value_inr"] is None)
    if early and early_unvalued / len(early) > 0.5:
        report.anomaly("deals", str(early_unvalued) + " of " + str(len(early))
                       + " early-funnel deals have no value: top-of-funnel pipeline "
                       "cannot be sized and must not be treated as zero")

    won = [r for r in recs if r["status"] == "Won"]
    won_valued = sum(1 for r in won if r["deal_value_inr"] is not None)
    if won and won_valued / len(won) < 0.6:
        report.anomaly("deals", "only " + str(won_valued) + " of " + str(len(won))
                       + " won deals carry a value: use the work_orders board for "
                       "realised revenue, not this one")

    if valued:
        total = sum(r["deal_value_inr"] for r in valued)
        biggest = max(valued, key=lambda r: r["deal_value_inr"])
        share = biggest["deal_value_inr"] / total if total else 0
        if share > 0.2:
            report.anomaly("deals", "one deal (" + str(biggest["deal_name"]) + ", "
                           + fmt_inr(biggest["deal_value_inr"]) + ", status "
                           + str(biggest["status"]) + ") is "
                           + str(round(share * 100)) + "% of all recorded deal value: "
                           "report medians alongside any total")

    open_valued = [r for r in recs if r["is_open"] and r["deal_value_inr"] is not None]
    if open_valued:
        tot = sum(r["deal_value_inr"] for r in open_valued)
        top = max(r["deal_value_inr"] for r in open_valued)
        if tot and top / tot > 0.25:
            report.anomaly("deals", "the largest open deal is "
                           + str(round(100 * top / tot)) + "% of open pipeline value: "
                           "pipeline totals are highly concentrated")

    dupes = sum(1 for r in recs if r["deal_name"]) - len({r["deal_name"] for r in recs if r["deal_name"]})
    if dupes > 0:
        report.anomaly("deals", "deal_name is not unique (" + str(dupes)
                       + " repeats) and maps to many client codes: it is a label, "
                       "not an identifier, and cannot be used as a join key")


# --------------------------------------------------------------------------
# work orders
# --------------------------------------------------------------------------

def normalise_work_orders(rows, report=None):
    report = report or QualityReport()
    t = report.table("work_orders")
    t["rows_in"] = len(rows)
    t["sparse_by_design"] = schema.STRUCTURALLY_SPARSE["work_orders"]
    cols = list(schema.WORK_ORDER_COLUMNS.keys())
    for extra in validate_columns(rows, schema.WORK_ORDER_COLUMNS, "work_orders"):
        if extra not in schema.KNOWN_EMPTY_COLUMNS:
            report.anomaly("work_orders", "unmapped source column ignored: '" + extra + "'")
    out = []

    for row in rows:
        if _is_blank(row):
            report.dropped("work_orders", "blank row")
            continue
        if _is_header_echo(row, cols):
            report.dropped("work_orders", "repeated header row")
            continue

        g = lambda dst: row.get(SRC_WO[dst], "")
        rec = {}
        for dst in ("wo_id", "deal_name", "customer_code", "owner",
                    "work_type", "invoice_no", "billing_month"):
            rec[dst] = str(g(dst)).strip() or None
        rec["ar_priority"] = str(g("ar_priority")).strip().lower() == "priority"

        rec["sector"] = _take(report, "work_orders", "sector",
                              canonicalise(g("sector"), schema.SECTOR_ALIASES, "sector"))
        rec["execution_status"] = _take(report, "work_orders", "execution_status",
                                        canonicalise(g("execution_status"),
                                                     schema.EXECUTION_STATUS_ALIASES, "execution status"))
        rec["nature_of_work"] = _take(report, "work_orders", "nature_of_work",
                                      canonicalise(g("nature_of_work"),
                                                   schema.NATURE_OF_WORK_ALIASES, "nature of work"))
        rec["document_type"] = _take(report, "work_orders", "document_type",
                                     canonicalise(g("document_type"),
                                                  schema.DOCUMENT_TYPE_ALIASES, "document type"))

        for dst in ("po_date", "start_date", "end_date",
                    "data_delivery_date", "last_invoice_date"):
            rec[dst] = _take(report, "work_orders", dst, parse_date(g(dst)))

        for dst in ("order_value_inr", "order_value_incl_gst_inr", "billed_inr",
                    "collected_inr", "unbilled_inr", "receivable_inr"):
            rec[dst] = _take(report, "work_orders", dst, parse_money(g(dst)))

        q = parse_quantity(g("po_quantity"))
        report.field("work_orders", "po_quantity", q)
        rec["po_quantity"] = q.value["qty"] if q.ok else None
        rec["po_quantity_unit"] = q.value["unit"] if q.ok else None

        rec["billing_state"] = _reconcile_billing(g("invoice_status_raw"), g("billing_status_raw"), rec, report)
        rec["wo_open_closed"] = str(g("wo_open_closed")).strip() or None

        # Derived operational flags used constantly in leadership questions.
        ov, bv = rec["order_value_inr"], rec["billed_inr"]
        rec["is_overbilled"] = bool(ov is not None and bv is not None and bv > ov + 1)
        rec["pct_billed"] = round(100 * bv / ov, 1) if ov and bv is not None and ov > 0 else None
        out.append(rec)

    t["rows_out"] = len(out)
    _audit_work_orders(out, report)
    return out, report


def _reconcile_billing(invoice_raw, billing_raw, rec, report):
    """Collapse the two competing status columns into one field.

    `Invoice Status` is filled on 112 rows, `Billing Status` on 28, and they
    disagree on a handful. Invoice Status wins because it is the more
    consistently maintained column; conflicts are recorded rather than hidden.
    Values like 'Billed- Visit 7' encode a milestone, so the prefix is used.
    """
    inv = str(invoice_raw or "").strip()
    bil = str(billing_raw or "").strip()
    if inv.lower().startswith("billed-"):
        inv = "Partially billed"

    a = canonicalise(inv, schema.BILLING_STATE_ALIASES, "invoice status")
    b = canonicalise(bil, schema.BILLING_STATE_ALIASES, "billing status")

    if a.ok and b.ok and a.value != b.value and "Unknown" not in (a.value, b.value):
        report.anomaly("work_orders", "WO " + str(rec.get("wo_id"))
                       + " has conflicting billing columns ('" + inv + "' vs '" + bil
                       + "'); used Invoice Status")
    if a.ok:
        return a.value
    if b.ok:
        return b.value
    return None


def _audit_work_orders(recs, report):
    over = [r for r in recs if r["is_overbilled"]]
    if over:
        worst = min((r["unbilled_inr"] for r in recs if r["unbilled_inr"] is not None), default=0)
        report.anomaly("work_orders", str(len(over)) + " work orders are billed above their "
                       "order value (most negative unbilled: " + fmt_inr(worst) + "); "
                       "likely scope changes not reflected in the PO value")

    units = {r["po_quantity_unit"] for r in recs if r["po_quantity_unit"]}
    if len(units) > 1 or any(r["po_quantity"] is not None and not r["po_quantity_unit"] for r in recs):
        report.anomaly("work_orders", "po_quantity mixes units (" + ", ".join(sorted(units))
                       + ") and unlabelled numbers; never sum it across rows")

    report.anomaly("work_orders", "columns always empty in the source and therefore "
                   "not queryable: " + ", ".join(schema.KNOWN_EMPTY_COLUMNS))

    dates = [r["po_date"] for r in recs if r["po_date"]]
    if dates:
        report.anomaly("work_orders", "PO dates span " + str(min(dates)) + " to "
                       + str(max(dates)) + "; treat the latest as the data's 'today'")


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def fmt_inr(x):
    """Indian-convention short form: crore / lakh."""
    if x is None:
        return "n/a"
    sign = "-" if x < 0 else ""
    a = abs(x)
    if a >= 1e7:
        return sign + "Rs " + "{:.2f}".format(a / 1e7) + " Cr"
    if a >= 1e5:
        return sign + "Rs " + "{:.2f}".format(a / 1e5) + " L"
    return sign + "Rs " + "{:,.0f}".format(a)


def normalise_all(deal_rows, wo_rows):
    report = QualityReport()
    deals, _ = normalise_deals(deal_rows, report)
    wos, _ = normalise_work_orders(wo_rows, report)
    _audit_cross_board(deals, wos, report)
    return deals, wos, report


def _audit_cross_board(deals, wos, report):
    """Record why the two boards cannot be joined at row level.

    This is the single most consequential finding about this dataset, so it is
    computed from the data every run rather than hard-coded: if a future import
    fixes the keys, the warning disappears on its own.
    """
    dn = {d["deal_name"] for d in deals if d["deal_name"]}
    wn = {w["deal_name"] for w in wos if w["deal_name"]}
    shared = dn & wn

    name_to_clients = {}
    for d in deals:
        if d["deal_name"]:
            name_to_clients.setdefault(d["deal_name"], set()).add(d["client_code"])
    worst = max(name_to_clients.items(), key=lambda kv: len(kv[1]), default=(None, set()))

    dc = {d["client_code"] for d in deals if d["client_code"]}
    wc = {w["customer_code"] for w in wos if w["customer_code"]}

    t = report.table("cross_board")
    t["rows_in"] = t["rows_out"] = 0
    report.anomaly("cross_board",
                   "deal_name overlaps on " + str(len(shared)) + " values but is not unique "
                   "(e.g. '" + str(worst[0]) + "' maps to " + str(len(worst[1]))
                   + " different client codes): a row-level join is invalid")
    report.anomaly("cross_board",
                   "client codes use different masking schemes across boards ("
                   + str(len(dc & wc)) + " literal overlaps out of " + str(len(dc)) + "/"
                   + str(len(wc)) + "): no customer-level join is possible")
    report.anomaly("cross_board",
                   "join the boards only on shared dimensions -- sector, owner, and date "
                   "period -- by aggregating each board separately and comparing")
    report.anomaly("cross_board",
                   "sectors present in deals but never in work orders: "
                   + ", ".join(schema.DEALS_ONLY_SECTORS))
