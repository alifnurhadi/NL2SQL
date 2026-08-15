"""Tests for the guard-execute-repair loop.

Hermetic. The provider is stubbed everywhere; the database is a real DuckDB, but an
in-memory one built here, so execution is exercised for real without the warehouse.
"""

from __future__ import annotations

import datetime
import decimal
import threading
import time

import duckdb
import pytest

from engine import nl2sql
from engine.types import ColumnSpec, TableSpec, ValidatedSQL


@pytest.fixture
def table() -> TableSpec:
    return TableSpec(
        name="mart_customer_health",
        description="One row per current customer.",
        grain="one row per customer_id",
        columns=[
            ColumnSpec("customer_id", "varchar", "Natural key.", []),
            ColumnSpec("plan_tier", "varchar", "Plan tier.", []),
            ColumnSpec("arr", "decimal(18,2)", "Annual recurring revenue.", []),
        ],
        joins=[],
        metrics={"total_arr": "sum(arr)"},
        example_questions=[],
    )


@pytest.fixture
def warehouse(monkeypatch):
    """An in-memory DuckDB carrying a marts.mart_customer_health with three rows."""
    connection = duckdb.connect(":memory:")
    connection.execute("create schema marts")
    connection.execute(
        "create table marts.mart_customer_health as "
        "select * from (values ('C1', 'growth', 100.50), ('C2', 'starter', 200.25), "
        "('C3', 'growth', 300.00)) as t(customer_id, plan_tier, arr)"
    )
    # execute_sql closes what get_db hands it, so hand it a cursor over the same
    # in-memory database rather than the connection itself.
    monkeypatch.setattr(nl2sql, "get_db", lambda *a, **k: connection.cursor())
    return connection


@pytest.fixture(autouse=True)
def clear_trace():
    nl2sql.TRACE.clear()
    yield
    nl2sql.TRACE.clear()


# --- execute_sql --------------------------------------------------------------


def test_execute_returns_rows_as_dicts_and_columns(warehouse):
    validated = ValidatedSQL(
        sql="select plan_tier, sum(arr) as total_arr from marts.mart_customer_health "
        "group by plan_tier order by plan_tier limit 500",
        tables_touched=["marts.mart_customer_health"],
        is_readonly=True,
    )

    rows, columns = nl2sql.execute_sql(validated)

    assert columns == ["plan_tier", "total_arr"]
    assert rows == [
        {"plan_tier": "growth", "total_arr": 400.5},
        {"plan_tier": "starter", "total_arr": 200.25},
    ]


def test_execute_resolves_an_unqualified_catalog_table(warehouse):
    """The guard accepts a bare catalog name, so execution has to bind one."""
    validated = ValidatedSQL(
        sql="select count(*) as n from mart_customer_health",
        tables_touched=["mart_customer_health"],
        is_readonly=True,
    )

    rows, _ = nl2sql.execute_sql(validated)

    assert rows == [{"n": 3}]


def test_execute_truncates_at_max_rows(warehouse, monkeypatch):
    monkeypatch.setenv("MAX_ROWS", "2")
    nl2sql.get_settings.cache_clear()

    validated = ValidatedSQL(
        sql="select customer_id from marts.mart_customer_health order by customer_id",
        tables_touched=["marts.mart_customer_health"],
        is_readonly=True,
    )
    rows, _ = nl2sql.execute_sql(validated)
    nl2sql.get_settings.cache_clear()

    assert len(rows) == 2
    record = next(r for r in nl2sql.TRACE if r["event"] == "nl2sql.executed")
    assert record["truncated"] is True


def test_execute_propagates_a_database_error(warehouse):
    validated = ValidatedSQL(
        sql="select nonexistent_column from marts.mart_customer_health",
        tables_touched=["marts.mart_customer_health"],
        is_readonly=True,
    )

    with pytest.raises(duckdb.Error):
        nl2sql.execute_sql(validated)


# --- timeout ------------------------------------------------------------------


