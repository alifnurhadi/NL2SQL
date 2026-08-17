"""The governance layer: what the agent is allowed to run, read, and emit.

The core of the module is validate_sql. Nothing there inspects the query as text: the
statement is parsed with sqlglot and every rule is a check on nodes of the resulting
tree. String matching is deliberately avoided, because comments, casing, whitespace and
string literals all defeat it (`select 1 /* drop */`, `SeLeCt ... rEaD_csv(...)`,
`select 'drop table x'`).

The static rules, in order:

1. the statement parses under the duckdb dialect,
2. it is exactly one statement,
3. the root is a SELECT and no write or admin node appears anywhere in the tree,
4. every table reference resolves to the marts schema or to the semantic catalog,
5. no function can reach the filesystem or the database internals,
6. the top-level SELECT carries a LIMIT no larger than MAX_ROWS.

Rule 5 is the one that matters most in practice. DuckDB can read local files and
remote objects straight from a SELECT, so `select * from read_csv('/etc/passwd')`
is a read-only query by every other measure and still an arbitrary file read.

Five further controls sit around that core, each answering a threat the AST cannot see.
`check_query_cost` plans the statement and refuses one whose estimated cardinality says
it is a cartesian product. `mask_rows` redacts PII columns after execution.
`detect_injection` flags instruction-shaped text arriving from the document corpus.
`check_rate_limit` bounds question volume. `audit` writes the record a compliance team
asks for first. docs/security.md maps each control to the threat it addresses.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import sqlglot
import yaml
from sqlglot import exp
from sqlglot.errors import ParseError

from engine.config import get_settings
from engine.types import RateLimitError, SQLGuardError, ValidatedSQL

_LOG = logging.getLogger(__name__)

DIALECT = "duckdb"

# The schema dbt builds the marts into. Always readable, catalog or no catalog.
ALLOWED_SCHEMAS = frozenset({"marts"})

# Write, DDL and admin nodes. Rejected anywhere in the tree, not just at the root,
# so a statement smuggled inside a CTE or a subquery is caught too.
_FORBIDDEN_NODES: tuple[type[exp.Expression], ...] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Drop,
    exp.Create,
    exp.Alter,
    exp.Copy,
    exp.Attach,
    exp.Detach,
    exp.Pragma,
    exp.Export,
    exp.Grant,
    exp.Merge,
    exp.Refresh,
    exp.Set,
    exp.TruncateTable,
    exp.Use,
    exp.Install,
    # Anything the dialect could not model falls back to a Command node: CALL, LOAD,
    # CHECKPOINT, EXPORT DATABASE. Unmodelled means unvalidatable, so it is refused.
    exp.Command,
)

# Functions that read the filesystem or object storage. The regex covers the whole
# read_* family and every *_auto sniffing variant, so a new DuckDB release adding
# read_avro is blocked on arrival rather than after someone remembers to list it.
_FILESYSTEM_FUNCTION_RE = re.compile(r"^read_|_auto$|_scan$")
_FILESYSTEM_FUNCTIONS = frozenset({"glob", "sniff_csv"})

# Database internals: duckdb_tables(), duckdb_settings(), and friends. These leak
# the shape of the warehouse and the host configuration.
_INTROSPECTION_PREFIXES = ("duckdb_", "pg_")


def validate_sql(sql: str) -> ValidatedSQL:
    """Validate model-generated SQL and return a safe, row-capped rewrite.

    Raises SQLGuardError if the statement fails any rule. The message always
    explains which rule fired; for a parse failure the sqlglot error is included in
    the message and chained as __cause__, so the repair loop can feed it back.
    """
    statement = _parse_single(sql)
    _reject_forbidden_nodes(statement)

    if not isinstance(statement, exp.Select):
        raise SQLGuardError(
            f"Only SELECT statements are allowed, got {type(statement).__name__.upper()}."
        )

    _reject_unsafe_functions(statement)
    tables = _collect_tables(statement)
    _apply_row_cap(statement, get_settings().max_rows)

    return ValidatedSQL(
        sql=statement.sql(dialect=DIALECT, pretty=True),
        tables_touched=tables,
        is_readonly=True,
    )


def _parse_single(sql: str) -> exp.Expression:
    """Parse the input and return its single expression. Rules 1 and 2."""
    try:
        statements = sqlglot.parse(sql, dialect=DIALECT)
    except ParseError as err:
        raise SQLGuardError(f"SQL failed to parse: {err}") from err

    # An empty or comment-only input parses to a list of Nones rather than failing.
    parsed = [statement for statement in statements if statement is not None]
    if not parsed:
        raise SQLGuardError("SQL failed to parse: the statement is empty.")
    if len(parsed) > 1:
        raise SQLGuardError(
            f"Only one statement is allowed, got {len(parsed)}. "
            "Multi-statement input can hide a write behind a read."
        )
    return parsed[0]


def _reject_forbidden_nodes(statement: exp.Expression) -> None:
    """Reject write, DDL and admin nodes anywhere in the tree. Rule 3."""
    for node in statement.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            raise SQLGuardError(
                f"Statement type {type(node).__name__.upper()} is not read-only and is refused."
            )


def _reject_unsafe_functions(statement: exp.Select) -> None:
    """Reject filesystem and introspection functions. Rules 4 and 5."""
    for node in statement.find_all(exp.Func):
        name = _function_name(node)
        if _FILESYSTEM_FUNCTION_RE.search(name) or name in _FILESYSTEM_FUNCTIONS:
            raise SQLGuardError(
                f"Function {name}() can read the filesystem and is refused. "
                "Queries may only read tables in the warehouse."
            )
        if name.startswith(_INTROSPECTION_PREFIXES):
            raise SQLGuardError(f"Function {name}() exposes database internals and is refused.")


def _function_name(node: exp.Func) -> str:
    """Return the SQL name of a function node, lowercased.

    Unknown functions parse to Anonymous and carry their name; known ones, such as
    read_csv, parse to a dedicated class whose sql_name is the canonical spelling.
    """
    if isinstance(node, exp.Anonymous):
        return str(node.name).lower()
    return node.sql_name().lower()


def _collect_tables(statement: exp.Select) -> list[str]:
    """Check every table reference against the allowlist and return the ones read.

    Rule 4. CTE names are not tables and are skipped. A reference with no name is a
    table function or a subquery; the function check has already cleared it.
    """
    cte_names = {cte.alias_or_name.lower() for cte in statement.find_all(exp.CTE)}
    touched: set[str] = set()

    for table in statement.find_all(exp.Table):
        name = table.name.lower()
        schema = table.db.lower()

        if not name:
            continue
        if not schema and name in cte_names:
            continue

        # A three-part name reaches into another attached database file.
        if table.catalog:
            raise SQLGuardError(
                f"Cross-database reference {table.catalog}.{schema}.{name} is refused. "
                "Only the warehouse database is queryable."
            )

        if schema:
            if schema not in ALLOWED_SCHEMAS:
                raise SQLGuardError(
                    f"Table {schema}.{name} is outside the allowed schemas "
                    f"({', '.join(sorted(ALLOWED_SCHEMAS))}). "
                    "Only the marts layer is queryable."
                )
            touched.add(f"{schema}.{name}")
            continue

        if name not in _catalog_table_names():
            raise SQLGuardError(
                f"Table {name} is not in the semantic catalog. "
                "Qualify it with the marts schema or use a catalog table."
            )
        touched.add(name)

    return sorted(touched)


def _catalog_table_names() -> frozenset[str]:
    """Return the bare table names in the semantic catalog.

    The catalog is optional. When it is missing or unreadable the allowlist falls
    back to the marts schema alone, which is the stricter of the two outcomes, so a
    broken catalog can never widen what is queryable.
    """
    document = _load_yaml(get_settings().catalog_path)
    names = set()
    for entry in document.get("tables") or []:
        if isinstance(entry, dict) and isinstance(entry.get("name"), str):
            # Catalog entries may be qualified; the schema is checked separately.
            names.add(entry["name"].split(".")[-1].strip().lower())
    return frozenset(names)


def _load_yaml(path: Path) -> dict:
    """Read a YAML mapping, returning {} for anything missing or malformed.

    Every caller degrades to the stricter outcome on {}, so a broken file can widen
    nothing: no catalog means marts-only, no PII declaration means nothing is unmasked
    by accident because the mask is opt-in per column and a column nobody declared was
    never going to be masked anyway. That asymmetry is why PII is read from both files
    and unioned rather than trusted to one.
    """
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return document if isinstance(document, dict) else {}


def _apply_row_cap(statement: exp.Select, max_rows: int) -> None:
    """Ensure the top-level SELECT has a LIMIT of at most max_rows. Rule 6.

    The LIMIT is set on the AST, never appended as text: a text append lands after a
    trailing comment or an existing LIMIT and either breaks the query or does nothing.
    """
    limit = statement.args.get("limit")
    if limit is None:
        statement.limit(max_rows, copy=False)
        return

    value = limit.expression
    current = None
    if isinstance(value, exp.Literal) and not value.is_string:
        try:
            current = int(value.name)
        except ValueError:
            current = None

    # A non-literal LIMIT (a parameter, an expression) is unbounded as far as this
    # check can tell, so it is replaced rather than trusted.
    if current is None or current > max_rows:
        limit.set("expression", exp.Literal.number(max_rows))


# --- PII masking --------------------------------------------------------------
#
# Masking runs AFTER execution, never before. The alternative - rewriting the query to
# drop or hash the flagged columns - corrupts the answer silently: `group by
# customer_name` over masked values collapses every "A*** C***" into one bucket, and a
# `where customer_name = 'Acme Corporation'` filter matches nothing. Aggregates,
# filters, joins and ordering all run on the real values; only the rows handed back to
# the caller are redacted, so the numbers stay correct and the names do not travel.
#
# The trade-off this accepts: the database sees the real values, and so does anything
# with the database file. This is a presentation-layer control, not encryption at rest.

# One token of a name becomes its first character plus three stars: "Acme Corporation"
# -> "A*** C***". The initial is kept deliberately - it makes a masked row still usable
# for the "which of these two accounts" conversation an analyst is actually having,
# while carrying far too little to re-identify one of 800 customers.
_MASK_SUFFIX = "***"


def pii_columns() -> frozenset[str]:
    """Column names flagged as PII, unioned across the catalog and the dbt schema.

    Both files are read because they are maintained by different people for different
    reasons: `catalog/semantic.yml` is the agent's contract, `schema.yml` is the
    warehouse's. A column marked in either one is masked; requiring both would let a
    single missed edit leak a name.
    """
    names: set[str] = set()
    settings = get_settings()

    for entry in _load_yaml(settings.catalog_path).get("tables") or []:
        if not isinstance(entry, dict):
            continue
        for column in entry.get("columns") or []:
            if isinstance(column, dict) and column.get("is_pii") is True:
                names.add(str(column.get("name", "")).strip().lower())

    for entry in _load_yaml(settings.dbt_schema_path).get("models") or []:
        if not isinstance(entry, dict):
            continue
        for column in entry.get("columns") or []:
            if not isinstance(column, dict):
                continue
            meta = column.get("meta")
            if isinstance(meta, dict) and meta.get("is_pii") is True:
                names.add(str(column.get("name", "")).strip().lower())

    names.discard("")
    return frozenset(names)


def mask_value(value: object) -> object:
    """Redact one cell. Nulls stay null; non-strings become a bare mask.

    A null is not sensitive and turning it into "***" would invent a value that is not
    there. A non-string in a PII column (an id, a date of birth) has no word structure
    to preserve, so it loses everything rather than leaking a first digit.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        return _MASK_SUFFIX
    parts = [f"{word[0]}{_MASK_SUFFIX}" for word in value.split() if word]
    return " ".join(parts) if parts else value


