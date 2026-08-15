"""Natural language to DuckDB SQL generation.

Generation only. The candidate returned here is untrusted text: it has not been
parsed, validated against the guard rules, or executed. `engine.guards.validate_sql`
and the repair loop in T17 own that half.
"""

from __future__ import annotations

import json
import logging
import re

from engine import llm
from engine.catalog import render_for_prompt, retrieve_tables
from engine.config import REPO_ROOT
from engine.types import TableSpec

_LOG = logging.getLogger(__name__)

SYSTEM_PROMPT_PATH = REPO_ROOT / "engine" / "prompts" / "nl2sql_system.md"

# temperature=0.0, always. T26 scores this generator against a golden set, and a
# non-zero temperature would make that score a sample rather than a measurement:
# a re-run could move the number without a single line of code changing.
_TEMPERATURE = 0.0
_MAX_TOKENS = 1200

# The trace is a ring buffer rather than an unbounded list so a long-running Streamlit
# session cannot accumulate every prompt it has ever rendered.
_TRACE_LIMIT = 200

TRACE: list[dict] = []

# The response is asked for as {"reasoning": ..., "sql": ...}. Smaller models rename the
# key rather than drop it, so the aliases are accepted too: a correct query behind the
# wrong key is a formatting miss, not a generation failure, and re-prompting for it
# costs a full minute on a local model.
_SQL_KEYS = ("sql", "query", "statement", "sql_query")

