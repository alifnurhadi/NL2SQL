"""Tests for catalog table retrieval.

Hermetic: no LanceDB, no embedding provider, no network. Scoring is stubbed so the
selection rules - top-k, join expansion, the dim_date rule, the cap and the ordering -
are tested for what they decide rather than for how the embedding model happens to
rank a particular question today. The keyword fallback runs for real, since it is pure
text work.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import engine.catalog as catalog_module
from engine.catalog import composite_document, load_catalog, retrieve_tables

REPO_ROOT = Path(__file__).resolve().parent.parent
CATALOG_PATH = REPO_ROOT / "catalog" / "semantic.yml"


@pytest.fixture(autouse=True)
def real_catalog():
    """Every test in this file runs against the shipped catalog."""
    return load_catalog(str(CATALOG_PATH))


@pytest.fixture
def stub_scores(monkeypatch):
    """Replace vector search with a fixed score map."""

    def install(scores: dict[str, float]) -> None:
        monkeypatch.setattr(catalog_module, "_vector_scores", lambda question, limit: scores)

    return install


@pytest.fixture
def no_vector_index(monkeypatch):
    """Force the keyword fallback by making vector search return nothing."""
    monkeypatch.setattr(catalog_module, "_vector_scores", lambda question, limit: {})


# --- composite document -----------------------------------------------------


def test_composite_document_carries_the_retrieval_signal(real_catalog):
    """Names, synonyms and example questions are why retrieval works at all."""
    table = real_catalog.get("mart_customer_health")
    document = composite_document(table)

    assert document.startswith("mart_customer_health\n")
    assert "Grain:" in document
    assert "Columns:" in document
    assert "churn_risk_score" in document
    assert "Answers questions like:" in document
    # A synonym the description alone would never supply.
    assert "arr (" in document


def test_composite_document_survives_a_table_without_questions(real_catalog):
    table = real_catalog.get("dim_date")
    table_without = catalog_module.TableSpec(
        name=table.name,
        description=table.description,
        grain=table.grain,
        columns=table.columns,
        joins=table.joins,
        metrics=table.metrics,
        example_questions=[],
    )
    assert "Answers questions like:" not in composite_document(table_without)


# --- join partners ----------------------------------------------------------


def test_join_partners_resolve_to_catalog_tables(real_catalog):
    partners = catalog_module._join_partners(real_catalog.get("fct_invoice"), real_catalog)
    assert set(partners) == {"dim_customer", "mart_customer_health", "fct_payment", "dim_date"}


def test_join_partners_drop_tables_outside_the_catalog(real_catalog):
    # dim_product joins to stg_subscriptions, which the catalog deliberately omits.
    assert catalog_module._join_partners(real_catalog.get("dim_product"), real_catalog) == []


# --- temporal rule ----------------------------------------------------------


@pytest.mark.parametrize(
    "question",
    [
        "revenue by quarter",
        "How many tickets last month?",
        "usage trend for our top accounts",
        "ARR year to date",
        "invoiced amount ytd",
        "everything since January",
        "daily active usage",
        "tickets per week",
    ],
)
def test_temporal_questions_are_detected(question):
    assert catalog_module._is_temporal(question)


@pytest.mark.parametrize(
    "question",
    [
        "Which customers are at high churn risk?",
        "List enterprise accounts by ARR",
        "How many open support tickets are there?",
    ],
)
def test_non_temporal_questions_are_not(question):
    assert not catalog_module._is_temporal(question)


def test_temporal_question_pulls_in_dim_date(stub_scores):
    stub_scores({"fct_invoice": 0.70, "fct_payment": 0.52, "dim_product": 0.50, "dim_date": 0.48})
    names = [table.name for table in retrieve_tables("invoiced amount by month", k=2)]
    assert "dim_date" in names


def test_non_temporal_question_does_not(stub_scores):
    stub_scores({"fct_invoice": 0.70, "fct_payment": 0.52, "dim_product": 0.50, "dim_date": 0.48})
    names = [table.name for table in retrieve_tables("which invoices are unpaid", k=2)]
    assert "dim_date" not in names


def test_dim_date_survives_a_full_expansion_budget(stub_scores):
    """The always-include rule outranks optional join partners for the same budget."""
    stub_scores(
        {
            "fct_invoice": 0.70,
            "fct_payment": 0.69,
            "mart_customer_health": 0.68,
            "dim_customer": 0.67,
            "dim_date": 0.30,
        }
    )
    names = [table.name for table in retrieve_tables("invoiced amount by quarter", k=3)]
    assert "dim_date" in names


# --- selection --------------------------------------------------------------


def test_top_k_comes_from_the_scores(stub_scores):
    stub_scores(
        {
            "mart_customer_health": 0.80,
            "dim_customer": 0.60,
            "fct_support_ticket": 0.55,
            "dim_product": 0.10,
        }
    )
    names = [table.name for table in retrieve_tables("who is at risk", k=2)]
    assert names[:2] == ["mart_customer_health", "dim_customer"]
    assert "dim_product" not in names


def test_join_partner_above_the_floor_is_pulled_in(stub_scores):
    """The two-table case: one table looks like the question, the other is joined to it."""
    stub_scores(
        {
            "dim_sales_rep": 0.69,
            "mart_customer_health": 0.60,
            "dim_customer": 0.45,
            "fct_support_ticket": 0.44,
            "dim_product": 0.43,
            "fct_payment": 0.42,
            "fct_invoice": 0.41,
            "fct_usage_daily": 0.40,
            "dim_date": 0.38,
        }
    )
    names = [table.name for table in retrieve_tables("at-risk customers by sales rep", k=1)]
    assert names == ["dim_sales_rep", "mart_customer_health"]


def test_unjoined_table_above_the_floor_is_not_pulled_in(stub_scores):
    """Expansion follows declared joins, not score alone."""
    stub_scores(
        {
            "dim_product": 0.69,
            "fct_support_ticket": 0.62,
            "dim_customer": 0.45,
            "fct_payment": 0.42,
            "dim_date": 0.38,
        }
    )
    names = [table.name for table in retrieve_tables("which products exist", k=1)]
    assert names == ["dim_product"]


def test_join_partner_below_the_floor_is_left_out(stub_scores):
    stub_scores(
        {
            "mart_customer_health": 0.80,
            "dim_customer": 0.42,
            "fct_support_ticket": 0.41,
            "fct_invoice": 0.40,
            "fct_usage_daily": 0.39,
            "dim_sales_rep": 0.38,
        }
    )
    names = [table.name for table in retrieve_tables("who is at risk", k=1)]
    assert names == ["mart_customer_health"]


# --- named-column rescue ------------------------------------------------------

# The real scores behind the T18 gate failure: every table carrying `industry` sat
# below the join floor, so the prompt had no column to group by and the model reached
# for a table it had never been shown.
_INDUSTRY_SCORES = {
    "fct_invoice": 0.659,
    "fct_payment": 0.625,
    "dim_product": 0.578,
    "mart_customer_health": 0.570,
    "fct_usage_daily": 0.560,
    "fct_support_ticket": 0.517,
    "dim_sales_rep": 0.516,
    "dim_customer": 0.503,
    "dim_date": 0.489,
}


def test_named_column_rescues_a_partner_the_score_left_out(stub_scores):
    stub_scores(_INDUSTRY_SCORES)
    names = [
        table.name
        for table in retrieve_tables("What is the average invoice amount by industry?", k=3)
    ]
    assert names[:3] == ["fct_invoice", "fct_payment", "dim_product"]
    assert "dim_customer" in names, "the only dimension carrying industry must reach the prompt"


def test_rescue_prefers_the_closer_of_two_tables_carrying_the_column(stub_scores):
    """industry lives on dim_customer and mart_customer_health; score breaks the tie."""
    stub_scores(_INDUSTRY_SCORES)
    tables = retrieve_tables("What is the average invoice amount by industry?", k=3)
    rescued = [table.name for table in tables[3:]]
    assert rescued[0] == "mart_customer_health"


def test_rescue_does_not_fire_when_a_selected_table_already_has_the_column(stub_scores):
    """mart_customer_health carries industry itself, so nothing needs pulling in."""
    stub_scores(
        {
            "mart_customer_health": 0.80,
            "dim_customer": 0.42,
            "fct_invoice": 0.41,
            "dim_product": 0.10,
        }
    )
    names = [table.name for table in retrieve_tables("customers by industry", k=1)]
    assert names == ["mart_customer_health"]


def test_rescue_follows_declared_joins_only(stub_scores):
    """dim_product declares no join to a customer dimension, so industry stays unreachable."""
    stub_scores({"dim_product": 0.70, "dim_customer": 0.40, "mart_customer_health": 0.39})
    names = [table.name for table in retrieve_tables("product revenue by industry", k=1)]
    assert names == ["dim_product"]


def test_a_bare_term_does_not_name_a_column(stub_scores):
    """`customer` alone must not count as naming customer_since, or every term matches."""
    stub_scores({"fct_payment": 0.70, "dim_customer": 0.40, "fct_invoice": 0.39})
    names = [table.name for table in retrieve_tables("customer", k=1)]
    assert names == ["fct_payment"]


def test_rescue_respects_the_expansion_budget(stub_scores):
    stub_scores(_INDUSTRY_SCORES)
    tables = retrieve_tables("What is the average invoice amount by industry?", k=3)
    assert len(tables) <= 5


def test_result_is_capped_at_k_plus_two(stub_scores):
    stub_scores(
        {
            "mart_customer_health": 0.80,
            "dim_customer": 0.79,
            "fct_invoice": 0.78,
            "fct_usage_daily": 0.77,
            "fct_support_ticket": 0.76,
            "dim_sales_rep": 0.75,
            "fct_payment": 0.74,
            "dim_date": 0.73,
            "dim_product": 0.10,
        }
    )
    tables = retrieve_tables("customer revenue by month across everything", k=3)
    assert len(tables) <= 5


def test_ordering_is_by_score_descending(stub_scores):
    stub_scores(
        {
            "dim_customer": 0.55,
            "mart_customer_health": 0.90,
            "fct_invoice": 0.70,
            "dim_product": 0.20,
        }
    )
    names = [table.name for table in retrieve_tables("customer revenue", k=3)]
    assert names == ["mart_customer_health", "fct_invoice", "dim_customer"]


def test_retrieval_is_deterministic(stub_scores):
    scores = {"dim_customer": 0.60, "mart_customer_health": 0.60, "fct_invoice": 0.30}
    stub_scores(scores)
    first = [table.name for table in retrieve_tables("customers", k=2)]
    stub_scores(scores)
    second = [table.name for table in retrieve_tables("customers", k=2)]
    assert first == second


# --- keyword fallback -------------------------------------------------------


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("Which enterprise customers are at high churn risk?", "mart_customer_health"),
        ("What was total invoiced amount by month last year?", "fct_invoice"),
        ("How many support tickets were opened last quarter?", "fct_support_ticket"),
        ("Show daily usage trend for our top accounts", "fct_usage_daily"),
    ],
)
def test_keyword_fallback_still_finds_the_table(no_vector_index, question, expected):
    """With no index at all, retrieval degrades rather than failing."""
    names = [table.name for table in retrieve_tables(question, k=3)]
    assert expected in names


def test_keyword_fallback_warns(no_vector_index, caplog):
    with caplog.at_level("WARNING"):
        retrieve_tables("which customers are at risk", k=2)
    assert "keyword" in caplog.text.lower()


def test_keyword_fallback_handles_a_question_of_pure_stopwords(no_vector_index):
    assert retrieve_tables("a of the", k=3) == []


def test_retrieval_never_calls_an_llm_on_the_fallback_path(monkeypatch, no_vector_index):
    """The fallback exists for the case where the provider is exactly what is missing."""
    import engine.llm as llm

    def explode(*args, **kwargs):
        raise AssertionError("the keyword fallback must not call engine.llm")

    monkeypatch.setattr(llm, "embed", explode, raising=False)
    monkeypatch.setattr(llm, "complete", explode, raising=False)

    assert retrieve_tables("which customers are at high churn risk", k=2)


def test_vector_scores_return_empty_when_the_index_is_missing(monkeypatch, tmp_path):
    """A missing LanceDB directory is a fallback, not an exception."""
    settings = catalog_module.get_settings()
    monkeypatch.setattr(
        catalog_module,
        "get_settings",
        lambda: type(settings)(
            duckdb_path=settings.duckdb_path,
            lancedb_path=tmp_path / "absent",
            catalog_path=settings.catalog_path,
            corpus_path=settings.corpus_path,
            max_rows=settings.max_rows,
            query_timeout_s=settings.query_timeout_s,
            llm_provider=settings.llm_provider,
        ),
    )
    assert catalog_module._vector_scores("anything", 5) == {}


# --- why each table was selected --------------------------------------------


def test_reasons_name_the_rule_that_selected_each_table(stub_scores):
    """The UI shows these verbatim, so a rule-selected table must not read as a match."""
    stub_scores({"fct_invoice": 0.70, "fct_payment": 0.52, "dim_product": 0.50, "dim_date": 0.48})
    names = [table.name for table in retrieve_tables("invoiced amount by month", k=1)]
    reasons = catalog_module.last_retrieval_reasons()

    assert set(reasons) == set(names)
    assert reasons["fct_invoice"] == catalog_module._REASON_SIMILARITY
    assert reasons["dim_date"] == catalog_module._REASON_TEMPORAL


def test_a_named_column_rescue_is_reported_as_one(stub_scores):
    """`industry` lives on dim_customer alone; the note has to say that is why it is here."""
    stub_scores({"fct_invoice": 0.70, "dim_customer": 0.44, "dim_product": 0.43})
    retrieve_tables("total invoiced amount by customer industry", k=1)
    reasons = catalog_module.last_retrieval_reasons()

    assert reasons.get("dim_customer") == catalog_module._REASON_COLUMN


def test_reasons_are_cleared_between_questions(stub_scores):
    stub_scores({"fct_invoice": 0.70, "dim_date": 0.48})
    retrieve_tables("invoiced amount by month", k=1)
    stub_scores({"mart_customer_health": 0.72})
    retrieve_tables("which customers are at high churn risk", k=1)

    assert set(catalog_module.last_retrieval_reasons()) == {"mart_customer_health"}
