# Decision Log — monday.com Business Intelligence Agent

## 1. The finding that shaped the architecture: the boards cannot be joined

The brief anticipates "querying information across multiple boards." Against
this data, a row-level join is not possible, and I decided it was better to
prove that and design around it than to produce a join that silently returns
corrupt numbers.

**Evidence.** The only shared identifier-shaped field is the deal name:

- `Sakura` appears **27 times** in Deals and 9 times in Work Orders. Those 27
  rows span **21 distinct client codes**, so the name is a reusable label, not
  a deal or account identifier.
- A naive inner join on deal name turns 344 + 176 rows into **1,387 rows** —
  every value aggregate computed on it is inflated several-fold.
- The fallback key is worse: client codes were masked independently per file
  (`COMPANY046` vs `WOCOMPANY_002`), giving **zero** literal overlap between
  199 deal clients and 51 work-order customers. There is no crosswalk.

**Consequence.** The boards are modelled as independent fact tables, compared
only on the dimensions that *are* shared and trustworthy — **sector, owner,
and date period**. The agent never implies a row-level link and reports
questions that presume one as unanswerable. The check runs on every load, so
if a future import adds a real foreign key the warning disappears on its own.

---

## 2. Assumptions

**A1 — Fiscal year is April–March.** Skylark is an Indian company and the
invoice numbers in the source confirm it (`SDPL/FY25-26/916`). "This quarter"
resolves to a fiscal quarter, and the agent says which window it used.

**A2 — "Now" is the latest date in the data, not the system clock.** The
boards end around January–April 2026. Anchoring relative time expressions to
the real current date returns empty results and looks like a broken agent, so
the agent anchors to the data's own latest date and discloses the staleness:
*"Using FY25-26 Q4, the most recent period with data."*

**A3 — Ambiguous numeric dates are day-first.** `03/04/2025` is 3 April. The
unambiguous rows in both boards are ISO or day-first. The parser flags only
the rows where the assumption actually changed the result, so caveats stay
proportionate rather than blanket.

**A4 — Missing is never zero.** 52% of deals have no value, and the gap is
*structural*, not random: 81 of 97 early-funnel deals are unsized because
leads are not costed until qualification. Zero-filling would invent a precise
and wrong pipeline. Aggregates therefore always report coverage alongside the
number.

**A5 — Revenue means amounts excluding GST**, since GST is collected on the
government's behalf. Inclusive figures exist but must be asked for.

**A6 — Realised revenue comes from Work Orders, not Deals.** Only 64 of 165
won deals carry a value, and `Close Date (A)` is populated on 26 of 344 rows.
The Deals board describes pipeline *shape*; the Work Orders board holds the
money. Query routing follows this split and is stated in the system prompt.

**A7 — The monday.com boards mirror the source faithfully and are not
pre-cleaned.** See trade-off T4.

---

## 3. Trade-offs

**T0 — Open-weights models over a frontier API.**
The agent runs Llama 3.3 70B on Groq's free tier through an OpenAI-compatible
client, so the hosted prototype costs nothing to operate and can be re-pointed
at Together, OpenRouter or a local Ollama by changing three environment
variables. A 70B model is a weaker analyst than a frontier model but an equally
good SQL writer, and the architecture deliberately confines it to that role.
The cost is reliability at tool use, bought back with exact categorical values
in the schema, an error-feedback retry, and a nudge when the model tries to
answer without querying.

**T1 — LLM-authored SQL over a fixed analysis toolkit.**
A fixed set of functions (`pipeline_by_sector()`, etc.) is more predictable,
but it pre-decides which questions a founder may ask, and the first
unanticipated question returns nothing. I chose text-to-SQL against a
normalised SQLite database, with the LLM never seeing raw rows and never
performing arithmetic — which is also what makes a smaller open model viable
here. Guardrails: read-only connection, single-`SELECT`
validation, auto-`LIMIT`, statement timeout, and one error-feedback retry that
resolves most malformed queries without prompt tuning.

**T2 — Fetch on a short TTL rather than per message.**
Both boards fit in a handful of API calls, so the agent pulls everything and
rebuilds the database on a ~5-minute TTL. This is still dynamic querying — no
CSV is bundled — but it keeps latency low and stays inside monday.com's
complexity budget. On failure the agent serves the last snapshot and says so.

**T3 — Explicit alias maps, not fuzzy matching.**
With roughly a dozen categories per field, a hand-written map is complete, and
fuzzy matching's failure mode is worse than its benefit: a value silently
placed in the wrong bucket is an invisible error, whereas `Unknown` is a
visible one the agent can name to the user. Unmapped values retain their raw
text and are reported.

**T4 — Import raw into monday.com; clean in the agent.**
Letting monday.com coerce `"5360 HA"` into a Numbers column or `"Mar 2024"`
into a Date column discards exactly the mess the agent is meant to handle.
Messy columns are imported as Text and normalisation lives in versioned,
testable code. This also matches reality: a founder's real board *is* messy.

**T5 — Never drop a row for having bad values.**
Rows are dropped only when they are not records at all. Two repeated header
rows were found pasted into the Deals board (source rows 51 and 180); they
pass any type-based filter because every cell is a valid string, so they are
caught structurally. A deal with an unreadable value stays in the row count
and is excluded only from value aggregates.

**T6 — Fail loudly on schema drift.**
A mistyped column title is indistinguishable from an empty column: the field
reports 100% missing and every answer built on it is quietly wrong. Two such
typos existed in my first mapping, and startup validation is what surfaced
them. It raises rather than warns.

---

## 4. How I interpreted "help prepare data for leadership updates"

Not a chart generator — a **weekly board-ready briefing** the founder can
paste into an update with no further editing, generated from live data in its
own tab and exportable as Markdown. Every number in it is computed in SQL, so
it is reproducible and needs no model API key:

1. **Pipeline** — open value by stage group and sector, with median beside
   every total, because concentration makes means meaningless here (the
   largest open deal is **44%** of open pipeline; Tender is **77%** of it).
2. **Execution** — order book, billed, and receivable, plus work orders
   stalled or blocked on the client.
3. **Attention list** — deals stuck in one stage, the 4 over-billed work
   orders, and AR-priority accounts.
4. **Sector view** — the one place both boards are compared, on the shared
   sector dimension only, noting that DSP, Tender, Manufacturing, Aviation and
   Security & Surveillance exist in Deals with no execution counterpart.
5. **Data-quality appendix** — what is missing and what that means for the
   numbers above. A leadership update that hides its own gaps is worse than
   one that names them, and this appendix is what makes the rest defensible in
   a board meeting.

---

## 5. What I would do differently with more time

- **Build the entity-resolution layer the data needs.** Clustering client
  codes by sector, owner and value patterns could recover a probabilistic
  deal↔work-order link. It would need a confidence score surfaced in every
  answer, which is why it was out of scope for six hours — a half-trusted join
  is more dangerous than none.
- **Add a golden-question regression suite.** ~30 founder questions with
  hand-verified answers, run on every prompt change. Text-to-SQL regressions
  are silent otherwise: the query still executes, it just answers a subtly
  different question.
- **Catch semantic drift directly.** The retry loop cannot detect valid SQL
  that filters on `created_date` when the user meant `close_date`. Today the
  agent states its interpretation; a second model verifying query-against-
  question would be better.
- **Persist the quality report** so the agent can say "sector coverage dropped
  8% this week" — turning data quality into a tracked metric, not a caveat.
