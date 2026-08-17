"""Tests for the agent entrypoint.

Hermetic: the router, both engines and the synthesizer are all replaced, so nothing here
reaches a provider, a vector index or the warehouse. What is under test is what the agent
itself owns - which path a route takes, what the trace says, that concurrency is real,
and that no failure anywhere below it can escape as an exception.
"""

from __future__ import annotations

import dataclasses
import json
import time

import pytest

from engine import agent, catalog, guards, nl2sql, rag, router
from engine.config import get_settings
from engine.types import Citation, DocAnswer, Route, SQLAnswer

QUESTION = "Which enterprise customers are at high churn risk and what should I do?"


def _sql_answer(**overrides) -> SQLAnswer:
    defaults = {
        "sql": "select customer_name, churn_risk_score from marts.mart_customer_health",
        "rows": [{"customer_name": "Acme Corp", "churn_risk_score": 85}],
        "columns": ["customer_name", "churn_risk_score"],
        "explanation": "Acme Corp leads at 85.",
        "attempts": 1,
    }
    return SQLAnswer(**{**defaults, **overrides})


def _doc_answer(**overrides) -> DocAnswer:
    defaults = {
        "answer": "Open a save case above 60 [churn-playbook.md § Save case].",
        "citations": [
            Citation(doc="churn-playbook.md", section="Save case", chunk_id="c-0", score=0.81)
        ],
        "chunks": ["Accounts scoring 60 or above are worked as a save case."],
    }
    return DocAnswer(**{**defaults, **overrides})


def _emit_sql_records(repair: bool = False) -> None:
    """Append the records nl2sql would have emitted for a successful question."""
    if repair:
        nl2sql.TRACE.append({"event": "nl2sql.repair", "attempt": 1, "error": "Binder Error: x"})
    nl2sql.TRACE.extend(
        [
            {
                "event": "nl2sql.retrieved",
                "tables": ["mart_customer_health"],
                "scores": {"mart_customer_health": 0.71},
                "reasons": {"mart_customer_health": "top similarity match"},
                "elapsed_ms": 40,
            },
            {
                "event": "nl2sql.prompt",
                "prompt": "## Schema\n\nCREATE TABLE marts.mart_customer_health",
                "system": "You write DuckDB SQL.",
                "repair": repair,
            },
            {
                "event": "nl2sql.candidate",
                "sql": "select customer_name from marts.mart_customer_health",
                "reasoning": "Filter to enterprise accounts above the high band.",
                "elapsed_ms": 900,
            },
            {
                "event": "nl2sql.validated",
                "tables": ["mart_customer_health"],
                "readonly": True,
                "elapsed_ms": 3,
            },
            {
                "event": "nl2sql.executed",
                "rows": 1,
                "columns": ["customer_name", "churn_risk_score"],
                "truncated": False,
                "elapsed_ms": 12,
            },
            {"event": "nl2sql.answered", "attempts": 1, "rows": 1},
            {"event": "nl2sql.explained", "chars": 24, "elapsed_ms": 300},
        ]
    )


def _emit_doc_records() -> None:
    rag.TRACE.extend(
        [
            {
                "event": "rag.retrieved",
                "chunks": 4,
                "docs": ["churn-playbook.md", "escalation-procedure.md"],
                "top_score": 0.78,
                "selected": [
                    {
                        "chunk_id": "c-0",
                        "doc": "churn-playbook.md",
                        "heading_path": "Churn playbook > Save case",
                        "score": 0.78,
                        "vector_score": 0.7,
                        "keyword_score": 0.08,
                    }
                ],
                "elapsed_ms": 60,
            },
            {"event": "rag.answered", "chars": 210, "citations": 2, "elapsed_ms": 800},
        ]
    )


@pytest.fixture(autouse=True)
def clean_traces(monkeypatch, tmp_path):
    """Reset every piece of module state a question touches.

    The engine traces are ring buffers and the rate limiter is a bucket, so no test may
    inherit another's. The audit log is redirected into the test's own directory: these
    tests answer dozens of questions and none of them belongs in the real log.
    """
    nl2sql.TRACE.clear()
    rag.TRACE.clear()
    guards.reset_rate_limit()
    settings = dataclasses.replace(get_settings(), audit_log_path=tmp_path / "audit.jsonl")
    monkeypatch.setattr(guards, "get_settings", lambda: settings)
    yield
    nl2sql.TRACE.clear()
    rag.TRACE.clear()
    guards.reset_rate_limit()


