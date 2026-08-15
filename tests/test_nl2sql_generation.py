"""Tests for SQL generation.

Hermetic: `engine.llm.complete` is replaced everywhere, so nothing here reaches a
provider. What is under test is the prompt assembly and the response parsing, which
is the part that has to survive a model that does not follow instructions.
"""

from __future__ import annotations

import json

import pytest

from engine import nl2sql
from engine.types import ColumnSpec, TableSpec


@pytest.fixture(autouse=True)
def clear_trace():
    nl2sql.TRACE.clear()
    yield
    nl2sql.TRACE.clear()


@pytest.fixture
def table() -> TableSpec:
    return TableSpec(
        name="mart_customer_health",
        description="One row per current customer.",
        grain="one row per customer_id",
        columns=[
            ColumnSpec("customer_id", "varchar", "Natural key.", ["account"]),
            ColumnSpec("arr", "decimal(18,2)", "Annual recurring revenue.", ["revenue"]),
        ],
        joins=["mart_customer_health.customer_id = fct_invoice.customer_id"],
        metrics={"total_arr": "sum(arr)"},
        example_questions=["What is total ARR?"],
    )


def _respond(monkeypatch, response: str) -> list[dict]:
    """Stub the provider with a fixed response and capture the call arguments."""
    calls: list[dict] = []

    def fake_complete(prompt: str, system: str = "", **kwargs: object) -> str:
        calls.append({"prompt": prompt, "system": system, **kwargs})
        return response

    monkeypatch.setattr(nl2sql.llm, "complete", fake_complete)
    return calls


# --- response parsing -------------------------------------------------------


def test_parses_strict_json():
    raw = json.dumps({"reasoning": "sums arr", "sql": "select sum(arr) as total_arr from marts.h"})
    sql, reasoning = nl2sql._parse_response(raw)
    assert sql == "select sum(arr) as total_arr from marts.h"
    assert reasoning == "sums arr"


def test_strips_markdown_fence_and_preamble():
    raw = 'Here is the answer:\n\n```json\n{"reasoning": "r", "sql": "select 1 from marts.h"}\n```'
    sql, reasoning = nl2sql._parse_response(raw)
    assert sql == "select 1 from marts.h"
    assert reasoning == "r"


def test_accepts_renamed_sql_key():
    """A correct query behind the wrong key is a formatting miss, not a failure."""
    raw = '{"query": "select 1 from marts.h", "result": []}'
    sql, _ = nl2sql._parse_response(raw)
    assert sql == "select 1 from marts.h"


def test_recovers_from_unescaped_newline_in_json():
    raw = '{"reasoning": "r", "sql": "select customer_id\nfrom marts.h"}'
    with pytest.raises(json.JSONDecodeError):
        json.loads(raw)
    sql, reasoning = nl2sql._parse_response(raw)
    assert sql == "select customer_id\nfrom marts.h"
    assert reasoning == "r"


def test_falls_back_to_bare_sql():
    sql, reasoning = nl2sql._parse_response("```sql\nselect 1 from marts.h;\n```")
    assert sql == "select 1 from marts.h"
    assert "bare SQL" in reasoning


def test_bare_sql_fallback_keeps_quoted_identifiers():
    """The JSON-envelope strip must not fire on SQL that merely contains quotes."""
    sql, _ = nl2sql._parse_response('select "first name", "last name" from marts.h')
    assert sql == 'select "first name", "last name" from marts.h'


def test_unknown_key_envelope_is_stripped():
    raw = '{\n  "answer": "select customer_id from marts.h",\n  "note": "done"\n}'
    sql, _ = nl2sql._parse_response(raw)
    assert sql == "select customer_id from marts.h"


def test_drops_trailing_semicolon_and_prose():
    sql, _ = nl2sql._parse_response("Sure! select 1 from marts.h;")
    assert sql == "select 1 from marts.h"


def test_empty_response_raises():
    with pytest.raises(nl2sql.NL2SQLError):
        nl2sql._parse_response("   ")