class _SlowConnection:
    """A connection whose execute blocks until interrupt() is called."""

    def __init__(self) -> None:
        self.released = threading.Event()
        self.interrupted = False

    def execute(self, sql: str):
        self.released.wait(5)
        return "cursor"

    def interrupt(self) -> None:
        self.interrupted = True
        self.released.set()


def test_query_over_the_timeout_is_interrupted():
    connection = _SlowConnection()

    with pytest.raises(nl2sql.QueryTimeout):
        nl2sql._execute_with_timeout(connection, "select 1", timeout_s=0)

    assert connection.interrupted


def test_query_inside_the_timeout_returns_its_cursor():
    connection = _SlowConnection()
    connection.released.set()

    assert nl2sql._execute_with_timeout(connection, "select 1", timeout_s=5) == "cursor"
    assert not connection.interrupted


def test_worker_thread_error_is_reraised_on_the_caller():
    class Failing:
        def execute(self, sql: str):
            raise duckdb.Error("binder error")

        def interrupt(self) -> None:
            raise AssertionError("must not interrupt a query that already failed")

    with pytest.raises(duckdb.Error, match="binder error"):
        nl2sql._execute_with_timeout(Failing(), "select 1", timeout_s=5)


# --- value coercion -----------------------------------------------------------


def test_values_are_coerced_to_json_safe_types():
    assert nl2sql._jsonable(decimal.Decimal("10.25")) == 10.25
    assert nl2sql._jsonable(datetime.date(2026, 8, 1)) == "2026-08-01"
    assert nl2sql._jsonable(None) is None
    assert nl2sql._jsonable("text") == "text"
    assert nl2sql._jsonable({"a": 1}) == "{'a': 1}"


# --- repair loop ---------------------------------------------------------------


def _install(monkeypatch, table, sqls: list[str]):
    """Stub retrieval and generation; return the error_context seen on each attempt."""
    seen: list[str | None] = []
    remaining = list(sqls)

    def fake_generate(question, tables=None, error_context=None):
        seen.append(error_context)
        return remaining.pop(0), "reasoning"

    monkeypatch.setattr(nl2sql, "retrieve_tables", lambda question, *a, **k: [table])
    monkeypatch.setattr(nl2sql, "generate_sql", fake_generate)
    monkeypatch.setattr(nl2sql.llm, "complete", lambda *a, **k: "Two tiers, growth leads.")
    return seen


def test_repair_recovers_after_a_guard_rejection(warehouse, monkeypatch, table):
    seen = _install(
        monkeypatch,
        table,
        [
            "drop table marts.mart_customer_health",
            "select count(*) as n from marts.mart_customer_health",
        ],
    )

    answer = nl2sql.answer_sql("How many customers?")

    assert answer.error is None
    assert answer.attempts == 2
    assert answer.rows == [{"n": 3}]
    assert seen[0] is None
    assert "safety validator" in seen[1]
    assert "drop table" in seen[1]


def test_repair_feeds_back_the_database_error_verbatim(warehouse, monkeypatch, table):
    seen = _install(
        monkeypatch,
        table,
        [
            "select nonexistent_column from marts.mart_customer_health",
            "select count(*) as n from marts.mart_customer_health",
        ],
    )

    answer = nl2sql.answer_sql("How many customers?")

    assert answer.attempts == 2
    assert "nonexistent_column" in seen[1]
    assert "failed to execute" in seen[1]


def test_attempts_are_capped_and_the_last_error_is_returned(warehouse, monkeypatch, table):
    _install(monkeypatch, table, ["drop table marts.x"] * 3)

    answer = nl2sql.answer_sql("How many customers?")

    assert answer.attempts == 3
    assert answer.sql is None
    assert answer.rows == []
    assert answer.error and "safety validator" in answer.error


def test_max_attempts_is_honoured(warehouse, monkeypatch, table):
    _install(monkeypatch, table, ["drop table marts.x"] * 2)

    assert nl2sql.answer_sql("How many customers?", max_attempts=2).attempts == 2


