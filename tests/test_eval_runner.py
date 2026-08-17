"""Tests for the eval harness itself.

The harness decides what counts as a correct answer, so a bug here is worse than a bug
in the system it grades: it produces a number that looks like evidence. Everything below
is hermetic - no provider, no warehouse - because the scoring logic is pure and the only
part that is not (running the reference query) is the part the golden set already
verified in T25.
"""

from __future__ import annotations

import json

import pytest

from evals import run_eval


def _spec(**overrides) -> dict:
    spec = {
        "id": "Q01",
        "category": "sql_simple",
        "question": "What is total ARR by plan tier?",
        "expected_route": "sql",
        "reference_sql": "select 1",
        "expected_tables": ["mart_customer_health"],
    }
    spec.update(overrides)
    return spec


def _result(rows: list[dict] | None = None, **overrides) -> dict:
    """A worker result shaped like `dataclasses.asdict(AgentAnswer)`."""
    answer = {
        "answer": "Enterprise leads on ARR.",
        "route": {"kind": "sql", "reason": "names a measure", "clarifying_question": None},
        "sql_answer": {
            "sql": "select plan_tier, sum(arr) from marts.mart_customer_health group by 1",
            "rows": rows if rows is not None else [{"plan_tier": "enterprise", "total": 1.0}],
            "columns": ["plan_tier", "total"],
            "explanation": "Enterprise leads on ARR.",
            "attempts": 1,
            "error": None,
        },
        "doc_answer": None,
        "trace": [
            {"step": "route", "detail": "Sent to sql.", "ms": 100},
            {
                "step": "retrieve_tables",
                "detail": "Matched 1 table.",
                "ms": 200,
                "payload": {"tables": ["mart_customer_health"]},
            },
            {"step": "generate_sql", "detail": "Wrote a candidate query.", "ms": 4000},
            {"step": "execute_sql", "detail": "Query returned 1 row.", "ms": 5},
        ],
        "latency_ms": 4305,
    }
    for key, value in overrides.items():
        answer[key] = value
    return {"id": "Q01", "run": 1, "answer": answer, "usage": [], "wall_ms": 4400}


def _reference(rows: list[dict] | None = None, sql: str | None = "select 1") -> dict:
    return {
        "sql": sql,
        "rows": rows if rows is not None else [{"plan_tier": "enterprise", "total_arr": 1.0}],
        "error": None,
    }


# --- result-set comparison ----------------------------------------------------


def test_column_names_and_order_do_not_matter():
    generated = [{"total": 100.0, "tier": "enterprise"}]
    reference = [{"plan_tier": "enterprise", "total_arr": 100.0}]
    assert run_eval.compare_results(generated, reference) == "exact"


def test_numeric_tolerance_is_absolute_and_small():
    reference = [{"arr": 1000.00}]
    assert run_eval.compare_results([{"a": 1000.009}], reference) == "exact"
    assert run_eval.compare_results([{"a": 1000.05}], reference) == "wrong"


def test_integers_and_floats_of_the_same_value_match():
    assert run_eval.compare_results([{"n": 68}], [{"n": 68.0}]) == "exact"


def test_decimal_and_date_values_normalise_to_the_engine_form():
    import datetime
    import decimal

    reference = [{"paid": decimal.Decimal("12.50"), "day": datetime.date(2026, 8, 1)}]
    # The engine coerces both before the rows ever reach here; the reference does not.
    generated = [{"amount": 12.5, "usage_date": "2026-08-01"}]
    assert run_eval.compare_results(generated, reference) == "exact"


def test_row_count_mismatch_is_never_exact():
    reference = [{"tier": "a"}, {"tier": "b"}]
    assert run_eval.compare_results([{"tier": "a"}], reference) == "wrong"


def test_extra_rows_score_as_subset_not_exact():
    reference = [{"tier": "a"}]
    assert run_eval.compare_results([{"tier": "a"}, {"tier": "b"}], reference) == "subset"


def test_duplicate_rows_are_matched_as_a_multiset():
    reference = [{"tier": "a"}, {"tier": "a"}]
    assert run_eval.compare_results([{"tier": "a"}], reference) == "wrong"
    assert run_eval.compare_results([{"tier": "a"}, {"tier": "a"}], reference) == "exact"


