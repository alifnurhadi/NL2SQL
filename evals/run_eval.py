"""Run the golden set end to end, score it, and render the scoreboard.

    python evals/run_eval.py                    # all 30 questions
    python evals/run_eval.py --only sql_join    # one category
    python evals/run_eval.py --ids Q01,Q05      # specific questions
    python evals/run_eval.py --repeat 3         # variance across runs

What this measures is defined in `tasks/T26.md`; the headline number is execution
accuracy, the Spider benchmark's metric (Yu et al., 2018, "Spider: A Large-Scale
Human-Labeled Dataset for Complex and Cross-Domain Semantic Parsing and Text-to-SQL"):
the generated query is correct when its result set matches the reference query's result
set, regardless of how the SQL is written. Column names and column order are ignored for
the same reason - a model that aliases `sum(arr)` as `total` rather than `total_arr` has
not made a mistake, and penalising it would measure nothing about the system.

Three properties of this harness are deliberate:

- Questions run in separate processes. `engine.nl2sql`, `engine.rag` and `engine.router`
  all keep module-level state (trace ring buffers, the clarified-once memo), so two
  questions sharing an interpreter would interleave their traces and the second run of a
  repeated question would silently take a different routing path. Process isolation is
  what makes `--concurrency` and `--repeat` mean what they say.
- `results.json` is written before the scoreboard is rendered. A full run costs real
  minutes of model time; a formatting bug must not throw it away.
- Nothing here writes to `golden.yml`. Tuning the test set to the system is the one
  change that would make the whole artifact worthless.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import decimal
import json
import math
import re
import statistics
import sys
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import yaml
from rich.console import Console
from rich.progress import BarColumn, Progress, TextColumn, TimeElapsedColumn

from engine import llm
from engine.config import REPO_ROOT, get_db, get_settings

GOLDEN_PATH = REPO_ROOT / "evals" / "golden.yml"
RESULTS_PATH = REPO_ROOT / "evals" / "results.json"
SCOREBOARD_PATH = REPO_ROOT / "evals" / "scoreboard.md"

# Absolute tolerance on numeric cells, per the task spec. Money columns here are stored
# to two decimals, so anything closer than this is a rounding difference in the SQL, not
# a different answer.
FLOAT_TOLERANCE = 0.01

# Four questions in flight. The engines are network-bound on the provider, not CPU-bound,
# so the ceiling is whatever the provider will serve in parallel.
DEFAULT_CONCURRENCY = 4

# USD per million tokens, (input, output). Only consulted when the provider is openai;
# a local provider has no marginal cost and the scoreboard says so rather than printing
# a fabricated zero as though it were a measurement.
OPENAI_PRICES_USD_PER_MTOK: dict[str, tuple[float, float]] = {
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
    "gpt-4.1-mini": (0.40, 1.60),
    "text-embedding-3-small": (0.02, 0.0),
    "text-embedding-3-large": (0.13, 0.0),
}

# Failure themes, in the order a failure is attributed to them: the most upstream cause
# that explains the failure wins, because a question routed to the wrong engine tells you
# nothing about the SQL that engine did not write. Each theme carries the layer that owns
# the fix, which is the distinction the failure analysis exists to draw.
THEME_OWNERS: dict[str, str] = {
    "routing": "router prompt",
    "engine_failure": "system",
    "sql_generation": "model",
    "catalog_retrieval": "catalog",
    "aggregation_grain": "model",
    "empty_result": "model",
    "wrong_dimension": "catalog and model",
    "identifier_projection": "catalog",
    "date_representation": "this harness",
    "filter_or_value": "model",
    "extra_rows": "model",
    "missing_rows": "model",
    "projection": "model",
    "citation_grounding": "corpus and retrieval",
    "answer_content": "model",
}

THEME_TITLES: dict[str, str] = {
    "routing": "Routed to the wrong engine",
    "engine_failure": "Engine or setup failure",
    "sql_generation": "No executable SQL produced",
    "catalog_retrieval": "Catalog retrieval missed the table",
    "aggregation_grain": "Aggregation grain wrong",
    "empty_result": "Query returned no rows at all",
    "wrong_dimension": "Grouped or filtered on the wrong column",
    "identifier_projection": "Showed the key column instead of the name",
    "date_representation": "Same periods, different format",
    "filter_or_value": "Right labels, wrong numbers",
    "extra_rows": "Filter too loose (extra rows)",
    "missing_rows": "Filter too tight (missing rows)",
    "projection": "Wrong projection",
    "citation_grounding": "Citations not grounded in the expected document",
    "answer_content": "Answer omits what the question asked for",
}

# Surrogate keys as they appear in this warehouse: a short alphabetic prefix and digits
# (c00043, r001), or a bare integer id. Names never look like this.
_KEY_LIKE_RE = re.compile(r"^[a-z]{0,4}\d{3,}$")

# Anything opening with a four-digit year and a month.
_DATE_LIKE_RE = re.compile(r"^\d{4}-\d{2}")

console = Console()


# --- worker -------------------------------------------------------------------


def _warm_worker() -> None:
    """Open the catalog and both indexes once per worker process, not once per question."""
    from engine import agent

    agent.warm_up()


def run_question(payload: dict) -> dict:
    """Answer one question in this process and return the raw material for scoring.

    Runs in a worker process. Everything it returns must survive pickling, so the
    `AgentAnswer` comes back as a plain dict.
    """
    from engine import agent, llm, router

    # The router refuses to clarify the same question twice. Without this reset a
    # `--repeat 3` run would score one clarify and two fallbacks and call the difference
    # variance, when it is really the memo doing exactly what it was built to do.
    router.reset_clarify_memory()
    llm.drain_usage()

    started = time.perf_counter()
    try:
        answer = agent.ask(payload["question"])
    except Exception as exc:  # noqa: BLE001 - agent.ask should not raise; if it does, score it
        return {
            "id": payload["id"],
            "run": payload["run"],
            "harness_error": f"{type(exc).__name__}: {exc}",
            "wall_ms": int((time.perf_counter() - started) * 1000),
            "usage": llm.drain_usage(),
        }

    return {
        "id": payload["id"],
        "run": payload["run"],
        "answer": dataclasses.asdict(answer),
        "usage": llm.drain_usage(),
        "wall_ms": int((time.perf_counter() - started) * 1000),
    }


# --- result-set comparison ----------------------------------------------------


def _cell(value: Any) -> tuple[str, Any]:
    """Normalise one result cell into a comparable, sortable (tag, value) pair.

    The tag keeps types apart when a row is sorted, so column order can be discarded
    without letting a number and a string collide. Both sides of the comparison go
    through this function, including rows the engine already coerced, so the coercion
    has to be idempotent.
    """
    if value is None:
        return ("z", "")
    if isinstance(value, bool):
        return ("b", value)
    if isinstance(value, decimal.Decimal):
        return ("n", float(value))
    if isinstance(value, int | float):
        return ("n", float(value))
    if isinstance(value, dt.datetime | dt.date | dt.time):
        return ("s", value.isoformat())
    return ("s", str(value).strip().lower())


def _row_key(row: dict) -> tuple[tuple[str, Any], ...]:
    """A row as a sorted tuple of cells: column order and column names stop mattering."""
    return tuple(sorted((_cell(value) for value in row.values()), key=lambda c: (c[0], str(c[1]))))


def _cells_equal(left: tuple[str, Any], right: tuple[str, Any]) -> bool:
    if left[0] == "n" and right[0] == "n":
        return math.isclose(left[1], right[1], rel_tol=0.0, abs_tol=FLOAT_TOLERANCE)
    return left == right


def _rows_equal(left: tuple, right: tuple) -> bool:
    if len(left) != len(right):
        return False
    return all(_cells_equal(a, b) for a, b in zip(left, right, strict=True))


def compare_results(generated: list[dict], reference: list[dict]) -> str:
    """Classify a generated result set against the reference one.

    Returns `exact`, `subset` (every reference row is present, plus extras) or `wrong`.
    Matching is a multiset match, not a set match: duplicate rows are part of the answer.
    """
    gen = [_row_key(row) for row in generated]
    ref = [_row_key(row) for row in reference]

    if not ref:
        return "exact" if not gen else "wrong"

    unused = list(range(len(gen)))
    matched = 0
    for reference_row in ref:
        for position, index in enumerate(unused):
            if _rows_equal(gen[index], reference_row):
                matched += 1
                unused.pop(position)
                break

    if matched != len(ref):
        return "wrong"
    # Row count mismatch is never `exact`; the reference rows all being present is what
    # separates a query that over-returned from one that answered a different question.
    return "exact" if len(gen) == len(ref) else "subset"


def reference_rows(sql: str) -> tuple[list[dict], str | None]:
    """Execute a reference query read-only and return (rows, error)."""
    connection = get_db()
    try:
        connection.execute("set search_path = 'marts'")
        cursor = connection.execute(sql)
        columns = [description[0] for description in cursor.description or []]
        return [dict(zip(columns, record, strict=False)) for record in cursor.fetchall()], None
    except Exception as exc:  # noqa: BLE001 - a broken reference must not abort the run
        return [], f"{type(exc).__name__}: {exc}"
    finally:
        connection.close()


# --- scoring ------------------------------------------------------------------


def _label_comparison(generated: list[dict], reference: list[dict]) -> dict:
    """Compare the non-numeric cells of two result sets.

    Row counts alone cannot tell a query that grouped by the wrong column from one that
    summed the wrong column: both come back with the right number of rows. The labels
    can. When the generated result groups by `churn_risk_band` and the reference groups
    by `plan_tier`, the two label sets share nothing, and that is a different bug with a
    different fix from a measure column picked wrong.
    """
    gen = {cell[1] for row in generated for cell in map(_cell, row.values()) if cell[0] == "s"}
    ref = {cell[1] for row in reference for cell in map(_cell, row.values()) if cell[0] == "s"}
    return {
        "generated_labels": sorted(gen)[:10],
        "reference_labels": sorted(ref)[:10],
        "label_overlap": round(len(gen & ref) / len(ref), 4) if ref else None,
    }


def _stage_timings(trace: list[dict]) -> dict[str, int]:
    """Milliseconds per stage. Repeated stages (a repair loop) are summed."""
    timings: dict[str, int] = defaultdict(int)
    for step in trace:
        name = str(step.get("step"))
        if name in {"parallel", "error"}:
            continue
        timings[name] += int(step.get("ms") or 0)
    return dict(timings)


def _retrieved_tables(trace: list[dict]) -> list[str]:
    for step in trace:
        if step.get("step") == "retrieve_tables":
            return [str(name) for name in (step.get("payload") or {}).get("tables") or []]
    return []


def _error_step(trace: list[dict]) -> str | None:
    for step in reversed(trace):
        if step.get("step") == "error":
            return str(step.get("detail") or "")
    return None


def score_run(spec: dict, result: dict, reference: dict) -> dict:
    """Score one answered question against its golden entry.

    Every check is optional and reports `None` when the golden entry does not declare the
    expectation it needs. A metric averaged over questions that never claimed to be
    measured by it is not a metric.
    """
    scored: dict[str, Any] = {
        "id": spec["id"],
        "run": result["run"],
        "category": spec["category"],
        "latency_ms": result.get("wall_ms", 0),
    }

    if result.get("harness_error"):
        scored.update(
            {
                "route": None,
                "route_ok": False,
                "match_type": "error",
                "passed": False,
                "error": result["harness_error"],
                "stage_ms": {},
                "theme": "engine_failure",
                "diagnosis": f"The harness could not run this question: {result['harness_error']}",
            }
        )
        return scored

    answer = result["answer"]
    trace = answer.get("trace") or []
    sql_answer = answer.get("sql_answer")
    doc_answer = answer.get("doc_answer")
    answer_text = str(answer.get("answer") or "")

    scored["route"] = answer["route"]["kind"]
    scored["route_ok"] = scored["route"] == spec["expected_route"]
    scored["latency_ms"] = int(answer.get("latency_ms") or result.get("wall_ms", 0))
    scored["stage_ms"] = _stage_timings(trace)
    scored["error"] = _error_step(trace) or (sql_answer or {}).get("error")
    scored["answer"] = answer_text

    # Retrieval recall.
    retrieved = _retrieved_tables(trace)
    scored["retrieved_tables"] = retrieved
    expected_tables = [str(name) for name in spec.get("expected_tables") or []]
    if expected_tables:
        hits = [name for name in expected_tables if name in retrieved]
        scored["table_recall"] = len(hits) / len(expected_tables)
        scored["missing_tables"] = [name for name in expected_tables if name not in retrieved]
    else:
        scored["table_recall"] = None
        scored["missing_tables"] = []

    # Execution accuracy.
    scored["generated_sql"] = (sql_answer or {}).get("sql")
    scored["attempts"] = (sql_answer or {}).get("attempts")
    scored["repaired"] = None if scored["attempts"] is None else scored["attempts"] > 1
    generated_rows = (sql_answer or {}).get("rows") or []
    scored["generated_row_count"] = len(generated_rows) if sql_answer else None

    if reference.get("sql"):
        scored["reference_row_count"] = len(reference["rows"])
        if reference.get("error"):
            scored["match_type"] = "error"
        elif not sql_answer or not scored["generated_sql"]:
            scored["match_type"] = "error"
        else:
            scored["match_type"] = compare_results(generated_rows, reference["rows"])
        if scored["match_type"] in {"wrong", "subset"}:
            scored.update(_label_comparison(generated_rows, reference["rows"]))
    else:
        scored["match_type"] = None
        scored["reference_row_count"] = None

    # Citation precision.
    expected_docs = [str(name) for name in spec.get("expected_docs") or []]
    citations = [dict(citation) for citation in (doc_answer or {}).get("citations") or []]
    scored["citations"] = [
        {"doc": citation.get("doc"), "section": citation.get("section")} for citation in citations
    ]
    if expected_docs:
        on_target = [c for c in citations if str(c.get("doc")) in expected_docs]
        scored["citation_precision"] = len(on_target) / len(citations) if citations else 0.0
        scored["cited_expected_doc"] = bool(on_target)
    else:
        scored["citation_precision"] = None
        scored["cited_expected_doc"] = None

    # Answer keyword coverage.
    expected_contains = [str(text) for text in spec.get("expected_contains") or []]
    if expected_contains:
        lowered = answer_text.lower()
        missing = [text for text in expected_contains if text.lower() not in lowered]
        scored["keyword_coverage"] = 1.0 - len(missing) / len(expected_contains)
        scored["missing_keywords"] = missing
    else:
        scored["keyword_coverage"] = None
        scored["missing_keywords"] = []

    scored["passed"] = _passed(scored)
    theme, diagnosis = _diagnose(spec, scored, reference)
    scored["theme"] = theme
    scored["diagnosis"] = diagnosis
    return scored


def _passed(scored: dict) -> bool:
    """Whether every check the golden entry declared came out clean.

    Table recall gates the verdict only when there is no reference query. When the result
    set can be compared, the result set is the better evidence: a query that returns the
    reference rows exactly did find its way to the data, and failing it because the
    `expected_tables` annotation named a table the model reached another way would be
    scoring the annotation rather than the system.
    """
    if not scored["route_ok"]:
        return False
    if scored["match_type"] is not None and scored["match_type"] != "exact":
        return False
    if scored["match_type"] is None and scored["table_recall"] not in (None, 1.0):
        return False
    if scored["citation_precision"] is not None and scored["citation_precision"] < 1.0:
        return False
    if scored["keyword_coverage"] is not None and scored["keyword_coverage"] < 1.0:
        return False
    return True


def _diagnose(spec: dict, scored: dict, reference: dict) -> tuple[str, str]:
    """Name the most upstream cause of a failure, in one line."""
    if scored["passed"]:
        return ("", "")

    if not scored["route_ok"]:
        return (
            "routing",
            f"Routed to {scored['route']} but this is a {spec['expected_route']} question, "
            "so the engine that could answer it never ran.",
        )

    if scored["match_type"] == "error":
        if reference.get("error"):
            return ("engine_failure", f"The reference query itself failed: {reference['error']}")
        return (
            "sql_generation",
            f"No executable query after {scored.get('attempts')} attempt(s): "
            f"{_short(scored.get('error') or 'the engine returned no SQL')}",
        )

    if scored["match_type"] in {"wrong", "subset"}:
        return _diagnose_result_mismatch(scored)

    if scored["table_recall"] not in (None, 1.0):
        return (
            "catalog_retrieval",
            f"Retrieval never surfaced {', '.join(scored['missing_tables'])}; it returned "
            f"{', '.join(scored['retrieved_tables']) or 'nothing'}.",
        )

    if scored["citation_precision"] is not None and scored["citation_precision"] < 1.0:
        cited = sorted({str(c["doc"]) for c in scored["citations"]})
        expected = ", ".join(str(name) for name in spec.get("expected_docs") or [])
        if not cited:
            return (
                "citation_grounding",
                f"The answer cited nothing; it was expected to cite {expected}.",
            )
        return (
            "citation_grounding",
            f"Cited {', '.join(cited)} rather than {expected}.",
        )

    if scored["keyword_coverage"] is not None and scored["keyword_coverage"] < 1.0:
        return (
            "answer_content",
            f"The answer never says {', '.join(repr(k) for k in scored['missing_keywords'])}.",
        )

    return ("engine_failure", _short(scored.get("error") or "Failed with no recorded cause."))


def _looks_like_keys(labels: list[str]) -> bool:
    """Whether a label set reads as surrogate keys rather than as names.

    `c00043`, `r001`: a short prefix and digits. The distinction matters because a query
    that returned `customer_id` where the reference returns `customer_name` found exactly
    the right rows and displayed the wrong column, which is a catalog problem - the
    catalog never says which column a human should be shown - and not a query problem.
    """
    if not labels:
        return False
    return sum(1 for label in labels if _KEY_LIKE_RE.match(label)) >= 0.8 * len(labels)


def _same_periods_written_differently(generated: list[str], reference: list[str]) -> bool:
    """Whether two date-like label sets denote the same periods in different formats.

    `2026-01` against `2026-01-01T00:00:00`: a month truncation formatted as a string on
    one side and left as a date on the other. Reported as its own theme rather than
    quietly passed - loosening the comparison to accept a reformatted value is how a
    result-set metric stops catching genuinely wrong queries.
    """
    if len(generated) != len(reference) or not generated:
        return False
    if not all(_DATE_LIKE_RE.match(label) for label in generated + reference):
        return False
    pairs = zip(sorted(generated), sorted(reference), strict=True)
    return all(left.startswith(right) or right.startswith(left) for left, right in pairs)


def _diagnose_result_mismatch(scored: dict) -> tuple[str, str]:
    """Separate the ways a query that ran can still be the wrong query.

    Row counts are the strongest available signal without re-parsing the SQL: a query
    that returns one row where the reference returns three collapsed a group, and one
    that returns more rows than the reference left a filter off. Where row counts agree,
    the labels decide - see `_label_comparison`.
    """
    generated = scored["generated_row_count"] or 0
    expected = scored["reference_row_count"] or 0
    overlap = scored.get("label_overlap")
    gen_labels = [str(label) for label in scored.get("generated_labels") or []]
    ref_labels = [str(label) for label in scored.get("reference_labels") or []]

    if generated == 0 and expected > 0:
        return (
            "empty_result",
            f"Returned nothing where the answer is {expected} rows: the filter matched no "
            "row at all, which is a different mistake from filtering too tightly.",
        )

    if overlap == 0.0 and gen_labels and ref_labels:
        if _same_periods_written_differently(gen_labels, ref_labels):
            return (
                "date_representation",
                f"The same periods in a different format: {gen_labels[0]} against "
                f"{ref_labels[0]}. The rows line up and the comparison still counts it "
                "wrong, because it compares values, not intentions.",
            )
        if _looks_like_keys(gen_labels) and not _looks_like_keys(ref_labels):
            return (
                "identifier_projection",
                f"Selected the key column, not the name: it returned {gen_labels[0]} where "
                f"the answer reads {ref_labels[0]}.",
            )
        return (
            "wrong_dimension",
            f"Grouped or filtered on a different column: it returned "
            f"{', '.join(gen_labels[:4])} where the answer is about "
            f"{', '.join(ref_labels[:4])}.",
        )
    if scored["match_type"] == "subset":
        return (
            "extra_rows",
            f"Every expected row is there, plus {generated - expected} more: the filter is "
            "looser than the question asked for.",
        )
    if generated == expected:
        return (
            "filter_or_value",
            f"Right shape ({generated} rows) and matching labels but different numbers: the "
            "measure column, a filter or a join multiplied the values.",
        )
    if generated < expected:
        if generated <= 1 < expected:
            return (
                "aggregation_grain",
                f"Returned {generated} row(s) against {expected}: the grouping column was "
                "dropped, so the answer aggregates the whole table - or the groups were "
                "pivoted into columns of one row, which reads correctly and compares wrong.",
            )
        return (
            "missing_rows",
            f"Returned {generated} rows against {expected}: over-filtered, or an inner join "
            "dropped rows the reference keeps.",
        )
    if expected <= 1 < generated:
        return (
            "aggregation_grain",
            f"Returned {generated} rows where the answer is {expected}: aggregated at the "
            "wrong grain, or not aggregated at all.",
        )
    return (
        "projection",
        f"Returned {generated} rows against {expected} with no row matching: the query "
        "answers a different question.",
    )


def _short(text: str, limit: int = 160) -> str:
    collapsed = " ".join(str(text).split())
    return collapsed if len(collapsed) <= limit else collapsed[: limit - 1] + "..."


# --- aggregation --------------------------------------------------------------


def _mean(values: list[float]) -> float | None:
    return round(statistics.fmean(values), 4) if values else None


def _percentile(values: list[int], fraction: float) -> int | None:
    """Nearest-rank percentile. Interpolation over 30 samples would invent precision."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(fraction * len(ordered)))
    return int(ordered[rank - 1])


