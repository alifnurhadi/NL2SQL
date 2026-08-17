"""The single entrypoint: a question in, a complete answered object out.

Everything downstream - the CLI, the eval harness, the Streamlit app - calls `ask` and
nothing else. That is the whole point of this module: routing, the two engines, the
fusion step and the failure handling live here once, so no caller has to reimplement
the flow and then drift from it.

Two properties this module owes its callers:

- It never raises. A missing index, a dead provider or a bug in a downstream module
  comes back as an `AgentAnswer` whose `answer` says what went wrong in plain language
  and whose trace carries the exception. A demo that shows a stack trace is a demo that
  has stopped.
- The trace is legible. Each step is a dict of `step`, `detail`, `ms` and an optional
  `payload`, where `detail` is a sentence a human reads, not a repr. The payload is
  where the machine-readable material goes (scores, prompts, column lists), so the UI
  can show the sentence and keep the rest behind a fold.

Step timings come from the engines themselves - `nl2sql.drain_trace` and
`rag.drain_trace` - rather than from a stopwatch wrapped around the call, so what the
trace reports is what those modules measured, not what this one inferred.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import lancedb

from engine import catalog, guards, nl2sql, rag, router
from engine.config import get_settings
from engine.synthesize import synthesize
from engine.types import AgentAnswer, DocAnswer, RateLimitError, Route, SQLAnswer

_LOG = logging.getLogger(__name__)

# nl2sql trace event -> the step name it becomes. Events not listed here (the prompt
# record, the final `answered` marker) are folded into another step or dropped: a step
# without a duration is noise on a timing panel.
_SQL_STEPS = {
    "nl2sql.retrieved": "retrieve_tables",
    "nl2sql.candidate": "generate_sql",
    "nl2sql.validated": "validate_sql",
    "nl2sql.executed": "execute_sql",
    "nl2sql.repair": "repair",
    "nl2sql.explained": "explain",
}

_DOC_STEPS = {
    "rag.retrieved": "retrieve_chunks",
    "rag.injection": "injection",
    "rag.answered": "answer_docs",
}

# Details are sentences, and a sentence carrying a full SQL string or a model's whole
# reasoning paragraph stops being one. The long form stays in the payload.
_MAX_DETAIL_CHARS = 160

_FAILURE = (
    "I could not answer that question: {error}. This is a system failure rather than a "
    "problem with the question - the trace shows which step stopped."
)


def ask(question: str) -> AgentAnswer:
    """Answer a question end to end. Never raises; failures come back in the answer.

    The route decides which engines run. `hybrid` runs both concurrently, because the
    two engines share no state and running them one after the other doubles the wait for
    exactly no benefit.
    """
    started = time.perf_counter()
    question = (question or "").strip()
    trace: list[dict] = []
    sql_answer: SQLAnswer | None = None
    doc_answer: DocAnswer | None = None

    # Both engines write to module-level ring buffers. Draining first means a previous
    # question's records cannot be attributed to this one.
    nl2sql.drain_trace()
    rag.drain_trace()

    try:
        guards.check_rate_limit()
    except RateLimitError as exc:
        # Refused before the router, because the router is itself a model call and the
        # point of the limit is to stop spending on a question that will not be answered.
        _step(trace, "rate_limit", str(exc), 0)
        refused = Route(kind="clarify", reason="Rate limit reached.")
        _audit(question, refused, None, None, trace, _ms(started), error=str(exc))
        return AgentAnswer(
            answer=str(exc),
            route=refused,
            sql_answer=None,
            doc_answer=None,
            trace=trace,
            latency_ms=_ms(started),
        )

    decided = _route(question, trace)

    try:
        if decided.kind == "clarify":
            answer = _clarify(decided, trace)
        elif decided.kind == "docs":
            doc_answer = _run_docs(question, trace)
            answer = doc_answer.answer if doc_answer else _failed(trace)
        elif decided.kind == "hybrid":
            sql_answer, doc_answer = _run_both(question, trace)
            answer = _synthesize(question, sql_answer, doc_answer, trace)
        else:
            sql_answer = _run_sql(question, trace)
            answer = sql_answer.explanation if sql_answer else _failed(trace)
    except Exception as exc:  # noqa: BLE001 - the contract is that nothing escapes
        _LOG.exception("Agent failed on %r", question)
        _step(trace, "error", f"The {decided.kind} path failed: {exc}", 0, _error_payload(exc))
        answer = _FAILURE.format(error=exc)

    latency_ms = _ms(started)
    _audit(question, decided, sql_answer, doc_answer, trace, latency_ms)

    return AgentAnswer(
        answer=answer or _FAILURE.format(error="the answer came back empty"),
        route=decided,
        sql_answer=sql_answer,
        doc_answer=doc_answer,
        trace=trace,
        latency_ms=latency_ms,
    )


def warm_up() -> None:
    """Load the catalog and open both vector indexes ahead of the first question.

    Cold, the first question pays for a YAML parse and two LanceDB table opens on top of
    its own work, which reads on stage as the agent being slow when it is really the
    process being new. Called once at Streamlit startup. Failures are logged and
    swallowed: a warm-up that raises would take down an app that would otherwise have
    run, and every one of these paths reports its own missing-index error later anyway.
    """
    started = time.perf_counter()

    try:
        tables = len(catalog.load_catalog().tables)
    except Exception as exc:  # noqa: BLE001 - warm-up is best effort by definition
        _LOG.warning("Warm-up could not load the catalog: %s", exc)
        tables = 0

    opened = []
    try:
        db = lancedb.connect(str(get_settings().lancedb_path))
        for name in (catalog.INDEX_TABLE_NAME, rag.TABLE_NAME):
            try:
                db.open_table(name)
                opened.append(name)
            except Exception as exc:  # noqa: BLE001
                _LOG.warning("Warm-up could not open index %r: %s", name, exc)
    except Exception as exc:  # noqa: BLE001
        _LOG.warning("Warm-up could not reach LanceDB: %s", exc)

    _LOG.info(
        "Warm-up: %d catalog tables, indexes [%s], %d ms", tables, ", ".join(opened), _ms(started)
    )


# --- the four paths -----------------------------------------------------------


def _route(question: str, trace: list[dict]) -> Route:
    """Decide the route, recording it. A router that dies is itself a routing decision.

    `router.route` already falls back to keyword routing when the provider fails, so an
    exception here means something structural (no catalog, no corpus). There is nothing
    to query in that state, so the question comes back as clarify rather than being sent
    down a path that is certain to fail again a minute later.
    """
    started = time.perf_counter()
    try:
        decided = router.route(question)
    except Exception as exc:  # noqa: BLE001
        _LOG.exception("Routing failed on %r", question)
        _step(trace, "route", f"Routing failed: {exc}", _ms(started), _error_payload(exc))
        return Route(kind="clarify", reason=f"Routing failed: {exc}")

    _step(
        trace,
        "route",
        f"Sent to {decided.kind}: {decided.reason}",
        _ms(started),
        {"kind": decided.kind, "reason": decided.reason},
    )
    return decided


def _clarify(decided: Route, trace: list[dict]) -> str:
    """The clarify path asks rather than guesses, and calls no engine at all."""
    question = decided.clarifying_question or (
        "I need a bit more to work with. Which accounts, which measure, and over what "
        "period should I look at?"
    )
    _step(trace, "clarify", "Asked for detail instead of guessing at a query.", 0)
    return question


def _run_sql(question: str, trace: list[dict]) -> SQLAnswer | None:
    answer = _guarded(nl2sql.answer_sql, question, step="answer_sql", trace=trace)
    trace.extend(_sql_trace(nl2sql.drain_trace()))
    return answer


def _run_docs(question: str, trace: list[dict]) -> DocAnswer | None:
    answer = _guarded(rag.answer_docs, question, step="answer_docs", trace=trace)
    trace.extend(_doc_trace(rag.drain_trace()))
    return answer


def _run_both(question: str, trace: list[dict]) -> tuple[SQLAnswer | None, DocAnswer | None]:
    """Run both engines at once and record what concurrency actually bought.

    Each side is settled independently: a hybrid question where the warehouse half fails
    still has a policy answer worth giving, and `synthesize` is built to take one source.
    """
    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="agent") as pool:
        sql_future = pool.submit(_timed, nl2sql.answer_sql, question)
        doc_future = pool.submit(_timed, rag.answer_docs, question)
        sql_answer, sql_ms = _settled(sql_future, "answer_sql", trace)
        doc_answer, doc_ms = _settled(doc_future, "answer_docs", trace)
    wall_ms = _ms(started)

    trace.extend(_sql_trace(nl2sql.drain_trace()))
    trace.extend(_doc_trace(rag.drain_trace()))
    _step(
        trace,
        "parallel",
        f"Warehouse and document engines ran together: {wall_ms} ms of wall clock "
        f"against {sql_ms + doc_ms} ms of work.",
        wall_ms,
        {"sql_ms": sql_ms, "doc_ms": doc_ms, "serial_ms": sql_ms + doc_ms},
    )
    return sql_answer, doc_answer


def _synthesize(
    question: str,
    sql_answer: SQLAnswer | None,
    doc_answer: DocAnswer | None,
    trace: list[dict],
) -> str:
    started = time.perf_counter()
    try:
        answer = synthesize(question, sql_answer, doc_answer)
    except Exception as exc:  # noqa: BLE001 - fall back to whichever half survived
        _LOG.exception("Synthesis failed on %r", question)
        _step(trace, "synthesize", f"Synthesis failed: {exc}", _ms(started), _error_payload(exc))
        return _fallback_answer(sql_answer, doc_answer, exc)

    _step(
        trace,
        "synthesize",
        f"Fused {_sources(sql_answer, doc_answer)} into one answer ({len(answer)} chars).",
        _ms(started),
    )
    return answer


def _fallback_answer(
    sql_answer: SQLAnswer | None, doc_answer: DocAnswer | None, exc: Exception
) -> str:
    """One half of a hybrid answer, when fusing the two halves is what broke."""
    for half in (
        doc_answer.answer if doc_answer else "",
        sql_answer.explanation if sql_answer else "",
    ):
        if half:
            return f"{half}\n\n(These sources could not be combined: {exc}.)"
    return _FAILURE.format(error=exc)


# --- running an engine safely -------------------------------------------------


def _timed(function: Callable[..., Any], *args: Any) -> tuple[Any, int]:
    started = time.perf_counter()
    return function(*args), _ms(started)


def _guarded(function: Callable[..., Any], question: str, step: str, trace: list[dict]) -> Any:
    """Call an engine, turning any exception into a trace step and a None result."""
    try:
        return function(question)
    except Exception as exc:  # noqa: BLE001 - engines are allowed to fail, we are not
        _LOG.exception("%s failed on %r", step, question)
        _step(trace, "error", f"{step} failed: {exc}", 0, _error_payload(exc))
        return None


def _settled(future: Any, step: str, trace: list[dict]) -> tuple[Any, int]:
    try:
        return future.result()
    except Exception as exc:  # noqa: BLE001
        _LOG.exception("%s failed in the hybrid path", step)
        _step(trace, "error", f"{step} failed: {exc}", 0, _error_payload(exc))
        return None, 0


def _failed(trace: list[dict]) -> str:
    """The answer text for a path whose only engine died. The trace holds the why."""
    for record in reversed(trace):
        if record["step"] == "error":
            return _FAILURE.format(error=record.get("payload", {}).get("error", record["detail"]))
    return _FAILURE.format(error="the engine returned nothing")


# --- engine traces -> readable steps ------------------------------------------


def _sql_trace(records: list[dict]) -> list[dict]:
    """Turn nl2sql's event records into steps, in the order they were emitted.

    The prompt record carries no duration but holds the exact text sent to the model,
    which is what `ask.py --explain` and the T27 debug pane render. It is attached to the
    generation step that follows it rather than becoming a step of its own.
    """
    steps: list[dict] = []
    pending_prompt: dict | None = None

    for record in records:
        event = str(record.get("event"))
        if event == "nl2sql.prompt":
            pending_prompt = record
            continue

        name = _SQL_STEPS.get(event)
        if name is None:
            continue

        payload = _sql_payload(event, record)
        if name == "generate_sql" and pending_prompt is not None:
            payload["prompt"] = pending_prompt.get("prompt", "")
            payload["system"] = pending_prompt.get("system", "")
            payload["repair"] = bool(pending_prompt.get("repair"))
            pending_prompt = None

        steps.append(
            {
                "step": name,
                "detail": _sql_detail(event, record),
                "ms": int(record.get("elapsed_ms") or 0),
                "payload": payload,
            }
        )
    return steps


def _sql_detail(event: str, record: dict) -> str:
    if event == "nl2sql.retrieved":
        tables = [str(name) for name in record.get("tables") or []]
        return f"Matched {len(tables)} catalog table(s): {', '.join(tables) or 'none'}."
    if event == "nl2sql.candidate":
        reasoning = _trim(str(record.get("reasoning") or "").strip())
        return f"Wrote a candidate query. {reasoning}" if reasoning else "Wrote a candidate query."
    if event == "nl2sql.validated":
        tables = [str(name) for name in record.get("tables") or []]
        return (
            "Guard passed: single read-only select over "
            f"{', '.join(tables) or 'no table'}, row cap applied."
        )
    if event == "nl2sql.executed":
        rows = int(record.get("rows") or 0)
        columns = len(record.get("columns") or [])
        tail = " (truncated at the row cap)" if record.get("truncated") else ""
        return f"Query returned {rows} row(s) across {columns} column(s){tail}."
    if event == "nl2sql.repair":
        return (
            f"Attempt {record.get('attempt')} failed, retrying with the error fed back: "
            f"{_trim(str(record.get('error') or ''))}"
        )
    if event == "nl2sql.explained":
        return f"Explained the result in plain language ({record.get('chars')} chars)."
    return event


def _sql_payload(event: str, record: dict) -> dict:
    if event == "nl2sql.validated":
        # Carried into the payload rather than left in the sentence because the audit
        # log reads the tables from here: they are the "what was touched" column, and
        # re-parsing the SQL to recover a list the guard already computed is waste.
        return {"tables": record.get("tables") or []}
    if event == "nl2sql.executed":
        return {
            "columns": record.get("columns") or [],
            "truncated": bool(record.get("truncated")),
            "estimated_rows": record.get("estimated_rows"),
            "masked": bool(record.get("masked")),
        }
    if event == "nl2sql.retrieved":
        return {
            "tables": record.get("tables") or [],
            "scores": record.get("scores") or {},
            "reasons": record.get("reasons") or {},
        }
    if event == "nl2sql.candidate":
        return {"sql": record.get("sql", ""), "reasoning": record.get("reasoning", "")}
    if event == "nl2sql.repair":
        return {"error": record.get("error", "")}
    return {}


def _doc_trace(records: list[dict]) -> list[dict]:
    steps: list[dict] = []
    for record in records:
        name = _DOC_STEPS.get(str(record.get("event")))
        if name is None:
            continue
        if name == "retrieve_chunks":
            docs = [str(doc) for doc in record.get("docs") or []]
            detail = (
                f"Retrieved {record.get('chunks')} chunk(s) from {len(docs)} document(s): "
                f"{', '.join(docs) or 'none'} (best score {record.get('top_score')})."
            )
            payload = {
                "docs": docs,
                "top_score": record.get("top_score"),
                "selected": record.get("selected") or [],
            }
        elif name == "injection":
            patterns = [str(pattern) for pattern in record.get("patterns") or []]
            detail = (
                f"{record.get('chunks')} retrieved chunk(s) contain instruction-shaped "
                f"text ({', '.join(patterns)}); the excerpts are fenced as untrusted "
                "content and the answer is not permitted to follow them."
            )
            payload = {"patterns": patterns, "flagged": record.get("flagged") or []}
        else:
            detail = (
                f"Answered from the excerpts with {record.get('citations')} citation(s) "
                f"({record.get('chars')} chars)."
            )
            payload = {"citations": record.get("citations")}
        steps.append(
            {
                "step": name,
                "detail": detail,
                "ms": int(record.get("elapsed_ms") or 0),
                "payload": payload,
            }
        )
    return steps


# --- audit --------------------------------------------------------------------


def _audit(
    question: str,
    route: Route,
    sql_answer: SQLAnswer | None,
    doc_answer: DocAnswer | None,
    trace: list[dict],
    latency_ms: int,
    error: str | None = None,
) -> None:
    """Record one answered question in logs/audit.jsonl.

    Written here rather than in each engine because this is the only place that sees a
    whole question: the route it took, both halves of a hybrid, and the wall clock a
    user actually waited. One line per question, whatever path it took, including the
    ones that failed - a log that only records successes answers no question a
    compliance team has.

    The question is stored verbatim. It is the field an investigation starts from, and
    a redacted question makes the log unusable for the purpose it exists for; the
    retention decision that follows from that belongs to whoever runs this, and is
    written down in docs/security.md rather than silently made here.
    """
    tables: list[str] = []
    injection: list[str] = []
    for record in trace:
        if record["step"] == "validate_sql":
            tables = list(record.get("payload", {}).get("tables") or [])
        if record["step"] == "injection":
            injection = list(record.get("payload", {}).get("patterns") or [])

    guards.audit(
        {
            "question": question,
            "route": route.kind,
            "route_reason": route.reason,
            "sql": sql_answer.sql if sql_answer else None,
            "tables_touched": tables,
            "rows": len(sql_answer.rows) if sql_answer else 0,
            "attempts": sql_answer.attempts if sql_answer else 0,
            "citations": [citation.chunk_id for citation in doc_answer.citations]
            if doc_answer
            else [],
            "pii_masked": get_settings().mask_pii,
            "injection_patterns": injection,
            "latency_ms": latency_ms,
            "error": error or (sql_answer.error if sql_answer else None),
        }
    )


# --- small helpers ------------------------------------------------------------


def _step(trace: list[dict], step: str, detail: str, ms: int, payload: dict | None = None) -> None:
    record: dict = {"step": step, "detail": detail, "ms": int(ms)}
    if payload:
        record["payload"] = payload
    trace.append(record)


def _sources(sql_answer: SQLAnswer | None, doc_answer: DocAnswer | None) -> str:
    rows = len(sql_answer.rows) if sql_answer else 0
    citations = len(doc_answer.citations) if doc_answer else 0
    return f"{rows} result row(s) and {citations} citation(s)"


def _error_payload(exc: Exception) -> dict:
    """The exception type travels with the message so callers can tell a broken setup
    (no catalog, no index, no provider) from a question the engines simply could not
    answer. `scripts/ask.py` maps it to an exit code."""
    return {"error_type": type(exc).__name__, "error": str(exc)}


def _trim(text: str) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= _MAX_DETAIL_CHARS:
        return collapsed
    return collapsed[: _MAX_DETAIL_CHARS - 1].rstrip() + "…"


def _ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)
