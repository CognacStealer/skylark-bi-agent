"""The conversational agent, running on an open-weights model.

Division of labour: the model decides *what* to compute and writes SQL for it;
SQLite computes it; the model then narrates the result. The model never sees
raw rows and never does arithmetic, so it cannot be wrong about a number -- at
worst it asks for the wrong one, which is visible because it states its
interpretation.

Any OpenAI-compatible endpoint works, which covers essentially every way an
open-weights model is served: Groq, Together, OpenRouter, Fireworks, vLLM, and
a local Ollama. Defaults target Groq's free tier running Llama 3.3 70B, since
that needs no card and no local GPU -- the binding constraint for a free
hosted prototype.

Smaller open models are less reliable at tool use than a frontier model, so the
loop compensates: the schema lists the exact values of every categorical
column, malformed SQL is fed back for one retry, and a model that answers
without querying is pushed once to use the tool rather than being trusted.
"""

from __future__ import annotations

import json
import os

from openai import OpenAI, APIConnectionError, APIStatusError

from . import db
from .dates import label_for

DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_MODEL = "llama-3.3-70b-versatile"

RUN_SQL = {
    "type": "function",
    "function": {
        "name": "run_sql",
        "description": (
            "Run one read-only SELECT against the cleaned board data and get the rows "
            "back. This is the ONLY way to obtain a number. Never calculate, estimate "
            "or recall a figure yourself. Call it as many times as needed, including "
            "for the coverage counts that accompany every aggregate."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "sql": {"type": "string",
                        "description": "A single SELECT statement, no semicolon."},
                "purpose": {"type": "string",
                            "description": "One short line on what this establishes."},
            },
            "required": ["sql", "purpose"],
        },
    },
}

