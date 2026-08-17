"""Natural language to DuckDB SQL generation.

Generation only. The candidate returned here is untrusted text: it has not been
parsed, validated against the guard rules, or executed. `engine.guards.validate_sql`
and the repair loop in T17 own that half.
"""

from __future__ import annotations

import datetime
import decimal
import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Any

import duckdb

from engine import llm
from engine.catalog import (
    caveats_for,
    last_retrieval_reasons,
    last_retrieval_scores,
    render_for_prompt,
    retrieve_tables,
)
from engine.config import REPO_ROOT, get_db, get_settings
from engine.guards import check_query_cost, mask_rows, validate_sql
from engine.types import SQLAnswer, SQLGuardError, TableSpec, ValidatedSQL

_LOG = logging.getLogger(__name__)

PROMPTS_DIR = REPO_ROOT / "engine" / "prompts"
SYSTEM_PROMPT_PATH = PROMPTS_DIR / "nl2sql_system.md"
EXPLAIN_PROMPT_PATH = PROMPTS_DIR / "sql_explain.md"

# temperature=0.0, always. T26 scores this generator against a golden set, and a
# non-zero temperature would make that score a sample rather than a measurement:
# a re-run could move the number without a single line of code changing.
_TEMPERATURE = 0.0
_MAX_TOKENS = 1200

# The trace is a ring buffer rather than an unbounded list so a long-running Streamlit
# session cannot accumulate every prompt it has ever rendered. Records carry the full
# prompt text, which is what `ask.py --explain` and the T27 debug pane display, so the
# cap is what bounds the memory: a few megabytes at worst, and only if nothing drains it.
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

# DuckDB phrasings for an unresolved column, across binder error variants.
_COLUMN_ERROR_RE = re.compile(
    r"referenced column|does not have a column|column named|no column|"
    r"binder error[^\n]*\bcolumn\b",
    re.IGNORECASE,
)

# Result rows sent to the explanation prompt. Twenty is enough for the model to state
# the top of a ranking and the shape of the rest without paying for the whole table.
_EXPLAIN_ROWS = 20

# A figure as written in prose: 22,068,183 / 34.5 / 1000. The inner group ends on a
# digit so a sentence comma after the number is not swallowed into it, which otherwise
# reports "10," as an unsupported figure and reads as a bug in the checker.
_NUMBER_RE = re.compile(r"\d(?:[\d,]*\d)?(?:\.\d+)?")

# Words a caveat must share with the question or the result columns to be worth showing.
# One is enough because only the best-scoring caveat per table is ever a candidate;
# the threshold decides whether that best is related to the question at all.
_MIN_CAVEAT_OVERLAP = 1

_STOPWORDS = frozenset(
    """
    the and for our with what which how many much are was were does did can you your
    that this from into over under about per any all its who whom whose when where why
    has have had will would should could there their them they not but show list give
    """.split()
)

# How long to wait for an interrupted query to unwind before giving up on it.
_INTERRUPT_GRACE_S = 5.0

# Matches guards.ALLOWED_SCHEMAS. Staging and raw stay unreachable by bare name.
_SEARCH_PATH = "marts"

_prompt_cache: dict[Path, str] = {}


class NL2SQLError(RuntimeError):
    """The question could not be turned into a SQL candidate at all.

    Distinct from SQLGuardError, which means a candidate was produced and rejected.
    """


