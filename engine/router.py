"""Question routing: warehouse, documents, both, or a clarifying question back.

The router is the first decision the agent makes and the cheapest one to get wrong.
Sending a policy question to the SQL path produces a confident query over the wrong
columns; sending a data question to the corpus produces a polite "not covered". So the
prompt is given the actual inventory of both sources - table names with one-line
descriptions, document names with their summary lines - rather than being asked to
guess from the question alone.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
from functools import lru_cache
from pathlib import Path

from engine import llm
from engine.catalog import load_catalog
from engine.config import REPO_ROOT, get_settings
from engine.types import CatalogError, Route

_LOG = logging.getLogger(__name__)

SYSTEM_PROMPT_PATH = REPO_ROOT / "engine" / "prompts" / "router.md"

KINDS = ("sql", "docs", "hybrid", "clarify")

# temperature=0.0 for the same reason as nl2sql: T26 scores routing accuracy against a
# golden set, and a sampled route would make that score move on its own.
_TEMPERATURE = 0.0
_MAX_TOKENS = 300

# One line per source. Long enough to say what a table or document is about, short
# enough that seventeen of them stay inside a couple of hundred tokens: the router
# reads this block on every question and prompt evaluation is the dominant cost.
_MAX_SOURCE_LINE_CHARS = 150

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)
_KIND_RE = re.compile(rf'"kind"\s*:\s*"?({"|".join(KINDS)})"?', re.IGNORECASE)
_FIELD_TEMPLATE = r'"{field}"\s*:\s*"((?:[^"\\]|\\.)*)"'
_SENTENCE_END_RE = re.compile(r"(?<=[.!?])\s")

# Keyword fallback vocabulary, used only when the model call fails or its answer cannot
# be read. The two lists are deliberately about different things: the warehouse words
# name measurements and aggregations, the policy words name rules and obligations.
_WAREHOUSE_WORDS = frozenset(
    """
    customer customers account accounts revenue arr mrr invoice invoices payment
    payments usage tickets count how_many many trend trending top bottom average
    total sum highest lowest rank ranking churn overdue subscription subscriptions
    """.split()
)
_POLICY_WORDS = frozenset(
    """
    policy policies process procedure procedures playbook should must allowed approve
    approval approver threshold sla entitled entitlement escalation escalate refund
    discount renewal notice required requirement rule rules guideline handbook
    """.split()
)

# Multi-word cues the single-token lists cannot see.
_WAREHOUSE_PHRASES = ("how many", "how much")
_POLICY_PHRASES = ("what should", "per our", "according to", "are we allowed", "do we owe")

# Questions already clarified once in this process. The task rule is that the router
# asks at most once per question: if the user comes back with the same wording, the
# clarification did not help them, and asking again is a loop rather than a service.
_clarified: set[str] = set()


def route(question: str) -> Route:
    """Decide which source answers a question: sql, docs, hybrid, or clarify.

    One LLM call at temperature 0.0. If the provider fails or returns something that
    cannot be read as a route, keyword routing takes over and the fallback is logged
    rather than hidden - a silent degradation here looks like a bad model, not a
    missing service.
    """
    question = (question or "").strip()
    if not question:
        return Route(
            kind="clarify",
            reason="The question is empty.",
            clarifying_question="What would you like to know?",
        )

    prompt = f"{sources_block()}\n\n## Question\n\n{question}\n\n{_REMINDER}"

    try:
        raw = llm.complete(
            prompt,
            system=_system(),
            temperature=_TEMPERATURE,
            max_tokens=_MAX_TOKENS,
        )
    except Exception as exc:  # noqa: BLE001 - any provider failure degrades, never raises
        _LOG.warning("Router LLM call failed (%s); falling back to keyword routing.", exc)
        return _fallback(question, f"LLM call failed: {exc}")

    parsed = _parse_route(raw)
    if parsed is None:
        _LOG.warning(
            "Router response unparseable (%r); falling back to keyword routing.", raw[:200]
        )
        return _fallback(question, "the model response could not be parsed")

    return _apply_clarify_policy(question, parsed)


def reset_clarify_memory() -> None:
    """Forget which questions have already been clarified. Called per user session."""
    _clarified.clear()


def sources_block() -> str:
    """Render the inventory of both sources for the prompt.

    Public because it is the part of the router worth showing in the debug pane: when a
    route looks wrong, the first question is whether the model was ever told the source
    it should have picked exists.
    """
    return "\n\n".join(
        [
            "## Warehouse tables\n\n" + _table_lines(),
            "## Policy documents\n\n" + _document_lines(),
        ]
    )


# --- prompt inventory --------------------------------------------------------


@lru_cache(maxsize=1)
def _table_lines() -> str:
    """`name - one-line description` for every table in the semantic catalog."""
    try:
        catalog = load_catalog()
    except CatalogError as exc:
        # The router still works without it; it just routes on the question alone.
        _LOG.warning("Catalog unavailable to the router (%s); listing no tables.", exc)
        return "(the table catalog could not be loaded)"

    return "\n".join(
        f"- {table.name} - {_first_sentence(table.description)}" for table in catalog.tables
    )


@lru_cache(maxsize=1)
def _document_lines() -> str:
    """`filename - first sentence of its ## Summary` for every corpus document."""
    corpus = get_settings().corpus_path
    paths = sorted(corpus.glob("*.md")) if corpus.exists() else []
    if not paths:
        _LOG.warning("No corpus documents under %s; the router cannot route to docs.", corpus)
        return "(no policy documents are indexed)"

    return "\n".join(f"- {path.name} - {_summary_line(path)}" for path in paths)


def _summary_line(path: Path) -> str:
    """First sentence of the document's `## Summary` section.

    The summary is the one section every corpus document has and the only one written
    to describe the document as a whole, so it is what the router needs. Falling back
    to the first prose paragraph keeps a document that skipped the convention listed
    with something useful rather than listed blank.
    """
    lines = path.read_text(encoding="utf-8").splitlines()
    body: list[str] = []
    in_summary = False

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("#"):
            if in_summary:
                break
            in_summary = stripped.lower().lstrip("# ").startswith("summary")
            continue
        if in_summary and stripped:
            body.append(stripped)
        elif in_summary and body:
            break

    if not body:
        body = [line.strip() for line in lines if line.strip() and not line.startswith("#")][:1]
    return _first_sentence(" ".join(body)) if body else "(no summary)"


def _first_sentence(text: str) -> str:
    """The first sentence of a description, collapsed to one line and length-capped."""
    collapsed = re.sub(r"\s+", " ", (text or "").replace("`", "").replace("*", "")).strip()
    if not collapsed:
        return "(no description)"
    sentence = _SENTENCE_END_RE.split(collapsed, maxsplit=1)[0].strip()
    if len(sentence) <= _MAX_SOURCE_LINE_CHARS:
        return sentence
    return sentence[: _MAX_SOURCE_LINE_CHARS - 1].rsplit(" ", 1)[0] + "..."


_REMINDER = (
    "Reply with exactly this shape, nothing before or after it:\n"
    '{"kind": "sql|docs|hybrid|clarify", "reason": "<one sentence>", '
    '"clarifying_question": null}\n'
    "Set clarifying_question to a real question naming concrete alternatives only when "
    "kind is clarify. Otherwise it is null."
)


@lru_cache(maxsize=1)
def _system() -> str:
    if not SYSTEM_PROMPT_PATH.exists():
        raise FileNotFoundError(f"Router prompt not found at {SYSTEM_PROMPT_PATH}.")
    return SYSTEM_PROMPT_PATH.read_text(encoding="utf-8").strip()


# --- response parsing --------------------------------------------------------


def _parse_route(raw: str) -> Route | None:
    """Read a Route out of a model response, or None if there is no kind in it.

    Two levels, matching nl2sql: strict JSON first, then a field-level regex for the
    responses that are JSON-shaped but not valid JSON. A route whose only defect is a
    trailing sentence of commentary is a correct decision with a formatting miss, and
    throwing it away would cost a second minute-long call on a local model.
    """
    text = (raw or "").strip()
    if not text:
        return None

    fenced = _FENCE_RE.search(text)
    body = fenced.group(1).strip() if fenced else text

    for candidate in (body, text):
        document = _load_json_object(candidate)
        if document is None:
            continue
        kind = str(document.get("kind") or "").strip().lower()
        if kind in KINDS:
            return Route(
                kind=kind,
                reason=str(document.get("reason") or "").strip() or "No reason given.",
                clarifying_question=_clean(document.get("clarifying_question")),
            )

    match = _KIND_RE.search(text)
    if not match:
        return None
    return Route(
        kind=match.group(1).lower(),
        reason=_field(text, "reason") or "Recovered from a malformed router response.",
        clarifying_question=_field(text, "clarifying_question"),
    )


def _load_json_object(text: str) -> dict | None:
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        document = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(document, dict):
        return None
    return {str(key).lower(): value for key, value in document.items()}


def _field(text: str, name: str) -> str | None:
    match = re.search(_FIELD_TEMPLATE.format(field=name), text, re.DOTALL)
    return _clean(match.group(1)) if match else None


def _clean(value: object) -> str | None:
    """Normalise a model-supplied string field: null-ish values become None."""
    if value is None:
        return None
    text = str(value).strip().strip('"').strip()
    if not text or text.lower() in {"null", "none", "n/a", "nan"}:
        return None
    return text


# --- clarify policy ----------------------------------------------------------


def _apply_clarify_policy(question: str, decided: Route) -> Route:
    """Enforce the two rules the prompt cannot enforce itself.

    A clarification with no concrete alternatives is worse than a guess, so it is
    downgraded rather than shown; and the same question is never clarified twice, so a
    user who restates gets the best available interpretation with the assumption stated.
    """
    if decided.kind != "clarify":
        return decided

    key = _memo_key(question)
    if key in _clarified:
        assumed = _fallback(question, "the question was already clarified once")
        return Route(
            kind=assumed.kind,
            reason=(
                "Already asked for clarification on this question once, so proceeding on "
                f"the most likely reading. {assumed.reason}"
            ),
        )

    if not decided.clarifying_question or "?" not in decided.clarifying_question:
        _LOG.info("Router asked to clarify without a usable question; routing instead.")
        assumed = _fallback(question, "the clarifying question was empty or not a question")
        return Route(
            kind=assumed.kind,
            reason=f"Clarification was rejected as too vague to be useful. {assumed.reason}",
        )

    _clarified.add(key)
    return decided


def _memo_key(question: str) -> str:
    """Normalise a question so punctuation and casing do not defeat the once-only rule."""
    return " ".join(re.findall(r"[a-z0-9]+", question.lower()))


# --- keyword fallback --------------------------------------------------------


def _fallback(question: str, why: str) -> Route:
    """Route on vocabulary alone. Reached when the model is unavailable or unreadable.

    Never returns `clarify`: this path has no way to name concrete alternatives, and an
    unhelpful clarification is exactly what the task rules out. When neither vocabulary
    fires, the warehouse is the better default - it is the source that can say "zero
    rows", where the corpus can only say "not covered".
    """
    lowered = question.lower()
    words = set(re.findall(r"[a-z_]+", lowered))

    warehouse = len(words & _WAREHOUSE_WORDS) + sum(
        phrase in lowered for phrase in _WAREHOUSE_PHRASES
    )
    policy = len(words & _POLICY_WORDS) + sum(phrase in lowered for phrase in _POLICY_PHRASES)

    if warehouse and policy:
        kind = "hybrid"
    elif policy:
        kind = "docs"
    else:
        kind = "sql"

    _LOG.warning("Router fallback fired (%s): routing %r as %s.", why, question, kind)
    return Route(
        kind=kind,
        reason=(
            f"Keyword fallback ({why}): {warehouse} warehouse signal(s) and "
            f"{policy} policy signal(s) in the question."
        ),
    )


# --- cli ---------------------------------------------------------------------


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Route a question to sql, docs, hybrid or clarify."
    )
    parser.add_argument("question", nargs="*", help="The question to route.")
    parser.add_argument("--sources", action="store_true", help="Print the source inventory only.")
    args = parser.parse_args()

    if args.sources:
        print(sources_block())
        return 0
    if not args.question:
        parser.error("a question is required unless --sources is given")

    decided = route(" ".join(args.question))
    print(f"{decided.kind}: {decided.reason}")
    if decided.clarifying_question:
        print(f"clarify: {decided.clarifying_question}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
