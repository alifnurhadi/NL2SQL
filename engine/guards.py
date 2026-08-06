"""AST-level validation of generated SQL before it reaches the database.

Every statement produced by the model passes through validate_sql. Nothing here
inspects the query as text: the statement is parsed with sqlglot and every rule is
a check on nodes of the resulting tree. String matching is deliberately avoided,
because comments, casing, whitespace and string literals all defeat it
(`select 1 /* drop */`, `SeLeCt ... rEaD_csv(...)`, `select 'drop table x'`).

The rules, in order:

1. the statement parses under the duckdb dialect,
2. it is exactly one statement,
3. the root is a SELECT and no write or admin node appears anywhere in the tree,
4. every table reference resolves to the marts schema or to the semantic catalog,
5. no function can reach the filesystem or the database internals,
6. the top-level SELECT carries a LIMIT no larger than MAX_ROWS.

Rule 5 is the one that matters most in practice. DuckDB can read local files and
remote objects straight from a SELECT, so `select * from read_csv('/etc/passwd')`
is a read-only query by every other measure and still an arbitrary file read.
"""

from __future__ import annotations

import re
from pathlib import Path

import sqlglot
import yaml
from sqlglot import exp
from sqlglot.errors import ParseError

from engine.config import get_settings
from engine.types import SQLGuardError, ValidatedSQL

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
    path: Path = get_settings().catalog_path
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return frozenset()

    if not isinstance(document, dict):
        return frozenset()

    names = set()
    for entry in document.get("tables") or []:
        if isinstance(entry, dict) and isinstance(entry.get("name"), str):
            # Catalog entries may be qualified; the schema is checked separately.
            names.add(entry["name"].split(".")[-1].strip().lower())
    return frozenset(names)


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
