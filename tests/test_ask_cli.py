"""Tests for the ask CLI.

Hermetic. `engine.agent.ask` is stubbed, so nothing here routes, retrieves, prompts a
model or opens the warehouse; what is under test is the rendering, the JSON contract and
the exit codes, which is all the CLI actually owns.
"""

from __future__ import annotations

import json

import pytest
from rich.console import Console

from engine.types import AgentAnswer, Citation, DocAnswer, Route, SQLAnswer
from scripts import ask


@pytest.fixture(autouse=True)
def wide_console(monkeypatch):
    """Pin the width and the color. Rich wraps to the terminal, and an 80-column CI runner
    would truncate the very cells these tests assert on.

    `force_terminal=False` matters just as much. Rich reads FORCE_COLOR in the Console
    constructor, so a shell that sets it makes the CLI emit ANSI codes even into a
    captured non-tty buffer - and Rich styles token by token, so the escapes land inside
    the strings asserted on here. `group` and `by` are two SQL keywords, and the row
    summary's digits are highlighted apart from its words, which breaks `"group by" in
    out` and `"25 row(s), showing the first 20" in out` on rendering that is in fact
    correct. Deleting the env var in a fixture is too late; the Console is built at import.
    """
    monkeypatch.setattr(ask, "console", Console(width=200, force_terminal=False))


@pytest.fixture
def sql_answer() -> SQLAnswer:
    return SQLAnswer(
        sql="select plan_tier, sum(arr) as total_arr from marts.mart_customer_health "
        "group by plan_tier",
        rows=[
            {"plan_tier": "enterprise", "total_arr": 18342100.0, "customers": 120},
            {"plan_tier": "growth", "total_arr": 9120050.5, "customers": 310},
        ],
        columns=["plan_tier", "total_arr", "customers"],
        explanation="Enterprise carries the most ARR.",
        attempts=1,
    )


@pytest.fixture
def trace() -> list[dict]:
    return [
        {
            "step": "route",
            "detail": "Sent to sql: asks for rows.",
            "ms": 700,
            "payload": {"kind": "sql", "reason": "asks for rows."},
        },
        {
            "step": "retrieve_tables",
            "detail": "Matched 1 catalog table(s): mart_customer_health.",
            "ms": 40,
            "payload": {
                "tables": ["mart_customer_health"],
                "scores": {"mart_customer_health": 0.71, "dim_customer": 0.63},
            },
        },
        {
            "step": "generate_sql",
            "detail": "Wrote a candidate query.",
            "ms": 900,
            "payload": {
                "sql": "select 1",
                "prompt": "## Schema\n\nCREATE TABLE marts.mart_customer_health",
                "system": "You write DuckDB SQL.",
            },
        },
        {"step": "execute_sql", "detail": "Query returned 2 row(s).", "ms": 12, "payload": {}},
    ]


def _agent_answer(sql_answer, trace, **overrides) -> AgentAnswer:
    defaults = {
        "answer": "Enterprise carries the most ARR.",
        "route": Route(kind="sql", reason="asks for rows."),
        "sql_answer": sql_answer,
        "doc_answer": None,
        "trace": trace,
        "latency_ms": 1700,
    }
    return AgentAnswer(**{**defaults, **overrides})


@pytest.fixture
def stub(monkeypatch, sql_answer, trace):
    """Wire the agent and report the question the CLI passed it."""
    seen: dict = {}

    def fake_ask(question: str) -> AgentAnswer:
        seen["question"] = question
        return seen.get("result", _agent_answer(sql_answer, trace))

    monkeypatch.setattr(ask, "run_agent", fake_ask)
    return seen


def test_exit_zero_and_renders_every_section(stub, capsys):
    assert ask.main(["What is total ARR by plan tier?"]) == ask.EXIT_OK

    out = capsys.readouterr().out
    assert "What is total ARR by plan tier?" in out
    assert "Route: sql" in out
    assert "Retrieved tables" in out and "0.710" in out
    assert "group by" in out
    assert "enterprise" in out and "18,342,100.00" in out
    assert "Enterprise carries the most ARR." in out
    for step in ("route", "retrieve_tables", "generate_sql", "total"):
        assert step in out


def test_the_question_reaches_the_agent(stub):
    ask.main(["how many customers"])
    assert stub["question"] == "how many customers"


def test_json_mode_is_machine_readable(stub, capsys):
    assert ask.main(["q", "--json"]) == ask.EXIT_OK

    payload = json.loads(capsys.readouterr().out)
    assert payload["route"]["kind"] == "sql"
    assert payload["latency_ms"] == 1700
    assert payload["sql_answer"]["rows"][0]["plan_tier"] == "enterprise"
    assert payload["trace"][0]["step"] == "route"


def test_json_mode_prints_only_json(stub, capsys):
    """Nothing decorative may reach stdout, or a downstream json.load breaks."""
    ask.main(["q", "--json"])
    assert "Retrieved tables" not in capsys.readouterr().out


def test_error_answer_exits_non_zero(stub, capsys, sql_answer, trace):
    stub["result"] = _agent_answer(
        SQLAnswer(
            sql=None,
            rows=[],
            columns=[],
            explanation="I could not produce a working query.",
            attempts=3,
            error="Binder Error: no such column",
        ),
        trace,
        answer="I could not produce a working query.",
    )

    assert ask.main(["q"]) == ask.EXIT_NO_ANSWER
    assert "Binder Error" in capsys.readouterr().out


