"""Tests for the Streamlit demo surface.

Hermetic. `engine.agent.ask` and `engine.agent.warm_up` are stubbed and the warehouse is
never opened, so nothing here routes, retrieves or prompts a model. What is under test is
what the app owns: the five panels, the sample buttons, the live step label, and the fact
that a failed answer renders as an error rather than a traceback.

The panel tests drive the real script through Streamlit's AppTest, which runs it in this
process, so a rendering call that would raise on stage raises here.
"""

from __future__ import annotations

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from app import streamlit_app as app
from engine import agent, config, nl2sql, rag
from engine.config import REPO_ROOT
from engine.types import AgentAnswer, Citation, DocAnswer, Route, SQLAnswer

SCRIPT = str(REPO_ROOT / "app" / "streamlit_app.py")


def hybrid_answer() -> AgentAnswer:
    """A hybrid answer carrying every panel's input, shaped like a real one."""
    return AgentAnswer(
        answer="Northwind and Acme are both high risk. The playbook prescribes an exec call.",
        route=Route(kind="hybrid", reason="asks for rows and for what the playbook says"),
        sql_answer=SQLAnswer(
            sql="select customer_name, churn_risk_score from marts.mart_customer_health",
            rows=[{"customer_name": "Northwind", "churn_risk_score": 80}],
            columns=["customer_name", "churn_risk_score"],
            explanation="One customer is in the high band.",
            attempts=1,
        ),
        doc_answer=DocAnswer(
            answer="Escalate to an executive call [churn-playbook.md § Interventions].",
            citations=[
                Citation(
                    doc="churn-playbook.md", section="Interventions", chunk_id="c1", score=0.81
                )
            ],
            chunks=["Book an executive call within five business days."],
        ),
        trace=[
            {"step": "route", "detail": "Routed to hybrid.", "ms": 900},
            {
                "step": "retrieve_tables",
                "detail": "Matched 2 catalog table(s).",
                "ms": 120,
                "payload": {
                    "tables": ["mart_customer_health", "dim_date"],
                    "scores": {"mart_customer_health": 0.72, "dim_date": 0.48},
                    "reasons": {
                        "mart_customer_health": "top similarity match",
                        "dim_date": "temporal keyword rule",
                    },
                },
            },
            {
                "step": "retrieve_chunks",
                "detail": "Retrieved 1 chunk(s).",
                "ms": 300,
                "payload": {
                    "docs": ["churn-playbook.md"],
                    "top_score": 0.81,
                    "selected": [
                        {
                            "chunk_id": "c1",
                            "doc": "churn-playbook.md",
                            "heading_path": "Churn playbook > Interventions",
                            "score": 0.81,
                            "vector_score": 0.7,
                            "keyword_score": 0.11,
                        }
                    ],
                },
            },
            {"step": "synthesize", "detail": "Fused both sources.", "ms": 4000},
        ],
        latency_ms=5320,
    )


class FakeConnection:
    """Enough of a DuckDB connection for the sidebar's row counts."""

    def __enter__(self) -> FakeConnection:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def execute(self, sql: str) -> FakeConnection:
        return self

    def fetchone(self) -> tuple[int]:
        return (800,)


def stub_engine(monkeypatch, answer: AgentAnswer) -> None:
    """Point the app at a canned answer and a fake warehouse.

    AppTest execs the script as a fresh module, so patching the imported `app.streamlit_app`
    would patch a different object than the one running. The patches therefore go on the
    engine modules the script imports at exec time, and the caches are cleared so a value
    memoized by an earlier run cannot leak in.
    """
    monkeypatch.setattr(agent, "ask", lambda question: answer)
    monkeypatch.setattr(agent, "warm_up", lambda: None)
    monkeypatch.setattr(config, "get_db", lambda read_only=True: FakeConnection())
    st.cache_resource.clear()
    st.cache_data.clear()


@pytest.fixture
def running_app(monkeypatch):
    """An AppTest over the real script with the engine and the warehouse stubbed out."""
    stub_engine(monkeypatch, hybrid_answer())
    return AppTest.from_file(SCRIPT, default_timeout=30)


def expander_labels(result) -> list[str]:
    return [expander.label for expander in result.get("expander")]


# --- panels -------------------------------------------------------------------


def test_boots_with_no_exception(running_app):
    result = running_app.run()
    assert not result.exception
    assert "InsightLayer" in result.title[0].value


