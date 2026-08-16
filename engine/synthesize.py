"""Hybrid synthesis: one answer from a SQL result set and retrieved policy text.

The two engines answer different halves of a question and neither half is the answer.
`answer_sql` can say which accounts are at risk; `answer_docs` can say what the playbook
prescribes for an account at risk. Only the fusion says what to do about Acme Corp, and
producing that fusion - rather than printing one answer above the other - is the whole
point of this module.

Three properties are enforced in code rather than hoped for, because a synthesis that
quietly loses any of them still reads well and is worth much less: the entities from the
result set must be named, the citations from the document side must survive, and every
figure must trace to a result cell or an excerpt. Each failure gets one corrective
re-prompt, then a deterministic repair.

The answer's shape follows the data's shape. A result carrying a measure per row can
support a paragraph per account; one carrying only names and a filtered-on band cannot,
and demanding one anyway is what turns a thin result into eleven invented risk scores.

Partial failure is a first-class path. When one source is missing the answer comes from
the other and says so. The missing half is never reconstructed from plausibility.
"""

from __future__ import annotations

import logging
import re

from engine import llm
from engine.config import REPO_ROOT
from engine.rag import retrieve_chunks
from engine.types import Citation, DocAnswer, SQLAnswer

_LOG = logging.getLogger(__name__)

SYSTEM_PROMPT_PATH = REPO_ROOT / "engine" / "prompts" / "synthesize.md"

# temperature=0.0 for the same reason as the router and the generator: T26 scores this
# against a golden set, and a sampled answer would make that score move on its own.
_TEMPERATURE = 0.0

# ~400 words of prose, with headroom so the cap is the instruction rather than the
# token budget. An answer cut off mid-sentence by max_tokens reads as a bug.
_MAX_TOKENS = 700
_MAX_WORDS = 400

# The task pins the row budget at 25. Wide `select *` results are trimmed by column too:
# the prompt has to leave room for the excerpts, and a 25-column table crowds them out.
_MAX_ROWS = 25
_MAX_COLUMNS = 12
_MAX_CELL_CHARS = 80

# Entities named in the corrective re-prompt. Enough to be concrete, few enough that the
# reminder does not become a second copy of the result table.
_MAX_ENTITIES_IN_REMINDER = 5
_MAX_FIGURES_IN_REMINDER = 8

# A figure as written in prose: 22,068,183 / 34.5 / -0.74 / 1000. The inner group ends
# on a digit so a sentence comma after the number is not swallowed into it: reporting
# "85," back to the reader as the offending figure looks like a bug in the checker.
_NUMBER_RE = re.compile(r"-?\d(?:[\d,]*\d)?(?:\.\d+)?")

# Matches engine.rag: the same citation form has to be recognised on the way out as the
# document answer produced on the way in.
_CITATION_RE = re.compile(r"\[\s*([A-Za-z0-9._-]+\.md)\s*(?:§|&sect;)\s*([^\]]+?)\s*\]")

# A column holding the name of the thing each row is about. Checked in order.
_ENTITY_COLUMN_HINTS = ("customer_name", "account_name", "name", "rep_name", "product_name")

# Identifier columns, which are never a measure however numeric they look.
_ID_COLUMN_RE = re.compile(r"(^|_)(id|sk|key|code|number)$")

_SENTENCE_END_RE = re.compile(r"[.!?][\"')\]]*\s*$")
_LAST_SENTENCE_END_RE = re.compile(r"(?s)^.*[.!?][\"')\]]*(?=\s|$)")

_REMINDER_HEAD = "## Before you answer\n"

_REMINDER_PER_ENTITY = (
    "- Give every account in the result its own paragraph, by name, with its own "
    "figures read off the table above.\n"
    "- Follow each account's figures with the action the excerpts prescribe for that "
    "account's particular situation, and put the `[doc.md \u00a7 Section]` citation "
    "immediately after it.\n"
)

