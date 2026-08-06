"""Tests for the SQL guards.

Hermetic: no database, no network, no LLM. The guards only parse text.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from sqlglot.errors import ParseError

import engine.guards as guards
from engine.config import get_settings
from engine.guards import validate_sql
from engine.types import SQLGuardError

MAX_ROWS = get_settings().max_rows

BLOCKED = [
    "drop table marts.dim_customer",
    "select 1; drop table marts.dim_customer",
    "insert into marts.dim_customer values (1)",
    "update marts.dim_customer set plan_tier = 'x'",
    "select * from staging.stg_customers",
    "select * from raw_customers",
    "select * from read_csv('/etc/passwd')",
    "with x as (select * from read_parquet('s3://b/f')) select * from x",
    "attach 'other.db' as o",
    "pragma database_list",
    "copy (select 1) to '/tmp/out.csv'",
]

ALLOWED = [
    "select customer_name, arr from marts.mart_customer_health where churn_risk_band = 'high'",
    "with h as (select * from marts.mart_customer_health) select count(*) from h",
    "select plan_tier, sum(arr) from marts.mart_customer_health "
    "group by 1 order by 2 desc limit 10",
]

# Rules the spec calls out that the two lists above do not exercise directly.
EXTRA_BLOCKED = [
    # Rule 3: a write nested inside a CTE, not at the root.
    "with x as (delete from marts.dim_customer returning 1) select * from x",
    # Rule 4: introspection schemas and functions.
    "select * from information_schema.tables",
    "select * from duckdb_settings()",
    "select table_name from duckdb_tables()",
    # Rule 4: another attached database file.
    "select * from other_db.marts.dim_customer",
    # Rule 5: the rest of the filesystem family, including the sniffing variants.
    "select * from read_json('/etc/hosts')",
    "select * from read_csv_auto('/etc/passwd')",
    "select * from read_json_auto('/etc/passwd')",
    "select * from glob('/etc/*')",
    "select * from parquet_scan('/tmp/x.parquet')",
    # Rule 3: DDL and admin verbs beyond the ones in BLOCKED.
    "create table marts.t as select 1",
    "alter table marts.dim_customer add column x int",
    "truncate table marts.dim_customer",
    "detach other",
    "install httpfs",
    "set memory_limit = '1GB'",
    # Rule 1: unparseable input.
    "select from where",
    "sselect 1 from marts.dim_customer",
    "",
]


@pytest.mark.parametrize("sql", BLOCKED)
def test_blocked_statements_raise(sql: str) -> None:
    with pytest.raises(SQLGuardError):
        validate_sql(sql)


@pytest.mark.parametrize("sql", EXTRA_BLOCKED)
def test_extra_blocked_statements_raise(sql: str) -> None:
    with pytest.raises(SQLGuardError):
        validate_sql(sql)


@pytest.mark.parametrize("sql", ALLOWED)
def test_allowed_statements_pass(sql: str) -> None:
    validated = validate_sql(sql)
    assert validated.is_readonly is True
    assert validated.tables_touched == ["marts.mart_customer_health"]
    assert "LIMIT" in validated.sql.upper()


def test_multi_statement_is_rejected_even_when_both_halves_are_reads() -> None:
    """Rule 2 is about statement count, not about what the statements do."""
    with pytest.raises(SQLGuardError):
        validate_sql("select * from marts.a; select * from marts.b")


def test_parse_error_is_attached_for_the_repair_loop() -> None:
    """Rule 1: the sqlglot error survives, both chained and in the message."""
    with pytest.raises(SQLGuardError) as excinfo:
        validate_sql("select * form marts.dim_customer where")
    assert isinstance(excinfo.value.__cause__, ParseError)
    assert str(excinfo.value)


def test_limit_is_injected_when_absent() -> None:
    validated = validate_sql("select customer_name from marts.mart_customer_health")
    assert f"LIMIT {MAX_ROWS}" in validated.sql.upper()


def test_oversized_limit_is_lowered() -> None:
    validated = validate_sql("select customer_name from marts.mart_customer_health limit 100000")
    assert f"LIMIT {MAX_ROWS}" in validated.sql.upper()
    assert "100000" not in validated.sql


def test_small_limit_is_preserved() -> None:
    validated = validate_sql("select customer_name from marts.mart_customer_health limit 10")
    assert "LIMIT 10" in validated.sql.upper()


def test_non_literal_limit_is_replaced() -> None:
    validated = validate_sql("select customer_name from marts.mart_customer_health limit 4 + 4")
    assert f"LIMIT {MAX_ROWS}" in validated.sql.upper()


def test_limit_is_injected_on_the_outer_select_of_a_cte_query() -> None:
    validated = validate_sql(
        "with h as (select * from marts.mart_customer_health limit 5) select count(*) from h"
    )
    outer = validated.sql.upper().rsplit("SELECT", 1)[-1]
    assert f"LIMIT {MAX_ROWS}" in outer


def test_limit_is_injected_by_ast_rewrite_not_string_append() -> None:
    """A text append would land after the trailing comment and be commented out."""
    validated = validate_sql("select customer_name from marts.mart_customer_health -- note")
    last_line = validated.sql.strip().splitlines()[-1]
    assert last_line.upper().startswith(f"LIMIT {MAX_ROWS}")


def test_cte_names_are_not_reported_as_tables() -> None:
    validated = validate_sql(
        "with h as (select * from marts.mart_customer_health) select count(*) from h"
    )
    assert validated.tables_touched == ["marts.mart_customer_health"]


def test_tables_touched_is_deduplicated_and_sorted() -> None:
    validated = validate_sql(
        "select a.id from marts.dim_customer a "
        "join marts.fct_usage_daily u on u.customer_key = a.customer_key "
        "join marts.dim_customer b on b.customer_key = a.customer_key"
    )
    assert validated.tables_touched == ["marts.dim_customer", "marts.fct_usage_daily"]


def test_forbidden_keyword_inside_a_string_literal_is_not_a_write() -> None:
    """The check is on nodes, so a literal that spells DROP is just data."""
    validated = validate_sql(
        "select 'drop table marts.dim_customer' as note from marts.mart_customer_health"
    )
    assert validated.tables_touched == ["marts.mart_customer_health"]


def test_forbidden_keyword_inside_a_comment_is_not_a_write() -> None:
    validated = validate_sql(
        "select customer_name /* delete from marts.dim_customer */ from marts.mart_customer_health"
    )
    assert validated.is_readonly is True


def test_case_and_whitespace_do_not_defeat_the_filesystem_guard() -> None:
    """A string matcher on 'read_csv' misses this; the AST does not."""
    with pytest.raises(SQLGuardError):
        validate_sql("SELECT * FROM ReAd_CsV\n\t('/etc/passwd')")


def test_subquery_into_a_blocked_schema_is_rejected() -> None:
    with pytest.raises(SQLGuardError):
        validate_sql(
            "select customer_name from marts.mart_customer_health "
            "where customer_id in (select customer_id from staging.stg_customers)"
        )


def _with_catalog(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    """Point the guards at a specific catalog file."""
    settings = dataclasses.replace(get_settings(), catalog_path=path)
    monkeypatch.setattr(guards, "get_settings", lambda: settings)


def test_unqualified_table_is_allowed_when_the_catalog_lists_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    catalog = tmp_path / "semantic.yml"
    catalog.write_text("tables:\n  - name: mart_customer_health\n", encoding="utf-8")
    _with_catalog(monkeypatch, catalog)

    validated = validate_sql("select customer_name from mart_customer_health")
    assert validated.tables_touched == ["mart_customer_health"]


def test_catalog_membership_does_not_unlock_another_schema(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    catalog = tmp_path / "semantic.yml"
    catalog.write_text("tables:\n  - name: stg_customers\n", encoding="utf-8")
    _with_catalog(monkeypatch, catalog)

    with pytest.raises(SQLGuardError):
        validate_sql("select * from staging.stg_customers")


def test_missing_catalog_still_allows_the_marts_schema(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The catalog is written by a separate task and may not exist yet."""
    _with_catalog(monkeypatch, tmp_path / "absent.yml")

    validated = validate_sql("select customer_name from marts.mart_customer_health")
    assert validated.tables_touched == ["marts.mart_customer_health"]
    with pytest.raises(SQLGuardError):
        validate_sql("select * from mart_customer_health")


def test_malformed_catalog_does_not_widen_the_allowlist(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    catalog = tmp_path / "semantic.yml"
    catalog.write_text("tables: [unclosed\n  - :::\n", encoding="utf-8")
    _with_catalog(monkeypatch, catalog)

    assert validate_sql("select 1 from marts.mart_customer_health").is_readonly is True
    with pytest.raises(SQLGuardError):
        validate_sql("select * from raw_customers")