def test_five_panels_render_in_order_for_a_hybrid_answer(running_app):
    result = running_app.run()
    result.chat_input[0].set_value("Which enterprise customers are at high churn risk?").run()

    labels = expander_labels(result)
    assert len(labels) == 5
    heads = [label.split(" ·")[0] for label in labels]
    assert heads == [
        "Route",
        "Generated SQL",
        "Retrieved tables",
        "Retrieved documents",
        "Trace",
    ]


def test_panels_carry_real_content(running_app):
    result = running_app.run()
    result.chat_input[0].set_value("flagship").run()

    assert "mart_customer_health" in result.code[0].value  # the generated SQL
    markdown = " ".join(block.value for block in result.markdown)
    assert "hybrid" in markdown
    assert "Churn playbook > Interventions" in markdown
    captions = " ".join(block.value for block in result.caption)
    assert "churn-playbook.md § Interventions" in captions
    # Retrieved tables, retrieved documents body and the trace are dataframes or
    # containers; the three tabular panels are what the dataframes are.
    assert len(result.dataframe) == 3


def test_sample_button_asks_its_question(running_app):
    result = running_app.run()
    result.button(key="sample-Hybrid: at-risk enterprise (flagship)").click().run()

    assert result.session_state["history"], "the clicked question produced no turn"
    assert result.session_state["history"][0]["question"] == (
        "Which enterprise customers are at high churn risk and what should I do about them?"
    )
    assert len(expander_labels(result)) == 5


def test_history_persists_across_reruns(running_app):
    result = running_app.run()
    result.chat_input[0].set_value("first question").run()
    result.run()  # a plain rerun, as any widget interaction would cause

    assert len(result.session_state["history"]) == 1
    assert result.session_state["history"][0]["question"] == "first question"
    assert expander_labels(result).count("Trace · 4 step(s) · 5320 ms total") == 1


def test_failure_renders_as_an_error_not_a_traceback(monkeypatch):
    failed = AgentAnswer(
        answer="I could not answer that question: no catalog index.",
        route=Route(kind="sql", reason="names a measure"),
        sql_answer=None,
        doc_answer=None,
        trace=[{"step": "error", "detail": "The sql path failed: no catalog index.", "ms": 0}],
        latency_ms=40,
    )
    stub_engine(monkeypatch, failed)
    result = AppTest.from_file(SCRIPT, default_timeout=30).run()
    result.chat_input[0].set_value("anything").run()

    assert not result.exception
    assert any("no catalog index" in block.value for block in result.error)


# --- the live step label ------------------------------------------------------


def test_live_step_is_the_router_before_any_engine_has_recorded_anything():
    nl2sql.TRACE.clear()
    rag.TRACE.clear()
    assert app.live_step() == "Routing the question"


def test_live_step_names_the_latest_engine_event():
    nl2sql.TRACE.clear()
    rag.TRACE.clear()
    nl2sql.TRACE.append({"event": "nl2sql.retrieved"})
    nl2sql.TRACE.append({"event": "nl2sql.candidate"})
    assert app.live_step() == "Validating SQL"
    nl2sql.TRACE.clear()


def test_live_step_shows_both_engines_on_the_hybrid_route():
    nl2sql.TRACE.clear()
    rag.TRACE.clear()
    nl2sql.TRACE.append({"event": "nl2sql.validated"})
    rag.TRACE.append({"event": "rag.retrieved"})
    assert app.live_step() == "Running the query · Reading the retrieved documents"
    nl2sql.TRACE.clear()
    rag.TRACE.clear()


def test_live_step_ignores_events_it_has_no_label_for():
    nl2sql.TRACE.clear()
    rag.TRACE.clear()
    nl2sql.TRACE.append({"event": "nl2sql.answered"})
    assert app.live_step() == "Routing the question"
    nl2sql.TRACE.clear()


# --- small helpers ------------------------------------------------------------


def test_trace_step_returns_the_last_occurrence():
    answer = AgentAnswer(
        answer="",
        route=Route(kind="sql", reason=""),
        sql_answer=None,
        doc_answer=None,
        trace=[
            {"step": "generate_sql", "detail": "first", "ms": 1},
            {"step": "repair", "detail": "retry", "ms": 2},
            {"step": "generate_sql", "detail": "second", "ms": 3},
        ],
        latency_ms=6,
    )
    assert app.trace_step(answer, "generate_sql")["detail"] == "second"
    assert app.trace_step(answer, "execute_sql") is None


def test_every_route_kind_has_a_sample_question():
    kinds = {label.split(":")[0].lower() for label, _ in app.SAMPLE_QUESTIONS}
    assert kinds == {"sql", "docs", "hybrid", "clarify"}
    assert len(app.SAMPLE_QUESTIONS) == 6