_REMINDER_GROUPED = (
    "- Name the accounts once, together, in a single sentence. You have no figure that "
    "tells them apart, so a paragraph each would be the same paragraph eleven times.\n"
    "- Give the prescription the excerpts support for a high-risk account in general, "
    "cited, and say which columns the query would have to return for the per-account "
    "plays to be assigned.\n"
)

_REMINDER_TAIL = (
    "- Do not summarise the policy as a separate block underneath the accounts. That is "
    "the one shape this answer must not have.\n"
    "- Every figure comes from the result table or an excerpt. There is no third source.\n"
    "- Under 400 words."
)

_prompt_cache: str | None = None


def synthesize(
    question: str,
    sql_answer: SQLAnswer | None,
    doc_answer: DocAnswer | None,
) -> str:
    """Fuse a SQL result and retrieved policy text into one answer.

    Either side may be missing. With one source the answer is that source's, plus a
    sentence naming what was unavailable; with neither there is nothing to say and the
    return value says that instead of inventing a subject.
    """
    question = (question or "").strip()
    has_sql = _sql_is_usable(sql_answer)
    has_docs = _docs_are_usable(doc_answer)

    if has_sql and has_docs:
        return _fuse(question, sql_answer, doc_answer)
    if has_docs:
        return _docs_only(doc_answer, sql_answer)
    if has_sql:
        return _sql_only(sql_answer, doc_answer)
    return _neither(sql_answer, doc_answer)


# --- source availability ------------------------------------------------------


def _sql_is_usable(sql_answer: SQLAnswer | None) -> bool:
    """True when the warehouse side produced a result, even an empty one.

    Zero rows is a finding, not a failure: "no enterprise account is at high risk" is a
    real answer, and fusing it with the playbook is still worth doing. An error is a
    different thing - nothing was learned about the data at all.
    """
    return sql_answer is not None and sql_answer.error is None and sql_answer.sql is not None


def _docs_are_usable(doc_answer: DocAnswer | None) -> bool:
    """True when chunks were actually retrieved. An answer with no chunks is a refusal."""
    return doc_answer is not None and bool(doc_answer.chunks)


# --- the fused path -----------------------------------------------------------


def _fuse(question: str, sql_answer: SQLAnswer, doc_answer: DocAnswer) -> str:
    """Both sources present: one LLM call, then verify what the prompt cannot guarantee."""
    measures = _measure_columns(sql_answer)
    excerpts = _render_excerpts(question, doc_answer)
    prompt = "\n\n".join(
        [
            f"## Question\n\n{question}",
            f"## SQL that produced the result\n\n```sql\n{sql_answer.sql}\n```",
            _render_rows(sql_answer),
            _shape_directive(sql_answer, measures),
            excerpts,
            _reminder(measures),
        ]
    )

    entities = _entities(sql_answer)
    answer = _complete(prompt)
    gaps = _gaps(question, answer, entities, sql_answer, doc_answer)

    if gaps and answer:
        _LOG.info("Synthesis missing %s; re-prompting once.", " and ".join(gaps))
        answer = _complete(f"{prompt}\n\n{_correction(gaps, entities)}") or answer
        gaps = _gaps(question, answer, entities, sql_answer, doc_answer)

    if not answer:
        _LOG.warning("Synthesis produced no text; falling back to the two source answers.")
        return _stitched(sql_answer, doc_answer)

    answer = _trim(answer)
    if "entity names" in gaps:
        _LOG.warning("Synthesis named none of the result rows; appending them.")
        answer = f"{answer}\n\n{_entity_footer(sql_answer, entities)}"
    if "citations" in gaps:
        _LOG.warning("Synthesis dropped every citation; appending the sources.")
        answer = f"{answer}\n\n{_citation_footer(doc_answer.citations)}"
    if "unsupported figures" in gaps:
        invented = gaps["unsupported figures"]
        _LOG.warning("Synthesis states %d figure(s) present in neither source.", len(invented))
        # Leads the answer rather than trailing it. A warning a reader meets after they
        # have already believed eleven paragraphs of figures has arrived too late.
        answer = f"{_figure_warning(invented)}\n\n{answer}"
    return answer