def test_response_without_sql_raises():
    with pytest.raises(nl2sql.NL2SQLError, match="Could not find SQL"):
        nl2sql._parse_response("I am unable to answer that question.")


# --- generate_sql -----------------------------------------------------------


def test_generate_sql_uses_supplied_tables_and_skips_retrieval(monkeypatch, table):
    def fail_retrieve(*args: object, **kwargs: object):
        raise AssertionError("retrieve_tables must not be called when tables are given")

    monkeypatch.setattr(nl2sql, "retrieve_tables", fail_retrieve)
    calls = _respond(monkeypatch, '{"reasoning": "r", "sql": "select 1 from marts.h"}')

    sql, reasoning = nl2sql.generate_sql("What is total ARR?", [table])

    assert sql == "select 1 from marts.h"
    assert reasoning == "r"
    assert calls[0]["temperature"] == 0.0


def test_generate_sql_retrieves_when_tables_omitted(monkeypatch, table):
    monkeypatch.setattr(nl2sql, "retrieve_tables", lambda question, *a, **k: [table])
    calls = _respond(monkeypatch, '{"reasoning": "r", "sql": "select 1 from marts.h"}')

    nl2sql.generate_sql("What is total ARR?")

    assert "mart_customer_health" in calls[0]["prompt"]


def test_prompt_carries_schema_question_and_reminders(monkeypatch, table):
    calls = _respond(monkeypatch, '{"reasoning": "r", "sql": "select 1 from marts.h"}')

    nl2sql.generate_sql("What is total ARR?", [table])

    prompt = calls[0]["prompt"]
    assert "CREATE TABLE marts.mart_customer_health" in prompt
    assert "## Question\n\nWhat is total ARR?" in prompt
    assert "marts.mart_customer_health" in prompt.split("## Reminders")[1]
    assert calls[0]["system"].startswith("You are an expert DuckDB analyst")


def test_empty_retrieval_raises_rather_than_prompting(monkeypatch):
    monkeypatch.setattr(nl2sql, "retrieve_tables", lambda question, *a, **k: [])

    def fail_complete(*args: object, **kwargs: object) -> str:
        raise AssertionError("must not prompt the model with no schema")

    monkeypatch.setattr(nl2sql.llm, "complete", fail_complete)

    with pytest.raises(nl2sql.NL2SQLError, match="No catalog table matched"):
        nl2sql.generate_sql("who won the world cup")


def test_empty_question_raises(monkeypatch):
    with pytest.raises(nl2sql.NL2SQLError, match="empty"):
        nl2sql.generate_sql("   ")


def test_trace_records_tables_and_prompt_length(monkeypatch, table):
    _respond(monkeypatch, '{"reasoning": "r", "sql": "select 1 from marts.h"}')

    nl2sql.generate_sql("What is total ARR?", [table])
    records = nl2sql.drain_trace()

    prompt_record = next(r for r in records if r["event"] == "nl2sql.prompt")
    assert prompt_record["tables"] == ["mart_customer_health"]
    assert prompt_record["prompt_chars"] > 0
    assert any(r["event"] == "nl2sql.candidate" for r in records)
    assert nl2sql.TRACE == []


def test_trace_is_bounded(monkeypatch, table):
    _respond(monkeypatch, '{"reasoning": "r", "sql": "select 1 from marts.h"}')

    for _ in range(nl2sql._TRACE_LIMIT):
        nl2sql.generate_sql("What is total ARR?", [table])

    assert len(nl2sql.TRACE) == nl2sql._TRACE_LIMIT


# --- system prompt ----------------------------------------------------------


def test_system_prompt_states_the_rules_other_tasks_depend_on():
    system = nl2sql._system()
    assert "(select max(usage_date) from marts.fct_usage_daily)" in system
    assert "current_date" in system
    assert system.lower().count("marts") >= 5
    # Three few-shots: filter+aggregate, fact-to-dim join, time window.
    assert system.count("Question:") == 3
    assert "join marts.dim_sales_rep" in system
    assert "interval 90 day" in system
