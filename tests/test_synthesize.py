"""Tests for hybrid synthesis.

Hermetic: `engine.llm.complete` and the chunk-metadata lookup are both replaced, so
nothing here reaches a provider or a vector index. What is under test is everything the
module decides for itself - which path a pair of half-answers takes, what the prompt is
given, and the two repairs that fire when the model drops an account or a citation.
"""

from __future__ import annotations

import re

import pytest

from engine import synthesize as syn
from engine.types import Citation, DocAnswer, SQLAnswer

QUESTION = "Which enterprise customers are at high churn risk and what should I do about them?"

CHUNK_TEXT = "Accounts scoring 60 or above are worked as a save case within two business days."


def _sql_answer(rows: list[dict] | None = None, **overrides) -> SQLAnswer:
    rows = [{"customer_name": "Acme Corp", "churn_risk_score": 85}] if rows is None else rows
    defaults = {
        "sql": "select customer_name, churn_risk_score from mart_customer_health",
        "rows": rows,
        "columns": list(rows[0]) if rows else [],
        "explanation": "Acme Corp leads at 85.",
        "attempts": 1,
    }
    return SQLAnswer(**{**defaults, **overrides})


def _doc_answer(**overrides) -> DocAnswer:
    defaults = {
        "answer": "Open a save case for any account above 60 [churn-playbook.md § Save case].",
        "citations": [
            Citation(doc="churn-playbook.md", section="Save case", chunk_id="c-0", score=0.8)
        ],
        "chunks": [CHUNK_TEXT],
    }
    return DocAnswer(**{**defaults, **overrides})


@pytest.fixture(autouse=True)
def stub_chunk_metadata(monkeypatch):
    """Give the excerpt renderer heading paths without touching LanceDB."""
    monkeypatch.setattr(
        syn,
        "retrieve_chunks",
        lambda question, **kwargs: [
            {
                "text": CHUNK_TEXT,
                "doc": "churn-playbook.md",
                "section": "Save case",
                "heading_path": "Churn playbook > Interventions > Save case",
            }
        ],
    )


def _respond(monkeypatch, *responses: str) -> list[str]:
    """Stub the provider with one response per call, capturing the prompts."""
    prompts: list[str] = []
    queue = list(responses)

    def fake_complete(prompt: str, system: str = "", **kwargs: object) -> str:
        prompts.append(prompt)
        return queue.pop(0) if queue else responses[-1]

    monkeypatch.setattr(syn.llm, "complete", fake_complete)
    return prompts


_GOOD = (
    "Acme Corp is the one enterprise account at high risk, scoring 85. "
    "Acme Corp scores 85, so it is worked as a save case within two business days "
    "[churn-playbook.md § Save case]."
)


# --- the fused prompt ---------------------------------------------------------


def test_prompt_carries_question_sql_rows_and_excerpts(monkeypatch):
    prompts = _respond(monkeypatch, _GOOD)
    syn.synthesize(QUESTION, _sql_answer(), _doc_answer())

    prompt = prompts[0]
    assert QUESTION in prompt
    assert "select customer_name, churn_risk_score" in prompt
    assert "| customer_name | churn_risk_score |" in prompt
    assert "| Acme Corp | 85 |" in prompt
    assert "SOURCE: [churn-playbook.md § Save case]" in prompt
    assert "PATH: Churn playbook > Interventions > Save case" in prompt
    assert CHUNK_TEXT in prompt


def test_rows_are_capped_at_twenty_five(monkeypatch):
    rows = [{"customer_name": f"Customer {index:02d}", "score": index} for index in range(40)]
    prompts = _respond(monkeypatch, _GOOD)
    syn.synthesize(QUESTION, _sql_answer(rows=rows), _doc_answer())

    prompt = prompts[0]
    assert "Customer 24" in prompt
    assert "Customer 25" not in prompt
    assert "40 row(s), first 25 shown" in prompt