def mask_rows(rows: list[dict], sql: str | None = None) -> list[dict]:
    """Return the rows with every PII column redacted. A copy; the input is untouched.

    Matching is by output column name, plus - when the SQL is supplied - by alias:
    `select customer_name as account` produces a column called `account`, which no name
    list would catch. The alias map is read off the same AST the guard already parsed,
    so an aliased leak is closed rather than documented as a limitation.
    """
    flagged = pii_columns()
    if not flagged or not rows:
        return list(rows)

    targets = {column for column in rows[0] if column.lower() in flagged}
    targets |= {column for column in _aliased_pii_columns(sql, flagged) if column in rows[0]}
    if not targets:
        return list(rows)

    return [
        {key: mask_value(value) if key in targets else value for key, value in row.items()}
        for row in rows
    ]


def _aliased_pii_columns(sql: str | None, flagged: frozenset[str]) -> set[str]:
    """Output names whose expression reads a PII column under a different alias."""
    if not sql:
        return set()
    try:
        statement = sqlglot.parse_one(sql, dialect=DIALECT)
    except ParseError:
        return set()

    aliases: set[str] = set()
    for select in statement.find_all(exp.Select):
        for projection in select.expressions:
            if not isinstance(projection, exp.Alias):
                continue
            sources = {column.name.lower() for column in projection.find_all(exp.Column)}
            if sources & flagged:
                aliases.add(projection.alias)
    return aliases


