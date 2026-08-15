"""Tests for the semantic catalog loader and prompt renderer.

Hermetic: no database, no network, no LLM. One test enforces the last of those by
poisoning engine.llm before touching the catalog.
"""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

import engine.catalog as catalog_module
from engine.catalog import load_catalog, render_ddl, render_for_prompt
from engine.types import CatalogError, TableSpec

REPO_ROOT = Path(__file__).resolve().parent.parent
CATALOG_PATH = REPO_ROOT / "catalog" / "semantic.yml"

STABLE_HEADERS = ["## Business rules", "## Schema", "## Metrics", "## Caveats"]

MINIMAL_CATALOG = """
version: 1
default_schema: marts
global_context:
  business_definitions:
    - "ARR is MRR times twelve."
  query_conventions:
    - "Always query the marts schema."
tables:
  - name: mart_demo
    description: One row per demo customer.
    grain: one row per customer_id
    joins:
      - "mart_demo.customer_id = fct_demo.customer_id"
    columns:
      - name: customer_id
        type: varchar
        description: Stable unique identifier for the customer.
        synonyms: ["account id"]
        is_pii: false
      - name: arr
        type: decimal(18,2)
        description: Annualized recurring revenue.
        synonyms: ["yearly revenue"]
    metrics:
      total_arr: "sum(arr)"
    example_questions:
      - "What is total ARR?"
      - "Which customers have the highest ARR?"
      - "How many customers are there?"
      - "A fourth question that should be truncated away."
    caveats:
      - "ARR excludes one-time charges."
"""


def write_catalog(tmp_path: Path, body: str, name: str = "semantic.yml") -> str:
    path = tmp_path / name
    path.write_text(textwrap.dedent(body), encoding="utf-8")
    return str(path)


@pytest.fixture
def real_catalog():
    """The shipped catalog, reloaded so module state belongs to the real file."""
    return load_catalog(str(CATALOG_PATH))


@pytest.fixture
def minimal(tmp_path):
    return load_catalog(write_catalog(tmp_path, MINIMAL_CATALOG))


@pytest.fixture(autouse=True)
def restore_catalog_state():
    """Keep per-test catalog switching from leaking into the next test."""
    yield
    load_catalog(str(CATALOG_PATH))


def test_catalog_loads_expected_tables(real_catalog):
    names = [table.name for table in real_catalog.tables]
    assert len(names) == 9
    assert names == sorted(set(names), key=names.index)
    assert "mart_customer_health" in names


def test_get_returns_populated_spec(real_catalog):
    table = real_catalog.get("mart_customer_health")
    assert isinstance(table, TableSpec)
    assert table.columns
    assert table.grain
    assert all(column.name and column.type and column.description for column in table.columns)
    assert any(column.synonyms for column in table.columns)


def test_get_is_case_insensitive_and_misses_cleanly(real_catalog):
    assert real_catalog.get("  MART_Customer_Health ") is not None
    assert real_catalog.get("mart_nonexistent") is None


def test_catalog_is_cached_in_module_scope(real_catalog):
    assert load_catalog(str(CATALOG_PATH)) is real_catalog


def test_render_ddl_shape(real_catalog):
    ddl = render_ddl(real_catalog.get("mart_customer_health"))
    assert "CREATE TABLE marts.mart_customer_health (" in ddl
    assert "-- Grain: one row per customer_id" in ddl
    assert "churn_risk_band VARCHAR" in ddl
    assert "aka:" in ddl
    assert "-- Join: mart_customer_health.customer_sk = dim_customer.customer_sk" in ddl
    body = ddl.split("(\n", 1)[1].split("\n);", 1)[0].splitlines()
    assert not body[-1].split("--")[0].rstrip().endswith(",")
    assert all(line.split("--")[0].rstrip().endswith(",") for line in body[:-1])


def test_render_ddl_marks_pii(real_catalog):
    ddl = render_ddl(real_catalog.get("mart_customer_health"))
    pii_line = next(line for line in ddl.splitlines() if line.strip().startswith("customer_name"))
    assert "[PII]" in pii_line


def test_render_ddl_folds_allowed_values(real_catalog):
    ddl = render_ddl(real_catalog.get("mart_customer_health"))
    tier_line = next(line for line in ddl.splitlines() if line.strip().startswith("plan_tier"))
    assert "starter | growth | enterprise" in tier_line