def test_successful_first_attempt_does_not_repair(warehouse, monkeypatch, table):
    seen = _install(monkeypatch, table, ["select count(*) as n from marts.mart_customer_health"])

    answer = nl2sql.answer_sql("How many customers?")

    assert answer.attempts == 1
    assert seen == [None]
    assert "LIMIT" in answer.sql.upper()


def test_empty_retrieval_returns_an_answer_rather_than_raising(monkeypatch):
    monkeypatch.setattr(nl2sql, "retrieve_tables", lambda question, *a, **k: [])

    answer = nl2sql.answer_sql("what is our refund policy")

    assert answer.attempts == 0
    assert answer.sql is None
    assert answer.error


# --- column-error handling ------------------------------------------------------


@pytest.mark.parametrize(
    "message",
    [
        'Binder Error: Referenced column "arr_total" not found in FROM clause!',
        'Binder Error: Table "h" does not have a column named "arr"',
        "Binder Error: No column named foo",
    ],
)
def test_column_errors_are_detected(message):
    assert nl2sql._is_column_error(message)


def test_non_column_errors_are_not(warehouse):
    assert not nl2sql._is_column_error("Parser Error: syntax error at or near 'seelct'")
    assert not nl2sql._is_column_error("Catalog Error: Table with name foo does not exist!")


def test_column_error_appends_the_full_column_list(table):
    block = nl2sql._repair_block('Referenced column "arr_total" not found', [table])

    assert "customer_id, plan_tier, arr" in block
    assert "only columns that exist" in block


def test_other_errors_do_not_append_the_column_list(table):
    block = nl2sql._repair_block("Parser Error: syntax error", [table])

    assert "only columns that exist" not in block
    assert "Parser Error: syntax error" in block


def test_repair_block_reaches_the_prompt(monkeypatch, table):
    captured: dict = {}

    def fake_complete(prompt: str, system: str = "", **kwargs: object) -> str:
        captured["prompt"] = prompt
        return '{"reasoning": "r", "sql": "select 1 from marts.h"}'

    monkeypatch.setattr(nl2sql.llm, "complete", fake_complete)

    nl2sql.generate_sql("q", [table], error_context='Referenced column "x" not found')

    assert "previous attempt failed" in captured["prompt"]
    assert 'Referenced column "x" not found' in captured["prompt"]
    assert "customer_id, plan_tier, arr" in captured["prompt"]


# --- explanation ----------------------------------------------------------------


def test_explanation_notes_truncation(monkeypatch, table):
    monkeypatch.setenv("MAX_ROWS", "2")
    nl2sql.get_settings.cache_clear()
    monkeypatch.setattr(nl2sql.llm, "complete", lambda *a, **k: "Two rows.")

    validated = ValidatedSQL(sql="select 1", tables_touched=[], is_readonly=True)
    explanation = nl2sql._explain("q", validated, [{"a": 1}, {"a": 2}], "r")
    nl2sql.get_settings.cache_clear()

    assert "truncated" in explanation


def test_explanation_survives_a_provider_failure(monkeypatch):
    def boom(*args: object, **kwargs: object) -> str:
        raise RuntimeError("provider down")

    monkeypatch.setattr(nl2sql.llm, "complete", boom)

    validated = ValidatedSQL(sql="select 1", tables_touched=[], is_readonly=True)
    explanation = nl2sql._explain("q", validated, [{"a": 1}], "r")

    assert "1 row" in explanation


def test_zero_rows_are_stated_not_invented(monkeypatch):
    captured: dict = {}

    def fake_complete(prompt: str, system: str = "", **kwargs: object) -> str:
        captured["prompt"] = prompt
        return "Nothing matched."

    monkeypatch.setattr(nl2sql.llm, "complete", fake_complete)

    validated = ValidatedSQL(sql="select 1", tables_touched=[], is_readonly=True)
    nl2sql._explain("q", validated, [], "r")

    assert "returned zero rows" in captured["prompt"]