_FENCE_RE = re.compile(r"```(?:json|sql)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)
_SQL_FIELD_RE = re.compile(
    rf'"(?:{"|".join(_SQL_KEYS)})"\s*:\s*"((?:[^"\\]|\\.)*)"', re.DOTALL | re.IGNORECASE
)
_REASONING_FIELD_RE = re.compile(r'"reasoning"\s*:\s*"((?:[^"\\]|\\.)*)"', re.DOTALL)
_SQL_START_RE = re.compile(r"\b(with|select)\b", re.IGNORECASE)
_JSON_STRING_RE = re.compile(r'"((?:[^"\\]|\\.)*)"', re.DOTALL)

_system_prompt: str | None = None


class NL2SQLError(RuntimeError):
    """The question could not be turned into a SQL candidate at all.

    Distinct from SQLGuardError, which means a candidate was produced and rejected.
    """


def generate_sql(question: str, tables: list[TableSpec] | None = None) -> tuple[str, str]:
    """Return (sql, reasoning) for a question. Retrieves tables itself when not given.

    The SQL is a raw candidate. It is not validated and must not reach the database
    without passing through `validate_sql` first.
    """
    question = question.strip()
    if not question:
        raise NL2SQLError("The question is empty, so there is nothing to translate.")

    if tables is None:
        tables = retrieve_tables(question)

    if not tables:
        # Prompting with no schema does not degrade gracefully: the model invents
        # plausible table names and the guard then rejects them for the wrong reason,
        # which sends the repair loop chasing a retrieval failure it cannot fix.
        raise NL2SQLError(
            f"No catalog table matched {question!r}. Check that the catalog index is "
            "built ('make index') and that the question refers to warehouse data."
        )

    context = render_for_prompt(tables)
    prompt = f"{context}\n\n## Question\n\n{question}\n\n{_reminder(tables)}"

    _trace(
        "nl2sql.prompt",
        question=question,
        tables=[table.name for table in tables],
        prompt_chars=len(prompt),
        system_chars=len(_system()),
    )

    raw = llm.complete(
        prompt,
        system=_system(),
        temperature=_TEMPERATURE,
        max_tokens=_MAX_TOKENS,
    )
    sql, reasoning = _parse_response(raw)

    _trace("nl2sql.candidate", sql=sql, reasoning=reasoning, response_chars=len(raw))
    return sql, reasoning


def drain_trace() -> list[dict]:
    """Return the trace records collected so far and clear the buffer."""
    records = list(TRACE)
    TRACE.clear()
    return records


# --- prompt -----------------------------------------------------------------


def _reminder(tables: list[TableSpec]) -> str:
    """Restate the few rules that are cheapest to break, immediately after the question.

    The rendered context runs to several thousand tokens, and the two rules that get
    lost in it are the ones with no local cue in the question: schema qualification,
    and the fact that a metric name is the alias for an expression rather than a column
    that exists. Repeating them last puts them next to the token the model writes first.
    """
    names = ", ".join(f"marts.{table.name}" for table in tables)
    return (
        "## Reminders\n"
        f"- Read only from these tables, written exactly like this: {names}.\n"
        "- Every table reference in the FROM and JOIN clauses carries the `marts.` "
        "prefix. An unqualified table name is a failure.\n"
        "- A name in the Metrics block is an alias, not a column. Write the expression "
        "and alias it, for example `sum(arr) as total_arr`, never `select total_arr`.\n"
        "- Select only column names that appear in the CREATE TABLE blocks above.\n"
        "- For any relative date, anchor to "
        "`(select max(usage_date) from marts.fct_usage_daily)`. Never write "
        "`current_date`, `now()`, or `date_sub`.\n"
        "\nReply with exactly this shape, both keys, nothing before or after it:\n"
        '{"reasoning": "<one or two sentences>", '
        '"sql": "select ... from marts.<table> ..."}'
    )


def _system() -> str:
    """Read the system prompt from disk once per process."""
    global _system_prompt
    if _system_prompt is None:
        if not SYSTEM_PROMPT_PATH.exists():
            raise NL2SQLError(f"System prompt not found at {SYSTEM_PROMPT_PATH}.")
        _system_prompt = SYSTEM_PROMPT_PATH.read_text(encoding="utf-8").strip()
    return _system_prompt


# --- response parsing -------------------------------------------------------


def _parse_response(raw: str) -> tuple[str, str]:
    """Pull (sql, reasoning) out of a model response.

    Three levels of tolerance, because the contract is a request and not a guarantee.
    A well-behaved model returns bare JSON; a smaller one wraps it in a fence, adds a
    sentence of preamble, or leaves a literal newline inside the JSON string, which is
    invalid JSON and would otherwise throw away a perfectly good query.
    """
    text = (raw or "").strip()
    if not text:
        raise NL2SQLError("The model returned an empty response.")

    fenced = _FENCE_RE.search(text)
    body = fenced.group(1).strip() if fenced else text

    for candidate in (body, text):
        parsed = _from_json(candidate)
        if parsed is not None:
            return parsed

    for candidate in (body, text):
        parsed = _from_fields(candidate)
        if parsed is not None:
            return parsed

    # Last resort: read the response as the query itself. It may still be wrapped in a
    # JSON object under a key nothing above recognised, so strip that envelope first.
    sql = _clean_sql(_strip_json_envelope(body))
    if sql:
        return sql, "Model returned bare SQL without the requested JSON envelope."

    raise NL2SQLError(f"Could not find SQL in the model response: {text[:400]}")


def _from_json(text: str) -> tuple[str, str] | None:
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        document = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(document, dict):
        return None

    lowered = {str(key).lower(): value for key, value in document.items()}
    for key in _SQL_KEYS:
        sql = _clean_sql(str(lowered.get(key) or ""))
        if sql:
            return sql, str(lowered.get("reasoning") or "").strip()
    return None


def _from_fields(text: str) -> tuple[str, str] | None:
    """Recover the fields by regex when the JSON as a whole will not parse."""
    match = _SQL_FIELD_RE.search(text)
    if not match:
        return None
    sql = _clean_sql(_unescape(match.group(1)))
    if not sql:
        return None
    reasoning_match = _REASONING_FIELD_RE.search(text)
    reasoning = _unescape(reasoning_match.group(1)).strip() if reasoning_match else ""
    return sql, reasoning


def _strip_json_envelope(text: str) -> str:
    """Pull the first JSON string value that looks like SQL out of an object.

    Reached only when the model put the query behind a key none of `_SQL_KEYS` covers.
    Applied to text that starts with `{` and nowhere else: an unconditional version
    would mangle real SQL, where a double-quoted identifier followed by a comma looks
    exactly like the end of a JSON string followed by the next key.
    """
    stripped = text.strip()
    if not stripped.startswith("{"):
        return text

    for match in _JSON_STRING_RE.finditer(stripped):
        value = _unescape(match.group(1))
        if _SQL_START_RE.match(value.strip()):
            return value
    return text


def _unescape(value: str) -> str:
    try:
        return json.loads(f'"{value}"')
    except json.JSONDecodeError:
        # A raw newline or tab inside the string is what broke json.loads in the first
        # place, so escape the control characters and try once more.
        escaped = value.replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")
        try:
            return json.loads(f'"{escaped}"')
        except json.JSONDecodeError:
            return value


def _clean_sql(sql: str) -> str:
    """Strip fences, leading prose and a trailing semicolon from a SQL candidate."""
    text = sql.strip()
    if not text:
        return ""

    fenced = _FENCE_RE.search(text)
    if fenced:
        text = fenced.group(1).strip()
    text = text.removeprefix("sql\n").strip()

    match = _SQL_START_RE.search(text)
    if not match:
        # No SELECT and no WITH anywhere: this is prose, a refusal, or an apology, and
        # returning it would hand the guard a candidate that was never SQL to begin with.
        return ""

    return text[match.start() :].rstrip().rstrip(";").rstrip()


# --- trace ------------------------------------------------------------------


def _trace(event: str, **fields: object) -> None:
    TRACE.append({"event": event, **fields})
    del TRACE[:-_TRACE_LIMIT]
    if event == "nl2sql.prompt":
        _LOG.info(
            "nl2sql: tables=%s prompt_chars=%s",
            ",".join(str(name) for name in fields.get("tables", [])),
            fields.get("prompt_chars"),
        )