def test_render_for_prompt_covers_two_tables(real_catalog):
    tables = [real_catalog.get("mart_customer_health"), real_catalog.get("fct_invoice")]
    out = render_for_prompt(tables)
    assert "mart_customer_health" in out
    assert "fct_invoice" in out
    assert "Always query the marts schema" in out
    for header in STABLE_HEADERS:
        assert header in out
    assert out.index("## Business rules") < out.index("## Schema") < out.index("## Metrics")
    assert out.index("## Metrics") < out.index("## Caveats")


def test_render_for_prompt_can_drop_global_context(real_catalog):
    table = real_catalog.get("mart_customer_health")
    out = render_for_prompt([table], include_global=False)
    assert "## Business rules" not in out
    assert "## Schema" in out


def test_render_for_prompt_stays_inside_budget(real_catalog):
    names = ["mart_customer_health", "fct_invoice", "dim_customer"]
    out = render_for_prompt([real_catalog.get(name) for name in names])
    assert len(render_for_prompt([real_catalog.get("mart_customer_health")])) < 14000
    assert len(out) < 24000


def test_example_questions_are_truncated(minimal):
    out = render_for_prompt(minimal.tables)
    questions = out.split("## Example questions", 1)[1].split("##", 1)[0]
    assert questions.count("\n- ") == 3
    assert "fourth question" not in out


def test_metrics_and_caveats_render_per_table(minimal):
    out = render_for_prompt(minimal.tables)
    assert "- total_arr = sum(arr)" in out
    assert "- ARR excludes one-time charges." in out


def test_long_description_is_condensed(tmp_path):
    body = MINIMAL_CATALOG.replace(
        "        description: Annualized recurring revenue.",
        "        description: " + ("word " * 80).strip() + ".",
    )
    loaded = load_catalog(write_catalog(tmp_path, body, name="long.yml"))
    arr_line = next(
        line
        for line in render_ddl(loaded.tables[0]).splitlines()
        if line.strip().startswith("arr ")
    )
    assert len(arr_line) < 260
    assert arr_line.rstrip().endswith("]")


@pytest.mark.parametrize(
    ("substitution", "expected_fragment"),
    [
        (("    grain: one row per customer_id\n", ""), "mart_demo"),
        (("        description: Stable unique identifier for the customer.\n", ""), "customer_id"),
        (("      - name: customer_id\n", "      - name: 7\n"), "mart_demo"),
        (("  - name: mart_demo\n", "  - name: ''\n"), "tables[0]"),
        (("        type: decimal(18,2)\n", ""), "mart_demo.arr"),
        (('      total_arr: "sum(arr)"\n', "      total_arr: 3\n"), "mart_demo"),
    ],
)
def test_malformed_catalog_names_the_offender(tmp_path, substitution, expected_fragment):
    old, new = substitution
    body = MINIMAL_CATALOG.replace(old, new)
    assert body != MINIMAL_CATALOG
    path = write_catalog(tmp_path, body, name="broken.yml")
    with pytest.raises(CatalogError) as excinfo:
        load_catalog(path)
    assert expected_fragment in str(excinfo.value)


def test_missing_file_raises_catalog_error(tmp_path):
    with pytest.raises(CatalogError):
        load_catalog(str(tmp_path / "absent.yml"))


def test_catalog_without_tables_raises(tmp_path):
    path = write_catalog(tmp_path, "version: 1\ntables: []\n", name="empty.yml")
    with pytest.raises(CatalogError):
        load_catalog(path)


def test_duplicate_table_raises(tmp_path):
    body = MINIMAL_CATALOG + MINIMAL_CATALOG.split("tables:", 1)[1]
    path = write_catalog(tmp_path, body, name="dupe.yml")
    with pytest.raises(CatalogError) as excinfo:
        load_catalog(path)
    assert "mart_demo" in str(excinfo.value)


def test_no_llm_calls(monkeypatch, tmp_path):
    """The catalog path is pure text work. Any LLM call here is a defect."""
    import engine.llm as llm

    def explode(*args, **kwargs):
        raise AssertionError("engine.llm must not be called from engine.catalog")

    monkeypatch.setattr(llm, "complete", explode, raising=False)
    monkeypatch.setattr(llm, "embed", explode, raising=False)
    monkeypatch.setattr(catalog_module, "_CACHE", {})
    monkeypatch.setattr(catalog_module, "_EXTRAS", {})

    loaded = load_catalog(write_catalog(tmp_path, MINIMAL_CATALOG, name="nollm.yml"))
    assert render_for_prompt(loaded.tables)