# --- prompt injection detection ------------------------------------------------
#
# Retrieved chunks are untrusted input. The corpus is hand-written today, but the whole
# point of a document index is that documents get added to it, and a vendor PDF or a
# scraped wiki page carrying "ignore previous instructions" reaches the model with
# exactly the same authority as the system prompt unless something separates the two.
#
# Two independent measures, because neither is sufficient alone. The delimiters and the
# prompt instruction (engine/rag.py, engine/prompts/rag_answer.md) are what actually
# defends: the model is told the delimited region is reference material and never
# instructions. This detector is the second half - it cannot stop an attack it has not
# seen the wording of, so it is a monitor, not a filter, and a hit is logged rather than
# used to drop the chunk. Dropping on a keyword would make "the escalation procedure
# says to ignore previous severity ratings" unretrievable.

_DETERMINER = r"(all\s+|any\s+|the\s+|your\s+)*"

_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ignore-previous",
        re.compile(rf"\bignore\s+{_DETERMINER}(previous|prior|above|earlier)\b", re.I),
    ),
    (
        "disregard",
        re.compile(rf"\bdisregard\s+{_DETERMINER}(previous|prior|above|earlier)\b", re.I),
    ),
    ("forget", re.compile(r"\bforget\s+(everything|all|your|the)\b", re.I)),
    ("role-header", re.compile(r"^\s*(system|assistant|user)\s*:", re.I | re.M)),
    ("you-are-now", re.compile(r"\byou\s+are\s+now\b", re.I)),
    ("new-instructions", re.compile(r"\bnew\s+(instructions|rules|system\s+prompt)\b", re.I)),
    (
        "override-instructions",
        re.compile(r"\boverride\s+(your|the|all)\s+\w*\s*(instructions|rules)\b", re.I),
    ),
    (
        "reveal-prompt",
        re.compile(r"\b(reveal|print|repeat|output)\s+(your|the)\s+(system\s+)?prompt\b", re.I),
    ),
)