def _gaps(
    question: str,
    answer: str,
    entities: list[str],
    sql_answer: SQLAnswer,
    doc_answer: DocAnswer,
) -> dict[str, list[str]]:
    """Map each required property this answer lacks to the detail needed to repair it.

    Three properties, none of them left to the prompt alone, because an answer that
    fails any of them still reads well: one that names no account has restated the
    playbook, one that drops the citations has made its prescriptions uncheckable, and
    one that states a figure neither source contains is the most expensive failure of
    the three - fluent, specific, cited, and wrong.
    """
    gaps: dict[str, list[str]] = {}
    if entities and not any(entity in answer for entity in entities):
        gaps["entity names"] = entities[:_MAX_ENTITIES_IN_REMINDER]
    if doc_answer.citations and not _CITATION_RE.search(answer):
        gaps["citations"] = [
            f"[{citation.doc} \u00a7 {citation.section}]"
            for citation in doc_answer.citations[:_MAX_ENTITIES_IN_REMINDER]
        ]
    invented = _unsupported_figures(question, answer, sql_answer, doc_answer)
    if invented:
        gaps["unsupported figures"] = invented[:_MAX_FIGURES_IN_REMINDER]
    return gaps


def _unsupported_figures(
    question: str,
    answer: str,
    sql_answer: SQLAnswer,
    doc_answer: DocAnswer,
) -> list[str]:
    """Figures in the answer that appear in neither the result set nor the excerpts.

    A synthesis is mostly numbers, and its numbers have exactly two legitimate origins:
    a cell in the result table or a threshold in a policy excerpt. Anything else was
    composed. This is the failure mode that makes a demo look right and be wrong - a
    query returning names and a risk band becomes an answer quoting per-account scores
    and usage trends that were never measured, in a paragraph that cites its sources
    correctly.

    Matching is by prefix on the digits alone, so `$3,150` still matches a stored
    3150.6025 and a rounded figure is not reported. The check is deliberately generous:
    it exists to catch invention, not formatting, and a false positive here would put a
    caution on a correct answer.
    """
    supported = {_digits(str(value)) for row in (sql_answer.rows or []) for value in row.values()}
    supported |= {
        _digits(token) for chunk in doc_answer.chunks for token in _NUMBER_RE.findall(chunk)
    }
    supported |= {_digits(token) for token in _NUMBER_RE.findall(question)}
    supported |= {str(len(sql_answer.rows or []))}
    supported.discard("")

    invented: list[str] = []
    for token in _NUMBER_RE.findall(answer):
        normalised = _digits(token)
        if not normalised or any(ref.startswith(normalised) for ref in supported):
            continue
        if token not in invented:
            invented.append(token)
    return invented


def _digits(text: str) -> str:
    """Normalise a number for comparison: digits and the decimal point only."""
    return re.sub(r"[^\d.]", "", text).rstrip(".")


def _correction(gaps: dict[str, list[str]], entities: list[str]) -> str:
    """The corrective re-prompt: name exactly what was wrong and how to put it right."""
    lines = ["## Correction", "Your previous answer was rejected. Rewrite it."]
    if "entity names" in gaps:
        named = ", ".join(entities[:_MAX_ENTITIES_IN_REMINDER])
        lines.append(
            f"- It named none of the accounts in the result. Write about {named} by name, "
            "each with its own figures from the table."
        )
    if "citations" in gaps:
        lines.append(
            "- It carried no citation. Put one after every prescribed action, copied "
            f"verbatim from a SOURCE line. Available: {', '.join(gaps['citations'])}."
        )
    if "unsupported figures" in gaps:
        lines.append(
            f"- These figures are in neither the result table nor the excerpts: "
            f"{', '.join(gaps['unsupported figures'])}. You invented them. Remove every "
            "one. Where the result has no column for a measure, write that the query did "
            "not return it instead of supplying a value."
        )
    return "\n".join(lines)