def test_nulls_compare_equal_to_nulls_only():
    assert run_eval.compare_results([{"x": None}], [{"x": None}]) == "exact"
    assert run_eval.compare_results([{"x": 0}], [{"x": None}]) == "wrong"


def test_string_comparison_ignores_case_and_padding():
    assert run_eval.compare_results([{"r": " EMEA "}], [{"r": "emea"}]) == "exact"


def test_empty_reference_needs_an_empty_result():
    assert run_eval.compare_results([], []) == "exact"
    assert run_eval.compare_results([{"x": 1}], []) == "wrong"


# --- per-question scoring -----------------------------------------------------


def test_a_clean_run_passes_every_check():
    scored = run_eval.score_run(_spec(), _result(), _reference())
    assert scored["passed"] is True
    assert scored["match_type"] == "exact"
    assert scored["route_ok"] is True
    assert scored["table_recall"] == 1.0
    assert scored["theme"] == ""


def test_wrong_route_fails_before_anything_downstream_is_blamed():
    result = _result()
    result["answer"]["route"]["kind"] = "docs"
    scored = run_eval.score_run(_spec(), result, _reference())
    assert scored["passed"] is False
    assert scored["theme"] == "routing"
    assert "docs" in scored["diagnosis"]


def test_missing_table_is_reported_as_recall_not_only_as_a_pass_or_fail():
    result = _result()
    result["answer"]["trace"][1]["payload"]["tables"] = ["dim_customer"]
    scored = run_eval.score_run(_spec(), result, _reference())
    assert scored["table_recall"] == 0.0
    assert scored["missing_tables"] == ["mart_customer_health"]


def test_retrieval_recall_does_not_fail_a_question_whose_rows_are_exact():
    """The result set is the stronger evidence; the annotation is not the system."""
    result = _result()
    result["answer"]["trace"][1]["payload"]["tables"] = ["dim_customer"]
    scored = run_eval.score_run(_spec(), result, _reference())
    assert scored["match_type"] == "exact"
    assert scored["passed"] is True


def test_retrieval_recall_does_gate_a_question_with_no_reference_query():
    spec = _spec(reference_sql=None, expected_route="sql")
    result = _result()
    result["answer"]["trace"][1]["payload"]["tables"] = ["dim_customer"]
    scored = run_eval.score_run(spec, result, _reference(sql=None))
    assert scored["passed"] is False
    assert scored["theme"] == "catalog_retrieval"


def test_no_sql_produced_is_an_error_not_a_wrong_answer():
    result = _result()
    result["answer"]["sql_answer"] = {
        "sql": None,
        "rows": [],
        "columns": [],
        "explanation": "I could not produce a working query.",
        "attempts": 3,
        "error": "Binder Error: no such column",
    }
    scored = run_eval.score_run(_spec(), result, _reference())
    assert scored["match_type"] == "error"
    assert scored["theme"] == "sql_generation"
    assert "3 attempt" in scored["diagnosis"]


def test_a_broken_reference_query_is_blamed_on_the_harness_not_the_model():
    reference = _reference()
    reference["error"] = "CatalogException: no such table"
    scored = run_eval.score_run(_spec(), _result(), reference)
    assert scored["theme"] == "engine_failure"
    assert "reference query itself" in scored["diagnosis"]


def test_citation_precision_counts_only_citations_to_the_expected_document():
    spec = _spec(
        category="docs",
        expected_route="docs",
        reference_sql=None,
        expected_tables=None,
        expected_docs=["refund-policy.md"],
    )
    result = _result()
    result["answer"]["route"]["kind"] = "docs"
    result["answer"]["sql_answer"] = None
    result["answer"]["doc_answer"] = {
        "answer": "Refunds take 10 business days.",
        "citations": [
            {"doc": "refund-policy.md", "section": "Timing", "chunk_id": "a", "score": 0.8},
            {"doc": "sla-tiers.md", "section": "Uptime", "chunk_id": "b", "score": 0.6},
        ],
        "chunks": [],
    }
    scored = run_eval.score_run(spec, result, _reference(sql=None))
    assert scored["citation_precision"] == 0.5
    assert scored["passed"] is False
    assert scored["theme"] == "citation_grounding"


