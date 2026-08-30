"""The agent as a LangGraph state machine.

A single-tool ReAct loop does not need a graph framework. What does need one is
the failure this dataset actually produces: the model writes *valid* SQL that
answers a subtly different question than the one asked -- filtering
`created_date` where the founder meant `close_date`, or counting all deals
where they meant open ones. Nothing raises, the numbers are internally
consistent, and the answer is wrong. An error-feedback retry cannot catch it
because there is no error.

So the graph is not a rewrapped while-loop; it adds a node the loop could not
express cleanly:

    START -> analyst -> (tool calls?) -> execute -> analyst
                     -> (done)        -> verify  -> analyst   (drift found)
                                                 -> END       (clean)

`verify` re-reads the original question, the SQL actually executed, and the
draft answer, and asks a second pass whether they correspond. This is the one
place a second model call is worth its latency, because it catches the error
class that is otherwise invisible.

Conversation memory is a checkpointer keyed by thread, which also removes the
manual history slicing the previous implementation carried.
"""

from __future__ import annotations

import json
import operator
import os
from typing import Annotated, TypedDict

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from . import db
from .bi_agent import DEFAULT_BASE_URL, DEFAULT_MODEL, RUN_SQL, _format_result, build_system

MAX_VERIFY_PASSES = 1

VERIFY_PROMPT = """You are checking another analyst's work. You are not rewriting \
the answer.

The question asked:
{question}

The SQL actually executed:
{sql}

The answer given:
{answer}

Does the SQL answer the question that was asked? Look specifically for:
- filtering on the wrong date column (created vs closed vs invoiced)
- missing a status filter (all deals when only open ones were meant)
- a sector, stage or owner value that does not match what was asked for
- an aggregate reported without its coverage counts
- a JOIN between deals and work_orders, which is never valid in this data

Reply with exactly "PASS" if the SQL and answer correspond to the question.
Otherwise reply with one sentence naming the specific mismatch and the correction \
needed. Do not nitpick wording or style -- only flag a mismatch that changes the \
number or its meaning."""


class State(TypedDict):
    messages: Annotated[list, operator.add]
    queries: Annotated[list, operator.add]
    question: str
    verify_passes: int


def _model():
    return ChatOpenAI(
        model=os.environ.get("LLM_MODEL", DEFAULT_MODEL),
        base_url=os.environ.get("LLM_BASE_URL", DEFAULT_BASE_URL),
        api_key=os.environ.get("LLM_API_KEY", "not-needed-for-local"),
        temperature=0,
        max_tokens=2000,
    )


