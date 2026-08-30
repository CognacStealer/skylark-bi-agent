# Skylark BI Agent

A conversational business intelligence agent over two monday.com boards — a
sales **Deals** pipeline and a **Work Orders** execution tracker. Ask it
founder-level questions in plain English and it queries the live boards,
cleans the data, computes the answer, and explains what the number does and
does not cover.

```
"How's our pipeline looking for renewables this quarter?"
"What's our order book, and how much have we actually billed?"
"Where is revenue stuck right now?"
```

---

## Architecture

```
        monday.com  (Deals board)   (Work Orders board)
             │  GraphQL, read-only, cursor-paginated
             ▼
        sources.py ── MondaySource │ ExcelSource (offline dev)
             │  raw rows: {column title: text}
             ▼
        normalise.py ── parsers.py ── schema.py
             │              │             │
             │         value + provenance │ canonical vocabularies
             ▼                            ▼
        clean records  +  quality.py (coverage, anomalies, caveats)
             │
             ▼
        db.py ── in-memory SQLite, rebuilt per fetch
             │      guarded: SELECT-only, auto-LIMIT, timeout
             ▼
   ┌─────────┴──────────┐
   │                    │
bi_agent.py         brief.py
LLM writes SQL      deterministic leadership brief
   │                    │
   └─────────┬──────────┘
             ▼
          app.py — Streamlit chat UI
```

### The one rule everything else follows

**The model chooses what to compute; SQLite computes it; the model narrates the
result.** The LLM never sees raw rows and never performs arithmetic, so it
cannot state a wrong number — at worst it asks for the wrong one, which is
visible because it reports its interpretation alongside the answer.

This matters more with open weights than it would with a frontier model. A 70B
model is a weaker analyst but a perfectly good SQL writer, and the architecture
puts it where it is strong.

### Why the boards are never joined

`deal_name` looks like a join key and is not one. `Sakura` appears 27 times in
Deals across **21 different client codes**, and a naive inner join turns
344 + 176 rows into **1,387**. The client codes were masked independently per
board (`COMPANY046` vs `WOCOMPANY_002`) so they share zero values.

The boards are therefore modelled as independent fact tables and compared only
on `sector`, `owner`, and date period. The check runs on every load rather than
being hard-coded — if a future import adds a real foreign key, the warning
stops appearing. Full reasoning in [DECISIONS.md](DECISIONS.md).

---

## Quick start

```bash
pip install -r requirements.txt
cp .env.example .env      # add your keys
streamlit run app.py
```

Without a monday.com token the app falls back to the committed synthetic demo
dataset, so the whole pipeline is testable before any board exists. The
Leadership Brief needs no model key at all — every number in it is computed in
SQL.

## Models

Runs on **open-weights models** through any OpenAI-compatible endpoint. The
default is Groq's free tier serving **Llama 3.3 70B**, which needs no card and
no local GPU.

| Provider | `LLM_BASE_URL` | `LLM_MODEL` |
|---|---|---|
| Groq (default, free) | `https://api.groq.com/openai/v1` | `llama-3.3-70b-versatile` |
| Together | `https://api.together.xyz/v1` | `meta-llama/Llama-3.3-70B-Instruct-Turbo` |
| OpenRouter | `https://openrouter.ai/api/v1` | `qwen/qwen-2.5-72b-instruct` |
| Ollama (local) | `http://localhost:11434/v1` | `qwen2.5:14b` |

Smaller models are less reliable at tool use, so the loop compensates: the
schema lists the exact values of every categorical column, malformed SQL is fed
back for one retry, and a model that tries to answer without querying is nudged
once to use the tool.

### Environment

| Variable | Required | Purpose |
|---|---|---|
| `LLM_API_KEY` | for chat | key for the model endpoint (free at console.groq.com) |
| `LLM_BASE_URL` | no | OpenAI-compatible endpoint, default Groq |
| `LLM_MODEL` | no | default `llama-3.3-70b-versatile` |
| `MONDAY_API_TOKEN` | for live data | monday.com personal API token |
| `MONDAY_DEALS_BOARD_ID` | for live data | numeric ID from the board URL |
| `MONDAY_WORK_ORDERS_BOARD_ID` | for live data | numeric ID from the board URL |
| `CACHE_TTL_SECONDS` | no | snapshot reuse window, default 300 |

---

## monday.com setup

### 1. Get an API token

monday.com → your avatar → **Developers** → **My access tokens** → copy.
Read-only use; this agent never writes.

### 2. Create the two boards

Import each spreadsheet as its own board (**Add** → **Import data** →
**Excel**). The Work Orders sheet has a **blank first row** — make sure
monday.com takes row 2 as the header.

### 3. Column types — import raw, do not let monday.com clean

This matters more than it looks. If you let monday.com coerce `"5360 HA"` into
a Numbers column or `"Mar 2024"` into a Date column, those values are dropped
or mangled on import — and the messy data this agent exists to handle is gone
before it ever runs.

| Column | Type | Why |
|---|---|---|
| Deal / client / project names | Text | free-form |
| Deal Status, Deal Stage | Status | consistent enough, and reads well on the board |
| Sector | **Text** | preserve variants; the agent canonicalises them |
| Any money column | **Text** | preserves `₹`, `1.2M`, `50k`, commas |
| Any date column | **Text** | preserves mixed formats and blanks |
| Quantities as per PO | **Text** | units are embedded in the value (`5360 HA`) |