def test_wide_results_are_capped_by_column(monkeypatch):
    row = {f"col_{index}": index for index in range(20)}
    prompts = _respond(monkeypatch, _GOOD)
    syn.synthesize(QUESTION, _sql_answer(rows=[row]), _doc_answer())

    assert "| col_11 |" in prompts[0]
    assert "Columns not shown: col_12," in prompts[0]


def test_cells_are_escaped_and_truncated(monkeypatch):
    rows = [{"customer_name": "A | B" + "x" * 200, "note": None}]
    prompts = _respond(monkeypatch, _GOOD)
    syn.synthesize(QUESTION, _sql_answer(rows=rows), _doc_answer())

    table_line = next(line for line in prompts[0].splitlines() if line.startswith("| A "))
    # The escaped pipe stays inside its cell, so the line still has two columns.
    assert "A \\| B" in table_line
    assert len(re.split(r"(?<!\\)\|", table_line)) == 4
    assert table_line.endswith("| null |")
    assert len(table_line) < 150


def test_zero_rows_still_fuses(monkeypatch):
    prompts = _respond(monkeypatch, "Nothing matched [churn-playbook.md § Save case].")
    out = syn.synthesize(QUESTION, _sql_answer(rows=[]), _doc_answer())

    assert "zero rows" in prompts[0]
    assert "Nothing matched" in out
    # No entity column means no entity repair to demand.
    assert "Accounts in the result" not in out


def test_missing_chunk_metadata_still_shows_the_text(monkeypatch):
    monkeypatch.setattr(
        syn,
        "retrieve_chunks",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("index missing")),
    )
    prompts = _respond(monkeypatch, _GOOD)
    syn.synthesize(QUESTION, _sql_answer(), _doc_answer())

    assert CHUNK_TEXT in prompts[0]
    assert "do not cite this excerpt" in prompts[0]


# --- the two enforced properties ----------------------------------------------


def test_good_answer_passes_through_untouched(monkeypatch):
    prompts = _respond(monkeypatch, _GOOD)
    out = syn.synthesize(QUESTION, _sql_answer(), _doc_answer())

    assert out == _GOOD
    assert len(prompts) == 1


def test_answer_without_entity_names_is_reprompted(monkeypatch):
    prompts = _respond(
        monkeypatch,
        "High-risk accounts are worked as save cases [churn-playbook.md § Save case].",
        _GOOD,
    )
    out = syn.synthesize(QUESTION, _sql_answer(), _doc_answer())

    assert len(prompts) == 2
    assert "Acme Corp" in prompts[1]
    assert "Your previous answer was rejected" in prompts[1]
    assert out == _GOOD


def test_answer_without_citations_is_reprompted(monkeypatch):
    prompts = _respond(monkeypatch, "Acme Corp scores 85 and needs a save case.", _GOOD)
    out = syn.synthesize(QUESTION, _sql_answer(), _doc_answer())

    assert len(prompts) == 2
    assert "[churn-playbook.md § Save case]" in prompts[1]
    assert out == _GOOD


def test_persistent_missing_entities_are_appended(monkeypatch):
    bare = "High-risk accounts are worked as save cases [churn-playbook.md § Save case]."
    _respond(monkeypatch, bare, bare)
    out = syn.synthesize(QUESTION, _sql_answer(), _doc_answer())

    assert out.startswith(bare)
    assert "Accounts in the result: Acme Corp." in out


def test_persistent_missing_citations_are_appended(monkeypatch):
    bare = "Acme Corp scores 85 and needs a save case."
    _respond(monkeypatch, bare, bare)
    out = syn.synthesize(QUESTION, _sql_answer(), _doc_answer())

    assert out.startswith(bare)
    assert "Sources: [churn-playbook.md § Save case]" in out


def test_no_citation_repair_when_the_doc_side_cited_nothing(monkeypatch):
    prompts = _respond(monkeypatch, "Acme Corp scores 85.")
    out = syn.synthesize(QUESTION, _sql_answer(), _doc_answer(citations=[]))

    assert len(prompts) == 1
    assert "Sources:" not in out


