"""Semantic catalog loader and prompt renderer.

Two jobs, both pure text work: turn `catalog/semantic.yml` into the dataclasses in
`engine.types`, and turn those dataclasses into the context block that goes into the
SQL generation prompt.

The rendered block is DDL-shaped on purpose. A model that is shown a CREATE TABLE
statement with an inline comment per column writes better SQL than one shown the same
facts as prose, and column synonyms rendered as `[aka: ...]` are what let "yearly
revenue" resolve to `arr`.

Section headers (`## Business rules`, `## Schema`, `## Metrics`, `## Example
questions`, `## Caveats`) are stable strings. T16's prompt and T30's checks match on
them, so they must not be reworded.

Nothing here calls an LLM. Retrieval and embeddings arrive in T14 and extend this
module.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

import yaml

from engine.config import get_settings
from engine.types import Catalog, CatalogError, ColumnSpec, TableSpec

_LOG = logging.getLogger(__name__)

# Size control. The whole point of the budget is that three tables of context plus the
# question plus the instructions have to leave room for the answer, so descriptions are
# condensed rather than reproduced verbatim. Roughly 4 chars per token: 150 chars of
# column comment is about 38 tokens, and a 30-column table lands near 2.5k tokens.
_MAX_TABLE_DESCRIPTION_CHARS = 260
_MAX_COLUMN_DESCRIPTION_CHARS = 150
_MAX_SYNONYMS = 6
_MAX_EXAMPLE_QUESTIONS = 3
_MAX_CAVEATS = 5
_MAX_COMMENT_COLUMN = 46

_DEFAULT_SCHEMA = "marts"

# Module-scope cache, keyed by the resolved catalog path so a test pointing at a
# fixture does not evict the real catalog.
_CACHE: dict[Path, Catalog] = {}

# Catalog facts that have no home on the dataclasses in engine/types.py. Those types
# are a fixed contract (PRD section 7) and this task may not widen them, so the global
# context, the per-table caveats and the default schema are held here instead and
# looked up by table name at render time. Populated by load_catalog; the most recent
# load wins, which matters only if two different catalog files are in play at once.
_BUSINESS_RULES: list[str] = []
_CAVEATS: dict[str, list[str]] = {}
_SCHEMA_NAME: str = _DEFAULT_SCHEMA

# Extras per catalog path: (business rules, caveats by table name, schema name).
_EXTRAS: dict[Path, tuple[list[str], dict[str, list[str]], str]] = {}


def load_catalog(path: str | None = None) -> Catalog:
    """Parse the semantic catalog into typed objects, caching by path.

    `path` defaults to `CATALOG_PATH` from the environment. Raises `CatalogError`
    naming the offending table when the file is missing, unparseable, or malformed.
    """
    resolved = Path(path) if path is not None else get_settings().catalog_path
    resolved = resolved.expanduser().resolve()

    cached = _CACHE.get(resolved)
    if cached is not None:
        _activate(resolved)
        return cached

    try:
        raw = resolved.read_text(encoding="utf-8")
    except OSError as exc:
        raise CatalogError(f"Cannot read semantic catalog at {resolved}: {exc}") from exc

    try:
        document = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise CatalogError(f"Semantic catalog at {resolved} is not valid YAML: {exc}") from exc

    if not isinstance(document, dict):
        raise CatalogError(f"Semantic catalog at {resolved} must be a mapping at the top level.")

    entries = document.get("tables")
    if not isinstance(entries, list) or not entries:
        raise CatalogError(f"Semantic catalog at {resolved} has no 'tables' list.")

    tables = [_parse_table(entry, index) for index, entry in enumerate(entries)]

    names = [table.name.lower() for table in tables]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise CatalogError(f"Duplicate table in semantic catalog: {', '.join(duplicates)}")

    catalog = Catalog(tables=tables)
    _CACHE[resolved] = catalog
    _remember_extras(resolved, document, entries)
    _activate(resolved)
    _LOG.debug(
        "Loaded semantic catalog %s: %d tables, %d columns",
        resolved,
        len(tables),
        sum(len(table.columns) for table in tables),
    )
    return catalog


def render_ddl(table: TableSpec) -> str:
    """Render one table as a commented CREATE TABLE statement.

    The description and grain lead as SQL comments, every column carries its own
    trailing comment with synonyms appended as `[aka: ...]`, and join paths follow the
    statement so the model can wire tables together without guessing keys.
    """
    lines: list[str] = []

    description = _condense(table.description, _MAX_TABLE_DESCRIPTION_CHARS)
    if description:
        lines.append(f"-- {description}")
    if table.grain.strip():
        lines.append(f"-- Grain: {_condense(table.grain, _MAX_TABLE_DESCRIPTION_CHARS)}")

    lines.append(f"CREATE TABLE {_SCHEMA_NAME}.{table.name} (")

    declarations = [f"  {column.name} {_ddl_type(column.type)}" for column in table.columns]
    width = min(max((len(text) for text in declarations), default=0) + 1, _MAX_COMMENT_COLUMN)

    for position, (column, declaration) in enumerate(zip(table.columns, declarations, strict=True)):
        separator = "," if position < len(declarations) - 1 else ""
        body = f"{declaration}{separator}"
        comment = _column_comment(column)
        lines.append(f"{body.ljust(width)} -- {comment}" if comment else body)

    lines.append(");")

    for join in table.joins:
        clean = _condense(join, _MAX_TABLE_DESCRIPTION_CHARS)
        if clean:
            lines.append(f"-- Join: {clean}")

    return "\n".join(lines)


def render_for_prompt(tables: list[TableSpec], include_global: bool = True) -> str:
    """Render the full context block for the SQL generation prompt.

    Order is business rules, schema DDL, predefined metrics, example questions, then
    caveats: rules first because they constrain everything after them, caveats last
    because they are the thing the model should still be holding when it writes the
    query.
    """
    if not _CAVEATS and not _BUSINESS_RULES:
        # Renderers can be called before the loader on a fresh process. The global
        # context and caveats live outside TableSpec, so make sure they are populated.
        load_catalog()

    blocks: list[str] = []

    if include_global and _BUSINESS_RULES:
        blocks.append(_section("## Business rules", [f"- {rule}" for rule in _BUSINESS_RULES]))

    if not tables:
        return "\n\n".join(blocks)

    blocks.append(_section("## Schema", [render_ddl(table) for table in tables], separator="\n\n"))

    metrics: list[str] = []
    for table in tables:
        if not table.metrics:
            continue
        entries = [f"- {name} = {expression}" for name, expression in table.metrics.items()]
        metrics.append("\n".join([f"{table.name}:", *entries]))
    if metrics:
        blocks.append(_section("## Metrics", metrics, separator="\n\n"))

    questions: list[str] = []
    for table in tables:
        selected = table.example_questions[:_MAX_EXAMPLE_QUESTIONS]
        if not selected:
            continue
        entries = [f"- {question}" for question in selected]
        questions.append("\n".join([f"{table.name}:", *entries]))
    if questions:
        blocks.append(_section("## Example questions", questions, separator="\n\n"))

    caveats: list[str] = []
    for table in tables:
        selected = _CAVEATS.get(table.name.lower(), [])[:_MAX_CAVEATS]
        if not selected:
            continue
        entries = [f"- {caveat}" for caveat in selected]
        caveats.append("\n".join([f"{table.name}:", *entries]))
    if caveats:
        blocks.append(_section("## Caveats", caveats, separator="\n\n"))

    return "\n\n".join(blocks)


def _parse_table(entry: Any, index: int) -> TableSpec:
    """Build one TableSpec, naming the offending table on any failure."""
    if not isinstance(entry, dict):
        raise CatalogError(f"tables[{index}] is not a mapping.")

    name = entry.get("name")
    if not isinstance(name, str) or not name.strip():
        raise CatalogError(f"tables[{index}] has no usable 'name'.")
    name = name.strip()

    description = entry.get("description", "")
    if not isinstance(description, str) or not description.strip():
        raise CatalogError(f"{name}: 'description' is required and must be a non-empty string.")

    grain = entry.get("grain", "")
    if not isinstance(grain, str) or not grain.strip():
        raise CatalogError(f"{name}: 'grain' is required and must be a non-empty string.")

    raw_columns = entry.get("columns")
    if not isinstance(raw_columns, list) or not raw_columns:
        raise CatalogError(f"{name}: 'columns' must be a non-empty list.")
    columns = [_parse_column(column, name) for column in raw_columns]

    raw_joins = entry.get("joins") or []
    if not isinstance(raw_joins, list) or any(not isinstance(join, str) for join in raw_joins):
        raise CatalogError(f"{name}: 'joins' must be a list of strings.")

    raw_metrics = entry.get("metrics") or {}
    if not isinstance(raw_metrics, dict):
        raise CatalogError(f"{name}: 'metrics' must be a mapping of name to SQL expression.")
    metrics: dict[str, str] = {}
    for metric_name, expression in raw_metrics.items():
        if not isinstance(metric_name, str) or not isinstance(expression, str):
            raise CatalogError(f"{name}: metric '{metric_name}' must map a string to a string.")
        metrics[metric_name.strip()] = _condense(expression, _MAX_COLUMN_DESCRIPTION_CHARS)

    raw_questions = entry.get("example_questions") or []
    if not isinstance(raw_questions, list) or any(
        not isinstance(question, str) for question in raw_questions
    ):
        raise CatalogError(f"{name}: 'example_questions' must be a list of strings.")

    return TableSpec(
        name=name,
        description=_collapse(description),
        grain=_collapse(grain),
        columns=columns,
        joins=[_collapse(join) for join in raw_joins],
        metrics=metrics,
        example_questions=[_collapse(question) for question in raw_questions],
    )


def _parse_column(entry: Any, table_name: str) -> ColumnSpec:
    """Build one ColumnSpec, naming the offending table and column on any failure."""
    if not isinstance(entry, dict):
        raise CatalogError(f"{table_name}: a column entry is not a mapping.")

    name = entry.get("name")
    if not isinstance(name, str) or not name.strip():
        raise CatalogError(f"{table_name}: a column has no usable 'name'.")
    name = name.strip()

    column_type = entry.get("type")
    if not isinstance(column_type, str) or not column_type.strip():
        raise CatalogError(f"{table_name}.{name}: 'type' is required.")

    description = entry.get("description", "")
    if not isinstance(description, str) or not description.strip():
        raise CatalogError(f"{table_name}.{name}: 'description' is required.")

    raw_synonyms = entry.get("synonyms") or []
    if not isinstance(raw_synonyms, list) or any(
        not isinstance(synonym, str) for synonym in raw_synonyms
    ):
        raise CatalogError(f"{table_name}.{name}: 'synonyms' must be a list of strings.")

    is_pii = entry.get("is_pii", False)
    if not isinstance(is_pii, bool):
        raise CatalogError(f"{table_name}.{name}: 'is_pii' must be true or false.")

    # allowed_values is part of the catalog but has no field on ColumnSpec. It is folded
    # into the description so the model still sees the domain of the column.
    allowed = entry.get("allowed_values") or []
    if not isinstance(allowed, list):
        raise CatalogError(f"{table_name}.{name}: 'allowed_values' must be a list.")
    text = _collapse(description)
    if allowed:
        values = " | ".join(str(value) for value in allowed)
        text = f"{text} Values: {values}."

    return ColumnSpec(
        name=name,
        type=column_type.strip(),
        description=text,
        synonyms=[_collapse(synonym) for synonym in raw_synonyms],
        is_pii=is_pii,
    )


def _remember_extras(path: Path, document: dict[str, Any], entries: list[Any]) -> None:
    """Stash the catalog facts that TableSpec and Catalog have no field for."""
    rules: list[str] = []
    context = document.get("global_context") or {}
    if isinstance(context, dict):
        for key in ("business_definitions", "query_conventions"):
            for rule in context.get(key) or []:
                if isinstance(rule, str) and rule.strip():
                    rules.append(_collapse(rule))

    caveats: dict[str, list[str]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name", "")).strip().lower()
        if not name:
            continue
        caveats[name] = [
            _collapse(caveat)
            for caveat in (entry.get("caveats") or [])
            if isinstance(caveat, str) and caveat.strip()
        ]

    schema = document.get("default_schema")
    schema_name = schema.strip() if isinstance(schema, str) and schema.strip() else _DEFAULT_SCHEMA

    _EXTRAS[path] = (rules, caveats, schema_name)


def _activate(path: Path) -> None:
    """Point the renderers at the extras belonging to the catalog just loaded."""
    global _BUSINESS_RULES, _CAVEATS, _SCHEMA_NAME
    _BUSINESS_RULES, _CAVEATS, _SCHEMA_NAME = _EXTRAS.get(path, ([], {}, _DEFAULT_SCHEMA))


def _column_comment(column: ColumnSpec) -> str:
    """Build the trailing comment for one column: description, synonyms, PII marker."""
    parts = [_condense(column.description, _MAX_COLUMN_DESCRIPTION_CHARS)]
    synonyms = column.synonyms[:_MAX_SYNONYMS]
    if synonyms:
        parts.append(f"[aka: {', '.join(synonyms)}]")
    if column.is_pii:
        parts.append("[PII]")
    return " ".join(part for part in parts if part)


def _ddl_type(raw: str) -> str:
    """Uppercase a catalog type for the DDL, leaving any precision intact."""
    return re.sub(r"\s+", "", raw).upper()


def _collapse(text: str) -> str:
    """Flatten YAML folded blocks into one line."""
    return re.sub(r"\s+", " ", text).strip()


def _condense(text: str, limit: int) -> str:
    """Collapse whitespace and cut to `limit`, preferring a sentence boundary.

    Truncation is deliberate: the catalog descriptions are written for humans reading
    the YAML, and reproducing all of them verbatim would spend the prompt budget on
    prose the model does not need to choose a column.
    """
    flat = _collapse(text)
    if len(flat) <= limit:
        return flat

    window = flat[:limit]
    sentence_end = max(window.rfind(". "), window.rfind("? "), window.rfind("! "))
    if sentence_end >= limit // 2:
        return window[: sentence_end + 1]

    space = window.rfind(" ")
    return (window[:space] if space > 0 else window).rstrip(",;:") + "..."


def _section(header: str, blocks: list[str], separator: str = "\n") -> str:
    """Join a stable section header to its body."""
    return "\n".join([header, separator.join(blocks)])