def test_only_a_related_caveat_is_appended():
    """The first caveat is not the relevant one; an unrelated note trains readers to
    skip the notes, which costs the caveat that does matter."""
    revenue = nl2sql._relevant_caveats(
        ["mart_customer_health"], "What is total ARR by plan tier?", ["plan_tier", "total_arr"]
    )
    churn = nl2sql._relevant_caveats(
        ["mart_customer_health"], "Which customers are at high churn risk?", ["churn_risk_score"]
    )

    assert revenue and "ARR" in revenue[0]
    assert churn and "Churn risk" in churn[0]
    assert revenue != churn


def test_extremes_name_the_row_holding_each_bound():
    """Computed, not asked for: a small model calls the first row the largest."""
    rows = [
        {"plan_tier": "growth", "total_arr": 9286692.36},
        {"plan_tier": "starter", "total_arr": 1047430.08},
        {"plan_tier": "enterprise", "total_arr": 22068183.24},
    ]

    assert nl2sql._extremes(rows) == (
        "total_arr: highest is 22,068,183.24 (enterprise), lowest is 1,047,430.08 (starter)"
    )


@pytest.mark.parametrize(
    "rows",
    [
        [{"customer_id": "C1"}, {"customer_id": "C2"}],
        [{"n": 800}],
        [],
    ],
)
def test_extremes_are_omitted_when_there_is_nothing_to_compare(rows):
    assert nl2sql._extremes(rows) == ""


def test_extremes_reach_the_explanation_prompt(monkeypatch):
    captured: dict = {}

    def fake_complete(prompt: str, system: str = "", **kwargs: object) -> str:
        captured["prompt"] = prompt
        return "Enterprise leads."

    monkeypatch.setattr(nl2sql.llm, "complete", fake_complete)
    validated = ValidatedSQL(sql="select 1", tables_touched=[], is_readonly=True)

    nl2sql._explain("q", validated, [{"t": "a", "v": 1.0}, {"t": "b", "v": 9.0}], "r")

    assert "## Verified extremes" in captured["prompt"]
    assert "highest is 9.00 (b)" in captured["prompt"]


def test_invented_figures_are_logged(caplog):
    rows = [{"customer_id": "C1", "customer_name": "Acme"}]

    with caplog.at_level("WARNING"):
        nl2sql._warn_on_unsupported_figures("Acme is declining 34% a month.", "q", rows)

    assert "absent from the result set" in caplog.text


def test_figures_present_in_the_rows_are_not_flagged(caplog):
    rows = [{"plan_tier": "enterprise", "total_arr": 22068183.24}]

    with caplog.at_level("WARNING"):
        nl2sql._warn_on_unsupported_figures("Enterprise totals $22,068,183.", "q", rows)

    assert caplog.text == ""


def test_unrelated_tables_contribute_no_caveat():
    assert nl2sql._relevant_caveats(["dim_date"], "zzzz qqqq", ["zzzz"]) == []


def test_execution_never_reaches_the_database_unvalidated(warehouse, monkeypatch, table):
    """Every path into execute_sql goes through validate_sql first."""
    calls: list[str] = []
    real_validate = nl2sql.validate_sql

    def spy(sql: str):
        calls.append(sql)
        return real_validate(sql)

    monkeypatch.setattr(nl2sql, "validate_sql", spy)
    _install(monkeypatch, table, ["select count(*) as n from marts.mart_customer_health"])

    nl2sql.answer_sql("How many customers?")

    assert calls == ["select count(*) as n from marts.mart_customer_health"]


def test_slow_query_does_not_leak_a_thread():
    before = threading.active_count()
    connection = _SlowConnection()

    with pytest.raises(nl2sql.QueryTimeout):
        nl2sql._execute_with_timeout(connection, "select 1", timeout_s=0)

    time.sleep(0.1)
    assert threading.active_count() <= before + 1
