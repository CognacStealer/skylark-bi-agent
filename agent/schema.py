"""Canonical vocabulary and column mappings for both boards.

Alias maps are keyed on the *normalised* form of a raw value: lowercased with
runs of non-alphanumerics collapsed to single spaces (see parsers.canonicalise).
Keeping them here rather than inline makes the agent's system prompt trivially
derivable from the same source of truth the cleaner uses -- so the LLM always
writes filters against values that actually exist in the database.
"""

# --------------------------------------------------------------------------
# sectors
# --------------------------------------------------------------------------
# Both boards use the same spellings, but the deals board carries five extra
# sectors the work-order board has never seen. "Tender" is a procurement route
# rather than an industry; it is preserved as-is because reassigning it would
# destroy the distinction the sales team actually records.

SECTOR_ALIASES = {
    "mining": "Mining",
    "renewables": "Renewables", "renewable": "Renewables", "renewable energy": "Renewables",
    "powerline": "Powerline", "power line": "Powerline", "powerlines": "Powerline",
    "railways": "Railways", "railway": "Railways",
    "construction": "Construction",
    "dsp": "DSP",
    "tender": "Tender",
    "manufacturing": "Manufacturing",
    "aviation": "Aviation",
    "security and surveillance": "Security and Surveillance",
    "others": "Others", "other": "Others", "misc": "Others",
}

# Sectors present in the deals board but never in work orders. Cross-board
# sector comparisons must state that these have no execution-side counterpart.
DEALS_ONLY_SECTORS = ["DSP", "Tender", "Manufacturing", "Aviation",
                      "Security and Surveillance"]

# --------------------------------------------------------------------------
# deal status
# --------------------------------------------------------------------------

DEAL_STATUS_ALIASES = {
    "won": "Won",
    "dead": "Dead", "lost": "Dead",
    "open": "Open", "active": "Open",
    "on hold": "On Hold", "hold": "On Hold",
}

# --------------------------------------------------------------------------
# deal stage
# --------------------------------------------------------------------------
# The source uses an A-O lettered funnel, except "Project Completed" which has
# no letter and is a *post-delivery* state. Rather than force it into the
# alphabet we expose two derived fields: stage_code (the letter, may be null)
# and stage_group (a coarse bucket that every stage maps into). Founder
# questions almost always want the group, not the individual stage.

STAGE_ALIASES = {
    "a lead generated": "A. Lead Generated",
    "b sales qualified leads": "B. Sales Qualified Leads",
    "c demo done": "C. Demo Done",
    "d feasibility": "D. Feasibility",
    "e proposal commercials sent": "E. Proposal/Commercials Sent",
    "f negotiations": "F. Negotiations",
    "g project won": "G. Project Won",
    "h work order received": "H. Work Order Received",
    "i poc": "I. POC",
    "j invoice sent": "J. Invoice sent",
    "k amount accrued": "K. Amount Accrued",
    "l project lost": "L. Project Lost",
    "m projects on hold": "M. Projects On Hold",
    "n not relevant at the moment": "N. Not relevant at the moment",
    "o not relevant at all": "O. Not Relevant at all",
    "project completed": "Project Completed",
}

STAGE_GROUPS = {
    "A. Lead Generated": "Early funnel",
    "B. Sales Qualified Leads": "Early funnel",
    "C. Demo Done": "Early funnel",
    "D. Feasibility": "Mid funnel",
    "E. Proposal/Commercials Sent": "Mid funnel",
    "F. Negotiations": "Late funnel",
    "G. Project Won": "Won",
    "H. Work Order Received": "Won",
    "I. POC": "Mid funnel",
    "J. Invoice sent": "Delivered",
    "K. Amount Accrued": "Delivered",
    "Project Completed": "Delivered",
    "L. Project Lost": "Lost",
    "O. Not Relevant at all": "Lost",
    "M. Projects On Hold": "Stalled",
    "N. Not relevant at the moment": "Stalled",
}

# Ordinal position for funnel-shape questions. Terminal states share the tail
# so "how far down the funnel" comparisons stay monotonic.
STAGE_ORDER = {
    "A. Lead Generated": 1, "B. Sales Qualified Leads": 2, "C. Demo Done": 3,
    "D. Feasibility": 4, "I. POC": 4, "E. Proposal/Commercials Sent": 5,
    "F. Negotiations": 6, "G. Project Won": 7, "H. Work Order Received": 8,
    "J. Invoice sent": 9, "K. Amount Accrued": 10, "Project Completed": 11,
}

CLOSURE_PROBABILITY_ALIASES = {"high": "High", "medium": "Medium", "med": "Medium", "low": "Low"}

