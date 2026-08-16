"""Tests for question routing.

Hermetic: `engine.llm.complete` is replaced everywhere, so nothing here reaches a
provider. What is under test is the response parsing, the clarify policy and the
keyword fallback - the three places where a route is decided by this module rather
than by the model.
"""

from __future__ import annotations

import json

import pytest

from engine import router


@pytest.fixture(autouse=True)
def forget_clarifications():
    router.reset_clarify_memory()
    yield
    router.reset_clarify_memory()


def _respond(monkeypatch, response: str) -> list[dict]:
    """Stub the provider with a fixed response and capture the call arguments."""
    calls: list[dict] = []

    def fake_complete(prompt: str, system: str = "", **kwargs: object) -> str:
        calls.append({"prompt": prompt, "system": system, **kwargs})
        return response

    monkeypatch.setattr(router.llm, "complete", fake_complete)
    return calls


def _fail(monkeypatch, exc: Exception) -> None:
    def fake_complete(*args: object, **kwargs: object) -> str:
        raise exc

    monkeypatch.setattr(router.llm, "complete", fake_complete)


# --- response parsing --------------------------------------------------------


def test_parses_strict_json(monkeypatch):
    _respond(monkeypatch, json.dumps({"kind": "sql", "reason": "counts rows"}))
    decided = router.route("How many customers are there?")
    assert decided.kind == "sql"
    assert decided.reason == "counts rows"
    assert decided.clarifying_question is None


def test_parses_fenced_json_with_preamble(monkeypatch):
    _respond(
        monkeypatch,
        'Here is my decision:\n```json\n{"kind": "docs", "reason": "a policy rule"}\n```\n',
    )
    assert router.route("What is the refund window?").kind == "docs"


def test_parses_kind_from_malformed_json(monkeypatch):
    # Unescaped newline inside the string: JSON-shaped, not valid JSON.
    _respond(monkeypatch, '{"kind": "hybrid", "reason": "data\nand policy"}')
    decided = router.route("Which accounts are overdue and what do we do?")
    assert decided.kind == "hybrid"
    assert "data" in decided.reason


def test_uppercase_kind_is_accepted(monkeypatch):
    _respond(monkeypatch, '{"kind": "SQL", "reason": "an aggregate"}')
    assert router.route("What is total ARR?").kind == "sql"


def test_null_clarifying_question_becomes_none(monkeypatch):
    _respond(
        monkeypatch, '{"kind": "sql", "reason": "an aggregate", "clarifying_question": "null"}'
    )
    assert router.route("What is total ARR?").clarifying_question is None


def test_missing_reason_gets_a_placeholder(monkeypatch):
    _respond(monkeypatch, '{"kind": "sql"}')
    assert router.route("What is total ARR?").reason


def test_unknown_kind_falls_back(monkeypatch):
    _respond(monkeypatch, '{"kind": "spreadsheet", "reason": "no such route"}')
    decided = router.route("What is our refund policy?")
    assert decided.kind == "docs"
    assert "fallback" in decided.reason.lower()


def test_prose_response_falls_back(monkeypatch):
    _respond(monkeypatch, "I think you should look at the invoices table.")
    decided = router.route("How many invoices are overdue?")
    assert decided.kind == "sql"
    assert "fallback" in decided.reason.lower()


# --- prompt assembly ---------------------------------------------------------


def test_prompt_lists_both_sources_and_pins_temperature(monkeypatch):
    calls = _respond(monkeypatch, '{"kind": "sql", "reason": "an aggregate"}')
    router.route("What is total ARR by plan tier?")

    prompt = calls[0]["prompt"]
    assert "mart_customer_health" in prompt
    assert "refund-policy.md" in prompt
    assert "What is total ARR by plan tier?" in prompt
    assert calls[0]["temperature"] == 0.0
    assert "sql" in calls[0]["system"]


def test_sources_block_covers_every_catalog_table():
    block = router.sources_block()
    for name in ("dim_customer", "fct_invoice", "fct_usage_daily"):
        assert name in block


