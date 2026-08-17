"""The demo surface: a chat window with the agent's internals hanging off every answer.

The point of this page is not the chat. It is the five panels under each answer, which
show which route was chosen and why, what SQL was written, which catalog tables and which
document chunks were retrieved with what scores, and where the seconds went. A reviewer
who does not trust the answer can open the panels and audit it.

Everything here reads from `AgentAnswer` - `engine.agent.ask` is the only engine call this
module makes, so the UI cannot drift from what the CLI and the eval harness do.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any

import streamlit as st

from engine import agent, llm, nl2sql, rag
from engine.config import REPO_ROOT, get_db, get_settings
from engine.types import AgentAnswer, Route

# Six questions that are known to work, one per route kind plus the flagship hybrid.
# Clicking is the safe move on stage: it cannot typo, and it cannot wander into a question
# nobody has run before. Every one of these appears in evals/golden.yml.
SAMPLE_QUESTIONS: list[tuple[str, str]] = [
    ("SQL: churn risk band", "How many customers are in the high churn risk band?"),
    ("SQL: tickets by priority", "How many support tickets were opened at each priority level?"),
    ("Docs: discount approval", "What approval is needed for a 40 percent discount?"),
    ("Docs: enterprise uptime", "What uptime do we commit to for enterprise customers?"),
    (
        "Hybrid: at-risk enterprise (flagship)",
        "Which enterprise customers are at high churn risk and what should I do about them?",
    ),
    ("Clarify: too vague", "How are we doing?"),
]

# Marts worth a row count in the sidebar: the one the flagship question reads, the SCD-2
# dimension, and the two largest facts.
STAT_TABLES = ("mart_customer_health", "dim_customer", "fct_invoice", "fct_usage_daily")

# Engine trace events -> what to call the step while it is still running.
LIVE_STEPS = {
    "nl2sql.retrieved": "Retrieving catalog tables",
    "nl2sql.prompt": "Writing SQL",
    "nl2sql.candidate": "Validating SQL",
    "nl2sql.validated": "Running the query",
    "nl2sql.executed": "Explaining the result",
    "nl2sql.repair": "Repairing the SQL after an error",
    "nl2sql.explained": "Explaining the result",
    "rag.retrieved": "Reading the retrieved documents",
    "rag.answered": "Writing the cited answer",
}

ROUTE_HELP = {
    "sql": "Answered from the warehouse.",
    "docs": "Answered from the policy corpus.",
    "hybrid": "Both engines ran concurrently and the answers were fused.",
    "clarify": "Too ambiguous to answer as asked.",
}

RUN_RESULTS = REPO_ROOT / "warehouse" / "target" / "run_results.json"
LINEAGE_DOC = REPO_ROOT / "docs" / "lineage.md"
POLL_SECONDS = 0.3


# --- cached setup -------------------------------------------------------------


@st.cache_resource
def warm_up() -> dict[str, str]:
    """Load the catalog and open the vector indexes once per process."""
    agent.warm_up()
    settings = get_settings()
    return {
        "provider": settings.llm_provider,
        "chat_model": llm.chat_model(),
        "embed_model": llm.embed_model(),
    }


@st.cache_data(ttl=300)
def warehouse_stats() -> tuple[dict[str, int], str]:
    """Row counts for the key marts, plus when dbt last built them.

    Both halves degrade rather than raise: a page that will not render because the
    sidebar could not count rows is a worse demo than a sidebar saying so.
    """
    counts: dict[str, int] = {}
    try:
        with get_db() as connection:
            for table in STAT_TABLES:
                row = connection.execute(f"select count(*) from marts.{table}").fetchone()
                counts[table] = int(row[0]) if row else 0
    except Exception as exc:  # noqa: BLE001 - reported in the sidebar, never raised
        counts = {}
        st.session_state["stats_error"] = str(exc)

    built = "unknown"
    try:
        metadata = json.loads(RUN_RESULTS.read_text()).get("metadata", {})
        built = str(metadata.get("generated_at", "unknown")).replace("T", " ")[:19] + " UTC"
    except Exception:  # noqa: BLE001 - a warehouse can exist without a dbt artifact
        pass
    return counts, built


# --- running a question -------------------------------------------------------


def live_step() -> str:
    """Name the step the engines are on right now, read from their trace buffers.

    `ask` is a blocking call, so the only in-flight signal available is what the engines
    have already appended. On the hybrid route both buffers fill at once and both names
    are shown, which is the honest picture: the two engines really are running together.
    """
    names = [
        LIVE_STEPS[str(buffer[-1].get("event"))]
        for buffer in (nl2sql.TRACE, rag.TRACE)
        if buffer and str(buffer[-1].get("event")) in LIVE_STEPS
    ]
    return " · ".join(dict.fromkeys(names)) if names else "Routing the question"


def run_question(question: str) -> AgentAnswer:
    """Answer a question on a worker thread, updating a status line as steps complete."""
    result: dict[str, AgentAnswer] = {}

    def work() -> None:
        result["answer"] = agent.ask(question)

    started = time.perf_counter()
    thread = threading.Thread(target=work, daemon=True)
    with st.status("Routing the question", expanded=False) as status:
        thread.start()
        while thread.is_alive():
            status.update(label=f"{live_step()} ({int(time.perf_counter() - started)}s)")
            time.sleep(POLL_SECONDS)
        thread.join()
        status.update(label=f"Answered in {int(time.perf_counter() - started)}s", state="complete")

    # `ask` is contracted never to raise, so a missing result means the thread itself died.
    return result.get("answer") or AgentAnswer(
        answer="The question could not be run. Check the server log.",
        route=Route(kind="error", reason="the worker thread ended without an answer"),
        sql_answer=None,
        doc_answer=None,
        trace=[],
        latency_ms=int((time.perf_counter() - started) * 1000),
    )


# --- rendering ----------------------------------------------------------------


def trace_step(answer: AgentAnswer, name: str) -> dict[str, Any] | None:
    """The last trace step with this name, or None if it never ran."""
    matches = [step for step in answer.trace if step.get("step") == name]
    return matches[-1] if matches else None


def render_route(answer: AgentAnswer) -> None:
    kind = answer.route.kind
    with st.expander(f"Route · {kind} · {answer.latency_ms / 1000:.1f}s", expanded=False):
        st.markdown(f"**Kind:** `{kind}` — {ROUTE_HELP.get(kind, '')}")
        st.markdown(f"**Reason:** {answer.route.reason}")
        step = trace_step(answer, "route")
        if step:
            st.caption(f"Routing decision took {step.get('ms', 0)} ms.")


def render_sql(answer: AgentAnswer) -> None:
    sql_answer = answer.sql_answer
    if sql_answer is None:
        return
    rows = len(sql_answer.rows)
    with st.expander(f"Generated SQL · {rows} row(s) · {sql_answer.attempts} attempt(s)"):
        if sql_answer.sql:
            st.code(sql_answer.sql, language="sql")
        else:
            st.info("No SQL survived validation for this question.")
        if sql_answer.error:
            st.error(sql_answer.error)
        if sql_answer.rows:
            st.dataframe(sql_answer.rows, width="stretch")


def render_tables(answer: AgentAnswer) -> None:
    step = trace_step(answer, "retrieve_tables")
    if step is None:
        return
    payload = step.get("payload") or {}
    tables = list(payload.get("tables") or [])
    scores = payload.get("scores") or {}
    reasons = payload.get("reasons") or {}
    with st.expander(f"Retrieved tables · {len(tables)}"):
        if not tables:
            st.info("No catalog table matched this question.")
            return
        st.dataframe(
            [
                {
                    "table": name,
                    "score": round(float(scores.get(name, 0.0)), 3),
                    "why": reasons.get(name, "selected by retrieval"),
                }
                for name in tables
            ],
            width="stretch",
            hide_index=True,
        )


def render_documents(answer: AgentAnswer) -> None:
    step = trace_step(answer, "retrieve_chunks")
    if step is None:
        return
    selected = list((step.get("payload") or {}).get("selected") or [])
    # The retrieval trace and DocAnswer.chunks are the same chunks in the same order, so
    # the metadata and the body text pair up by position.
    bodies = answer.doc_answer.chunks if answer.doc_answer else []
    with st.expander(f"Retrieved documents · {len(selected)} chunk(s)"):
        if not selected:
            st.info("No document chunk matched this question.")
            return
        for index, chunk in enumerate(selected):
            st.markdown(
                f"**{chunk.get('doc', '?')}** › {chunk.get('heading_path', '?')}  \n"
                f"score {chunk.get('score', 0)} "
                f"(vector {chunk.get('vector_score', 0)}, keyword {chunk.get('keyword_score', 0)})"
            )
            if index < len(bodies):
                # Nested expanders are not a thing in Streamlit, so the body goes in a
                # bordered container instead of a second fold.
                with st.container(border=True, height=220):
                    st.markdown(bodies[index])
        if answer.doc_answer and answer.doc_answer.citations:
            cited = ", ".join(
                f"{citation.doc} § {citation.section}" for citation in answer.doc_answer.citations
            )
            st.caption(f"Cited in the answer: {cited}")


def render_trace(answer: AgentAnswer) -> None:
    with st.expander(f"Trace · {len(answer.trace)} step(s) · {answer.latency_ms} ms total"):
        if not answer.trace:
            st.info("No steps were recorded.")
            return
        st.dataframe(
            [
                {
                    "step": step.get("step", ""),
                    "ms": step.get("ms", 0),
                    "detail": step.get("detail", ""),
                }
                for step in answer.trace
            ],
            width="stretch",
            hide_index=True,
        )


def render_answer(answer: AgentAnswer) -> None:
    """The answer text, any failure, then the five panels in a fixed order."""
    failure = trace_step(answer, "error")
    if failure:
        st.error(failure.get("detail", "The question failed."))
    else:
        st.markdown(answer.answer)

    render_route(answer)
    render_sql(answer)
    render_tables(answer)
    render_documents(answer)
    render_trace(answer)


def render_sidebar(models: dict[str, str]) -> str | None:
    """Draw the sidebar. Returns the sample question clicked, if any."""
    clicked: str | None = None
    with st.sidebar:
        st.subheader("Provider")
        st.markdown(
            f"**{models['provider']}**  \nchat `{models['chat_model']}`  \n"
            f"embed `{models['embed_model']}`"
        )

        st.subheader("Warehouse")
        counts, built = warehouse_stats()
        if counts:
            for table, count in counts.items():
                st.markdown(f"`{table}` — {count:,} rows")
        else:
            st.warning(f"Could not read the warehouse: {st.session_state.get('stats_error', '')}")
        st.caption(f"Last dbt build: {built}")

        st.subheader("Sample questions")
        for label, question in SAMPLE_QUESTIONS:
            if st.button(label, key=f"sample-{label}", width="stretch"):
                clicked = question

        st.subheader("Lineage")
        if LINEAGE_DOC.exists():
            st.markdown(f"dbt DAG: `{LINEAGE_DOC.relative_to(REPO_ROOT)}`")
        st.caption("Run `make docs` to regenerate the dbt docs site and the lineage diagrams.")

        if st.button("Clear chat", width="stretch"):
            st.session_state["history"] = []
    return clicked


def main() -> None:
    st.set_page_config(page_title="InsightLayer", page_icon=":bar_chart:", layout="wide")
    st.title("InsightLayer")
    st.caption(
        "Ask about the warehouse or the policy corpus. Every answer carries its route, "
        "its SQL, what was retrieved, and where the time went."
    )

    models = warm_up()
    st.session_state.setdefault("history", [])
    clicked = render_sidebar(models)

    for turn in st.session_state["history"]:
        with st.chat_message("user"):
            st.markdown(turn["question"])
        with st.chat_message("assistant"):
            render_answer(turn["answer"])

    question = st.chat_input("Ask a question") or clicked
    if not question:
        return

    with st.chat_message("user"):
        st.markdown(question)
    with st.chat_message("assistant"):
        answer = run_question(question)
        render_answer(answer)
    st.session_state["history"].append({"question": question, "answer": answer})


if __name__ == "__main__":
    main()