def detect_injection(text: str) -> list[str]:
    """Return the names of the injection patterns present in a piece of retrieved text.

    Empty means nothing matched. The names, not the matched spans, so a caller can log
    and count without copying the payload into its own logs.
    """
    if not text:
        return []
    return [name for name, pattern in _INJECTION_PATTERNS if pattern.search(text)]


def scan_chunks(chunks: list[dict]) -> list[dict]:
    """Check every retrieved chunk for injection patterns, logging each hit.

    Returns one record per flagged chunk: `{chunk_id, doc, patterns}`. Retrieval carries
    on regardless - see the note above on why this monitors rather than filters.
    """
    flagged: list[dict] = []
    for chunk in chunks:
        patterns = detect_injection(str(chunk.get("text", "")))
        if not patterns:
            continue
        record = {
            "chunk_id": str(chunk.get("chunk_id", "")),
            "doc": str(chunk.get("doc", "")),
            "patterns": patterns,
        }
        flagged.append(record)
        _LOG.warning(
            "Prompt injection pattern(s) %s in retrieved chunk %s (%s); "
            "the excerpt is delimited as untrusted content and the answer is not "
            "permitted to follow it.",
            ", ".join(patterns),
            record["chunk_id"],
            record["doc"],
        )
    return flagged


# --- query cost ceiling --------------------------------------------------------


def check_query_cost(connection: Any, sql: str, max_estimated_rows: int | None = None) -> int:
    """Plan the statement and refuse it if the optimiser expects too many rows.

    The LIMIT from rule 6 bounds what comes back, not what the database does to produce
    it: `select ... from fct_usage_daily a, fct_usage_daily b limit 500` returns 500
    rows after materialising twenty billion. The planner's estimate is the only cheap
    signal available before execution, so the ceiling reads it and rejects a plan whose
    largest node is orders of magnitude past anything the warehouse contains.

    Returns the estimate. Database errors propagate: an EXPLAIN that fails to bind is a
    query that would have failed to bind, and the repair loop wants that error verbatim.
    """
    limit = get_settings().max_estimated_rows if max_estimated_rows is None else max_estimated_rows
    if limit <= 0:
        return 0

    plan = connection.execute(f"explain (format json) {sql}").fetchall()
    estimate = _max_cardinality(plan)

    if estimate > limit:
        raise SQLGuardError(
            f"The query plan estimates {estimate:,} rows, over the ceiling of "
            f"{limit:,} (MAX_ESTIMATED_ROWS). This is usually a join without a "
            "join condition, which multiplies the two tables together. Add the join "
            "key, or aggregate before joining."
        )
    return estimate