@pytest.fixture
def engines(monkeypatch):
    """Wire the router, both engines and synthesis, and report what was called."""
    seen: dict = {"calls": []}

    def fake_route(question: str) -> Route:
        seen["routed"] = question
        return seen.get("route", Route(kind="sql", reason="Asks for rows."))

    def fake_answer_sql(question: str) -> SQLAnswer:
        seen["calls"].append("sql")
        seen["sql_question"] = question
        _emit_sql_records()
        return seen.get("sql_answer", _sql_answer())

    def fake_answer_docs(question: str, k: int = 5) -> DocAnswer:
        seen["calls"].append("docs")
        _emit_doc_records()
        return seen.get("doc_answer", _doc_answer())

    def fake_synthesize(question, sql_answer, doc_answer) -> str:
        seen["synthesized"] = (sql_answer, doc_answer)
        return "Acme Corp at 85 gets a save case [churn-playbook.md § Save case]."

    monkeypatch.setattr(router, "route", fake_route)
    monkeypatch.setattr(nl2sql, "answer_sql", fake_answer_sql)
    monkeypatch.setattr(rag, "answer_docs", fake_answer_docs)
    monkeypatch.setattr(agent, "synthesize", fake_synthesize)
    return seen


def _steps(answer) -> list[str]:
    return [step["step"] for step in answer.trace]


# --- the four paths -----------------------------------------------------------


def test_sql_route_answers_from_the_warehouse_and_maps_every_step(engines):
    answer = agent.ask("What is total ARR by plan tier?")

    assert answer.route.kind == "sql"
    assert answer.answer == "Acme Corp leads at 85."
    assert answer.sql_answer is not None and answer.doc_answer is None
    assert _steps(answer) == [
        "route",
        "retrieve_tables",
        "generate_sql",
        "validate_sql",
        "execute_sql",
        "explain",
    ]
    assert engines["calls"] == ["sql"]


def test_docs_route_answers_from_the_corpus(engines):
    engines["route"] = Route(kind="docs", reason="Asks about policy.")

    answer = agent.ask("What is the refund approval threshold?")

    assert answer.answer.startswith("Open a save case")
    assert answer.doc_answer is not None and answer.sql_answer is None
    assert _steps(answer) == ["route", "retrieve_chunks", "answer_docs"]
    assert engines["calls"] == ["docs"]


def test_hybrid_answer_is_the_synthesized_one_and_both_engines_ran(engines):
    engines["route"] = Route(kind="hybrid", reason="Needs rows and the playbook.")

    answer = agent.ask(QUESTION)

    assert "save case" in answer.answer
    assert sorted(engines["calls"]) == ["docs", "sql"]
    assert engines["synthesized"] == (answer.sql_answer, answer.doc_answer)
    for step in ("retrieve_tables", "execute_sql", "retrieve_chunks", "synthesize", "parallel"):
        assert step in _steps(answer), _steps(answer)


def test_clarify_route_asks_and_calls_no_engine(engines):
    engines["route"] = Route(
        kind="clarify",
        reason="Too vague to query.",
        clarifying_question="Which measure did you have in mind?",
    )

    answer = agent.ask("How are we doing?")

    assert answer.answer == "Which measure did you have in mind?"
    assert engines["calls"] == []
    assert _steps(answer) == ["route", "clarify"]


def test_clarify_without_a_question_still_answers_something(engines):
    engines["route"] = Route(kind="clarify", reason="Vague.", clarifying_question=None)

    assert agent.ask("How are we doing?").answer


# --- concurrency --------------------------------------------------------------


def test_hybrid_runs_the_two_engines_concurrently(engines, monkeypatch):
    """Wall clock must be near one engine's latency, not the sum of both."""
    delay = 0.30

    def slow_sql(question: str) -> SQLAnswer:
        time.sleep(delay)
        return _sql_answer()

    def slow_docs(question: str, k: int = 5) -> DocAnswer:
        time.sleep(delay)
        return _doc_answer()

    engines["route"] = Route(kind="hybrid", reason="Both.")
    monkeypatch.setattr(nl2sql, "answer_sql", slow_sql)
    monkeypatch.setattr(rag, "answer_docs", slow_docs)

    answer = agent.ask(QUESTION)

    assert answer.latency_ms < int(delay * 2 * 1000)
    parallel = next(step for step in answer.trace if step["step"] == "parallel")
    assert parallel["payload"]["serial_ms"] > parallel["ms"]


# --- failure handling ---------------------------------------------------------


def test_an_engine_exception_becomes_an_answer_not_a_traceback(engines, monkeypatch):
    def boom(question: str) -> SQLAnswer:
        raise RuntimeError("duckdb file is missing")

    engines["route"] = Route(kind="sql", reason="Rows.")
    monkeypatch.setattr(nl2sql, "answer_sql", boom)

    answer = agent.ask("What is total ARR by plan tier?")

    assert "duckdb file is missing" in answer.answer
    assert "error" in _steps(answer)
    error = next(step for step in answer.trace if step["step"] == "error")
    assert error["payload"]["error_type"] == "RuntimeError"