def test_setup_failure_is_a_sentence_on_stderr_not_a_traceback(stub, capsys, trace):
    """The agent never raises, so a broken setup arrives as an error step."""
    stub["result"] = _agent_answer(
        None,
        [
            *trace,
            {
                "step": "error",
                "detail": "answer_sql failed",
                "ms": 0,
                "payload": {"error_type": "CatalogError", "error": "semantic.yml is missing"},
            },
        ],
        answer="I could not answer that question.",
    )

    assert ask.main(["q", "--json"]) == ask.EXIT_NOT_CONFIGURED
    captured = capsys.readouterr()
    assert "CatalogError: semantic.yml is missing" in captured.err
    json.loads(captured.out)  # stdout is still nothing but JSON


def test_explain_prints_the_prompt_as_sent(stub, capsys):
    ask.main(["q", "--explain"])
    out = capsys.readouterr().out
    assert "Prompt as sent" in out
    assert "You write DuckDB SQL." in out


def test_prompt_is_hidden_without_explain(stub, capsys):
    ask.main(["q"])
    assert "Prompt as sent" not in capsys.readouterr().out


def test_docs_route_renders_citations_and_no_sql(stub, capsys):
    stub["result"] = _agent_answer(
        None,
        [{"step": "route", "detail": "Sent to docs.", "ms": 700}],
        answer="Refunds over 30 days need approval [refund-policy.md § Approvals].",
        route=Route(kind="docs", reason="policy question."),
        doc_answer=DocAnswer(
            answer="Refunds over 30 days need approval.",
            citations=[
                Citation(doc="refund-policy.md", section="Approvals", chunk_id="c-1", score=0.77)
            ],
            chunks=["..."],
        ),
    )

    assert ask.main(["q"]) == ask.EXIT_OK
    out = capsys.readouterr().out
    assert "Route: docs" in out
    assert "refund-policy.md" in out and "Approvals" in out
    assert "SQL (attempt" not in out


def test_inline_citations_survive_the_answer_panel(stub, capsys):
    """Rich reads `[doc.md § Section]` as style markup and deletes it unless it is Text."""
    stub["result"] = _agent_answer(
        None,
        [{"step": "route", "detail": "Sent to docs.", "ms": 700}],
        answer="Escalate within 5 business days [churn-playbook.md § Save case].",
    )

    ask.main(["q"])
    assert "[churn-playbook.md § Save case]" in capsys.readouterr().out


def test_rows_beyond_the_preview_are_trimmed_and_counted(stub, capsys, trace):
    stub["result"] = _agent_answer(
        SQLAnswer(
            sql="select 1",
            rows=[{"n": index} for index in range(ask.PREVIEW_ROWS + 5)],
            columns=["n"],
            explanation="ok",
            attempts=1,
        ),
        trace,
    )

    ask.main(["q"])
    out = capsys.readouterr().out
    assert f"{ask.PREVIEW_ROWS + 5} row(s), showing the first {ask.PREVIEW_ROWS}" in out


def test_zero_rows_is_not_an_error(stub, capsys, trace):
    stub["result"] = _agent_answer(
        SQLAnswer(
            sql="select 1 where false",
            rows=[],
            columns=["n"],
            explanation="Nothing matched.",
            attempts=1,
        ),
        trace,
    )

    assert ask.main(["q"]) == ask.EXIT_OK
    assert "returned no rows" in capsys.readouterr().out


def test_timing_other_row_absorbs_untraced_time(stub, capsys):
    """The step totals plus `other` must equal the wall clock, never exceed it."""
    ask.main(["q"])
    out = capsys.readouterr().out
    assert "other" in out
    assert "total" in out


def test_overlapping_hybrid_steps_do_not_produce_a_negative_remainder(stub, capsys, trace):
    stub["result"] = _agent_answer(
        None,
        [
            {"step": "execute_sql", "detail": "ok", "ms": 9000},
            {"step": "answer_docs", "detail": "ok", "ms": 9000},
            {
                "step": "parallel",
                "detail": "ran together",
                "ms": 9200,
                "payload": {"serial_ms": 18000},
            },
        ],
        latency_ms=9500,
    )

    ask.main(["q"])
    assert "-" not in capsys.readouterr().out.split("other")[1].split("total")[0]


def test_null_cell_renders_as_a_dash(stub, capsys, trace):
    stub["result"] = _agent_answer(
        SQLAnswer(
            sql="select 1",
            rows=[{"customer_id": "C1", "last_seen": None}],
            columns=["customer_id", "last_seen"],
            explanation="ok",
            attempts=1,
        ),
        trace,
    )

    ask.main(["q"])
    assert "-" in capsys.readouterr().out


def test_all_null_column_still_appears(stub, capsys, trace):
    """Columns come from SQLAnswer.columns, not from the first row's keys."""
    stub["result"] = _agent_answer(
        SQLAnswer(
            sql="select 1",
            rows=[{"customer_id": "C1"}],
            columns=["customer_id", "churn_score"],
            explanation="ok",
            attempts=1,
        ),
        trace,
    )

    ask.main(["q"])
    assert "churn_score" in capsys.readouterr().out
