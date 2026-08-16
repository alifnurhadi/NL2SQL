"""Ask the warehouse one question from the command line.

The thinnest possible shell around `engine.agent.ask`: it renders what the agent already
produced and adds nothing of its own. Every number shown here comes from the trace the
agent emitted, so what the CLI reports and what the Streamlit UI reports in T27 cannot
drift apart.

    python scripts/ask.py "What is total ARR by plan tier?"
    python scripts/ask.py "..." --json      # AgentAnswer as JSON, for scripting
    python scripts/ask.py "..." --explain   # plus the exact prompt the model received
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys

from rich.console import Console
from rich.panel import Panel
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

from engine.agent import ask as run_agent
from engine.types import AgentAnswer, SQLAnswer

# Rows printed. The answer itself may carry up to MAX_ROWS; a terminal is not where
# anyone reads 500 of them, and --json exists for the case where something else does.
PREVIEW_ROWS = 20

# Cells wider than this are cut. One long description column otherwise wraps the whole
# table into unreadability.
MAX_CELL_CHARS = 60

# Exception types that mean the system is not set up rather than the question was bad.
# The agent never raises, so these arrive as the `error_type` of a trace error step.
SETUP_ERRORS = frozenset(
    {"CatalogError", "LLMConfigError", "FileNotFoundError", "NL2SQLError", "SQLGuardError"}
)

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
        help="Emit the AgentAnswer as JSON and print nothing else.",
    )
    parser.add_argument(
        "--explain",
        action="store_true",
        help="Also print the full prompt the model received.",
    )
    args = parser.parse_args(argv)

    answer = run_agent(args.question)
    failure = _failure(answer)

    if args.as_json:
        print(json.dumps(dataclasses.asdict(answer), indent=2, default=str))
    else:
        _render(args.question, answer, explain=args.explain)

    if failure and failure.get("error_type") in SETUP_ERRORS:
        # stderr, so --json output stays parseable even when the run fails.
        print(f"{failure['error_type']}: {failure.get('error', '')}", file=sys.stderr)
        return EXIT_NOT_CONFIGURED
    if failure or (answer.sql_answer is not None and answer.sql_answer.error):
        return EXIT_NO_ANSWER
    return EXIT_OK


def _failure(answer: AgentAnswer) -> dict | None:
    """The payload of the last error step, or None if nothing failed."""
    for step in reversed(answer.trace):
        if step.get("step") == "error":
            return dict(step.get("payload") or {"error": step.get("detail", "")})
    return None


def _render(question: str, answer: AgentAnswer, explain: bool) -> None:
    console.print()
    console.print(Panel(Text(question, style="bold"), title="Question", border_style="cyan"))
    console.print(
        Panel(
            Text(answer.route.reason or "(no reason given)"),
            title=f"Route: {answer.route.kind}",
            border_style="blue",
        )
    )

    tables = _payload(answer, "retrieve_tables").get("scores") or {}
    if tables:
        console.print(_score_table(tables))

    if explain:
        console.print(_prompt_panel(answer))

    sql_answer = answer.sql_answer
    if sql_answer is not None:
        _render_sql(sql_answer)

    if answer.doc_answer is not None and answer.doc_answer.citations:
        console.print(_citation_table(answer))

    # Text, not a bare string: citations are written `[refund-policy.md § Approvals]`, and
    # rich reads square brackets as style markup and silently deletes them. The one thing
    # a grounded answer must not lose is where it came from.
    console.print(Panel(Text(answer.answer or "(no answer)"), title="Answer"))
    console.print(_timing_table(answer))
    # The timing table cannot show this: on the hybrid path the step rows overlap in real
    # time, so the one line that says what concurrency bought goes underneath it.
    for step in answer.trace:
        if step.get("step") == "parallel":
            console.print(f"[dim]{step['detail']}[/dim]")
    console.print()


def _render_sql(answer: SQLAnswer) -> None:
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


def _payload(answer: AgentAnswer, step: str) -> dict:
    """The payload of the last step with this name, or {} if the path never ran it."""
    for record in reversed(answer.trace):
        if record.get("step") == step:
            return dict(record.get("payload") or {})
    return {}


def _score_table(scores: dict) -> Table:
    table = Table(title="Retrieved tables", title_justify="left", header_style="bold")
    table.add_column("table")
    table.add_column("score", justify="right")
    for name, score in scores.items():
        table.add_row(str(name), f"{float(score):.3f}")
    return table


def _citation_table(answer: AgentAnswer) -> Table:
    table = Table(title="Citations", title_justify="left", header_style="bold")
    table.add_column("document")
    table.add_column("section")
    table.add_column("score", justify="right")
    for citation in answer.doc_answer.citations:
        table.add_row(citation.doc, citation.section, f"{citation.score:.3f}")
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


def _timing_table(answer: AgentAnswer) -> Table:
    """Per-step timings from the agent trace, with the remainder made explicit.

    A repair loop runs generation more than once, so a step can appear twice; the rows
    are totals and the `calls` column says how many. The `other` row is the difference
    between the steps and the wall clock, which is where prompt rendering and process
    overhead show up. Without it the numbers quietly fail to add up to the total and the
    reader is left guessing which one is lying.

    On the hybrid path the steps overlap in real time, so their sum can exceed the wall
    clock. That is the concurrency working, and the `parallel` step reports both numbers,
    so `other` is floored at zero rather than shown as a negative.
    """
    measured: dict[str, int] = {}
    counts: dict[str, int] = {}
    for record in answer.trace:
        step = str(record.get("step"))
        if step == "parallel":
            # Its ms is the wall clock of the two steps already listed above it.
            continue
        measured[step] = measured.get(step, 0) + int(record.get("ms") or 0)
        counts[step] = counts.get(step, 0) + 1

    table = Table(title="Timing", title_justify="left", header_style="bold")
    table.add_column("step")
    table.add_column("ms", justify="right")
    table.add_column("calls", justify="right")
    for step, elapsed in measured.items():
        table.add_row(step, f"{elapsed:,}", str(counts[step]))
    table.add_row("other", f"{max(answer.latency_ms - sum(measured.values()), 0):,}", "")
    table.add_row("total", f"{answer.latency_ms:,}", "", style="bold")
    return table


def _prompt_panel(answer: AgentAnswer) -> Panel:
    """The exact system and user prompt of the last generation call."""
    payload = _payload(answer, "generate_sql")
    if "prompt" in payload:
        body = (
            f"### System\n\n{payload.get('system', '')}\n\n### User\n\n{payload.get('prompt', '')}"
        )
        return Panel(
            Syntax(body, "markdown", theme="ansi_dark", word_wrap=True),
            title="Prompt as sent",
            border_style="magenta",
        )
    return Panel("No SQL prompt was rendered on this route.", title="Prompt as sent")


if __name__ == "__main__":
    raise SystemExit(main())
