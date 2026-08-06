"""Load raw CSVs into DuckDB raw_* tables.

The raw layer is a faithful copy of source: everything is loaded as VARCHAR and
nothing is cleaned. Type casting, trimming, deduplication and date normalisation
are the staging layer's job. Keeping raw faithful is what makes staging auditable.

What this script does provide is the operational scaffolding around the load:
idempotency, watermark-based incrementals, an upsert for the mutable dimensions,
data-quality capture, and a loud failure when a source arrives broken.

This is the only script permitted to open DuckDB with read_only=False.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import duckdb
from rich.console import Console
from rich.table import Table

from engine.config import REPO_ROOT, get_db

RAW_DIR = REPO_ROOT / "data" / "raw"
STATE_DIR = REPO_ROOT / "data" / "_state"
WATERMARK_PATH = STATE_DIR / "watermarks.json"
DQ_REPORT_PATH = STATE_DIR / "dq_report.json"

# A source that loses more than this share of its rows between runs is assumed
# broken rather than genuinely shrunken.
MAX_SHRINK = 0.50

console = Console()


@dataclass(frozen=True)
class SourceSpec:
    """How one CSV source is loaded and checked."""

    name: str
    primary_key: str | None = None
    # SQL expression over the raw VARCHAR column producing a comparable timestamp.
    # Parsing here is for watermark arithmetic only; stored values stay untouched.
    watermark_column: str | None = None
    watermark_expr: str | None = None
    mode: str = "replace"  # replace | append | upsert
    numeric_columns: tuple[str, ...] = field(default_factory=tuple)


# invoice_date carries the injected DD/MM/YYYY defect, so its watermark expression
# has to try both formats. Comparing the raw strings would silently mis-order them.
INVOICE_DATE_EXPR = (
    "coalesce(try_strptime(invoice_date, '%Y-%m-%d'), try_strptime(invoice_date, '%d/%m/%Y'))"
)

SOURCES: tuple[SourceSpec, ...] = (
    SourceSpec(
        name="customers",
        primary_key="customer_id",
        watermark_column="updated_at",
        watermark_expr="try_cast(updated_at as timestamp)",
        mode="upsert",
        numeric_columns=("employee_count",),
    ),
    SourceSpec(
        name="subscriptions",
        primary_key="subscription_id",
        watermark_column="updated_at",
        watermark_expr="try_cast(updated_at as timestamp)",
        mode="upsert",
        numeric_columns=("mrr", "seats"),
    ),
    SourceSpec(
        name="invoices",
        primary_key="invoice_id",
        watermark_column="invoice_date",
        watermark_expr=INVOICE_DATE_EXPR,
        mode="append",
        numeric_columns=("amount",),
    ),
    SourceSpec(
        name="usage_events",
        primary_key="event_id",
        watermark_column="event_date",
        watermark_expr="try_cast(event_date as timestamp)",
        mode="append",
        numeric_columns=("event_count",),
    ),
    SourceSpec(
        name="support_tickets",
        primary_key="ticket_id",
        watermark_column="opened_at",
        watermark_expr="try_cast(opened_at as timestamp)",
        mode="append",
        numeric_columns=("satisfaction_score",),
    ),
    # No watermark column in the spec's list, and small enough that a full replace
    # is cheaper than the bookkeeping an incremental would need.
    SourceSpec(name="payments", primary_key="payment_id", numeric_columns=("amount",)),
    SourceSpec(name="products", primary_key="product_id", numeric_columns=("list_price_monthly",)),
    SourceSpec(name="sales_reps", primary_key="rep_id"),
)


class IngestError(RuntimeError):
    """A source failed validation and the load must not proceed."""


# --- state ------------------------------------------------------------------


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def write_state(path: Path, payload: dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


# --- source inspection ------------------------------------------------------


def source_relation(spec: SourceSpec) -> str:
    """A read_csv call that keeps every column as VARCHAR."""
    path = RAW_DIR / f"{spec.name}.csv"
    if not path.exists():
        raise IngestError(f"Missing source file {path.relative_to(REPO_ROOT)}. Run 'make seed'.")
    return f"read_csv('{path.as_posix()}', all_varchar = true, header = true)"


def source_columns(con: duckdb.DuckDBPyConnection, spec: SourceSpec) -> list[str]:
    relation = source_relation(spec)
    return [row[0] for row in con.execute(f"describe select * from {relation}").fetchall()]


def profile_source(
    con: duckdb.DuckDBPyConnection, spec: SourceSpec, columns: list[str]
) -> dict[str, Any]:
    """Row count, per-column null rate, duplicate PK count, numeric ranges."""
    relation = source_relation(spec)

    parts = ["count(*) as row_count"]
    for column in columns:
        parts.append(f'sum(case when "{column}" is null then 1 else 0 end) as "null__{column}"')
    for column in spec.numeric_columns:
        parts.append(f'min(try_cast("{column}" as double)) as "min__{column}"')
        parts.append(f'max(try_cast("{column}" as double)) as "max__{column}"')

    row = con.execute(f"select {', '.join(parts)} from {relation}").fetchone()
    labels = [description[0] for description in con.description]
    values = dict(zip(labels, row, strict=True))

    row_count = int(values["row_count"])
    duplicate_pks = 0
    if spec.primary_key:
        duplicate_pks = int(
            con.execute(
                f'select count(*) from (select "{spec.primary_key}" from {relation} '
                f'group by 1 having count(*) > 1)'
            ).fetchone()[0]
        )

    null_rates = {
        column: round(int(values[f"null__{column}"]) / row_count, 6) if row_count else 0.0
        for column in columns
    }
    ranges = {
        column: {"min": values[f"min__{column}"], "max": values[f"max__{column}"]}
        for column in spec.numeric_columns
    }

    return {
        "row_count": row_count,
        "null_rates": null_rates,
        "duplicate_pk_groups": duplicate_pks,
        "numeric_ranges": ranges,
    }


def guard(spec: SourceSpec, profile: dict[str, Any], previous: dict[str, Any]) -> None:
    """Abort before loading if the source looks broken rather than merely changed."""
    row_count = profile["row_count"]
    if row_count == 0:
        raise IngestError(f"{spec.name}: source arrived with 0 rows; refusing to load.")

    prior = previous.get(spec.name, {}).get("row_count")
    if prior:
        drop = (prior - row_count) / prior
        if drop > MAX_SHRINK:
            raise IngestError(
                f"{spec.name}: row count fell {drop:.1%} versus the previous run "
                f"({prior:,} -> {row_count:,}), beyond the {MAX_SHRINK:.0%} tolerance. "
                "Refusing to load. Re-run 'make seed' or investigate the source."
            )


# --- loading ----------------------------------------------------------------


def metadata_select(columns: list[str], spec: SourceSpec) -> str:
    quoted = ", ".join(f'"{column}"' for column in columns)
    source_file = (RAW_DIR / f"{spec.name}.csv").relative_to(REPO_ROOT).as_posix()
    return f"{quoted}, now() as _ingested_at, '{source_file}' as _source_file"


def table_exists(con: duckdb.DuckDBPyConnection, table: str) -> bool:
    return (
        con.execute(
            "select count(*) from information_schema.tables where table_name = ?", [table]
        ).fetchone()[0]
        > 0
    )


def load_source(
    con: duckdb.DuckDBPyConnection,
    spec: SourceSpec,
    columns: list[str],
    watermark: str | None,
) -> int:
    """Load one source inside a transaction. Returns rows written."""
    table = f"raw_{spec.name}"
    relation = source_relation(spec)
    projection = metadata_select(columns, spec)

    con.execute("begin transaction")
    try:
        before = (
            con.execute(f"select count(*) from {table}").fetchone()[0]
            if table_exists(con, table)
            else 0
        )

        # Create the shell empty first so append and upsert run their real code path
        # on run one. Seeding the table with a plain full load instead would make the
        # first run disagree with every later run, which is the subtle way an
        # "idempotent" loader turns out not to be.
        if spec.mode != "replace" and not table_exists(con, table):
            con.execute(
                f"create table {table} as select {projection} from {relation} where false"
            )
            before = 0

        if spec.mode == "replace":
            con.execute(f"create or replace table {table} as select {projection} from {relation}")

        elif spec.mode == "append":
            # The watermark narrows the scan; the primary-key anti-join is what
            # actually guarantees idempotency. Using >= rather than > means rows
            # sharing the boundary timestamp are not lost, and re-reading them is
            # harmless because the anti-join discards what is already stored.
            predicate = "true"
            if watermark and spec.watermark_expr:
                predicate = (
                    f"({spec.watermark_expr} >= timestamp '{watermark}' "
                    f"or {spec.watermark_expr} is null)"
                )
            con.execute(
                f"insert into {table} "
                f"select {projection} from {relation} s "
                f"where {predicate} and not exists ("
                f'  select 1 from {table} t where t."{spec.primary_key}" = s."{spec.primary_key}"'
                f")"
            )

        elif spec.mode == "upsert":
            # Classic late-arriving-data pattern: a mutable source re-sends a key
            # every time the record changes, so the same primary key arrives more
            # than once carrying different updated_at values.
            #
            # The merge key is therefore (primary key, updated_at), not the primary
            # key alone. Every version the source has ever sent is retained here and
            # the greatest updated_at per key wins downstream, in staging. Collapsing
            # to one row per key at this point would be cleaning, which the raw layer
            # does not do -- and it would destroy the duplicate-key defect that PRD
            # section 6 assigns to the staging layer to fix, plus the change history
            # that the SCD-2 dimension is built from.
            con.execute(
                f"insert into {table} "
                f"select {projection} from {relation} s "
                f"where not exists ("
                f"  select 1 from {table} t "
                f'  where t."{spec.primary_key}" = s."{spec.primary_key}" '
                f"    and t.{spec.watermark_column} is not distinct from s.{spec.watermark_column}"
                f")"
            )

        else:
            raise IngestError(f"{spec.name}: unknown load mode '{spec.mode}'")

        after = con.execute(f"select count(*) from {table}").fetchone()[0]
        con.execute("commit")
    except Exception:
        con.execute("rollback")
        raise

    return after - before


def compute_watermark(
    con: duckdb.DuckDBPyConnection, spec: SourceSpec
) -> str | None:
    if not spec.watermark_expr:
        return None
    relation = source_relation(spec)
    value = con.execute(f"select max({spec.watermark_expr}) from {relation}").fetchone()[0]
    return value.isoformat(sep=" ") if value else None


# --- entrypoint -------------------------------------------------------------


def main() -> int:
    if not RAW_DIR.exists():
        console.print(f"[red]No raw directory at {RAW_DIR}. Run 'make seed' first.[/red]")
        return 1

    watermarks = load_state(WATERMARK_PATH)
    previous_dq = load_state(DQ_REPORT_PATH).get("sources", {})

    con = get_db(read_only=False)
    started = datetime.now()
    dq: dict[str, Any] = {}
    summary: list[tuple[str, int, int, str]] = []

    try:
        for spec in SOURCES:
            columns = source_columns(con, spec)
            profile = profile_source(con, spec, columns)

            # Validate before touching the table: a broken source must not land.
            guard(spec, profile, previous_dq)

            written = load_source(con, spec, columns, watermarks.get(spec.name))

            new_watermark = compute_watermark(con, spec)
            if new_watermark:
                watermarks[spec.name] = new_watermark

            profile["mode"] = spec.mode
            profile["watermark"] = new_watermark
            dq[spec.name] = profile

            total = con.execute(f"select count(*) from raw_{spec.name}").fetchone()[0]
            summary.append((spec.name, total, written, "ok"))

    except IngestError as exc:
        console.print(f"\n[bold red]INGEST ABORTED[/bold red] {exc}")
        if summary:
            console.print("[yellow]Tables loaded before the abort are unchanged on disk.[/yellow]")
        con.close()
        return 1

    write_state(WATERMARK_PATH, watermarks)
    write_state(
        DQ_REPORT_PATH,
        {"generated_at": started.isoformat(timespec="seconds"), "sources": dq},
    )
    con.close()

    table = Table(title="Ingestion summary", header_style="bold")
    table.add_column("source")
    table.add_column("mode")
    table.add_column("rows in table", justify="right")
    table.add_column("new rows", justify="right")
    table.add_column("dup PK groups", justify="right")
    table.add_column("max null rate", justify="right")
    table.add_column("DQ")

    for name, total, written, status in summary:
        profile = dq[name]
        worst = max(profile["null_rates"].values(), default=0.0)
        table.add_row(
            name,
            profile["mode"],
            f"{total:,}",
            f"{written:,}",
            f"{profile['duplicate_pk_groups']:,}",
            f"{worst:.1%}",
            f"[green]{status}[/green]",
        )

    console.print(table)
    console.print(
        f"watermarks -> {WATERMARK_PATH.relative_to(REPO_ROOT)}  "
        f"dq report -> {DQ_REPORT_PATH.relative_to(REPO_ROOT)}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
