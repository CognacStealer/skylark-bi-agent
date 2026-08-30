"""Graph routing tests, driven by a scripted stub model.

These run with no API key and no network: the point is to prove the state
machine routes correctly -- particularly that the verify node catches an answer
whose SQL does not match the question, which is the failure the graph exists to
address.
"""

from datetime import date

import pytest
from langchain_core.messages import AIMessage

from agent import db
from agent.graph import Agent

DEALS = [
    {"deal_name": "Willow", "status": "Open", "sector": "Mining", "stage_group": "Mid funnel",
     "deal_value_inr": 100.0, "is_open": True, "created_date": date(2025, 5, 1)},
    {"deal_name": "Cobalt", "status": "Dead", "sector": "Mining", "stage_group": "Lost",
     "deal_value_inr": 900.0, "is_open": False, "created_date": date(2025, 6, 1)},
]
WOS = [{"wo_id": "W1", "sector": "Mining", "order_value_inr": 50.0,
        "po_date": date(2025, 12, 1)}]


class StubStore:
    """Minimal stand-in for Store, backed by a real SQLite build."""

    def __init__(self):
        from agent.dates import build_clock
        from agent.quality import QualityReport

        class Snap:
            pass

        self._s = Snap()
        self._s.con = db.build(DEALS, WOS)
        self._s.clock = build_clock(DEALS, WOS)
        self._s.report = QualityReport()
        self._s.report.table("deals")["rows_out"] = len(DEALS)
        self._s.source = "test"
        self._s.warning = ""
        self._s.schema_text = lambda: db.describe(self._s.con)
        self._s.query = lambda sql, max_rows=200: db.run(self._s.con, sql, max_rows=max_rows)

    def get(self, force=False):
        return self._s


class StubModel:
    """Replays a scripted list of AIMessages and records what it was asked."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def bind_tools(self, _tools):
        return self

    def invoke(self, messages):
        self.calls.append(messages)
        return self.script.pop(0) if self.script else AIMessage(content="done")


def tool_call(sql, purpose="check", call_id="c1"):
    return AIMessage(content="", tool_calls=[
        {"name": "run_sql", "args": {"sql": sql, "purpose": purpose}, "id": call_id}])


@pytest.fixture
def store():
    return StubStore()


def test_query_then_answer(store):
    model = StubModel([
        tool_call("SELECT COUNT(*) FROM deals WHERE is_open = 1"),
        AIMessage(content="1 open deal."),
        AIMessage(content="PASS"),
    ])
    out = Agent(store, model=model).ask("How many open deals?", thread_id="t1")
    assert out["error"] is None
    assert out["text"] == "1 open deal."
    assert len(out["queries"]) == 1 and not out["queries"][0]["error"]
    assert out["queries"][0]["result"].splitlines()[2] == "1"


def test_answer_without_querying_skips_verification(store):
    """No query ran, so there is nothing to verify -- the graph must not spend a
    second model call proving that."""
    model = StubModel([AIMessage(content="I need more detail — which sector?")])
    out = Agent(store, model=model).ask("How are we doing?", thread_id="t2")
    assert "which sector" in out["text"]
    assert out["queries"] == []
    assert len(model.calls) == 1


def test_verify_catches_mismatch_and_forces_a_correction(store):
    """The failure the graph exists for: valid SQL, wrong question."""
    model = StubModel([
        tool_call("SELECT COUNT(*) FROM deals"),            # all deals, not open ones
        AIMessage(content="You have 2 deals."),
        AIMessage(content="The query counts all deals but the question asked about "
                          "open deals; add WHERE is_open = 1."),
        tool_call("SELECT COUNT(*) FROM deals WHERE is_open = 1", call_id="c2"),
        AIMessage(content="1 open deal."),
    ])
    out = Agent(store, model=model).ask("How many open deals?", thread_id="t3")
    assert out["text"] == "1 open deal."
    assert len(out["queries"]) == 2      # the wrong one and the corrected one
    assert "is_open" in out["queries"][1]["sql"]


def test_verification_runs_at_most_once(store):
    """A second verify pass would let two models argue indefinitely."""
    model = StubModel([
        tool_call("SELECT COUNT(*) FROM deals"),
        AIMessage(content="2 deals."),
        AIMessage(content="Still wrong, filter differently."),
        tool_call("SELECT COUNT(*) FROM deals WHERE is_open = 1", call_id="c2"),
        AIMessage(content="1 open deal."),
        AIMessage(content="Still wrong again."),
    ])
    out = Agent(store, model=model).ask("How many open deals?", thread_id="t4")
    assert out["text"] == "1 open deal."


def test_unsafe_sql_is_returned_to_the_model_not_raised(store):
    model = StubModel([
        tool_call("DROP TABLE deals"),
        AIMessage(content="I cannot modify the data."),
        AIMessage(content="PASS"),
    ])
    out = Agent(store, model=model).ask("Delete everything", thread_id="t5")
    assert out["error"] is None
    assert out["queries"][0]["error"]
    assert "only SELECT" in out["queries"][0]["result"]


def test_conversation_memory_is_kept_per_thread(store):
    model = StubModel([AIMessage(content="first"), AIMessage(content="second")])
    agent = Agent(store, model=model)
    agent.ask("question one", thread_id="mem")
    agent.ask("question two", thread_id="mem")
    # The second turn must see the first exchange, and the system prompt must be
    # sent once rather than re-prepended on every turn.
    second_turn = model.calls[-1]
    contents = [getattr(m, "content", "") for m in second_turn]
    assert any("question one" in c for c in contents)
    assert sum(1 for m in second_turn if m.type == "system") == 1
