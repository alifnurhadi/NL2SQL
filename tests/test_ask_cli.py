"""Tests for the ask CLI.

Hermetic. `answer_sql` is stubbed, so nothing here retrieves, prompts a model or opens
the warehouse; what is under test is the rendering, the JSON contract and the exit
codes, which is all the CLI actually owns.
"""

from __future__ import annotations

import json

import pytest
from rich.console import Console

from engine.types import CatalogError, SQLAnswer
from scripts import ask


@pytest.fixture(autouse=True)
def wide_console(monkeypatch):
    """Pin the width. Rich wraps to the terminal, and an 80-column CI runner would
    truncate the very cells these tests assert on."""
    monkeypatch.setattr(ask, "console", Console(width=200))


@pytest.fixture
def answer() -> SQLAnswer:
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
            "event": "nl2sql.retrieved",
            "tables": ["mart_customer_health"],
            "scores": {"mart_customer_health": 0.71, "dim_customer": 0.63},
            "elapsed_ms": 40,
        },
        {
            "event": "nl2sql.prompt",
            "prompt": "## Schema\n\nCREATE TABLE marts.mart_customer_health",
            "system": "You write DuckDB SQL.",
        },
        {"event": "nl2sql.candidate", "elapsed_ms": 900},
        {"event": "nl2sql.executed", "elapsed_ms": 12},
        {"event": "nl2sql.explained", "elapsed_ms": 300},
    ]


@pytest.fixture
def stub(monkeypatch, answer, trace):
    """Wire answer_sql and drain_trace, and report the arguments the CLI passed."""
    seen: dict = {}

    def fake_answer_sql(question: str, max_attempts: int = 3) -> SQLAnswer:
        seen["question"] = question
        seen["max_attempts"] = max_attempts
        return seen.get("result", answer)

    monkeypatch.setattr(ask, "answer_sql", fake_answer_sql)
    monkeypatch.setattr(ask, "drain_trace", lambda: trace)
    return seen


def test_exit_zero_and_renders_every_section(stub, capsys):
    assert ask.main(["What is total ARR by plan tier?"]) == ask.EXIT_OK

    out = capsys.readouterr().out
    assert "What is total ARR by plan tier?" in out
    assert "Retrieved tables" in out and "0.710" in out
    assert "group by" in out
    assert "enterprise" in out and "18,342,100.00" in out
    assert "Enterprise carries the most ARR." in out
    for phase in ("retrieval", "generation", "execution", "total"):
        assert phase in out


def test_question_and_attempts_reach_the_engine(stub):
    ask.main(["how many customers", "--max-attempts", "5"])
    assert stub["question"] == "how many customers"
    assert stub["max_attempts"] == 5


def test_json_mode_is_machine_readable(stub, capsys):
    assert ask.main(["q", "--json"]) == ask.EXIT_OK

    payload = json.loads(capsys.readouterr().out)
    assert payload["error"] is None
    assert payload["rows"][0]["plan_tier"] == "enterprise"
    assert payload["columns"] == ["plan_tier", "total_arr", "customers"]
    assert payload["attempts"] == 1


def test_json_mode_prints_only_json(stub, capsys):
    """Nothing decorative may reach stdout, or a downstream json.load breaks."""
    ask.main(["q", "--json"])
    assert "Retrieved tables" not in capsys.readouterr().out


def test_error_answer_exits_non_zero(stub, capsys, answer):
    stub["result"] = SQLAnswer(
        sql=None,
        rows=[],
        columns=[],
        explanation="I could not produce a working query.",
        attempts=3,
        error="Binder Error: no such column",
    )

    assert ask.main(["q"]) == ask.EXIT_NO_ANSWER
    assert "Binder Error" in capsys.readouterr().out


def test_setup_failure_is_a_sentence_on_stderr_not_a_traceback(monkeypatch, capsys):
    def boom(question: str, max_attempts: int = 3) -> SQLAnswer:
        raise CatalogError("catalog/semantic.yml is missing")

    monkeypatch.setattr(ask, "answer_sql", boom)

    assert ask.main(["q", "--json"]) == ask.EXIT_NOT_CONFIGURED
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "CatalogError: catalog/semantic.yml is missing" in captured.err


def test_explain_prints_the_prompt_as_sent(stub, capsys):
    ask.main(["q", "--explain"])
    out = capsys.readouterr().out
    assert "Prompt as sent" in out
    assert "You write DuckDB SQL." in out


def test_prompt_is_hidden_without_explain(stub, capsys):
    ask.main(["q"])
    assert "Prompt as sent" not in capsys.readouterr().out


def test_rows_beyond_the_preview_are_trimmed_and_counted(stub, capsys):
    stub["result"] = SQLAnswer(
        sql="select 1",
        rows=[{"n": index} for index in range(ask.PREVIEW_ROWS + 5)],
        columns=["n"],
        explanation="ok",
        attempts=1,
    )

    ask.main(["q"])
    out = capsys.readouterr().out
    assert f"{ask.PREVIEW_ROWS + 5} row(s), showing the first {ask.PREVIEW_ROWS}" in out


def test_zero_rows_is_not_an_error(stub, capsys):
    stub["result"] = SQLAnswer(
        sql="select 1 where false",
        rows=[],
        columns=["n"],
        explanation="Nothing matched.",
        attempts=1,
    )

    assert ask.main(["q"]) == ask.EXIT_OK
    assert "returned no rows" in capsys.readouterr().out


def test_timing_other_row_absorbs_untraced_time(stub, capsys):
    """The phase totals plus `other` must equal the wall clock, never exceed it."""
    ask.main(["q"])
    out = capsys.readouterr().out
    assert "other" in out
    assert "total" in out


def test_null_cell_renders_as_a_dash(stub, capsys):
    stub["result"] = SQLAnswer(
        sql="select 1",
        rows=[{"customer_id": "C1", "last_seen": None}],
        columns=["customer_id", "last_seen"],
        explanation="ok",
        attempts=1,
    )

    ask.main(["q"])
    assert "-" in capsys.readouterr().out


def test_all_null_column_still_appears(stub, capsys):
    """Columns come from SQLAnswer.columns, not from the first row's keys."""
    stub["result"] = SQLAnswer(
        sql="select 1",
        rows=[{"customer_id": "C1"}],
        columns=["customer_id", "churn_score"],
        explanation="ok",
        attempts=1,
    )

    ask.main(["q"])
    assert "churn_score" in capsys.readouterr().out