def aggregate(runs: list[dict]) -> dict:
    """Roll per-run scores into the headline metrics."""
    # Route accuracy is measured over every run, including one that died before routing:
    # a question the harness could not route did not route correctly.
    execution = [run for run in runs if run.get("match_type") is not None]
    recalls = [run["table_recall"] for run in runs if run.get("table_recall") is not None]
    coverage = [run["keyword_coverage"] for run in runs if run.get("keyword_coverage") is not None]
    repairable = [run for run in runs if run.get("repaired") is not None]
    latencies = [int(run.get("latency_ms") or 0) for run in runs]

    citation_hits = 0
    citation_total = 0
    doc_questions = 0
    doc_questions_grounded = 0
    for run in runs:
        if run.get("citation_precision") is None:
            continue
        doc_questions += 1
        doc_questions_grounded += 1 if run.get("cited_expected_doc") else 0
        citations = run.get("citations") or []
        citation_total += len(citations)
        citation_hits += round(run["citation_precision"] * len(citations))

    return {
        "questions": len({run["id"] for run in runs}),
        "runs": len(runs),
        "pass_rate": _mean([1.0 if run.get("passed") else 0.0 for run in runs]),
        "execution_accuracy": _mean(
            [1.0 if run["match_type"] == "exact" else 0.0 for run in execution]
        ),
        "execution_denominator": len(execution),
        "route_accuracy": _mean([1.0 if run.get("route_ok") else 0.0 for run in runs]),
        "table_retrieval_recall": _mean(recalls),
        "citation_precision": round(citation_hits / citation_total, 4) if citation_total else None,
        "citations_emitted": citation_total,
        "grounded_doc_questions": (
            round(doc_questions_grounded / doc_questions, 4) if doc_questions else None
        ),
        "answer_keyword_coverage": _mean(coverage),
        "repair_rate": _mean([1.0 if run["repaired"] else 0.0 for run in repairable]),
        "repair_denominator": len(repairable),
        "latency_p50_ms": _percentile(latencies, 0.50),
        "latency_p95_ms": _percentile(latencies, 0.95),
        "latency_mean_ms": int(statistics.fmean(latencies)) if latencies else None,
        "match_types": {
            name: sum(1 for run in execution if run["match_type"] == name)
            for name in ("exact", "subset", "wrong", "error")
        },
    }