def test_an_answer_with_no_citations_scores_zero_precision():
    spec = _spec(
        category="docs",
        expected_route="docs",
        reference_sql=None,
        expected_tables=None,
        expected_docs=["refund-policy.md"],
    )
    result = _result()
    result["answer"]["route"]["kind"] = "docs"
    result["answer"]["sql_answer"] = None
    result["answer"]["doc_answer"] = {"answer": "Ten days.", "citations": [], "chunks": []}
    scored = run_eval.score_run(spec, result, _reference(sql=None))
    assert scored["citation_precision"] == 0.0
    assert "cited nothing" in scored["diagnosis"]


def test_keyword_coverage_is_case_insensitive_and_partial():
    spec = _spec(expected_contains=["Enterprise", "growth"])
    scored = run_eval.score_run(spec, _result(), _reference())
    assert scored["keyword_coverage"] == 0.5
    assert scored["missing_keywords"] == ["growth"]
    assert scored["theme"] == "answer_content"


def test_a_refusal_question_passes_on_the_words_it_must_say():
    spec = _spec(
        id="Q08",
        reference_sql=None,
        expects_refusal=True,
        expected_contains=["does not", "channel"],
    )
    result = _result()
    result["answer"]["answer"] = "The warehouse does not record an acquisition channel."
    scored = run_eval.score_run(spec, result, _reference(sql=None))
    assert scored["keyword_coverage"] == 1.0
    assert scored["passed"] is True


def test_a_harness_error_is_scored_rather_than_dropped():
    result = {"id": "Q01", "run": 1, "harness_error": "RuntimeError: boom", "wall_ms": 10}
    scored = run_eval.score_run(_spec(), result, _reference())
    assert scored["passed"] is False
    assert scored["match_type"] == "error"
    assert scored["theme"] == "engine_failure"


def test_repairs_are_counted_from_the_attempt_count():
    result = _result()
    result["answer"]["sql_answer"]["attempts"] = 2
    scored = run_eval.score_run(_spec(), result, _reference())
    assert scored["repaired"] is True


def test_stage_timings_sum_repeated_stages_and_drop_bookkeeping_steps():
    result = _result()
    result["answer"]["trace"].append({"step": "generate_sql", "detail": "retry", "ms": 1000})
    result["answer"]["trace"].append({"step": "parallel", "detail": "both ran", "ms": 9999})
    scored = run_eval.score_run(_spec(), result, _reference())
    assert scored["stage_ms"]["generate_sql"] == 5000
    assert "parallel" not in scored["stage_ms"]


# --- mismatch diagnosis -------------------------------------------------------


@pytest.mark.parametrize(
    ("generated", "reference", "theme"),
    [
        (1, 3, "aggregation_grain"),
        (800, 1, "aggregation_grain"),
        (2, 5, "missing_rows"),
        (3, 3, "filter_or_value"),
    ],
)
def test_row_counts_localise_the_mistake(generated, reference, theme):
    scored = {
        "match_type": "wrong",
        "generated_row_count": generated,
        "reference_row_count": reference,
    }
    assert run_eval._diagnose_result_mismatch(scored)[0] == theme


def test_disjoint_labels_beat_row_counts_and_name_the_wrong_column():
    """Q01 in the real set: grouped by churn_risk_band, which also returns three rows."""
    generated = [{"band": "high", "arr": 1.0}, {"band": "low", "arr": 2.0}]
    reference = [{"tier": "enterprise", "arr": 9.0}, {"tier": "starter", "arr": 8.0}]
    scored = {
        "match_type": "wrong",
        "generated_row_count": 2,
        "reference_row_count": 2,
        **run_eval._label_comparison(generated, reference),
    }
    assert scored["label_overlap"] == 0.0
    theme, diagnosis = run_eval._diagnose_result_mismatch(scored)
    assert theme == "wrong_dimension"
    assert "high" in diagnosis and "enterprise" in diagnosis


def test_key_labels_against_name_labels_are_a_projection_not_a_grouping_mistake():
    """Q03/Q10/Q27/Q28 in the real set: the right rows, shown by id instead of by name."""
    generated = [{"customer_id": "c00043", "arr": 1.0}, {"customer_id": "c00237", "arr": 2.0}]
    reference = [{"customer_name": "ewing-mendoza", "arr": 1.0}, {"customer_name": "x", "arr": 2.0}]
    scored = {
        "match_type": "wrong",
        "generated_row_count": 2,
        "reference_row_count": 2,
        **run_eval._label_comparison(generated, reference),
    }
    theme, diagnosis = run_eval._diagnose_result_mismatch(scored)
    assert theme == "identifier_projection"
    assert "c00043" in diagnosis


