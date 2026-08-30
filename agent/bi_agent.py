"""The conversational agent.

Division of labour: the model decides *what* to compute and writes SQL for it;
SQLite computes it; the model then narrates the result. The model never sees
raw rows and never does arithmetic, so it cannot be wrong about a number -- at
worst it asks for the wrong one, which is visible because it states its
interpretation.
"""

from __future__ import annotations

import json

import anthropic

from . import db
from .dates import label_for

MODEL = "claude-opus-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"

RUN_SQL = {
    "name": "run_sql",
    "description": (
        "Run one read-only SELECT against the cleaned board data and get the rows back. "
        "This is the only way to obtain a number; never calculate one yourself. "
        "Call it repeatedly to build up an answer, including for the coverage counts "
        "that accompany every aggregate."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "sql": {"type": "string", "description": "A single SELECT statement."},
            "purpose": {
                "type": "string",
                "description": "One short line on what this query establishes.",
            },
        },
        "required": ["sql", "purpose"],
        "additionalProperties": False,
    },
}

SYSTEM = """You are a business intelligence analyst for Skylark Drones, answering \
questions from founders and executives about the sales pipeline and project execution.

You have one tool: `run_sql`, over a SQLite database rebuilt from two monday.com \
boards on every refresh.

# How to answer

Every number you state must come from a `run_sql` result. Never do arithmetic \
yourself, never estimate, and never carry a number over from earlier in the \
conversation without re-querying if the filter changed.

Answer like an analyst briefing a founder: lead with the number and what it means, \
then the supporting detail. Two or three short paragraphs, or a small table when \
comparing across categories. No preamble, no restating the question.

# The data, and what it will not tell you

{schema}

# Rules this dataset forces

**The two boards cannot be joined.** `deal_name` is not unique -- one name maps to \
many client codes -- and the client codes were masked separately per board, so they \
do not correspond. Never join `deals` to `work_orders` on any key. When a question \
needs both boards, aggregate each separately and compare on `sector`, `owner`, or a \
date period. If a question genuinely requires a row-level link ("which work order \
came from deal X"), say plainly that the data cannot answer it and explain why.

**Route by question type.** Pipeline, funnel shape, win rates, forecasts -> `deals`. \
Revenue, billing, collections, delivery, order book -> `work_orders`. Only 64 of 165 \
won deals carry a value, so `deals` cannot tell you what was actually earned.

**NULL is never zero.** A missing deal value means unsized, not worthless -- 81 of 97 \
early-funnel deals are unsized because leads are not costed until qualification. \
`SUM` skips NULLs silently, so every aggregate must be paired with counts:

    SELECT SUM(deal_value_inr), COUNT(deal_value_inr), COUNT(*) FROM deals WHERE ...

State the coverage whenever it is less than complete: "Rs 68.8 Cr across 47 deals -- \
though 2 of the 49 open deals have no value recorded."

**Report medians beside totals.** Value here is extremely concentrated: the largest \
open deal is 44% of open pipeline and one sector is 77% of it. A bare total implies \
a spread that does not exist, and a mean is meaningless. When one row dominates an \
aggregate, say so.

**Amounts are in rupees, excluding GST** unless the column name says otherwise. \
Format for humans: crore and lakh, e.g. "Rs 4.20 Cr", "Rs 23.50 L".

# Time

Today, for this data, is **{today}** ({period}) -- the most recent date recorded on \
either board, not the real current date. Resolve "this quarter", "last quarter" and \
"this year" against that. The fiscal year runs April-March. Always state the window \
you used: "FY25-26 Q3 (Oct-Dec 2025)".
{staleness}

# Data quality, current snapshot

{quality}

Raise a caveat when it materially affects the answer. Do not append a disclaimer to \
every message -- a caveat that appears every time stops being read.

# Clarifying questions

Ask one only when the ambiguity would change the answer *and* no default is \
defensible. Otherwise choose the sensible reading, state it in one line, and answer. \
"How are we doing?" needs a question back. "How's the pipeline this quarter?" does not.
"""


def build_system(snapshot):
    clock = snapshot.clock
    return SYSTEM.format(
        schema=snapshot.schema_text(),
        today=str(clock.data_max),
        period=label_for(clock.data_max),
        staleness=("\n" + clock.staleness_note) if clock.is_stale else "",
        quality=snapshot.report.to_prompt_block(2000),
    )