def test_summary_line_reads_the_summary_section(tmp_path):
    path = tmp_path / "sample-policy.md"
    path.write_text(
        "# Sample Policy\n\nOwner: Finance.\n\n## Summary\n\n"
        "Who may approve what, and by when. Everything else is detail.\n\n"
        "## Details\n\nNot this paragraph.\n",
        encoding="utf-8",
    )
    assert router._summary_line(path) == "Who may approve what, and by when."


def test_summary_line_falls_back_to_the_first_paragraph(tmp_path):
    path = tmp_path / "no-summary.md"
    path.write_text("# Title\n\nThe first prose line. The second one.\n", encoding="utf-8")
    assert router._summary_line(path) == "The first prose line."


def test_first_sentence_truncates_a_long_one():
    line = router._first_sentence("word " * 80)
    assert len(line) <= router._MAX_SOURCE_LINE_CHARS
    assert line.endswith("...")


# --- clarify policy ----------------------------------------------------------


def test_clarify_is_returned_with_its_question(monkeypatch):
    _respond(
        monkeypatch,
        json.dumps(
            {
                "kind": "clarify",
                "reason": "no measure named",
                "clarifying_question": "Do you mean highest ARR or highest usage?",
            }
        ),
    )
    decided = router.route("Show me the best customers")
    assert decided.kind == "clarify"
    assert "?" in (decided.clarifying_question or "")


def test_vague_clarification_is_downgraded(monkeypatch):
    _respond(
        monkeypatch,
        json.dumps(
            {"kind": "clarify", "reason": "unclear", "clarifying_question": "Please be specific."}
        ),
    )
    decided = router.route("Show me the best customers")
    assert decided.kind != "clarify"
    assert "too vague" in decided.reason


def test_clarification_without_a_question_is_downgraded(monkeypatch):
    _respond(monkeypatch, json.dumps({"kind": "clarify", "reason": "unclear"}))
    decided = router.route("What does our refund policy say?")
    assert decided.kind == "docs"


def test_the_same_question_is_never_clarified_twice(monkeypatch):
    _respond(
        monkeypatch,
        json.dumps(
            {
                "kind": "clarify",
                "reason": "no measure named",
                "clarifying_question": "Do you mean highest ARR or longest tenure?",
            }
        ),
    )
    first = router.route("Show me the best customers")
    second = router.route("  show me the BEST customers?  ")
    assert first.kind == "clarify"
    assert second.kind != "clarify"
    assert second.clarifying_question is None
    assert "already asked" in second.reason.lower()


def test_reset_clarify_memory_allows_asking_again(monkeypatch):
    _respond(
        monkeypatch,
        json.dumps(
            {
                "kind": "clarify",
                "reason": "no measure named",
                "clarifying_question": "Do you mean highest ARR or longest tenure?",
            }
        ),
    )
    assert router.route("Show me the best customers").kind == "clarify"
    router.reset_clarify_memory()
    assert router.route("Show me the best customers").kind == "clarify"


def test_empty_question_asks_for_one(monkeypatch):
    _fail(monkeypatch, AssertionError("the provider must not be called"))
    decided = router.route("   ")
    assert decided.kind == "clarify"
    assert "?" in (decided.clarifying_question or "")


# --- keyword fallback --------------------------------------------------------


def test_provider_failure_falls_back(monkeypatch):
    _fail(monkeypatch, RuntimeError("connection refused"))
    decided = router.route("How many customers are overdue?")
    assert decided.kind == "sql"
    assert "connection refused" in decided.reason


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("How many customers have overdue invoices?", "sql"),
        ("What is the average usage trend?", "sql"),
        ("What is the refund approval threshold?", "docs"),
        ("What should happen when an escalation is raised?", "docs"),
        ("Which customers are overdue and what does the playbook require?", "hybrid"),
        ("Tell me about the thing", "sql"),
    ],
)
def test_keyword_fallback_routes(question, expected):
    assert router._fallback(question, "test").kind == expected


def test_the_fallback_never_clarifies():
    # It has no way to name concrete alternatives, and a vague clarification is the one
    # outcome the task rules out.
    assert router._fallback("How are we doing?", "test").kind != "clarify"
