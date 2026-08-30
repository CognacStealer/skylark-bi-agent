"""Streamlit chat interface.

Streamlit is the deliberate choice for a six-hour build: one file, a built-in
chat primitive, and a free public deploy from a GitHub repo, which is what the
brief means by "testable without local setup".
"""

from __future__ import annotations

import os
import traceback

import streamlit as st

from agent.bi_agent import Agent
from agent.brief import generate as generate_brief
from agent.store import Store

st.set_page_config(page_title="Skylark BI Agent", page_icon="📊", layout="centered")

SUGGESTIONS = [
    "How's our pipeline looking for the renewables sector this quarter?",
    "What's our order book, and how much of it have we billed?",
    "Which sectors have pipeline but no execution history?",
    "Where is revenue stuck right now?",
]


@st.cache_resource
def get_store():
    return Store(ttl_seconds=int(os.environ.get("CACHE_TTL_SECONDS", "300")))


@st.cache_resource
def get_agent():
    return Agent(get_store())


def sidebar(store):
    with st.sidebar:
        st.subheader("Data source")
        try:
            snap = store.get()
            st.caption(store.status())
            if not snap.source.startswith("monday"):
                st.info("Not connected to monday.com — reading " + snap.source
                        + ". Set `MONDAY_API_TOKEN` and the two board IDs to "
                          "query the live boards.", icon="💤")
            if snap.warning:
                st.warning(snap.warning, icon="⚠️")
            if snap.clock.is_stale:
                st.warning(snap.clock.staleness_note, icon="🕓")

            st.metric("Deals", len(snap.deals))
            st.metric("Work orders", len(snap.work_orders))

            if st.button("Refresh from monday.com", use_container_width=True):
                store.get(force=True)
                st.rerun()

            with st.expander("Data quality report"):
                st.code(snap.report.to_prompt_block(6000), language="text")
        except Exception as e:
            st.error("Could not load data: " + str(e))


def main():
    store = get_store()
    st.title("Skylark BI Agent")
    st.caption("Ask about pipeline, revenue, sectors, or delivery. "
               "Answers come from live monday.com data.")
    sidebar(store)

    if "messages" not in st.session_state:
        st.session_state.messages = []   # display log
        st.session_state.history = []    # API history

    if not os.environ.get("LLM_API_KEY"):
        st.error("`LLM_API_KEY` is not set — the agent cannot answer questions. "
                 "Get a free key at console.groq.com. The Leadership Brief below "
                 "still works, since it is computed entirely in SQL.")

    tab_chat, tab_brief = st.tabs(["Chat", "Leadership brief"])

    with tab_brief:
        st.caption("A board-ready weekly summary. Every number is computed in SQL, "
                   "so it is identical between runs on the same data.")
        if st.button("Generate brief", type="primary"):
            with st.spinner("Building..."):
                try:
                    md = generate_brief(store.get())
                    st.session_state.brief = md
                except Exception as e:
                    st.error("Could not build the brief: " + str(e))
                    st.code(traceback.format_exc(), language="text")
        if st.session_state.get("brief"):
            st.markdown(st.session_state.brief)
            st.download_button("Download as Markdown", st.session_state.brief,
                               file_name="leadership_brief.md", mime="text/markdown")

    with tab_chat:
        if not st.session_state.messages:
            st.caption("Try one of these:")
            cols = st.columns(2)
            for i, s in enumerate(SUGGESTIONS):
                if cols[i % 2].button(s, key="sug" + str(i), use_container_width=True):
                    st.session_state.pending = s
                    st.rerun()

        for m in st.session_state.messages:
            with st.chat_message(m["role"]):
                st.markdown(m["content"])
                for q in m.get("queries", []):
                    with st.expander(("⚠️ " if q["error"] else "") + q["purpose"]):
                        st.code(q["sql"], language="sql")
                        st.code(q["result"], language="text")

        prompt = st.chat_input("Ask a question") or st.session_state.pop("pending", None)
        if prompt:
            st.session_state.messages.append({"role": "user", "content": prompt})
            with st.chat_message("user"):
                st.markdown(prompt)

            with st.chat_message("assistant"):
                status = st.status("Working...", expanded=True)

                def on_event(kind, payload):
                    if kind == "query":
                        status.write("**" + payload["purpose"] + "**")
                        status.code(payload["sql"], language="sql")

                try:
                    out = get_agent().ask(prompt, st.session_state.history, on_event)
                except Exception as e:
                    status.update(label="Failed", state="error")
                    st.error("Something went wrong: " + str(e))
                    st.code(traceback.format_exc(), language="text")
                    st.session_state.messages.pop()
                    return

                status.update(label=str(len(out["queries"])) + " queries run",
                              state="complete", expanded=False)
                st.markdown(out["text"])
                st.session_state.messages.append(
                    {"role": "assistant", "content": out["text"],
                     "queries": out["queries"]})
                # Keep the API history short: the schema and quality report are
                # re-sent in the system prompt each turn anyway.
                st.session_state.history = ([{"role": "user", "content": prompt},
                                             {"role": "assistant", "content": out["text"]}]
                                            + st.session_state.history)[:8]


if __name__ == "__main__":
    main()