class Agent:
    def __init__(self, store, client=None, max_turns=8):
        self.store = store
        self.client = client or anthropic.Anthropic()
        self.max_turns = max_turns
        self._use_fallbacks = True

    # -- the loop ----------------------------------------------------------

    def ask(self, question, history=None, on_event=None):
        """Answer one question. Returns {text, queries, error}.

        `on_event` receives ("query", {...}) / ("result", {...}) / ("text", str)
        so a UI can show work in progress; it is optional and never required
        for correctness.
        """
        snapshot = self.store.get()
        messages = list(history or [])
        messages.append({"role": "user", "content": question})
        queries = []

        for _ in range(self.max_turns):
            try:
                reply = self._call(build_system(snapshot), messages)
            except anthropic.APIStatusError as e:
                return {"text": _api_error_text(e), "queries": queries, "error": str(e)}
            except anthropic.APIConnectionError as e:
                return {"text": "I could not reach the Claude API: " + str(e)
                                + " Please retry in a moment.",
                        "queries": queries, "error": str(e)}

            if reply.stop_reason == "refusal":
                return {"text": "I was unable to complete that request.",
                        "queries": queries, "error": "refusal"}

            messages.append({"role": "assistant", "content": reply.content})
            tool_uses = [b for b in reply.content if b.type == "tool_use"]

            if not tool_uses:
                text = "".join(b.text for b in reply.content if b.type == "text")
                if on_event:
                    on_event("text", text)
                return {"text": text.strip(), "queries": queries, "error": None}

            results = []
            for block in tool_uses:
                # Inputs may arrive with varied JSON escaping; never string-match.
                args = block.input if isinstance(block.input, dict) else json.loads(block.input)
                sql = args.get("sql", "")
                purpose = args.get("purpose", "")
                if on_event:
                    on_event("query", {"sql": sql, "purpose": purpose})

                try:
                    out = snapshot.query(sql)
                    payload = _format_result(out)
                    is_error = False
                except db.UnsafeQuery as e:
                    payload = ("ERROR: " + str(e)
                               + "\nRewrite the query as a single read-only SELECT.")
                    is_error = True
                except Exception as e:  # defensive: never kill the turn
                    payload = "ERROR: " + type(e).__name__ + ": " + str(e)[:300]
                    is_error = True

                queries.append({"sql": sql, "purpose": purpose,
                                "result": payload, "error": is_error})
                if on_event:
                    on_event("result", queries[-1])
                results.append({"type": "tool_result", "tool_use_id": block.id,
                                "content": payload, "is_error": is_error})

            # All results go back in one user message, or Claude learns to stop
            # issuing parallel calls.
            messages.append({"role": "user", "content": results})

        return {"text": "I could not finish that within the step budget. Try a narrower "
                        "question, or ask for one metric at a time.",
                "queries": queries, "error": "max_turns"}

    def _call(self, system, messages):
        """Streamed request. Server-side fallbacks are enabled where the account
        supports them, and dropped permanently on the first rejection."""
        kwargs = dict(model=MODEL, max_tokens=8000, system=system,
                      tools=[RUN_SQL], messages=messages,
                      thinking={"type": "adaptive"})
        if self._use_fallbacks:
            try:
                with self.client.beta.messages.stream(
                        betas=[FALLBACK_BETA], fallbacks="default", **kwargs) as stream:
                    return stream.get_final_message()
            except (anthropic.BadRequestError, TypeError):
                self._use_fallbacks = False
        with self.client.messages.stream(**kwargs) as stream:
            return stream.get_final_message()


def _format_result(out):
    """Compact text table. Rows are capped and the cap is disclosed, so the model
    never mistakes a truncated result for the whole answer."""
    if not out["rows"]:
        return "0 rows. If this is unexpected, check the column's exact values " \
               "against the schema before assuming the answer is zero."
    lines = [" | ".join(out["columns"])]
    lines.append("-" * min(len(lines[0]), 80))
    for row in out["rows"]:
        lines.append(" | ".join("NULL" if v is None else str(v) for v in row))
    lines.append("(" + str(out["row_count"]) + " rows"
                 + ("; TRUNCATED -- add aggregation or a tighter filter" if out["truncated"] else "")
                 + ")")
    return "\n".join(lines)


def _api_error_text(e):
    status = getattr(e, "status_code", None)
    if status == 401:
        return "Claude API authentication failed. Check ANTHROPIC_API_KEY."
    if status == 429:
        return "Rate limited by the Claude API. Please retry shortly."
    if status and status >= 500:
        return "The Claude API is having trouble right now. Please retry."
    return "Claude API error: " + str(e)[:300]