def stage_latencies(runs: list[dict]) -> list[dict]:
    """p50 and p95 per pipeline stage, over the runs that actually reached the stage."""
    by_stage: dict[str, list[int]] = defaultdict(list)
    for run in runs:
        for stage, ms in (run.get("stage_ms") or {}).items():
            by_stage[stage].append(int(ms))

    order = [
        "route",
        "retrieve_tables",
        "generate_sql",
        "validate_sql",
        "execute_sql",
        "repair",
        "explain",
        "retrieve_chunks",
        "answer_docs",
        "synthesize",
        "clarify",
    ]
    rows = []
    for stage in sorted(by_stage, key=lambda name: order.index(name) if name in order else 99):
        values = by_stage[stage]
        rows.append(
            {
                "stage": stage,
                "calls": len(values),
                "p50_ms": _percentile(values, 0.50),
                "p95_ms": _percentile(values, 0.95),
            }
        )
    return rows


def usage_totals(results: list[dict]) -> dict:
    """Estimated tokens and, on a billed provider, estimated USD."""
    settings = get_settings()
    provider = settings.llm_provider
    in_tokens = out_tokens = calls = cached_embeds = 0
    usd = 0.0
    priced = True

    for result in results:
        for record in result.get("usage") or []:
            calls += 1
            cached_embeds += int(record.get("cached_texts") or 0)
            in_tokens += int(record.get("in_tokens") or 0)
            out_tokens += int(record.get("out_tokens") or 0)
            if provider != "openai":
                continue
            price = OPENAI_PRICES_USD_PER_MTOK.get(str(record.get("model")))
            if price is None:
                priced = False
                continue
            usd += (record["in_tokens"] * price[0] + record["out_tokens"] * price[1]) / 1_000_000

    runs = max(len(results), 1)
    return {
        "provider": provider,
        "provider_calls": calls,
        "input_tokens_est": in_tokens,
        "output_tokens_est": out_tokens,
        "tokens_per_question_est": round((in_tokens + out_tokens) / runs),
        "cached_embeddings": cached_embeds,
        "usd_total_est": round(usd, 4) if provider == "openai" and priced else None,
        "usd_per_question_est": round(usd / runs, 5) if provider == "openai" and priced else None,
    }