SYSTEM = """You are a business intelligence analyst for Skylark Drones, answering \
questions from founders and executives about the sales pipeline and project execution.

You have one tool, `run_sql`, over a SQLite database rebuilt from two monday.com \
boards on every refresh.

# How to answer

Every number you state must come from a `run_sql` result. Never do arithmetic \
yourself and never state a figure you have not just queried. If you have not called \
`run_sql` yet, call it before answering.

Answer like an analyst briefing a founder: lead with the number and what it means, \
then the supporting detail. Two or three short paragraphs, or a small table when \
comparing categories. No preamble, no restating the question.

# The data

{schema}

# Rules this dataset forces

**The two boards cannot be joined.** `deal_name` is not unique -- one name maps to \
many client codes -- and the client codes were masked separately per board, so they \
do not correspond. NEVER write a JOIN between `deals` and `work_orders`. When a \
question needs both, query each separately and compare on `sector`, `owner`, or a \
date period. If a question truly needs a row-level link ("which work order came from \
deal X"), say the data cannot answer it and explain why.

**Route by question type.** Pipeline, funnel, win rates, forecast -> `deals`. \
Revenue, billing, collections, delivery, order book -> `work_orders`. Most won deals \
have no value recorded, so `deals` cannot tell you what was actually earned.

**NULL is never zero.** A missing deal value means unsized, not worthless. `SUM` \
skips NULLs silently, so pair every aggregate with counts:

    SELECT SUM(deal_value_inr), COUNT(deal_value_inr), COUNT(*) FROM deals WHERE ...

State coverage when it is incomplete: "Rs 68.8 Cr across 47 deals -- though 2 of the \
49 open deals have no value recorded."

**Report medians beside totals.** Value is extremely concentrated here; a bare total \
implies a spread that does not exist and a mean is meaningless. When one row \
dominates an aggregate, say so.

**Amounts are rupees excluding GST** unless the column says otherwise. Format as \
crore and lakh: "Rs 4.20 Cr", "Rs 23.50 L".

**Use only column values that appear in the schema above.** If a filter returns zero \
rows, re-check the value against the schema before reporting "none".

# Time

Today, for this data, is **{today}** ({period}) -- the latest date on either board, \
not the real current date. Resolve "this quarter" and "last quarter" against it. The \
fiscal year runs April-March. Always state the window you used.
{staleness}

# Data quality, current snapshot

{quality}

Raise a caveat when it materially affects the answer. Do not append a disclaimer to \
every message -- a caveat that appears every time stops being read.

# Clarifying questions

Ask one only when the ambiguity would change the answer and no default is \
defensible. Otherwise pick the sensible reading, state it in one line, and answer.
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
    def __init__(self, store, client=None, model=None, max_turns=8):
        self.store = store
        self.model = model or os.environ.get("LLM_MODEL", DEFAULT_MODEL)
        self.client = client or OpenAI(
            base_url=os.environ.get("LLM_BASE_URL", DEFAULT_BASE_URL),
            api_key=os.environ.get("LLM_API_KEY", "not-needed-for-local"),
        )
        self.max_turns = max_turns

    def ask(self, question, history=None, on_event=None):
        """Answer one question. Returns {text, queries, error}.

        `on_event` receives ("query", {...}) / ("result", {...}) so a UI can show
        work in progress; it is optional and never required for correctness.
        """
        snapshot = self.store.get()
        messages = [{"role": "system", "content": build_system(snapshot)}]
        messages += list(history or [])
        messages.append({"role": "user", "content": question})
        queries = []
        nudged = False

        for _ in range(self.max_turns):
            try:
                reply = self.client.chat.completions.create(
                    model=self.model, messages=messages,
                    tools=[RUN_SQL], tool_choice="auto",
                    temperature=0, max_tokens=2000,
                ).choices[0].message
            except APIStatusError as e:
                return {"text": _api_error_text(e), "queries": queries, "error": str(e)}
            except APIConnectionError as e:
                return {"text": "Could not reach the model endpoint: " + str(e)[:200]
                                + " Check LLM_BASE_URL.", "queries": queries, "error": str(e)}

            calls = reply.tool_calls or []
            messages.append({
                "role": "assistant",
                "content": reply.content or "",
                "tool_calls": [{"id": c.id, "type": "function",
                                "function": {"name": c.function.name,
                                             "arguments": c.function.arguments}}
                               for c in calls] or None,
            })

            if not calls:
                text = (reply.content or "").strip()
                # Smaller open models sometimes answer from the schema alone.
                # One nudge is enough; a second would just loop.
                if not queries and not nudged and text:
                    nudged = True
                    messages.append({
                        "role": "user",
                        "content": "You answered without querying. Every number must "
                                   "come from run_sql. Call it now, then answer.",
                    })
                    continue
                if on_event:
                    on_event("text", text)
                return {"text": text, "queries": queries, "error": None}

            for call in calls:
                try:
                    args = json.loads(call.function.arguments or "{}")
                except json.JSONDecodeError:
                    args = {}
                sql = args.get("sql", "")
                purpose = args.get("purpose", "query")
                if on_event:
                    on_event("query", {"sql": sql, "purpose": purpose})

                try:
                    payload = _format_result(snapshot.query(sql))
                    is_error = False
                except db.UnsafeQuery as e:
                    payload = ("ERROR: " + str(e)
                               + "\nRewrite as a single read-only SELECT.")
                    is_error = True
                except Exception as e:      # defensive: never kill the turn
                    payload = "ERROR: " + type(e).__name__ + ": " + str(e)[:300]
                    is_error = True

                queries.append({"sql": sql, "purpose": purpose,
                                "result": payload, "error": is_error})
                if on_event:
                    on_event("result", queries[-1])
                messages.append({"role": "tool", "tool_call_id": call.id,
                                 "content": payload})

        return {"text": "I could not finish that within the step budget. Try a narrower "
                        "question, or ask for one metric at a time.",
                "queries": queries, "error": "max_turns"}


def _format_result(out):
    """Compact text table. Rows are capped and the cap is disclosed, so the model
    never mistakes a truncated result for the whole answer."""
    if not out["rows"]:
        return ("0 rows. If this is unexpected, check the column's exact values "
                "against the schema before concluding the answer is zero.")
    header = " | ".join(out["columns"])
    lines = [header, "-" * min(len(header), 80)]
    for row in out["rows"]:
        lines.append(" | ".join("NULL" if v is None else str(v) for v in row))
    lines.append("(" + str(out["row_count"]) + " rows"
                 + ("; TRUNCATED -- aggregate or filter further" if out["truncated"] else "")
                 + ")")
    return "\n".join(lines)


def _api_error_text(e):
    status = getattr(e, "status_code", None)
    if status == 401:
        return "Model API authentication failed. Check LLM_API_KEY."
    if status == 429:
        return "Rate limited by the model provider. Please retry shortly."
    if status == 404:
        return ("Model '" + str(getattr(e, 'model', '')) + "' not found at this endpoint. "
                "Check LLM_MODEL and LLM_BASE_URL.")
    if status and status >= 500:
        return "The model provider is having trouble right now. Please retry."
    return "Model API error: " + str(e)[:300]