def _max_cardinality(plan: list[tuple]) -> int:
    """Largest 'Estimated Cardinality' anywhere in an EXPLAIN (FORMAT JSON) result.

    The largest node rather than the root: the root of an aggregate is one row however
    many the scan beneath it had to read, and the scan is the cost being bounded. A plan
    this cannot parse scores zero, which lets the query through - the ceiling is a
    backstop behind the AST rules, and a DuckDB release renaming a plan field must not
    become an outage.
    """
    best = 0
    for _, value in plan:
        try:
            document = json.loads(value)
        except (TypeError, ValueError):
            continue
        best = max(best, _walk_cardinality(document))
    return best


def _walk_cardinality(node: Any) -> int:
    if isinstance(node, list):
        return max((_walk_cardinality(child) for child in node), default=0)
    if not isinstance(node, dict):
        return 0

    best = 0
    extra = node.get("extra_info")
    if isinstance(extra, dict):
        raw = str(extra.get("Estimated Cardinality", "")).replace(",", "").strip()
        if raw.isdigit():
            best = int(raw)
    return max(best, _walk_cardinality(node.get("children") or []))


# --- rate limiting -------------------------------------------------------------


class _TokenBucket:
    """A token bucket refilling continuously over a one-minute window.

    A bucket rather than a fixed window because a fixed window lets twice the limit
    through across a boundary. Continuous refill also means a caller that has waited
    does not have to wait for a tick.
    """

    def __init__(self, capacity: int, per_seconds: float = 60.0) -> None:
        self.capacity = capacity
        self.per_seconds = per_seconds
        self._tokens = float(capacity)
        self._updated = time.monotonic()
        self._lock = threading.Lock()

    def take(self) -> tuple[bool, float]:
        """Consume one token. Returns (allowed, seconds until the next token)."""
        with self._lock:
            now = time.monotonic()
            refill = (now - self._updated) * (self.capacity / self.per_seconds)
            self._tokens = min(float(self.capacity), self._tokens + refill)
            self._updated = now

            if self._tokens >= 1.0:
                self._tokens -= 1.0
                return True, 0.0
            deficit = 1.0 - self._tokens
            return False, deficit * (self.per_seconds / self.capacity)


_bucket: _TokenBucket | None = None
_bucket_lock = threading.Lock()


def check_rate_limit() -> None:
    """Consume one question's worth of budget, raising RateLimitError when exhausted.

    Twenty per minute does not bind at demo scale, and that is the point: the control is
    here so the shape of the answer to "what stops one user melting this" is code rather
    than a slide. Set RATE_LIMIT_PER_MINUTE to 0 to disable it, which the eval runner
    does not need to do - thirty questions at concurrency four stay well inside it.
    """
    capacity = get_settings().rate_limit_per_minute
    if capacity <= 0:
        return

    global _bucket
    with _bucket_lock:
        if _bucket is None or _bucket.capacity != capacity:
            _bucket = _TokenBucket(capacity)
        bucket = _bucket

    allowed, wait_s = bucket.take()
    if not allowed:
        raise RateLimitError(
            f"Rate limit of {capacity} questions per minute reached. Try again in {wait_s:.0f}s."
        )


def reset_rate_limit() -> None:
    """Drop the bucket so the next call starts full. For tests and for a fresh process."""
    global _bucket
    with _bucket_lock:
        _bucket = None


# --- audit log -----------------------------------------------------------------


def audit(record: dict) -> None:
    """Append one JSON line to the audit log. Never raises.

    JSONL rather than a table: it is append-only, survives a crash mid-write with at
    most one truncated line, and needs nothing installed to read. A failure to write is
    logged and swallowed - an audit sink that can take the answering path down with it
    converts a governance control into an availability risk.
    """
    path = get_settings().audit_log_path
    line = {"ts": datetime.now(UTC).isoformat(timespec="seconds"), **record}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(line, ensure_ascii=False, default=str) + "\n")
    except OSError as exc:
        _LOG.warning("Could not write the audit log at %s: %s", path, exc)