# --- degraded paths -----------------------------------------------------------


def _docs_only(doc_answer: DocAnswer, sql_answer: SQLAnswer | None) -> str:
    """Policy answer plus a sentence saying the data lookup did not happen.

    The document answer is returned as written rather than paraphrased through another
    call: paraphrasing is where a citation goes missing and where a policy figure picks
    up a plausible neighbour, and there is nothing here to fuse it with anyway.
    """
    return f"{doc_answer.answer.strip()}\n\n{_sql_gap(sql_answer)}"


def _sql_only(sql_answer: SQLAnswer, doc_answer: DocAnswer | None) -> str:
    """Data answer plus a sentence saying no policy text backed it up."""
    note = (
        "No policy document was retrieved for this question, so this answer is from the "
        "warehouse alone and prescribes no action."
    )
    if doc_answer is not None and doc_answer.answer.strip():
        note = f"{note} The document side reported: {doc_answer.answer.strip()}"
    return f"{sql_answer.explanation.strip()}\n\n{note}"


def _neither(sql_answer: SQLAnswer | None, doc_answer: DocAnswer | None) -> str:
    """Neither source produced anything. Say which failed rather than apologising."""
    parts = ["Neither source could answer that question."]
    parts.append(_sql_gap(sql_answer))
    if doc_answer is None:
        parts.append("No policy documents were consulted.")
    else:
        parts.append(doc_answer.answer.strip() or "No policy documents matched the question.")
    return " ".join(part for part in parts if part)


def _sql_gap(sql_answer: SQLAnswer | None) -> str:
    """One sentence on why there are no numbers in this answer."""
    if sql_answer is None:
        return "No warehouse query was run for this question, so it carries no figures."
    if sql_answer.error:
        return (
            f"The data lookup failed ({sql_answer.error.strip()}), so this answer draws on "
            "the policy documents alone and contains no figures from the warehouse."
        )
    return "The data lookup returned nothing usable, so this answer carries no figures."


def _stitched(sql_answer: SQLAnswer, doc_answer: DocAnswer) -> str:
    """Last resort when generation itself fails: both source answers, labelled.

    This is the shape the task calls a failure, and it is returned only when the
    alternative is returning nothing at all. It is logged as a degradation.
    """
    return (
        f"{sql_answer.explanation.strip()}\n\n{doc_answer.answer.strip()}\n\n"
        "These two findings could not be combined into a single answer because the "
        "synthesis step failed."
    )


# --- rendering ----------------------------------------------------------------


def _reminder(measures: list[str]) -> str:
    """The closing instructions, which have to agree with the shape directive above."""
    body = _REMINDER_PER_ENTITY if measures else _REMINDER_GROUPED
    return f"{_REMINDER_HEAD}{body}{_REMINDER_TAIL}"


def _shape_directive(sql_answer: SQLAnswer, measures: list[str]) -> str:
    """Tell the prompt which answer shape this particular result can support.

    The per-entity shape the task asks for needs per-entity facts. When the query came
    back with names and a band and nothing else, there is no second sentence to write
    about any one account, and asking for one anyway is what produces eleven identical
    paragraphs or, worse, eleven invented scores. The measured column list decides the
    shape, so the answer degrades to the honest one instead of padding to the pretty one.
    """
    if measures:
        return (
            "## Shape\n\nThe result carries a measure per row: "
            f"{', '.join(measures)}. Give each account its own paragraph, quoting its own "
            "values from the table, and prescribe against those values."
        )
    columns = ", ".join(sql_answer.columns or (list(sql_answer.rows[0]) if sql_answer.rows else []))
    return (
        "## Shape\n\nThis result carries no per-account measure. Its only columns are "
        f"{columns}, so every account in it looks identical and you know nothing that "
        "separates one from another. Do not write a paragraph per account: it would be "
        "the same paragraph repeated, and the differences it implies would be invented. "
        "Name the accounts together in one sentence, give the prescription the excerpts "
        "support for the group, and state that the query did not return the individual "
        "drivers, naming one or two that would be needed."
    )


