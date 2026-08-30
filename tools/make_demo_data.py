"""Generate the synthetic demo dataset committed under demo/.

The real workbooks are Skylark's and are not redistributed, but a public
deployment still needs *something* to read before monday.com is configured.
This generator produces two boards with the same schema and, more importantly,
the same defects as the originals -- repeated header rows, unit-bearing
quantities, competing billing columns, structurally missing values, mixed date
formats, and a value distribution dominated by a single deal.

That last property matters: a tidy demo dataset would make the agent look good
for the wrong reason. The point of the demo is to show the cleaning working.

Run:  python tools/make_demo_data.py
"""

from __future__ import annotations

import os
import random

import pandas as pd

random.seed(20260830)

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "demo")

NAMES = ["Willow", "Cobalt", "Basalt", "Juniper", "Marlin", "Onyx", "Pike",
         "Quartz", "Rowan", "Sable", "Thistle", "Umber", "Vesper", "Wren"]
SECTORS_D = ["Mining", "Renewables", "Railways", "Powerline", "Construction",
             "DSP", "Tender", "Others", "Manufacturing", "Aviation"]
SECTORS_W = ["Mining", "Renewables", "Railways", "Powerline", "Construction", "Others"]
STAGES = ["A. Lead Generated", "B. Sales Qualified Leads", "C. Demo Done",
          "D. Feasibility", "E. Proposal/Commercials Sent", "F. Negotiations",
          "G. Project Won", "H. Work Order Received", "I. POC", "J. Invoice sent",
          "K. Amount Accrued", "L. Project Lost", "M. Projects On Hold",
          "N. Not relevant at the moment", "O. Not Relevant at all",
          "Project Completed"]
OWNERS = ["OWNER_00" + str(i) for i in range(1, 8)]
WORK = ["Topography Survey: RGB", "Volumetric survey", "Powerline Inspection",
        "Hydrology", "Raw images/videography", "Stockpile measurement"]
UNITS = ["HA", "Acres", "Acers", "ACR", "KM", "RKM", "MW", "Sites", "", ""]


def messy_date(y, m, d, style=None):
    """Same date, five different spellings -- the parser's real job."""
    style = style if style is not None else random.randint(0, 5)
    if style == 0:
        return str(pd.Timestamp(y, m, d))
    if style == 1:
        return "{:02d}/{:02d}/{}".format(d, m, y)
    if style == 2:
        return "{:02d}-{:02d}-{}".format(d, m, y)
    if style == 3:
        return pd.Timestamp(y, m, d).strftime("%d-%b-%Y")
    if style == 4:
        return pd.Timestamp(y, m, d).strftime("%b %Y")   # month precision only
    return pd.Timestamp(y, m, d).strftime("%Y-%m-%d")


def messy_money(v):
    """Same amount, six different notations."""
    style = random.randint(0, 5)
    if style == 0:
        return str(round(v, 2))
    if style == 1:
        return "Rs {:,.0f}".format(v)
    if style == 2:
        return "{:.2f} Cr".format(v / 1e7) if v >= 1e7 else "{:.2f} lakh".format(v / 1e5)
    if style == 3:
        return "{:,.0f}".format(v)
    if style == 4:
        return "{:.1f}M".format(v / 1e6)
    return str(int(v))


def build_deals(n=180):
    rows, header = [], {
        "Deal Name": "Deal Name", "Owner code": "Owner code",
        "Client Code": "Client Code", "Deal Status": "Deal Status",
        "Close Date (A)": "Close Date (A)", "Closure Probability": "Closure Probability",
        "Masked Deal value": "Masked Deal value",
        "Tentative Close Date": "Tentative Close Date", "Deal Stage": "Deal Stage",
        "Product deal": "Product deal", "Sector/service": "Sector/service",
        "Created Date": "Created Date",
    }
    for i in range(n):
        stage = random.choice(STAGES)
        early = stage.startswith(("A.", "B.", "C."))
        status = random.choices(["Won", "Dead", "Open", "On Hold"],
                                weights=[45, 35, 18, 2])[0]

        # Structural sparsity: early-funnel deals are mostly unsized, and won
        # deals frequently lack a value -- exactly as in the real board.
        if early and random.random() < 0.85:
            value = ""
        elif status == "Won" and random.random() < 0.6:
            value = ""
        else:
            base = random.choice([5e4, 3e5, 1.2e6, 4e6, 2.5e7])
            value = messy_money(base * random.uniform(0.5, 2.2))

        # One deal dominates the distribution, as Giorno does in the original.
        if i == 7:
            value = "62.5 Cr"
            status, stage = "Dead", "L. Project Lost"

        y = random.choice([2025, 2025, 2026])
        rows.append({
            "Deal Name": random.choice(NAMES),
            "Owner code": random.choice(OWNERS) if random.random() > 0.05 else "",
            "Client Code": "COMPANY{:03d}".format(random.randint(1, 199)),
            "Deal Status": status,
            "Close Date (A)": (messy_date(y, random.randint(1, 12), random.randint(1, 28))
                               if status == "Won" and random.random() < 0.15 else ""),
            "Closure Probability": (random.choice(["High", "Medium", "Low"])
                                    if random.random() < 0.25 else ""),
            "Masked Deal value": value,
            "Tentative Close Date": (messy_date(y, random.randint(1, 12), random.randint(1, 28))
                                     if random.random() > 0.2 else ""),
            "Deal Stage": stage,
            "Product deal": random.choice(["Pure Service", "Service + Spectra", "", "", "Hardware"]),
            "Sector/service": random.choice(SECTORS_D) if random.random() > 0.03 else "",
            "Created Date": messy_date(y, random.randint(1, 12), random.randint(1, 28)),
        })
    # Header rows pasted mid-sheet, as in the original board.
    rows.insert(40, dict(header))
    rows.insert(120, dict(header))
    return pd.DataFrame(rows)