# --------------------------------------------------------------------------
# work orders
# --------------------------------------------------------------------------

EXECUTION_STATUS_ALIASES = {
    "completed": "Completed", "complete": "Completed",
    "not started": "Not Started",
    "ongoing": "Ongoing", "in progress": "Ongoing",
    "partial completed": "Partially completed", "partially completed": "Partially completed",
    "details pending from client": "Blocked on client",
    "executed until current month": "Executed to date",
    "pause struck": "Paused", "paused": "Paused", "struck": "Paused",
    "cancelled": "Cancelled", "canceled": "Cancelled",
}

# Two overlapping columns exist in the source: `Invoice Status` (112 filled)
# and `Billing Status` (28 filled). They disagree on 3 rows. Both are mapped
# into one vocabulary and reconciled in normalise.py, which prefers
# Invoice Status as the more consistently maintained of the two.
BILLING_STATE_ALIASES = {
    "fully billed": "Fully billed", "billed": "Fully billed",
    "partially billed": "Partially billed",
    "not billed yet": "Not billed", "not billable": "Not billable",
    "stuck": "Stuck", "update required": "Unknown", "open": "Unknown",
}

DOCUMENT_TYPE_ALIASES = {
    "purchase order": "Purchase Order", "po": "Purchase Order",
    "loa loi": "LOA/LOI", "loi": "LOA/LOI", "loa": "LOA/LOI",
    "email confirmation": "Email Confirmation",
}

NATURE_OF_WORK_ALIASES = {
    "one time project": "One-time Project",
    "proof of concept": "Proof of Concept", "poc": "Proof of Concept",
    "monthly contract": "Monthly Contract",
    "annual rate contract": "Annual Rate Contract",
}

# --------------------------------------------------------------------------
# source column -> canonical field
# --------------------------------------------------------------------------
# monday.com column titles are preserved verbatim on the left so the mapping
# survives a re-import, and the agent only ever sees the right-hand names.

DEALS_COLUMNS = {
    "Deal Name": "deal_name",
    "Owner code": "owner",
    "Client Code": "client_code",
    "Deal Status": "status",
    "Close Date (A)": "actual_close_date",
    "Closure Probability": "closure_probability",
    "Masked Deal value": "deal_value_inr",
    "Tentative Close Date": "expected_close_date",
    "Deal Stage": "stage",
    "Product deal": "product_mix",
    "Sector/service": "sector",
    "Created Date": "created_date",
}

WORK_ORDER_COLUMNS = {
    "Deal name masked": "deal_name",
    "Customer Name Code": "customer_code",
    "Serial #": "wo_id",
    "Nature of Work": "nature_of_work",
    "Execution Status": "execution_status",
    "Data Delivery Date": "data_delivery_date",
    "Date of PO/LOI": "po_date",
    "Document Type": "document_type",
    "Probable Start Date": "start_date",
    "Probable End Date": "end_date",
    "BD/KAM Personnel code": "owner",
    "Sector": "sector",
    "Type of Work": "work_type",
    "Is any Skylark software platform part of the client deliverables in this deal?": "software_attached",
    "Last invoice date": "last_invoice_date",
    "latest invoice no.": "invoice_no",
    "Amount in Rupees (Excl of GST) (Masked)": "order_value_inr",
    "Amount in Rupees (Incl of GST) (Masked)": "order_value_incl_gst_inr",
    "Billed Value in Rupees (Excl of GST.) (Masked)": "billed_inr",
    "Collected Amount in Rupees (Incl of GST.) (Masked)": "collected_inr",
    "Amount to be billed in Rs. (Exl. of GST) (Masked)": "unbilled_inr",
    "Amount Receivable (Masked)": "receivable_inr",
    "AR Priority account": "ar_priority",
    "Quantities as per PO": "po_quantity",
    "Invoice Status": "invoice_status_raw",
    "Billing Status": "billing_status_raw",
    "Actual Billing Month": "billing_month",
    "WO Status (billed)": "wo_open_closed",
}

# Present in the source but empty on every row. Dropped from the database and
# reported to the user, because "we don't track that" is itself an answer.
KNOWN_EMPTY_COLUMNS = [
    "Expected Billing Month", "Actual Collection Month",
    "Collection status", "Collection Date",
]

# Fields whose absence is expected rather than a data-quality failure: a lead
# that has not been sized yet legitimately has no value or close date.
STRUCTURALLY_SPARSE = {
    "deals": ["actual_close_date", "closure_probability", "deal_value_inr", "product_mix"],
    "work_orders": ["data_delivery_date", "last_invoice_date", "invoice_no",
                    "collected_inr", "billing_month", "ar_priority"],
}