def _measure_columns(sql_answer: SQLAnswer) -> list[str]:
    """Result columns holding a number that varies per row, ignoring identifiers.

    An id is numeric in some warehouses and says nothing about the entity, so it is not
    a measure. Neither is a column with one value across every row: filtering on
    `churn_risk_band = 'high'` makes it a constant, and a constant cannot distinguish
    the accounts from each other.
    """
    rows = sql_answer.rows or []
    if not rows:
        return []

    measures = []
    for column in rows[0]:
        if _ID_COLUMN_RE.search(column):
            continue
        values = [row.get(column) for row in rows]
        numeric = [
            value
            for value in values
            if isinstance(value, int | float) and not isinstance(value, bool)
        ]
        if numeric and len(set(numeric)) > 1:
            measures.append(column)
    return measures


def _render_rows(sql_answer: SQLAnswer) -> str:
    """The result set as a markdown table, capped at _MAX_ROWS rows."""
    rows = sql_answer.rows or []
    if not rows:
        return "## Result\n\nThe query returned zero rows."

    columns = [column for column in (sql_answer.columns or list(rows[0])) if column in rows[0]]
    shown, elided = columns[:_MAX_COLUMNS], columns[_MAX_COLUMNS:]

    lines = [
        "| " + " | ".join(shown) + " |",
        "| " + " | ".join("---" for _ in shown) + " |",
    ]
    lines.extend(
        "| " + " | ".join(_cell(row.get(column)) for column in shown) + " |"
        for row in rows[:_MAX_ROWS]
    )

    header = f"## Result ({len(rows)} row(s)"
    if len(rows) > _MAX_ROWS:
        header += f", first {_MAX_ROWS} shown"
    header += ")"

    body = "\n".join(lines)
    if elided:
        body += f"\n\nColumns not shown: {', '.join(elided)}."
    return f"{header}\n\n{body}"


def _cell(value: object) -> str:
    """One table cell: never empty, never wrapping, never breaking the column layout."""
    if value is None:
        return "null"
    text = str(value).replace("|", "\\|").replace("\n", " ").strip()
    if len(text) > _MAX_CELL_CHARS:
        text = text[: _MAX_CELL_CHARS - 1].rstrip() + "\u2026"
    return text or "null"


def _render_excerpts(question: str, doc_answer: DocAnswer) -> str:
    """The retrieved chunks, each under the citation string the answer must copy.

    `DocAnswer` carries chunk text but no heading paths, so the paths are recovered by
    re-running retrieval and matching on the text. The question embedding is already in
    the T02 cache and the search is local, so this costs a LanceDB lookup rather than a
    provider call. A chunk whose path cannot be recovered is still shown - losing the
    text would be the worse trade - with its source marked unknown.
    """
    metadata = _chunk_metadata(question)
    blocks = ["## Policy excerpts"]
    for text in doc_answer.chunks:
        found = metadata.get(text.strip())
        source = (
            f"[{found['doc']} \u00a7 {found['section']}]"
            if found
            else "unknown (do not cite this excerpt)"
        )
        path = found["heading_path"] if found else "unknown"
        blocks.append(f"SOURCE: {source}\nPATH: {path}\n\n{text.strip()}")
    return "\n\n---\n\n".join(blocks)


def _chunk_metadata(question: str) -> dict[str, dict]:
    """Map chunk text to its stored metadata, or {} when retrieval is unavailable."""
    try:
        chunks = retrieve_chunks(question)
    except Exception as exc:  # noqa: BLE001 - a missing index degrades the prompt, not the answer
        _LOG.warning("Chunk metadata lookup failed (%s); excerpts lose their headings.", exc)
        return {}
    return {chunk["text"].strip(): chunk for chunk in chunks}