def test_the_same_months_in_two_formats_are_named_as_a_metric_artefact():
    """Q17 in the real set. Still a failure - the theme says who owns it, not that it passed."""
    generated = [{"month": "2026-01", "amount": 1.0}, {"month": "2026-02", "amount": 2.0}]
    reference = [
        {"month": "2026-01-01T00:00:00", "amount": 1.0},
        {"month": "2026-02-01T00:00:00", "amount": 2.0},
    ]
    scored = {
        "match_type": "wrong",
        "generated_row_count": 2,
        "reference_row_count": 2,
        **run_eval._label_comparison(generated, reference),
    }
    assert run_eval._diagnose_result_mismatch(scored)[0] == "date_representation"
    assert run_eval.THEME_OWNERS["date_representation"] == "this harness"


def test_unrelated_dates_are_not_excused_as_a_format_difference():
    generated = [{"month": "2025-01"}]
    reference = [{"month": "2026-07-01T00:00:00"}]
    scored = {
        "match_type": "wrong",
        "generated_row_count": 1,
        "reference_row_count": 1,
        **run_eval._label_comparison(generated, reference),
    }
    assert run_eval._diagnose_result_mismatch(scored)[0] == "wrong_dimension"


def test_an_empty_result_is_its_own_theme():
    scored = {"match_type": "wrong", "generated_row_count": 0, "reference_row_count": 22}
    theme, diagnosis = run_eval._diagnose_result_mismatch(scored)
    assert theme == "empty_result"
    assert "22" in diagnosis


def test_matching_labels_with_different_numbers_stay_a_value_error():
    generated = [{"tier": "enterprise", "arr": 1.0}]
    reference = [{"tier": "enterprise", "arr": 9.0}]
    scored = {
        "match_type": "wrong",
        "generated_row_count": 1,
        "reference_row_count": 1,
        **run_eval._label_comparison(generated, reference),
    }
    assert run_eval._diagnose_result_mismatch(scored)[0] == "filter_or_value"


def test_extra_rows_are_diagnosed_as_a_loose_filter():
    scored = {"match_type": "subset", "generated_row_count": 9, "reference_row_count": 3}
    theme, diagnosis = run_eval._diagnose_result_mismatch(scored)
    assert theme == "extra_rows"
    assert "6 more" in diagnosis


def test_every_theme_has_a_title_an_owner_and_a_standing_note():
    for theme in run_eval.THEME_TITLES:
        assert theme in run_eval.THEME_OWNERS
        assert theme in run_eval._THEME_NOTES


# --- aggregation --------------------------------------------------------------


def test_metrics_average_only_over_questions_that_declared_the_expectation():
    runs = [
        {
            "id": "Q01",
            "route_ok": True,
            "match_type": "exact",
            "table_recall": 1.0,
            "citation_precision": None,
            "citations": [],
            "cited_expected_doc": None,
            "keyword_coverage": None,
            "repaired": False,
            "latency_ms": 1000,
            "passed": True,
        },
        {
            "id": "Q19",
            "route_ok": True,
            "match_type": None,
            "table_recall": None,
            "citation_precision": 0.5,
            "citations": [{"doc": "a"}, {"doc": "b"}],
            "cited_expected_doc": True,
            "keyword_coverage": 1.0,
            "repaired": None,
            "latency_ms": 3000,
            "passed": False,
        },
    ]
    metrics = run_eval.aggregate(runs)
    assert metrics["execution_accuracy"] == 1.0
    assert metrics["execution_denominator"] == 1
    assert metrics["route_accuracy"] == 1.0
    assert metrics["citation_precision"] == 0.5
    assert metrics["citations_emitted"] == 2
    assert metrics["repair_denominator"] == 1
    assert metrics["pass_rate"] == 0.5
    assert metrics["latency_p50_ms"] == 1000
    assert metrics["latency_p95_ms"] == 3000


def test_percentiles_use_nearest_rank():
    values = [100, 200, 300, 400, 500, 600, 700, 800, 900, 1000]
    assert run_eval._percentile(values, 0.50) == 500
    assert run_eval._percentile(values, 0.95) == 1000
    assert run_eval._percentile([], 0.5) is None


# --- selection and rendering --------------------------------------------------