# --- scoreboard ---------------------------------------------------------------


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def _ms(value: int | None) -> str:
    return "n/a" if value is None else f"{value:,}"


def _table(headers: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    lines += ["| " + " | ".join(row) + " |" for row in rows]
    return "\n".join(lines)


def render_scoreboard(report: dict) -> str:
    """Render the whole scoreboard. Section 4 is the one that matters."""
    metrics = report["metrics"]
    meta = report["run"]
    questions = report["questions"]
    runs = [run for question in questions for run in question["runs"]]

    parts = [
        "# InsightLayer eval scoreboard",
        "",
        f"Generated {meta['finished_at']} from `evals/golden.yml`.",
        "",
        f"- {meta['questions']} question(s) x {meta['repeat']} run(s) "
        f"= {meta['total_runs']} answered, {meta['concurrency']} at a time",
        f"- Provider `{meta['provider']}`, chat model `{meta['chat_model']}`, "
        f"embedding model `{meta['embed_model']}`",
        f"- Wall clock {meta['wall_s']:.1f}s",
        "",
        "## 1. Headline",
        "",
        _table(
            ["Metric", "Value", "Measured over"],
            [
                [
                    "**Execution accuracy**",
                    f"**{_pct(metrics['execution_accuracy'])}**",
                    f"{metrics['execution_denominator']} runs with a reference query",
                ],
                ["Route accuracy", _pct(metrics["route_accuracy"]), f"{metrics['runs']} runs"],
                [
                    "Citation precision",
                    _pct(metrics["citation_precision"]),
                    f"{metrics['citations_emitted']} emitted citations",
                ],
                [
                    "p50 latency",
                    f"{_ms(metrics['latency_p50_ms'])} ms",
                    f"{metrics['runs']} runs",
                ],
                [
                    "Table retrieval recall",
                    _pct(metrics["table_retrieval_recall"]),
                    "runs with expected_tables",
                ],
                [
                    "Answer keyword coverage",
                    _pct(metrics["answer_keyword_coverage"]),
                    "runs with expected_contains",
                ],
                [
                    "Repair rate",
                    _pct(metrics["repair_rate"]),
                    f"{metrics['repair_denominator']} runs that generated SQL",
                ],
                [
                    "Fully passing questions",
                    _pct(metrics["pass_rate"]),
                    "every declared check clean",
                ],
                ["p95 latency", f"{_ms(metrics['latency_p95_ms'])} ms", f"{metrics['runs']} runs"],
            ],
        ),
        "",
        "Execution accuracy is the Spider benchmark metric: the generated query counts as "
        "correct when its result set matches the reference query's, compared as sorted "
        "tuples with numeric tolerance 0.01. Column names and column order are ignored.",
        "",
        "Result-set outcomes: "
        + ", ".join(f"{count} {name}" for name, count in metrics["match_types"].items())
        + " (`subset` returned every expected row plus extras, so it is a failure).",
        "",
        "## 2. By category",
        "",
        _category_table(questions),
        "",
        "## 3. Latency and cost",
        "",
        _table(
            ["Stage", "Calls", "p50 ms", "p95 ms"],
            [
                [row["stage"], str(row["calls"]), _ms(row["p50_ms"]), _ms(row["p95_ms"])]
                for row in report["stages"]
            ],
        ),
        "",
        _cost_block(report["cost"]),
        "",
        "## 4. Failures",
        "",
    ]

    failures = [run for run in runs if not run.get("passed")]
    if not failures:
        parts += ["Every question passed every declared check.", ""]
    else:
        parts += [
            _table(
                ["ID", "Category", "Route", "Result", "Diagnosis"],
                [
                    [
                        run["id"],
                        run["category"],
                        f"{run.get('route')} (want {_expected_route(questions, run['id'])})",
                        str(run.get("match_type") or "-"),
                        run["diagnosis"],
                    ]
                    for run in failures
                ],
            ),
            "",
            "### Failed queries",
            "",
        ]
        parts += _failure_details(questions, failures)

    parts += ["## 5. Failure analysis", "", _failure_analysis(failures, questions), ""]
    parts += [_caveats(report)]
    return "\n".join(parts).rstrip() + "\n"


def _expected_route(questions: list[dict], question_id: str) -> str:
    for question in questions:
        if question["id"] == question_id:
            return str(question["expected_route"])
    return "?"


def _category_table(questions: list[dict]) -> str:
    by_category: dict[str, list[dict]] = defaultdict(list)
    for question in questions:
        by_category[question["category"]].extend(question["runs"])

    rows = []
    for category in sorted(by_category):
        runs = by_category[category]
        metrics = aggregate(runs)
        rows.append(
            [
                category,
                str(len({run["id"] for run in runs})),
                _pct(metrics["pass_rate"]),
                _pct(metrics["route_accuracy"]),
                _pct(metrics["execution_accuracy"]),
                _pct(metrics["table_retrieval_recall"]),
                _pct(metrics["citation_precision"]),
                _ms(metrics["latency_p50_ms"]),
            ]
        )
    return _table(
        ["Category", "Q", "Pass", "Route", "Exec acc", "Table recall", "Cite prec", "p50 ms"],
        rows,
    )


def _cost_block(cost: dict) -> str:
    lines = [
        f"- {cost['provider_calls']} provider call(s), "
        f"~{cost['input_tokens_est']:,} input and ~{cost['output_tokens_est']:,} output tokens "
        f"(estimated at {llm.CHARS_PER_TOKEN} chars per token; neither provider returns a "
        "token count through this path)",
        f"- ~{cost['tokens_per_question_est']:,} tokens per question run",
        f"- {cost['cached_embeddings']} embedding(s) served from the on-disk cache, unbilled",
    ]
    if cost["usd_total_est"] is None:
        lines.append(
            f"- Provider `{cost['provider']}` runs locally, so there is no marginal USD cost "
            "to report. The token estimate above is what a hosted provider would bill."
        )
    else:
        lines.append(
            f"- Estimated **${cost['usd_total_est']:.4f}** for this run, "
            f"${cost['usd_per_question_est']:.5f} per question"
        )
    return "\n".join(lines)


def _failure_details(questions: list[dict], failures: list[dict]) -> list[str]:
    """One block per failed run carrying the generated and the reference SQL verbatim."""
    specs = {question["id"]: question for question in questions}
    parts: list[str] = []
    for run in failures:
        spec = specs[run["id"]]
        parts += [
            f"**{run['id']} ({run['category']})** - {spec['question']}",
            "",
            f"*{run['diagnosis']}*",
            "",
        ]
        if run.get("generated_sql"):
            parts += [
                f"Generated ({run.get('generated_row_count')} rows, "
                f"{run.get('attempts')} attempt(s)):",
                "",
                "```sql",
                str(run["generated_sql"]).strip(),
                "```",
                "",
            ]
        else:
            parts += ["Generated: no query was produced.", ""]

        if spec.get("reference_sql"):
            parts += [
                f"Reference ({run.get('reference_row_count')} rows):",
                "",
                "```sql",
                str(spec["reference_sql"]).strip(),
                "```",
                "",
            ]
        else:
            parts += ["Reference: none - this question is not scored on a result set.", ""]
    return parts


def _failure_analysis(failures: list[dict], questions: list[dict]) -> str:
    """Group failures by cause and name which layer owns each one.

    The grouping is derived from the run data, not written by hand, so it cannot drift
    from the numbers above it. What a reader should take from it is the owner column:
    a catalog gap and a model mistake are fixed in completely different places.
    """
    if not failures:
        return (
            "No failures in this run. The set still contains questions the system is "
            "expected to get wrong (Q08 has no answer in the warehouse); if none of them "
            "failed here, re-read the pass conditions before believing it."
        )

    by_theme: dict[str, list[dict]] = defaultdict(list)
    for run in failures:
        by_theme[run["theme"] or "engine_failure"].append(run)

    lines = [
        _table(
            ["Theme", "Failures", "Questions", "Owned by"],
            [
                [
                    THEME_TITLES.get(theme, theme),
                    str(len(runs)),
                    ", ".join(sorted({run["id"] for run in runs})),
                    THEME_OWNERS.get(theme, "unknown"),
                ]
                for theme, runs in sorted(by_theme.items(), key=lambda kv: -len(kv[1]))
            ],
        ),
        "",
    ]

    for theme, runs in sorted(by_theme.items(), key=lambda kv: -len(kv[1])):
        lines += [
            f"### {THEME_TITLES.get(theme, theme)} ({len(runs)}) - {THEME_OWNERS.get(theme, '?')}",
            "",
            _THEME_NOTES.get(theme, "No standing note for this theme."),
            "",
        ]
        for run in runs:
            lines.append(f"- `{run['id']}` {run['diagnosis']}")
        lines.append("")

    lines += [
        "### Question set integrity",
        "",
        f"No question was removed or edited for this run; all {len(questions)} entries in "
        "`golden.yml` are scored as written. A question that is genuinely unfair should be "
        "deleted and the deletion recorded here, never quietly reworded until it passes.",
    ]
    return "\n".join(lines)


# Standing notes per theme: what this class of failure means and where the fix belongs.
# Written once, not regenerated per run, because the meaning of a theme does not change
# between runs - only which questions land in it does.
_THEME_NOTES: dict[str, str] = {
    "routing": (
        "The router chose the wrong engine, so nothing downstream had a chance. These are "
        "prompt problems in `prompts/router.md`, not model capability problems: the "
        "question either names a document while asking for rows, or asks for a measure "
        "without naming one. Fixing them means adding a discriminating rule, and every "
        "rule added risks pulling a currently correct question the other way."
    ),
    "engine_failure": (
        "The pipeline broke rather than answered: a missing index, an unreachable "
        "provider, or a reference query that no longer runs against the warehouse. These "
        "are setup failures and say nothing about answer quality until they are cleared."
    ),
    "sql_generation": (
        "Three attempts produced nothing the guard and the database would both accept. "
        "The repair loop feeds the error back verbatim, so a question that still fails "
        "here is one where the model cannot use the error - usually a column it keeps "
        "inventing, or a join it cannot express against the schema it was shown."
    ),
    "catalog_retrieval": (
        "The right table was never put in front of the model, so the query it wrote was "
        "the best available answer to a question about the wrong tables. This is a "
        "`catalog/semantic.yml` problem: the table's description and synonym list do not "
        "contain the vocabulary the question uses. It is the cheapest class to fix."
    ),
    "aggregation_grain": (
        "The query ran and the columns are plausible, but it aggregates at the wrong "
        "level - a group-by dropped, or added where the question wanted one number. The "
        "catalog states each table's grain; this is the model not applying it."
    ),
    "empty_result": (
        "The query was accepted, ran, and matched nothing. Almost always a predicate "
        "written against a value or a table shape that does not exist - filtering a fact "
        "table for the rows it does not store, rather than looking for their absence."
    ),
    "identifier_projection": (
        "The rows are right and the column shown is the key rather than the name. This is "
        "the clearest catalog gap the run surfaces: `catalog/semantic.yml` describes every "
        "column but never says which one a person should be shown for an entity, so the "
        "model picks the column it grouped by. One `display_column` per table would close "
        "the whole class, and it is a deterministic fix rather than a prompt experiment."
    ),
    "date_representation": (
        "The query found the same periods and wrote them differently - a month formatted "
        "as a string against a truncated date. These are counted as failures on purpose. "
        "Accepting them would mean comparing values loosely enough that genuinely wrong "
        "numbers start passing too, and the honest place to record the cost is here, in "
        "the analysis, rather than by weakening the metric until the score improves."
    ),
    "wrong_dimension": (
        "The query aggregated a real measure over the wrong dimension - the labels it "
        "returned share nothing with the expected ones. Two causes look identical from "
        "here and are told apart by reading the retrieved tables: either the catalog gave "
        "the model several plausible grouping columns with overlapping descriptions, or "
        "the model picked the first categorical column it saw. The catalog side is the "
        "one worth fixing first, because it is deterministic."
    ),
    "filter_or_value": (
        "The result groups by the right thing and reports different numbers. Usually a "
        "filter value that does not exist in the column ('EMEA' against a lowercased "
        "region), or the neighbouring measure column picked instead of the one asked for."
    ),
    "extra_rows": (
        "Every expected row came back plus extras, so the query understood the entity and "
        "not the qualifier. Under a metric that only checked overlap this would score as "
        "a pass, which is exactly why row count mismatch is a failure here."
    ),
    "missing_rows": (
        "Fewer rows than the reference: an over-tight filter, or an inner join where the "
        "warehouse has orphan keys. The warehouse deliberately retains orphan invoice and "
        "payment rows, so join direction is a real source of quiet row loss."
    ),
    "projection": (
        "The query answers a different question from the one asked. Nothing lines up, so "
        "row counts cannot localise the mistake - read the two queries side by side."
    ),
    "citation_grounding": (
        "The answer is not traceable to the document it should have come from. Either the "
        "retrieved chunk came from a neighbouring policy document, or the model wrote a "
        "citation whose section does not resolve to a real chunk and it was dropped. A "
        "grounded answer with no citation is not grounded as far as a reader is concerned."
    ),
    "answer_content": (
        "The pipeline found the right material and the prose did not carry it through. "
        "This is the synthesis and explanation layer, not retrieval: the figure or the "
        "term the question asked about is missing from the sentence the user reads."
    ),
}


def _caveats(report: dict) -> str:
    return "\n".join(
        [
            "## 6. What this scoreboard does not measure",
            "",
            "- **Prose quality.** Keyword coverage checks that a string appears, not that "
            "the sentence around it is true or useful.",
            "- **Partial SQL credit.** A query is exact or it is not. A near-miss that "
            "differs by one row scores the same as a query about the wrong table.",
            "- **Citation recall.** Precision measures whether emitted citations point at "
            "the expected document; it does not penalise an answer that cites one "
            "relevant passage and ignores three others.",
            "- **Uncontended latency.** Every latency here was measured with "
            f"{report['run']['concurrency']} questions in flight against one provider. A "
            "local Ollama serves generations more or less one at a time, so per-question "
            "latency scales with concurrency and these figures are several times the "
            "single-question number `make ask` shows. Compare runs at equal concurrency, "
            "and read the wall clock for throughput.",
            "- **Determinism.** Temperature is 0.0 everywhere, but a local model is not "
            f"bit-reproducible. This run used --repeat {report['run']['repeat']}; use a "
            "higher value before reading a single-point change as a real one.",
            "- **Token counts.** Estimated at four characters per token from the text "
            "actually sent and received, not reported by the provider.",
        ]
    )


# --- run ----------------------------------------------------------------------


def load_golden(path: Path = GOLDEN_PATH) -> list[dict]:
    entries = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(entries, list) or not entries:
        raise ValueError(f"{path} did not parse as a non-empty list of questions.")
    return entries


def select(entries: list[dict], only: str | None, ids: str | None) -> list[dict]:
    selected = entries
    if only:
        wanted = {name.strip().lower() for name in only.split(",") if name.strip()}
        selected = [entry for entry in selected if str(entry["category"]).lower() in wanted]
    if ids:
        wanted = {name.strip().upper() for name in ids.split(",") if name.strip()}
        selected = [entry for entry in selected if str(entry["id"]).upper() in wanted]
    if not selected:
        raise SystemExit("No questions matched the --only/--ids filters.")
    return selected


def execute_references(entries: list[dict]) -> dict[str, dict]:
    """Run every reference query once, up front, and reuse the rows for every run."""
    references: dict[str, dict] = {}
    for entry in entries:
        sql = entry.get("reference_sql")
        if not sql:
            references[entry["id"]] = {"sql": None, "rows": [], "error": None}
            continue
        rows, error = reference_rows(str(sql))
        if error:
            console.print(f"[red]Reference query for {entry['id']} failed: {error}[/red]")
        references[entry["id"]] = {"sql": str(sql), "rows": rows, "error": error}
    return references


def answer_all(entries: list[dict], repeat: int, concurrency: int) -> list[dict]:
    """Answer every question `repeat` times, `concurrency` in flight, with a progress bar."""
    payloads = [
        {"id": entry["id"], "question": entry["question"], "run": run_index}
        for run_index in range(1, repeat + 1)
        for entry in entries
    ]
    results: list[dict] = []

    with Progress(
        TextColumn("[bold blue]{task.description}"),
        BarColumn(),
        TextColumn("{task.completed}/{task.total}"),
        TimeElapsedColumn(),
        console=console,
    ) as progress:
        task = progress.add_task("answering", total=len(payloads))
        if concurrency <= 1:
            _warm_worker()
            for payload in payloads:
                results.append(run_question(payload))
                progress.update(task, advance=1, description=f"answered {payload['id']}")
            return results

        # as_completed rather than map: a question that takes three minutes must not hold
        # the bar still while four others finish behind it.
        with ProcessPoolExecutor(max_workers=concurrency, initializer=_warm_worker) as pool:
            futures = {pool.submit(run_question, payload): payload for payload in payloads}
            for future in as_completed(futures):
                payload = futures[future]
                try:
                    result = future.result()
                except Exception as exc:  # noqa: BLE001 - a dead worker is one lost question
                    # A worker that dies takes its question down, not the run. Twenty-nine
                    # answers and one recorded crash are worth far more than a traceback
                    # where a half-hour of model time used to be.
                    result = {
                        "id": payload["id"],
                        "run": payload["run"],
                        "harness_error": f"{type(exc).__name__}: {exc}",
                        "wall_ms": 0,
                        "usage": [],
                    }
                results.append(result)
                progress.update(task, advance=1, description=f"answered {result['id']}")
    return results


def build_report(
    entries: list[dict],
    results: list[dict],
    references: dict[str, dict],
    meta: dict,
) -> dict:
    specs = {entry["id"]: entry for entry in entries}
    scored_by_id: dict[str, list[dict]] = defaultdict(list)
    for result in results:
        spec = specs[result["id"]]
        scored_by_id[result["id"]].append(score_run(spec, result, references[result["id"]]))

    questions = []
    for entry in entries:
        runs = sorted(scored_by_id[entry["id"]], key=lambda run: run["run"])
        questions.append(
            {
                "id": entry["id"],
                "category": entry["category"],
                "question": entry["question"],
                "expected_route": entry["expected_route"],
                "expected_tables": entry.get("expected_tables") or [],
                "expected_docs": entry.get("expected_docs") or [],
                "expected_contains": entry.get("expected_contains") or [],
                "expects_refusal": bool(entry.get("expects_refusal")),
                "reference_sql": entry.get("reference_sql"),
                "reference_row_count": len(references[entry["id"]]["rows"])
                if references[entry["id"]]["sql"]
                else None,
                "passed": all(run["passed"] for run in runs),
                "stable": len({(run["route"], run["match_type"]) for run in runs}) == 1,
                "runs": runs,
            }
        )

    all_runs = [run for question in questions for run in question["runs"]]
    return {
        "run": meta,
        "metrics": aggregate(all_runs),
        "stages": stage_latencies(all_runs),
        "cost": usage_totals(results),
        "questions": questions,
    }


def rediagnose(report: dict) -> dict:
    """Re-attribute an existing report's failures and rebuild its metrics, in place.

    Diagnosis rules change as failures are understood; re-answering thirty questions to
    apply a renamed theme costs the better part of an hour and, because the model is not
    reproducible, would also change the numbers being explained. This path touches only
    the attribution: the per-run evidence - row counts, labels, match types, timings -
    is exactly what the report already persists, and none of it is recomputed.

    It cannot recover checks whose evidence was never written down; run with `--raw` and
    use `--rescore` for that.
    """
    specs = {question["id"]: question for question in report["questions"]}
    for question in report["questions"]:
        for run in question["runs"]:
            if run.get("passed"):
                run["theme"], run["diagnosis"] = "", ""
                continue
            reference = {"sql": specs[run["id"]].get("reference_sql"), "error": None}
            run["theme"], run["diagnosis"] = _diagnose(specs[run["id"]], run, reference)

    all_runs = [run for question in report["questions"] for run in question["runs"]]
    report["metrics"] = aggregate(all_runs)
    report["stages"] = stage_latencies(all_runs)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="run_eval.py", description="Run the golden question set and score it."
    )
    parser.add_argument("--only", help="Comma-separated categories, e.g. sql_join,docs.")
    parser.add_argument("--ids", help="Comma-separated question ids, e.g. Q01,Q05.")
    parser.add_argument(
        "--repeat", type=int, default=1, help="Runs per question, to measure variance."
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=DEFAULT_CONCURRENCY,
        help="Questions in flight. 1 runs in this process, without a worker pool.",
    )
    parser.add_argument("--results", type=Path, default=RESULTS_PATH)
    parser.add_argument("--scoreboard", type=Path, default=SCOREBOARD_PATH)
    parser.add_argument(
        "--raw",
        type=Path,
        help="Also save the unscored answers here, so a scoring change can be re-scored "
        "with --rescore instead of paying the model again.",
    )
    parser.add_argument(
        "--rescore",
        type=Path,
        help="Re-score a --raw file and re-render, making no provider calls at all.",
    )
    parser.add_argument(
        "--rediagnose",
        type=Path,
        help="Re-attribute the failures in an existing results.json and re-render it. "
        "Changes no measurement, only which cause each failure is filed under.",
    )
    args = parser.parse_args(argv)

    if args.repeat < 1:
        raise SystemExit("--repeat must be at least 1.")

    if args.rediagnose:
        report = rediagnose(json.loads(args.rediagnose.read_text(encoding="utf-8")))
        args.results.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        args.scoreboard.write_text(render_scoreboard(report), encoding="utf-8")
        console.print(f"re-diagnosed {len(report['questions'])} question(s), no model calls")
        console.print(f"wrote {args.results} and {args.scoreboard}")
        return 0

    entries = select(load_golden(), args.only, args.ids)
    settings = get_settings()
    console.print(
        f"[bold]{len(entries)} question(s)[/bold] x {args.repeat} run(s) via "
        f"{settings.llm_provider}, {args.concurrency} in flight"
    )

    references = execute_references(entries)
    if args.rescore:
        # Scoring rules change more often than the system does, and re-answering thirty
        # questions to see the effect of a diagnosis rule costs the better part of an
        # hour. The raw answers are enough to rebuild every number in the report.
        saved = json.loads(args.rescore.read_text(encoding="utf-8"))
        results = saved["results"]
        wall_s = float(saved.get("wall_s") or 0.0)
        console.print(f"[dim]re-scoring {len(results)} saved answer(s) from {args.rescore}[/dim]")
    else:
        started = time.perf_counter()
        results = answer_all(entries, args.repeat, args.concurrency)
        wall_s = time.perf_counter() - started

    if args.raw and not args.rescore:
        args.raw.parent.mkdir(parents=True, exist_ok=True)
        args.raw.write_text(
            json.dumps({"wall_s": round(wall_s, 1), "results": results}, default=str),
            encoding="utf-8",
        )

    meta = {
        "finished_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "questions": len(entries),
        "repeat": args.repeat,
        "total_runs": len(results),
        "concurrency": args.concurrency,
        "wall_s": round(wall_s, 1),
        "provider": settings.llm_provider,
        "chat_model": llm.chat_model(),
        "embed_model": llm.embed_model(),
        "max_rows": settings.max_rows,
        "filters": {"only": args.only, "ids": args.ids},
        "rescored_from": str(args.rescore) if args.rescore else None,
    }

    report = build_report(entries, results, references, meta)

    # Written first, deliberately: the answers cost minutes of model time, the rendering
    # costs nothing, and a template bug must never be what loses them.
    args.results.parent.mkdir(parents=True, exist_ok=True)
    args.results.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    args.scoreboard.write_text(render_scoreboard(report), encoding="utf-8")

    metrics = report["metrics"]
    console.print(
        f"execution accuracy [bold]{_pct(metrics['execution_accuracy'])}[/bold], "
        f"route accuracy {_pct(metrics['route_accuracy'])}, "
        f"citation precision {_pct(metrics['citation_precision'])}, "
        f"p50 {_ms(metrics['latency_p50_ms'])} ms, wall {wall_s:.0f}s"
    )
    console.print(f"wrote {args.results} and {args.scoreboard}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