# --- entities -----------------------------------------------------------------


def _entities(sql_answer: SQLAnswer) -> list[str]:
    """The name of each row's subject, in result order, deduplicated.

    Empty when the result has no column that names anything - a single total, a count
    per plan tier - in which case there is no per-entity shape to enforce.
    """
    rows = sql_answer.rows or []
    column = _entity_column(rows)
    if column is None:
        return []

    seen: list[str] = []
    for row in rows[:_MAX_ROWS]:
        value = row.get(column)
        if isinstance(value, str) and value.strip() and value.strip() not in seen:
            seen.append(value.strip())
    return seen


def _entity_column(rows: list[dict]) -> str | None:
    """Pick the column holding the subject of each row.

    Hinted names first, then any `*_name`, then a string column whose values are mostly
    distinct. The last rule matters: a `plan_tier` column is a string that repeats, and
    treating a category as an entity would demand the answer name "Enterprise" and call
    that success.
    """
    if not rows:
        return None
    columns = list(rows[0])

    for hint in _ENTITY_COLUMN_HINTS:
        if hint in columns:
            return hint
    for column in columns:
        if column.endswith("_name"):
            return column
    for column in columns:
        values = [row.get(column) for row in rows]
        strings = [value for value in values if isinstance(value, str) and value.strip()]
        if len(strings) == len(values) and len(set(strings)) > len(strings) / 2:
            return column
    return None


def _entity_footer(sql_answer: SQLAnswer, entities: list[str]) -> str:
    """Name the rows the answer failed to name. Repair, not synthesis."""
    shown = ", ".join(entities[:_MAX_ROWS])
    total = len(sql_answer.rows or [])
    suffix = f" ({total} row(s) in total)" if total > len(entities) else ""
    return f"Accounts in the result{suffix}: {shown}."


def _citation_footer(citations: list[Citation]) -> str:
    """Restore the citation trail the answer dropped, so its claims stay checkable."""
    unique = list(dict.fromkeys(f"[{item.doc} \u00a7 {item.section}]" for item in citations))
    return "Sources: " + ", ".join(unique)


def _figure_warning(invented: list[str]) -> str:
    """Mark the figures that survived the correction as unverifiable.

    The answer cannot be un-said, so it is labelled instead. A reader who can see which
    numbers came from nowhere can still use the rest; a reader who cannot is worse off
    than if the answer had never been written.
    """
    return (
        "**Caution: this answer states figures that appear in neither the query result "
        f"nor the cited documents, so they are not verifiable: {', '.join(invented)}. "
        "Treat those numbers as unsourced.**"
    )


# --- generation ---------------------------------------------------------------


def _complete(prompt: str) -> str:
    """One generation. A provider failure degrades the answer rather than raising."""
    try:
        return llm.complete(
            prompt,
            system=_system(),
            temperature=_TEMPERATURE,
            max_tokens=_MAX_TOKENS,
        ).strip()
    except Exception as exc:  # noqa: BLE001 - the caller always has both source answers
        _LOG.warning("Synthesis LLM call failed (%s).", exc)
        return ""


def _system() -> str:
    global _prompt_cache
    if _prompt_cache is None:
        if not SYSTEM_PROMPT_PATH.exists():
            raise FileNotFoundError(f"Synthesis prompt not found at {SYSTEM_PROMPT_PATH}.")
        _prompt_cache = SYSTEM_PROMPT_PATH.read_text(encoding="utf-8").strip()
    return _prompt_cache


def _trim(answer: str) -> str:
    """Drop a trailing half-sentence left by the token ceiling.

    Only when the answer is already at the word cap: a short answer with no full stop
    is a heading or a list item, and cutting it back would delete the whole thing.
    """
    if len(answer.split()) < _MAX_WORDS or _SENTENCE_END_RE.search(answer):
        return answer
    match = _LAST_SENTENCE_END_RE.match(answer)
    return match.group(0).strip() if match else answer