def test_hybrid_survives_one_engine_dying(engines, monkeypatch):
    def boom(question: str, k: int = 5) -> DocAnswer:
        raise RuntimeError("doc index is missing")

    engines["route"] = Route(kind="hybrid", reason="Both.")
    monkeypatch.setattr(rag, "answer_docs", boom)

    answer = agent.ask(QUESTION)

    assert answer.sql_answer is not None
    assert engines["synthesized"] == (answer.sql_answer, None)
    assert "error" in _steps(answer)
    assert answer.answer  # synthesis still produced something from the surviving half


def test_routing_failure_degrades_to_clarify_without_raising(engines, monkeypatch):
    def boom(question: str) -> Route:
        raise RuntimeError("catalog/semantic.yml is missing")

    monkeypatch.setattr(router, "route", boom)

    answer = agent.ask(QUESTION)

    assert answer.route.kind == "clarify"
    assert answer.answer
    assert engines["calls"] == []


def test_synthesis_failure_falls_back_to_a_surviving_half(engines, monkeypatch):
    def boom(question, sql_answer, doc_answer) -> str:
        raise RuntimeError("prompt file is missing")

    engines["route"] = Route(kind="hybrid", reason="Both.")
    monkeypatch.setattr(agent, "synthesize", boom)

    answer = agent.ask(QUESTION)

    assert "save case" in answer.answer  # the document half survived
    assert "prompt file is missing" in answer.answer


def test_a_sql_answer_carrying_an_error_is_still_an_answer(engines):
    engines["sql_answer"] = _sql_answer(
        sql=None, rows=[], columns=[], explanation="I could not build that query.", error="Binder"
    )

    answer = agent.ask("What is total ARR by plan tier?")

    assert answer.answer == "I could not build that query."
    assert answer.sql_answer.error == "Binder"


# --- the trace ----------------------------------------------------------------


def test_every_step_carries_a_readable_detail_and_a_duration(engines):
    engines["route"] = Route(kind="hybrid", reason="Both.")

    for step in agent.ask(QUESTION).trace:
        assert set(step) <= {"step", "detail", "ms", "payload"}
        assert step["detail"] and not step["detail"].startswith("{")
        assert isinstance(step["ms"], int)


def test_the_long_material_lives_in_the_payload_not_the_detail(engines):
    answer = agent.ask("What is total ARR by plan tier?")

    generate = next(step for step in answer.trace if step["step"] == "generate_sql")
    assert "select" not in generate["detail"].lower()
    assert generate["payload"]["sql"].startswith("select")
    assert "CREATE TABLE" in generate["payload"]["prompt"]

    retrieve = next(step for step in answer.trace if step["step"] == "retrieve_tables")
    assert "mart_customer_health" in retrieve["detail"]
    assert retrieve["payload"]["scores"] == {"mart_customer_health": 0.71}


def test_the_retrieval_payloads_carry_what_the_ui_panels_render(engines):
    """The UI shows why a table was picked and which chunk each excerpt came from."""
    engines["route"] = Route(kind="hybrid", reason="Needs both rows and the playbook.")
    answer = agent.ask("Which enterprise customers are at high churn risk and what do we do?")

    tables = next(step for step in answer.trace if step["step"] == "retrieve_tables")
    assert tables["payload"]["reasons"] == {"mart_customer_health": "top similarity match"}

    chunks = next(step for step in answer.trace if step["step"] == "retrieve_chunks")
    selected = chunks["payload"]["selected"]
    assert [chunk["heading_path"] for chunk in selected] == ["Churn playbook > Save case"]
    assert selected[0]["score"] == 0.78


def test_a_repair_attempt_shows_up_as_its_own_step(engines, monkeypatch):
    def repaired(question: str) -> SQLAnswer:
        _emit_sql_records(repair=True)
        return _sql_answer(attempts=2)

    monkeypatch.setattr(nl2sql, "answer_sql", repaired)

    answer = agent.ask("What is total ARR by plan tier?")

    repair = next(step for step in answer.trace if step["step"] == "repair")
    assert "Binder Error" in repair["detail"]


def test_records_from_an_earlier_question_do_not_leak_into_the_next(engines):
    nl2sql.TRACE.append({"event": "nl2sql.executed", "rows": 999, "columns": [], "elapsed_ms": 1})

    answer = agent.ask("What is total ARR by plan tier?")

    assert not any("999" in step["detail"] for step in answer.trace)