class Agent:
    """Same surface as the previous implementation: ask() -> {text, queries, error}."""

    def __init__(self, store, model=None, max_turns=8):
        self.store = store
        self.max_turns = max_turns
        self._llm = model or _model()
        self._bound = self._llm.bind_tools([RUN_SQL])
        self._graph = self._build()

    # -- nodes -------------------------------------------------------------

    def _analyst(self, state):
        return {"messages": [self._bound.invoke(state["messages"])]}

    def _execute(self, state):
        """Run each requested query through the same guardrails as before.

        Errors are returned as tool results rather than raised, so the model
        gets one chance to repair its own SQL instead of the turn dying.
        """
        snapshot = self.store.get()
        last = state["messages"][-1]
        out_messages, recorded = [], []

        for call in last.tool_calls:
            args = call["args"] if isinstance(call["args"], dict) else json.loads(call["args"])
            sql = args.get("sql", "")
            purpose = args.get("purpose", "query")
            try:
                payload = _format_result(snapshot.query(sql))
                is_error = False
            except db.UnsafeQuery as e:
                payload = "ERROR: " + str(e) + "\nRewrite as a single read-only SELECT."
                is_error = True
            except Exception as e:            # defensive: never kill the turn
                payload = "ERROR: " + type(e).__name__ + ": " + str(e)[:300]
                is_error = True

            recorded.append({"sql": sql, "purpose": purpose,
                             "result": payload, "error": is_error})
            out_messages.append(ToolMessage(content=payload, tool_call_id=call["id"]))

        return {"messages": out_messages, "queries": recorded}

    def _verify(self, state):
        """Second pass: does the SQL answer the question that was asked?"""
        answer = state["messages"][-1].content or ""
        sql = "\n\n".join(q["sql"] for q in state["queries"] if not q["error"])
        if not sql.strip():
            return {"verify_passes": state["verify_passes"] + 1}

        verdict = self._llm.invoke([
            SystemMessage(content="You verify analytical work. Be terse."),
            HumanMessage(content=VERIFY_PROMPT.format(
                question=state["question"], sql=sql, answer=answer)),
        ]).content.strip()

        update = {"verify_passes": state["verify_passes"] + 1}
        if not verdict.upper().startswith("PASS"):
            update["messages"] = [HumanMessage(
                content="A review of your answer found an issue: " + verdict
                        + "\nRe-query as needed and give the corrected answer.")]
        return update

    # -- routing -----------------------------------------------------------

    def _after_analyst(self, state):
        last = state["messages"][-1]
        if getattr(last, "tool_calls", None):
            return "execute"
        # Only worth verifying when a query actually ran and we have not already.
        if state["queries"] and state["verify_passes"] < MAX_VERIFY_PASSES:
            return "verify"
        return END

    def _after_verify(self, state):
        # The verify node appends a correction message only when it found one.
        return "analyst" if isinstance(state["messages"][-1], HumanMessage) else END

    def _build(self):
        g = StateGraph(State)
        g.add_node("analyst", self._analyst)
        g.add_node("execute", self._execute)
        g.add_node("verify", self._verify)
        g.add_edge(START, "analyst")
        g.add_conditional_edges("analyst", self._after_analyst,
                                {"execute": "execute", "verify": "verify", END: END})
        g.add_edge("execute", "analyst")
        g.add_conditional_edges("verify", self._after_verify,
                                {"analyst": "analyst", END: END})
        return g.compile(checkpointer=MemorySaver())

    # -- public ------------------------------------------------------------

    def ask(self, question, history=None, on_event=None, thread_id="default"):
        """Answer one question. `history` is ignored -- the checkpointer holds it,
        keyed by thread_id -- and kept in the signature so callers do not change."""
        snapshot = self.store.get()
        config = {"configurable": {"thread_id": thread_id},
                  "recursion_limit": self.max_turns * 3}

        state = self._graph.get_state(config)
        opening = ([] if state.values.get("messages")
                   else [SystemMessage(content=build_system(snapshot))])

        try:
            final = self._graph.invoke(
                {"messages": opening + [HumanMessage(content=question)],
                 "queries": [], "question": question, "verify_passes": 0},
                config=config,
            )
        except Exception as e:
            return {"text": _error_text(e), "queries": [], "error": str(e)}

        queries = final.get("queries", [])
        if on_event:
            for q in queries:
                on_event("query", q)
                on_event("result", q)

        text = ""
        for m in reversed(final["messages"]):
            if isinstance(m, AIMessage) and not getattr(m, "tool_calls", None):
                text = m.content or ""
                break
        return {"text": text.strip(), "queries": queries, "error": None}


def _error_text(e):
    msg = str(e)
    if "recursion" in msg.lower():
        return ("I could not finish that within the step budget. Try a narrower "
                "question, or ask for one metric at a time.")
    low = msg.lower()
    if "401" in msg or "authentication" in low:
        return "Model API authentication failed. Check LLM_API_KEY."
    if "429" in msg or "rate limit" in low:
        return "Rate limited by the model provider. Please retry shortly."
    if "404" in msg:
        return "Model not found at this endpoint. Check LLM_MODEL and LLM_BASE_URL."
    if "connect" in low or "timeout" in low:
        return "Could not reach the model endpoint. Check LLM_BASE_URL."
    return "The agent hit an error: " + msg[:300]