def test_shape_directive_asks_for_per_account_detail_when_measures_exist(monkeypatch):
    rows = [
        {"customer_name": "Acme Corp", "churn_risk_score": 85},
        {"customer_name": "Globex", "churn_risk_score": 62},
    ]
    prompts = _respond(monkeypatch, _GOOD)
    syn.synthesize(QUESTION, _sql_answer(rows=rows), _doc_answer())

    assert "The result carries a measure per row: churn_risk_score" in prompts[0]
    assert "own paragraph" in prompts[0]


def test_shape_directive_forbids_per_account_detail_without_measures(monkeypatch):
    rows = [
        {"customer_name": "Acme Corp", "churn_risk_band": "high"},
        {"customer_name": "Globex", "churn_risk_band": "high"},
    ]
    prompts = _respond(monkeypatch, _GOOD)
    syn.synthesize(QUESTION, _sql_answer(rows=rows), _doc_answer())

    assert "no per-account measure" in prompts[0]
    assert "Do not write a paragraph per account" in prompts[0]


def test_a_constant_column_is_not_a_measure():
    rows = [{"name": "A", "band": "high", "score": 5}, {"name": "B", "band": "high", "score": 5}]
    assert syn._measure_columns(_sql_answer(rows=rows)) == []


def test_identifier_columns_are_not_measures():
    rows = [{"customer_id": 1, "account_sk": 2}, {"customer_id": 3, "account_sk": 4}]
    assert syn._measure_columns(_sql_answer(rows=rows)) == []


def test_invented_figures_are_reprompted(monkeypatch):
    invented = "Acme Corp scores 85 with a usage decline of -0.74 [churn-playbook.md § Save case]."
    prompts = _respond(monkeypatch, invented, _GOOD)
    out = syn.synthesize(QUESTION, _sql_answer(), _doc_answer())

    assert len(prompts) == 2
    assert "You invented them" in prompts[1]
    assert "-0.74" in prompts[1]
    assert out == _GOOD


def test_persistent_invented_figures_are_flagged(monkeypatch):
    invented = "Acme Corp scores 85 with a usage decline of -0.74 [churn-playbook.md § Save case]."
    _respond(monkeypatch, invented, invented)
    out = syn.synthesize(QUESTION, _sql_answer(), _doc_answer())

    assert out.endswith(invented)
    assert out.startswith("**Caution:")
    assert "not verifiable: -0.74" in out


def test_figures_taken_from_the_excerpts_are_supported(monkeypatch):
    # 60 is in the chunk text, not in the rows. It is a real policy threshold.
    grounded = "Acme Corp scores 85, over the 60 line [churn-playbook.md § Save case]."
    prompts = _respond(monkeypatch, grounded)
    out = syn.synthesize(QUESTION, _sql_answer(), _doc_answer())

    assert len(prompts) == 1
    assert "could not be verified" not in out


def test_rounded_figures_are_not_flagged(monkeypatch):
    rows = [{"customer_name": "Acme Corp", "arr": 3150.6025418326694}]
    rounded = "Acme Corp is worth $3,150 [churn-playbook.md § Save case]."
    prompts = _respond(monkeypatch, rounded)
    out = syn.synthesize(QUESTION, _sql_answer(rows=rows), _doc_answer())

    assert len(prompts) == 1
    assert "could not be verified" not in out


def test_the_missing_column_case_end_to_end(monkeypatch):
    """The real failure: a two-column result becomes an answer full of per-account scores."""
    rows = [
        {"customer_name": "Gonzales-Harrison", "churn_risk_band": "high"},
        {"customer_name": "Blake Group", "churn_risk_band": "high"},
    ]
    fabricated = (
        "Gonzales-Harrison scores 85, driven by a 90-day usage decline of -0.74 "
        "[churn-playbook.md § Save case]. Blake Group scores 80 [churn-playbook.md § Save case]."
    )
    _respond(monkeypatch, fabricated, fabricated)
    out = syn.synthesize(QUESTION, _sql_answer(rows=rows), _doc_answer())

    warning, _, body = out.partition("\n\n")
    assert warning.startswith("**Caution:")
    for figure in ("85", "-0.74", "80"):
        assert figure in warning
    assert body.startswith("Gonzales-Harrison")


