"""Ask the warehouse one question from the command line.

The thinnest possible shell around `engine.nl2sql.answer_sql`: it renders what the
pipeline already produced and adds nothing of its own. Every number shown here comes
from the trace the engine emitted, so what the CLI reports and what the Streamlit UI
reports in T27 cannot drift apart.

    python scripts/ask.py "What is total ARR by plan tier?"
    python scripts/ask.py "..." --json      # SQLAnswer as JSON, for scripting
    python scripts/ask.py "..." --explain   # plus the exact prompt the model received
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
import time

from rich.console import Console
from rich.panel import Panel
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

from engine.nl2sql import NL2SQLError, answer_sql, drain_trace
from engine.types import CatalogError, LLMConfigError, SQLAnswer, SQLGuardError

# Rows printed. The answer itself may carry up to MAX_ROWS; a terminal is not where
# anyone reads 500 of them, and --json exists for the case where something else does.
PREVIEW_ROWS = 20

# Cells wider than this are cut. One long description column otherwise wraps the whole
# table into unreadability.
MAX_CELL_CHARS = 60

# Trace event -> the timing line it feeds. Anything else in the trace is not a phase.
PHASES = {
    "nl2sql.retrieved": "retrieval",
    "nl2sql.candidate": "generation",
    "nl2sql.executed": "execution",
    "nl2sql.explained": "explanation",
}

# Failures that mean the system is not set up rather than the question was bad. They
# get a plain sentence and a distinct exit code, never a traceback.
SETUP_ERRORS = (CatalogError, LLMConfigError, FileNotFoundError, NL2SQLError, SQLGuardError)

EXIT_OK = 0
EXIT_NO_ANSWER = 1
EXIT_NOT_CONFIGURED = 2

console = Console()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ask.py",
        description="Ask a natural-language question about the warehouse.",
    )
    parser.add_argument("question", help="The question, quoted.")
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit the SQLAnswer as JSON and print nothing else.",
    )
    parser.add_argument(
        "--explain",
        action="store_true",
        help="Also print the full prompt the model received.",
    )
    parser.add_argument(
        "--max-attempts",
        type=int,
        default=3,
        help="Repair attempts before giving up (default: 3).",
    )
    args = parser.parse_args(argv)

    started = time.perf_counter()
    try:
        answer = answer_sql(args.question, max_attempts=args.max_attempts)
    except SETUP_ERRORS as exc:
        # stderr, so --json output stays parseable even when the run fails.
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_NOT_CONFIGURED
    total_ms = int((time.perf_counter() - started) * 1000)
    trace = drain_trace()

    if args.as_json:
        print(json.dumps(dataclasses.asdict(answer), indent=2, default=str))
    else:
        _render(args.question, answer, trace, total_ms, explain=args.explain)

    return EXIT_NO_ANSWER if answer.error else EXIT_OK


def _render(
    question: str,
    answer: SQLAnswer,
    trace: list[dict],
    total_ms: int,
    explain: bool,
) -> None:
    console.print()
    console.print(Panel(Text(question, style="bold"), title="Question", border_style="cyan"))

    tables = _retrieved(trace)
    if tables:
        console.print(_score_table(tables))

    if explain:
        console.print(_prompt_panel(trace))

    if answer.sql:
        console.print(
            Panel(
                Syntax(answer.sql, "sql", theme="ansi_dark", word_wrap=True),
                title=f"SQL (attempt {answer.attempts})",
                border_style="green",
            )
        )

    if answer.error:
        console.print(Panel(Text(answer.error, style="red"), title="Error", border_style="red"))
    elif answer.rows:
        console.print(_result_table(answer))
        console.print(f"[dim]{_row_summary(answer.rows)}[/dim]")
    else:
        console.print("[yellow]The query returned no rows.[/yellow]")

    console.print(Panel(answer.explanation or "(no explanation)", title="Answer"))
    console.print(_timing_table(trace, total_ms))
    console.print()


def _retrieved(trace: list[dict]) -> dict[str, float]:
    """Table scores from the last retrieval in the trace, or {} if there was none."""
    for record in reversed(trace):
        if record.get("event") == "nl2sql.retrieved":
            scores = record.get("scores") or {}
            return {str(name): float(score) for name, score in scores.items()}
    return {}


def _score_table(scores: dict[str, float]) -> Table:
    table = Table(title="Retrieved tables", title_justify="left", header_style="bold")
    table.add_column("table")
    table.add_column("score", justify="right")
    for name, score in scores.items():
        table.add_row(name, f"{score:.3f}")
    return table


def _row_summary(rows: list[dict]) -> str:
    """The row count, printed beside the table rather than as its caption.

    A rich caption is wrapped to the table's own width, so a single narrow column folds
    this sentence into three unreadable lines exactly when it is doing its only job.
    """
    if len(rows) <= PREVIEW_ROWS:
        return f"{len(rows)} row(s)"
    return f"{len(rows)} row(s), showing the first {PREVIEW_ROWS}"


def _result_table(answer: SQLAnswer) -> Table:
    shown = answer.rows[:PREVIEW_ROWS]
    table = Table(title="Result", title_justify="left", header_style="bold")
    # Columns come from the answer, not from the first row, so a column that is null in
    # every row still appears rather than silently vanishing from the output.
    columns = answer.columns or list(shown[0])
    for column in columns:
        numeric = any(isinstance(row.get(column), int | float) for row in shown)
        table.add_column(column, justify="right" if numeric else "left")
    for row in shown:
        table.add_row(*(_cell(row.get(column)) for column in columns))
    return table


def _cell(value: object) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        return f"{value:,.2f}"
    text = str(value)
    return text if len(text) <= MAX_CELL_CHARS else text[: MAX_CELL_CHARS - 1] + "…"


def _timing_table(trace: list[dict], total_ms: int) -> Table:
    """Per-phase timings, summed over attempts, with the remainder made explicit.

    A repair loop runs generation more than once, so these are totals rather than
    single-call latencies; the attempt count is on the SQL panel. The `other` line is
    the difference between the phases and the wall clock, which is where prompt
    rendering and process overhead show up. Without it the three numbers quietly fail
    to add up to the total and the reader is left guessing which one is lying.
    """
    measured: dict[str, int] = dict.fromkeys(PHASES.values(), 0)
    counts: dict[str, int] = dict.fromkeys(PHASES.values(), 0)
    for record in trace:
        phase = PHASES.get(str(record.get("event")))
        if phase is None:
            continue
        measured[phase] += int(record.get("elapsed_ms") or 0)
        counts[phase] += 1

    table = Table(title="Timing", title_justify="left", header_style="bold")
    table.add_column("phase")
    table.add_column("ms", justify="right")
    table.add_column("calls", justify="right")
    for phase, elapsed in measured.items():
        table.add_row(phase, f"{elapsed:,}", str(counts[phase]))
    table.add_row("other", f"{max(total_ms - sum(measured.values()), 0):,}", "")
    table.add_row("total", f"{total_ms:,}", "", style="bold")
    return table


def _prompt_panel(trace: list[dict]) -> Panel:
    """The exact system and user prompt of the last generation call."""
    for record in reversed(trace):
        if record.get("event") == "nl2sql.prompt":
            body = (
                f"### System\n\n{record.get('system', '')}\n\n"
                f"### User\n\n{record.get('prompt', '')}"
            )
            return Panel(
                Syntax(body, "markdown", theme="ansi_dark", word_wrap=True),
                title="Prompt as sent",
                border_style="magenta",
            )
    return Panel("No prompt was rendered: retrieval returned nothing.", title="Prompt as sent")


if __name__ == "__main__":
    raise SystemExit(main())