The board mirrors the source; cleaning happens in versioned, tested code.

### 4. Board IDs

From the board URL — `https://your-team.monday.com/boards/1234567890` → the ID
is `1234567890`.

The boards provisioned for this project are:

| Board | ID |
|---|---|
| Deals | `5030971687` |
| Work Orders | `5030971688` |

Both were created through the monday.com API with **Text** columns for every
money, date, sector and quantity field, so no value was coerced on import. The
two repeated header rows in the source survive as ordinary items — which is the
point: the agent detects and drops them at normalisation time, and you can see
them on the board.

### 5. Verify

```bash
python -c "from agent.store import Store; print(Store().status() or Store().get().source)"
```

Should print `monday.com`. If it prints `synthetic demo data` or `local workbook`, one of
the three environment variables is missing.

---

## Deploying

**Streamlit Community Cloud** — push to GitHub, point it at `app.py`, and add
the environment variables as secrets. Free, public URL, no container work.

Any host that runs `streamlit run app.py` works equally well.

---

## Data resilience

The normalisation layer is where most of the work is. It handles, from the
real boards:

- **Repeated header rows** pasted into the data (2 in the Deals board). They
  pass every type-based filter because each cell is a valid string, so they're
  caught structurally.
- **15 different quantity units** in one column, including three spellings of
  acre (`ACRE` / `ACERS` / `ACR`), plus prose like `"Rate based on MW slabs"`.
- **Two conflicting billing-status columns** that disagree on three rows,
  reconciled into one field with the conflicts recorded.
- **Four columns that are empty on every row** — dropped from the database but
  reported, because "we don't track that" is itself an answer.
- **Money as text** — `₹12,00,000`, `1.2M`, `50k`, `12.5 lakh`, `2 Cr`,
  `(5,000)`. monday.com returns every cell as a string regardless of column
  type, so this is the production path, not an edge case.
- **Mixed date formats** with day-first assumed, flagged only on the rows where
  the assumption actually changed the result.

Nothing is silently dropped or coerced. Every parser returns a value *plus*
provenance, and a row with an unreadable field stays in the row count — it
just doesn't contribute to that aggregate.

### Missing data is structural, not random

52% of deals have no value, and the gap follows the funnel: **81 of 97**
early-funnel deals are unsized, because leads aren't costed until
qualification. Zero-filling would invent a precise, wrong pipeline. So every
aggregate is paired with coverage counts, and the agent reports them:

> ₹68.8 Cr across 47 deals — though 2 of the 49 open deals have no value
> recorded, so the true figure is likely higher.

### Time is anchored to the data, not the clock

The boards end around January 2026. Resolving "this quarter" against the real
current date returns nothing and looks like a broken agent, so relative periods
resolve against the latest date *in the data*, with the staleness disclosed.

---

## Tests

```bash
python -m pytest tests/ -q
```

26 tests covering the parsers (money, dates, quantities, categories), the SQL
guardrails (writes, stacked statements, `PRAGMA`, auto-`LIMIT`, truncation),
and the fiscal calendar.

---

## Project layout

| Path | Role |
|---|---|
| `agent/sources.py` | monday.com GraphQL client + offline Excel source |
| `agent/parsers.py` | field-level parsers returning value + provenance |
| `agent/schema.py` | canonical vocabularies and column mappings |
| `agent/normalise.py` | raw rows → clean records, plus cross-board audits |
| `agent/quality.py` | coverage, anomalies, and the prompt-injected caveats |
| `agent/db.py` | SQLite build and the guarded query path |
| `agent/dates.py` | fiscal calendar and data-relative clock |
| `agent/store.py` | TTL cache with degrade-to-snapshot on fetch failure |
| `agent/bi_agent.py` | the Claude tool-use loop |
| `agent/brief.py` | the deterministic leadership brief |
| `app.py` | Streamlit chat UI |

---

## Data

The two source workbooks are **not committed** — they're Skylark's data, not
ours to redistribute. Place `deals.xlsx` and `workorders.xlsx` in the project
root to use them, or point `DEALS_XLSX` / `WORK_ORDERS_XLSX` at them.

`demo/` holds a **synthetic** dataset generated by
`python tools/make_demo_data.py`. It reproduces the schema and every defect
class of the originals — repeated header rows, unit-bearing quantities,
competing billing columns, structurally missing values, mixed date formats, one
dominant deal — so a public deployment demonstrates the cleaning honestly
without redistributing anyone's business data.

---

## Known limitations

- **No row-level cross-board join**, for the reasons above. Questions that
  need one are reported as unanswerable rather than answered approximately.
- **Semantic drift isn't caught.** If the model writes valid SQL that answers a
  subtly different question — filtering `created_date` where you meant
  `close_date` — nothing errors. The mitigation is that it states its
  interpretation; the fix would be a second model verifying query against
  question.
- **`po_quantity` can't be summed across rows.** The units differ and roughly
  a third are unlabelled bare numbers.
- **Collections timing is unavailable** — the four relevant columns are empty
  on every row in the source.