def build_work_orders(n=95):
    rows = []
    for i in range(n):
        amount = random.choice([1.5e5, 6e5, 2.4e6, 9e6]) * random.uniform(0.4, 2.0)
        billed_frac = random.choice([0, 0, 0.35, 1.0, 1.0, 1.08])
        billed = amount * billed_frac
        exec_status = random.choices(
            ["Completed", "Ongoing", "Not Started", "Executed until current month",
             "Pause / struck", "Partial Completed", "Details pending from Client"],
            weights=[55, 18, 10, 8, 4, 3, 2])[0]
        y = random.choice([2025, 2025, 2026])

        qty = random.random()
        if qty < 0.08:
            po_qty = random.choice(["Rate based on MW slabs", "3 Quarter (Till Dec)"])
        else:
            unit = random.choice(UNITS)
            po_qty = "{:.0f} {}".format(random.uniform(1, 5000), unit).strip()

        rows.append({
            "Deal name masked": random.choice(NAMES),
            "Customer Name Code": "WOCOMPANY_{:03d}".format(random.randint(1, 51)),
            "Serial #": "DEMO-{:03d}".format(i + 1),
            "Nature of Work": random.choice(["One time Project", "Monthly Contract",
                                             "Proof of Concept", "Annual Rate Contract", ""]),
            "Last executed month of recurring project": random.choice(["", "", "Dec", "June"]),
            "Execution Status": exec_status,
            "Data Delivery Date": (messy_date(y, random.randint(1, 12), random.randint(1, 28))
                                   if random.random() < 0.35 else ""),
            "Date of PO/LOI": messy_date(y, random.randint(1, 12), random.randint(1, 28)),
            "Document Type": random.choice(["Purchase Order", "Purchase Order", "LOA/LOI", ""]),
            "Probable Start Date": messy_date(y, random.randint(1, 12), random.randint(1, 28)),
            "Probable End Date": messy_date(y + 1, random.randint(1, 12), random.randint(1, 28)),
            "BD/KAM Personnel code": random.choice(OWNERS),
            "Sector": random.choice(SECTORS_W),
            "Type of Work": random.choice(WORK),
            "Is any Skylark software platform part of the client deliverables in this deal?":
                random.choice(["NONE", "SPECTRA", "DMO", ""]),
            "Last invoice date": (messy_date(y, random.randint(1, 12), random.randint(1, 28))
                                  if billed else ""),
            "latest invoice no.": ("DEMO/FY25-26/{:03d}".format(i) if billed else ""),
            "Amount in Rupees (Excl of GST) (Masked)": messy_money(amount),
            "Amount in Rupees (Incl of GST) (Masked)": messy_money(amount * 1.18),
            "Billed Value in Rupees (Excl of GST.) (Masked)": (messy_money(billed) if billed else ""),
            "Billed Value in Rupees (Incl of GST.) (Masked)": str(round(billed * 1.18, 2)),
            "Collected Amount in Rupees (Incl of GST.) (Masked)":
                (str(round(billed * 1.18 * random.uniform(0.3, 1.0), 2))
                 if billed and random.random() < 0.45 else ""),
            "Amount to be billed in Rs. (Exl. of GST) (Masked)": str(round(amount - billed, 2)),
            "Amount to be billed in Rs. (Incl. of GST) (Masked)": str(round((amount - billed) * 1.18, 2)),
            "Amount Receivable (Masked)": str(round(max(0.0, billed * 1.18 * 0.4), 2)),
            "AR Priority account": ("Priority" if random.random() < 0.06 else ""),
            "Quantity by Ops": (str(round(random.uniform(1, 3000), 2)) if random.random() < 0.25 else ""),
            "Quantities as per PO": po_qty,
            "Quantity billed (till date)": (str(random.randint(1, 500)) if random.random() < 0.15 else ""),
            "Balance in quantity": str(random.randint(1, 5000)),
            # Two competing status columns that disagree, as in the original.
            "Invoice Status": random.choice(["Fully Billed", "Partially Billed",
                                             "Not billed yet", "", "", "Billed- Visit 3"]),
            "Expected Billing Month": "",          # always empty, deliberately
            "Actual Billing Month": random.choice(["", "July", "August", "November"]),
            "Actual Collection Month": "",         # always empty, deliberately
            "WO Status (billed)": random.choice(["Open", "Closed", ""]),
            "Collection status": "",               # always empty, deliberately
            "Collection Date": "",                 # always empty, deliberately
            "Billing Status": random.choice(["", "", "", "BIlled", "Update Required", "Stuck"]),
        })
    return pd.DataFrame(rows)


def main():
    os.makedirs(OUT, exist_ok=True)
    build_deals().to_excel(os.path.join(OUT, "deals.xlsx"), index=False)

    # The work-order sheet has a blank first row before the header, matching the
    # original export, so the header-offset handling is exercised too.
    wo = build_work_orders()
    path = os.path.join(OUT, "workorders.xlsx")
    with pd.ExcelWriter(path, engine="openpyxl") as xl:
        wo.to_excel(xl, index=False, startrow=1, sheet_name="work order tracker")
    print("wrote", OUT)


if __name__ == "__main__":
    main()