def test_provider_failure_falls_back_to_both_source_answers(monkeypatch):
    def fake_complete(*args: object, **kwargs: object) -> str:
        raise RuntimeError("ollama is down")

    monkeypatch.setattr(syn.llm, "complete", fake_complete)
    out = syn.synthesize(QUESTION, _sql_answer(), _doc_answer())

    assert "Acme Corp leads at 85." in out
    assert "[churn-playbook.md § Save case]" in out
    assert "synthesis step failed" in out


# --- entity detection ---------------------------------------------------------


def test_entity_column_prefers_customer_name():
    rows = [{"plan_tier": "enterprise", "customer_name": "Acme Corp", "customer_id": "C1"}]
    assert syn._entity_column(rows) == "customer_name"


def test_entity_column_falls_back_to_any_name_suffix():
    rows = [{"segment": "smb", "vendor_name": "Globex"}]
    assert syn._entity_column(rows) == "vendor_name"


def test_entity_column_ignores_repeating_categories():
    rows = [{"plan_tier": "enterprise", "total": 1}, {"plan_tier": "enterprise", "total": 2}]
    assert syn._entity_column(rows) is None


def test_entity_column_accepts_a_distinct_string_column():
    rows = [{"account": "Acme Corp", "total": 1}, {"account": "Globex", "total": 2}]
    assert syn._entity_column(rows) == "account"


def test_entities_deduplicate_and_keep_result_order():
    rows = [{"customer_name": name} for name in ("Globex", "Acme Corp", "Globex")]
    assert syn._entities(_sql_answer(rows=rows)) == ["Globex", "Acme Corp"]


# --- degraded paths -----------------------------------------------------------


def test_sql_missing_answers_from_documents_alone(monkeypatch):
    prompts = _respond(monkeypatch, "should not be called")
    out = syn.synthesize(QUESTION, None, _doc_answer())

    assert prompts == []
    assert "[churn-playbook.md § Save case]" in out
    assert "no warehouse query was run" in out.lower()


def test_sql_error_is_reported_verbatim(monkeypatch):
    _respond(monkeypatch, "should not be called")
    errored = _sql_answer(sql=None, rows=[], columns=[], error="Binder Error: no such column")
    out = syn.synthesize(QUESTION, errored, _doc_answer())

    assert "The data lookup failed (Binder Error: no such column)" in out
    assert "[churn-playbook.md § Save case]" in out


def test_docs_missing_answers_from_data_alone(monkeypatch):
    prompts = _respond(monkeypatch, "should not be called")
    out = syn.synthesize(QUESTION, _sql_answer(), None)

    assert prompts == []
    assert "Acme Corp leads at 85." in out
    assert "warehouse alone" in out


def test_empty_chunks_count_as_no_documents(monkeypatch):
    _respond(monkeypatch, "should not be called")
    out = syn.synthesize(QUESTION, _sql_answer(), _doc_answer(chunks=[], citations=[]))

    assert "Acme Corp leads at 85." in out
    assert "The document side reported:" in out


def test_neither_source_available(monkeypatch):
    _respond(monkeypatch, "should not be called")
    out = syn.synthesize(QUESTION, None, None)

    assert out.startswith("Neither source could answer that question.")
    assert "No policy documents were consulted." in out


# --- length -------------------------------------------------------------------


def test_trim_drops_a_dangling_half_sentence():
    answer = " ".join(["word"] * 420) + ". And then it was cut off mid"
    trimmed = syn._trim(answer)
    assert trimmed.endswith("word.")


def test_trim_leaves_short_answers_alone():
    answer = "A short answer with no full stop"
    assert syn._trim(answer) == answer