def test_filters_select_by_category_and_by_id():
    entries = [
        {"id": "Q01", "category": "sql_simple"},
        {"id": "Q19", "category": "docs"},
        {"id": "Q29", "category": "clarify"},
    ]
    assert [e["id"] for e in run_eval.select(entries, "docs", None)] == ["Q19"]
    assert [e["id"] for e in run_eval.select(entries, None, "q01,Q29")] == ["Q01", "Q29"]
    with pytest.raises(SystemExit):
        run_eval.select(entries, "nonexistent", None)


def _report(spec: dict, result: dict, reference: dict) -> dict:
    meta = {
        "finished_at": "2026-08-17T00:00:00+00:00",
        "questions": 1,
        "repeat": 1,
        "total_runs": 1,
        "concurrency": 4,
        "wall_s": 12.0,
        "provider": "ollama",
        "chat_model": "llama3",
        "embed_model": "nomic-embed-text",
        "max_rows": 500,
        "filters": {"only": None, "ids": None},
    }
    return run_eval.build_report([spec], [result], {spec["id"]: reference}, meta)


def test_the_scoreboard_carries_all_required_sections():
    report = _report(_spec(), _result(), _reference())
    rendered = run_eval.render_scoreboard(report)
    for heading in ("## 1. Headline", "## 2. By category", "## 4. Failures", "## 5. Failure"):
        assert heading in rendered
    assert "Failure analysis" in rendered
    assert "Spider" in rendered


def test_a_failure_puts_both_queries_and_a_diagnosis_in_the_scoreboard():
    spec = _spec()
    result = _result(rows=[{"tier": "enterprise", "total": 999.0}])
    report = _report(spec, result, _reference())
    rendered = run_eval.render_scoreboard(report)
    assert "Q01" in rendered
    assert "```sql" in rendered
    assert "select plan_tier, sum(arr)" in rendered  # the generated query
    assert "select 1" in rendered  # the reference query
    assert "Right shape" in rendered


def test_the_report_is_json_serialisable_and_keeps_one_entry_per_question():
    report = _report(_spec(), _result(), _reference())
    restored = json.loads(json.dumps(report, default=str))
    assert len(restored["questions"]) == 1
    assert restored["questions"][0]["runs"][0]["id"] == "Q01"
    assert restored["metrics"]["execution_accuracy"] == 1.0


def test_rediagnose_reattributes_a_saved_report_without_changing_its_measurements():
    report = _report(_spec(), _result(rows=[{"id": "c00043", "arr": 1.0}]), _reference())
    before = json.loads(json.dumps(report["metrics"], default=str))
    run = report["questions"][0]["runs"][0]
    run["theme"], run["diagnosis"] = "projection", "stale attribution"

    rediagnosed = run_eval.rediagnose(report)
    run = rediagnosed["questions"][0]["runs"][0]
    assert run["theme"] == "identifier_projection"
    assert rediagnosed["metrics"]["execution_accuracy"] == before["execution_accuracy"]
    assert rediagnosed["metrics"]["latency_p50_ms"] == before["latency_p50_ms"]


def test_rediagnose_leaves_a_passing_run_unlabelled():
    report = _report(_spec(), _result(), _reference())
    rediagnosed = run_eval.rediagnose(report)
    run = rediagnosed["questions"][0]["runs"][0]
    assert run["passed"] is True
    assert run["theme"] == ""


def test_a_local_provider_reports_no_usd_cost_rather_than_zero(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    run_eval.get_settings.cache_clear()
    try:
        cost = run_eval.usage_totals(
            [{"usage": [{"kind": "complete", "model": "llama3", "in_tokens": 10, "out_tokens": 5}]}]
        )
    finally:
        run_eval.get_settings.cache_clear()
    assert cost["usd_total_est"] is None
    assert cost["input_tokens_est"] == 10


def test_openai_usage_is_priced_from_the_token_estimate(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    run_eval.get_settings.cache_clear()
    try:
        cost = run_eval.usage_totals(
            [
                {
                    "usage": [
                        {
                            "kind": "complete",
                            "model": "gpt-4o-mini",
                            "in_tokens": 1_000_000,
                            "out_tokens": 1_000_000,
                        }
                    ]
                }
            ]
        )
    finally:
        run_eval.get_settings.cache_clear()
    assert cost["usd_total_est"] == pytest.approx(0.75)