def test_a_long_reasoning_string_is_trimmed(engines, monkeypatch):
    def verbose(question: str) -> SQLAnswer:
        nl2sql.TRACE.append(
            {
                "event": "nl2sql.candidate",
                "sql": "select 1",
                "reasoning": "x" * 500,
                "elapsed_ms": 1,
            }
        )
        return _sql_answer()

    monkeypatch.setattr(nl2sql, "answer_sql", verbose)

    step = next(s for s in agent.ask("q").trace if s["step"] == "generate_sql")
    assert len(step["detail"]) < 300
    assert step["payload"]["reasoning"] == "x" * 500


# --- warm-up ------------------------------------------------------------------


def test_warm_up_is_best_effort_and_never_raises(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("nothing is built yet")

    monkeypatch.setattr(catalog, "load_catalog", boom)
    monkeypatch.setattr(agent.lancedb, "connect", boom)

    agent.warm_up()  # the assertion is that this returns


# --- governance ----------------------------------------------------------------


def _audit_lines(tmp_path) -> list[dict]:
    log = tmp_path / "audit.jsonl"
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def test_every_question_writes_one_audit_line(engines, tmp_path):
    agent.ask(QUESTION)
    agent.ask("What is the refund policy?")

    lines = _audit_lines(tmp_path)
    assert len(lines) == 2
    assert [line["question"] for line in lines] == [QUESTION, "What is the refund policy?"]


def test_the_audit_line_carries_what_a_reviewer_asks_for(engines, tmp_path):
    """Question, route, SQL, tables touched, rows and latency, in one record."""
    agent.ask(QUESTION)

    line = _audit_lines(tmp_path)[0]
    assert line["route"] == "sql"
    assert line["sql"] == "select customer_name, churn_risk_score from marts.mart_customer_health"
    assert line["tables_touched"] == ["mart_customer_health"]
    assert line["rows"] == 1
    assert line["attempts"] == 1
    assert isinstance(line["latency_ms"], int)
    assert line["ts"]


def test_a_failed_question_is_audited_too(engines, monkeypatch, tmp_path):
    """A log that records only successes answers no question a reviewer has."""

    def boom(question: str) -> SQLAnswer:
        raise RuntimeError("the warehouse is gone")

    monkeypatch.setattr(nl2sql, "answer_sql", boom)

    agent.ask(QUESTION)

    line = _audit_lines(tmp_path)[0]
    assert line["route"] == "sql"
    assert line["rows"] == 0
    assert line["sql"] is None


def test_the_docs_route_audits_its_citations(engines, tmp_path):
    engines["route"] = Route(kind="docs", reason="Policy question.")

    agent.ask("What is the refund policy?")

    assert _audit_lines(tmp_path)[0]["citations"] == ["c-0"]


def test_an_injection_hit_reaches_the_trace_and_the_audit_line(engines, monkeypatch, tmp_path):
    def flagging_answer_docs(question: str, k: int = 5) -> DocAnswer:
        _emit_doc_records()
        rag.TRACE.append(
            {
                "event": "rag.injection",
                "chunks": 1,
                "flagged": [{"chunk_id": "x#0", "doc": "x.md", "patterns": ["ignore-previous"]}],
                "patterns": ["ignore-previous"],
            }
        )
        return _doc_answer()

    engines["route"] = Route(kind="docs", reason="Policy question.")
    monkeypatch.setattr(rag, "answer_docs", flagging_answer_docs)

    answer = agent.ask("What does the injected document say?")

    step = next(step for step in answer.trace if step["step"] == "injection")
    assert "not permitted to follow" in step["detail"]
    assert step["payload"]["patterns"] == ["ignore-previous"]
    assert _audit_lines(tmp_path)[0]["injection_patterns"] == ["ignore-previous"]


def test_the_rate_limit_refuses_before_the_router_runs(engines, monkeypatch):
    """A refused question must cost no inference, so nothing below the limit is called."""
    settings = dataclasses.replace(get_settings(), rate_limit_per_minute=2)
    monkeypatch.setattr(guards, "get_settings", lambda: settings)
    guards.reset_rate_limit()

    agent.ask(QUESTION)
    agent.ask(QUESTION)
    refused = agent.ask(QUESTION)

    assert "Rate limit" in refused.answer
    assert refused.route.kind == "clarify"
    assert [step["step"] for step in refused.trace] == ["rate_limit"]
    assert engines["calls"] == ["sql", "sql"]


def test_a_rate_limited_question_never_raises(engines, monkeypatch):
    settings = dataclasses.replace(get_settings(), rate_limit_per_minute=1)
    monkeypatch.setattr(guards, "get_settings", lambda: settings)
    guards.reset_rate_limit()

    agent.ask(QUESTION)
    refused = agent.ask(QUESTION)

    assert refused.sql_answer is None
    assert refused.doc_answer is None
    assert refused.latency_ms >= 0