def generate_sql(
    question: str,
    tables: list[TableSpec] | None = None,
    error_context: str | None = None,
) -> tuple[str, str]:
    """Return (sql, reasoning) for a question. Retrieves tables itself when not given.

    The SQL is a raw candidate. It is not validated and must not reach the database
    without passing through `validate_sql` first.

    `error_context` carries the previous attempt's SQL and the verbatim error from the
    guard or the database, turning this into the repair half of the T17 loop.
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
    sections = [context, f"## Question\n\n{question}"]
    if error_context:
        sections.append(_repair_block(error_context, tables))
    sections.append(_reminder(tables))
    prompt = "\n\n".join(sections)

    _trace(
        "nl2sql.prompt",
        question=question,
        tables=[table.name for table in tables],
        prompt=prompt,
        system=_system(),
        prompt_chars=len(prompt),
        system_chars=len(_system()),
        repair=bool(error_context),
    )

    started = time.perf_counter()
    raw = llm.complete(
        prompt,
        system=_system(),
        temperature=_TEMPERATURE,
        max_tokens=_MAX_TOKENS,
    )
    elapsed_ms = _since(started)
    sql, reasoning = _parse_response(raw)

    _trace(
        "nl2sql.candidate",
        sql=sql,
        reasoning=reasoning,
        response_chars=len(raw),
        elapsed_ms=elapsed_ms,
    )
    return sql, reasoning


def execute_sql(validated: ValidatedSQL) -> tuple[list[dict], list[str]]:
    """Run validated SQL on a read-only connection and return (rows, columns).

    Only a ValidatedSQL is accepted, so there is no path from a raw model string to the
    database that does not pass the guard first. The connection is read-only by
    default from `get_db`, which is the second, independent line of defence.

    Two governance controls bracket the execution itself: the cost ceiling plans the
    statement before it runs, and PII masking redacts the rows after it has. Masking
    afterwards is what keeps the aggregates correct - see the note in engine.guards.
    """
    settings = get_settings()
    connection = get_db()
    started = time.perf_counter()
    estimate = 0
    try:
        # The guard accepts a bare catalog table name as well as a marts-qualified one,
        # but DuckDB's search_path is empty by default, so the bare form would fail to
        # bind. Setting it here keeps the two halves agreeing on what is queryable.
        connection.execute(f"set search_path = '{_SEARCH_PATH}'")
        estimate = check_query_cost(connection, validated.sql)
        cursor = _execute_with_timeout(connection, validated.sql, settings.query_timeout_s)
        columns = [description[0] for description in cursor.description or []]
        # One row past the cap, so truncation can be detected rather than guessed at.
        fetched = cursor.fetchmany(settings.max_rows + 1)
    finally:
        elapsed_ms = _since(started)
        connection.close()

    rows = [
        {column: _jsonable(value) for column, value in zip(columns, record, strict=False)}
        for record in fetched[: settings.max_rows]
    ]
    masked = settings.mask_pii
    if masked:
        rows = mask_rows(rows, validated.sql)

    _trace(
        "nl2sql.executed",
        rows=len(rows),
        columns=columns,
        truncated=len(fetched) > len(rows),
        estimated_rows=estimate,
        masked=masked,
        elapsed_ms=elapsed_ms,
    )
    return rows, columns


def answer_sql(question: str, max_attempts: int = 3) -> SQLAnswer:
    """Generate, guard, execute and explain, repairing up to max_attempts times.

    Tables are retrieved once and reused across attempts: the retrieval is not what
    failed, and re-running it would re-embed the question on every repair.
    """
    started = time.perf_counter()
    tables = retrieve_tables(question)
    _trace(
        "nl2sql.retrieved",
        tables=[table.name for table in tables],
        scores=last_retrieval_scores(),
        reasons=last_retrieval_reasons(),
        elapsed_ms=_since(started),
    )
    if not tables:
        return SQLAnswer(
            sql=None,
            rows=[],
            columns=[],
            explanation=(
                "That question does not map to any table in the semantic catalog, so "
                "there is nothing to query. It may be a policy question rather than a "
                "data one."
            ),
            attempts=0,
            error="No catalog table matched the question.",
        )

    error_context: str | None = None
    last_error: str | None = None
    attempts = 0

    for _ in range(max_attempts):
        attempts += 1
        try:
            sql, reasoning = generate_sql(question, tables, error_context=error_context)
        except NL2SQLError as exc:
            last_error = str(exc)
            error_context = None
            continue

        try:
            guard_started = time.perf_counter()
            validated = validate_sql(sql)
            _trace(
                "nl2sql.validated",
                tables=validated.tables_touched,
                readonly=validated.is_readonly,
                elapsed_ms=_since(guard_started),
            )
            rows, columns = execute_sql(validated)
        except SQLGuardError as exc:
            last_error = f"Your SQL was rejected by the safety validator: {exc}"
        except duckdb.Error as exc:
            last_error = f"Your SQL failed to execute: {exc}"
        except QueryTimeout as exc:
            last_error = f"Your SQL was still running after the timeout and was cancelled: {exc}"
        else:
            _trace("nl2sql.answered", attempts=attempts, rows=len(rows))
            return SQLAnswer(
                sql=validated.sql,
                rows=rows,
                columns=columns,
                explanation=_explain(question, validated, rows, reasoning),
                attempts=attempts,
            )

        _LOG.info("nl2sql attempt %d failed: %s", attempts, last_error)
        _trace("nl2sql.repair", attempt=attempts, error=last_error)
        error_context = f"This SQL:\n\n{sql}\n\n{last_error}"

    return SQLAnswer(
        sql=None,
        rows=[],
        columns=[],
        explanation=(
            f"I could not produce a working query for that question in {attempts} attempts. "
            "The last failure is in the error field; rephrasing the question, or naming the "
            "measure you want explicitly, usually gets past it."
        ),
        attempts=attempts,
        error=last_error,
    )


def drain_trace() -> list[dict]:
    """Return the trace records collected so far and clear the buffer."""
    records = list(TRACE)
    TRACE.clear()
    return records


# --- execution ---------------------------------------------------------------


class QueryTimeout(RuntimeError):
    """The query outlived QUERY_TIMEOUT_S and was interrupted."""


def _execute_with_timeout(connection: Any, sql: str, timeout_s: int) -> Any:
    """Execute on a worker thread, interrupting the connection if it overruns.

    DuckDB has no per-statement timeout setting, but `interrupt()` is safe to call
    from another thread and unblocks the running execute. The worker is left to
    unwind on its own; the connection is closed by the caller either way.
    """
    result: dict[str, Any] = {}

    def run() -> None:
        try:
            result["cursor"] = connection.execute(sql)
        except BaseException as exc:  # noqa: BLE001 - re-raised on the calling thread
            result["error"] = exc

    worker = threading.Thread(target=run, name="duckdb-query", daemon=True)
    worker.start()
    worker.join(timeout_s)

    if worker.is_alive():
        connection.interrupt()
        worker.join(_INTERRUPT_GRACE_S)
        raise QueryTimeout(f"exceeded QUERY_TIMEOUT_S of {timeout_s}s")

    if "error" in result:
        raise result["error"]
    return result["cursor"]


def _jsonable(value: Any) -> Any:
    """Coerce a DuckDB value into something the UI, the CLI and json.dumps all accept.

    Decimals become floats: the loss is below the display precision of any money column
    here, and leaving them as Decimal breaks json serialisation in T18 and T26.
    """
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, datetime.datetime | datetime.date | datetime.time):
        return value.isoformat()
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return str(value)


# --- explanation -------------------------------------------------------------


def _explain(question: str, validated: ValidatedSQL, rows: list[dict], reasoning: str) -> str:
    """Turn the result set into a sentence or two of plain English, plus any caveat."""
    settings = get_settings()
    columns = list(rows[0]) if rows else []
    caveats = _relevant_caveats(validated.tables_touched, question, columns)

    if not rows:
        preview = "The query returned zero rows."
    else:
        preview = json.dumps(rows[:_EXPLAIN_ROWS], ensure_ascii=False, default=str)

    sections = [
        f"## Question\n\n{question}",
        f"## Rows returned\n\n{len(rows)}",
        f"## Result (first {_EXPLAIN_ROWS})\n\n{preview}",
    ]
    extremes = _extremes(rows)
    if extremes:
        sections.append(f"## Verified extremes\n\n{extremes}")
    sections.append(f"## How the query was built\n\n{reasoning or 'not stated'}")
    prompt = "\n\n".join(sections)

    started = time.perf_counter()
    try:
        answer = llm.complete(
            prompt,
            system=_prompt(EXPLAIN_PROMPT_PATH),
            temperature=_TEMPERATURE,
            max_tokens=400,
        ).strip()
    except Exception as exc:  # noqa: BLE001 - a missing prose layer must not lose the rows
        _LOG.warning("Explanation generation failed (%s); returning the row count.", exc)
        answer = f"The query returned {len(rows)} row(s). See the table for the values."
    _trace("nl2sql.explained", elapsed_ms=_since(started), chars=len(answer))

    _warn_on_unsupported_figures(answer, question, rows)

    if len(rows) >= settings.max_rows:
        answer += (
            f"\n\nResults are truncated to the first {settings.max_rows} rows (MAX_ROWS); "
            "there may be more."
        )
    if caveats:
        answer += "\n\n" + "\n".join(f"Note: {caveat}" for caveat in caveats)
    return answer


def _extremes(rows: list[dict]) -> str:
    """State which row holds the highest and lowest value of each numeric column.

    Computed here rather than asked for. A small model reads the rows in the order it
    was given them and calls the first one the largest, which is how an explanation
    ends up naming the wrong leader while quoting every number correctly. Comparing
    three numbers is not a job for an LLM when the caller already has them.
    """
    if len(rows) < 2:
        return ""

    labels = [key for key in rows[0] if all(isinstance(row.get(key), str) for row in rows)]
    label = labels[0] if labels else None

    lines: list[str] = []
    for key in rows[0]:
        values = [
            (row[key], row.get(label)) for row in rows if isinstance(row.get(key), int | float)
        ]
        if len(values) < 2 or isinstance(rows[0][key], bool):
            continue
        top, bottom = max(values), min(values)
        lines.append(
            f"{key}: highest is {_format_number(top[0])}"
            + (f" ({top[1]})" if top[1] else "")
            + f", lowest is {_format_number(bottom[0])}"
            + (f" ({bottom[1]})" if bottom[1] else "")
        )
    return "\n".join(lines)


def _format_number(value: float) -> str:
    """Thousands-separated, and never in scientific notation, which no reader wants."""
    return f"{value:,}" if isinstance(value, int) else f"{value:,.2f}"


def _warn_on_unsupported_figures(answer: str, question: str, rows: list[dict]) -> None:
    """Log any number in the explanation that is not in the rows or the question.

    Not enforced, only measured. Rounding, currency symbols and thousands separators
    make a strict check fire on correct answers, and suppressing a good explanation
    over a formatting difference would be the worse error. What this does buy is a
    rate: T26 can count how often the prose invents a figure the query never returned,
    which is the failure that makes a demo look right and be wrong.
    """
    supported = {_digits(str(value)) for row in rows for value in row.values()}
    supported |= {_digits(token) for token in _NUMBER_RE.findall(question)}
    supported |= {str(len(rows))}
    supported.discard("")

    def is_supported(token: str) -> bool:
        normalised = _digits(token)
        return bool(normalised) and any(ref.startswith(normalised) for ref in supported)

    unsupported = [token for token in _NUMBER_RE.findall(answer) if not is_supported(token)]
    if unsupported:
        _LOG.warning(
            "Explanation cites %d figure(s) absent from the result set: %s",
            len(unsupported),
            ", ".join(unsupported[:5]),
        )
        _trace("nl2sql.unsupported_figures", figures=unsupported[:5])


def _digits(text: str) -> str:
    """Normalise a number for comparison: digits and the decimal point only."""
    return re.sub(r"[^\d.]", "", text).rstrip(".")


def _relevant_caveats(tables_touched: list[str], question: str, columns: list[str]) -> list[str]:
    """At most one caveat per touched table, chosen by overlap with what was asked.

    Tables here carry up to five caveats each and only some bear on any one query. The
    first one is not the relevant one: appending a note about churn scoring to a
    revenue total trains the reader to skip the notes, which costs the caveat that does
    matter. Overlap is measured against the question and the result columns, and a
    caveat sharing nothing with either is dropped rather than shown.
    """
    wanted = _terms(f"{question} {' '.join(columns)}")
    if not wanted:
        return []

    selected: list[str] = []
    for name in tables_touched:
        scored = [(len(wanted & _terms(caveat)), caveat) for caveat in caveats_for(name)]
        best = max(scored, default=(0, ""))
        if best[0] >= _MIN_CAVEAT_OVERLAP:
            selected.append(best[1])
    return selected


def _terms(text: str) -> set[str]:
    """Content words, splitting snake_case so `total_arr` yields `total` and `arr`.

    Three letters is the floor rather than four, because arr, mrr and sla are exactly
    the words that decide which caveat is the relevant one.
    """
    words = re.findall(r"[a-z0-9]+", text.lower())
    return {word for word in words if len(word) >= 3 and word not in _STOPWORDS}


# --- prompt -----------------------------------------------------------------


def _repair_block(error_context: str, tables: list[TableSpec]) -> str:
    """Render the previous failure so the next attempt can fix it.

    The error is passed through verbatim, never paraphrased. A binder error names the
    column it could not resolve and often the alternatives it considered, and that
    exact text is what the model needs; a summary of it throws away the only part that
    identifies the mistake.
    """
    block = f"## Your previous attempt failed\n\n{error_context.strip()}\n\nFix it and try again."

    if _is_column_error(error_context):
        # The most common failure by a wide margin, and the cheapest to fix: the model
        # invented a plausible column name. Re-listing the real ones, bare and without
        # descriptions, settles it in one line per table.
        listing = "\n".join(
            f"{table.name}: {', '.join(column.name for column in table.columns)}"
            for table in tables
        )
        block += (
            "\n\nThese are the only columns that exist. Use no others:\n\n"
            f"{listing}\n\nA column not in this list does not exist, whatever it is called "
            "elsewhere. If the value you want is not here, derive it from what is."
        )

    return block


def _is_column_error(text: str) -> bool:
    """True when the database error is an unresolved column reference."""
    return bool(_COLUMN_ERROR_RE.search(text))


def _reminder(tables: list[TableSpec]) -> str:
    """Restate the few rules that are cheapest to break, immediately after the question.

    The rendered context runs to several thousand tokens, and the two rules that get
    lost in it are the ones with no local cue in the question: schema qualification,
    and the fact that a metric name is the alias for an expression rather than a column
    that exists. Repeating them last puts them next to the token the model writes first.

    The display-name rule leads the block, and its position is the whole reason it
    works. T26 filed four evaluation failures against one cause - the model answers a
    "which customers" question with a column of ids - and the same rule stated in the
    catalog's query conventions, or fifth in this list, changed nothing on llama3.1:8b.
    First in the block fixed all of them. Measured, not assumed: a worked example in
    fifth position fixed only the question the example resembled, which is the shape of
    an overfit rather than a rule being followed.
    """
    names = ", ".join(f"marts.{table.name}" for table in tables)
    return (
        "## Reminders\n"
        "- If the question asks which, who, name, or for a list of customers, accounts "
        "or reps, put the display name column (`customer_name`, `rep_name`) in the "
        "select list, not only the id. A column of ids names nobody.\n"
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


def _prompt(path: Path) -> str:
    """Read a prompt from disk once per process."""
    if path not in _prompt_cache:
        if not path.exists():
            raise NL2SQLError(f"Prompt not found at {path}.")
        _prompt_cache[path] = path.read_text(encoding="utf-8").strip()
    return _prompt_cache[path]


def _system() -> str:
    return _prompt(SYSTEM_PROMPT_PATH)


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


def _since(started: float) -> int:
    """Milliseconds elapsed since a perf_counter reading."""
    return int((time.perf_counter() - started) * 1000)


def _trace(event: str, **fields: object) -> None:
    TRACE.append({"event": event, **fields})
    del TRACE[:-_TRACE_LIMIT]
    if event == "nl2sql.prompt":
        _LOG.info(
            "nl2sql: tables=%s prompt_chars=%s",
            ",".join(str(name) for name in fields.get("tables", [])),
            fields.get("prompt_chars"),
        )
