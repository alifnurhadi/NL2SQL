"""Semantic catalog loader, prompt renderer, and table retrieval.

Three jobs: turn `catalog/semantic.yml` into the dataclasses in `engine.types`, turn
those dataclasses into the context block that goes into the SQL generation prompt, and
pick which tables belong in that block for a given question.

The rendered block is DDL-shaped on purpose. A model that is shown a CREATE TABLE
statement with an inline comment per column writes better SQL than one shown the same
facts as prose, and column synonyms rendered as `[aka: ...]` are what let "yearly
revenue" resolve to `arr`.

Section headers (`## Business rules`, `## Schema`, `## Metrics`, `## Example
questions`, `## Caveats`) are stable strings. T16's prompt and T30's checks match on
them, so they must not be reworded.

Loading and rendering call no LLM. Only `build_catalog_index` and `retrieve_tables`
do, and `retrieve_tables` degrades to keyword scoring rather than failing when the
vector index is missing.
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import re
from pathlib import Path
from typing import Any

import yaml

from engine import llm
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

# LanceDB table holding one embedded composite document per catalog table.
INDEX_TABLE_NAME = "catalog_index"

# Retrieval budget. Vector search returns k tables; join expansion and the dim_date
# rule may add at most this many more before the prompt budget starts to hurt.
_MAX_EXTRA_TABLES = 2

# How many candidates to score before selecting. Join expansion has to consult the
# score of a table that did not make the top k, so the candidate window is wider than
# k. It is still a window rather than the whole catalog: at 200 tables, scoring every
# row to decide a 3-table prompt is the thing this design exists to avoid.
_CANDIDATE_MULTIPLIER = 4

# ...but never fewer than this many. The join floor below is measured against the
# window, so the window has to be wide enough to contain the unrelated crowd it is
# measured from. At k=1 a window of four is all near-winners, the floor lands just
# under the top score, and no join partner can ever clear it.
_MIN_CANDIDATES = 10

# A join partner rides along only if it scores at least halfway between the worst and
# the best candidate in the window. The floor is derived from the window rather than
# fixed because the absolute scale belongs to the embedding model, not to the data:
# nomic-embed-text scores unrelated English around 0.5 cosine and the right table
# around 0.7, so a literal 0.5 would admit everything and a literal 0.7 nothing.
# Deriving it self-calibrates across models and keeps the keyword fallback, whose
# scores live on a completely different scale, on the same rule.
_JOIN_SCORE_FRACTION = 0.5

# Temporal phrasing that should pull in dim_date. Word-boundary matched so "month"
# does not fire on "monthly_recurring_revenue" being absent from the question anyway,
# and so "last" catches "last quarter" without catching "lastname".
_TEMPORAL_RE = re.compile(
    r"\b(quarter|quarterly|month|monthly|last|trend|trending|year|yearly|annual|ytd|mtd|qtd"
    r"|since|daily|day|days|week|weekly|over\s+time|per\s+(?:day|week|month|quarter|year))\b"
)

# Enough to stop question filler from scoring in the keyword fallback. Not a real stop
# list: the fallback is a safety net, and a longer list would only make it look more
# principled than it is.
_STOPWORDS = frozenset(
    {
        "a", "all", "an", "and", "any", "are", "as", "at", "be", "by", "can", "did", "do",
        "does", "for", "from", "get", "give", "has", "have", "how", "in", "is", "it", "many",
        "me", "much", "of", "on", "or", "our", "show", "that", "the", "their", "there",
        "these", "this", "to", "us", "was", "we", "were", "what", "when", "where", "which",
        "who", "why", "with",
    }
)  # fmt: skip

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

# Scores behind the most recent retrieve_tables call, for display only. The return
# type is a PRD section 7 contract that carries no score, and the numbers are worth
# showing: a wrong answer built on a 0.45 match is a retrieval problem, and the CLI
# and the UI can only say so if the score reaches them.
_LAST_SCORES: dict[str, float] = {}

# Which of the four selection paths put each table in the prompt, for display only.
# A score alone does not explain why dim_date is present on a 0.48 match: the UI needs
# to say "temporal keyword rule", not leave a reviewer guessing that similarity picked it.
_LAST_REASONS: dict[str, str] = {}

_REASON_SIMILARITY = "top similarity match"
_REASON_TEMPORAL = "temporal keyword rule (dim_date is always pulled in for a period question)"
_REASON_COLUMN = "named-column rescue (the question names one of its columns)"
_REASON_JOIN = "join partner above the score floor"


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


def render_ddl(table: TableSpec, include_synonyms: bool = True) -> str:
    """Render one table as a commented CREATE TABLE statement.

    The description and grain lead as SQL comments, every column carries its own
    trailing comment with synonyms appended as `[aka: ...]`, and join paths follow the
    statement so the model can wire tables together without guessing keys.

    include_synonyms=False drops the `[aka: ...]` lists. Synonyms are retrieval
    vocabulary: they exist so that a question's words find the right table in the vector
    index. Once the table has been chosen they no longer carry information the generator
    needs, and they are a quarter of the rendered schema by volume.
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
        comment = _column_comment(column, include_synonyms)
        lines.append(f"{body.ljust(width)} -- {comment}" if comment else body)

    lines.append(");")

    for join in table.joins:
        clean = _condense(join, _MAX_TABLE_DESCRIPTION_CHARS)
        if clean:
            lines.append(f"-- Join: {clean}")

    return "\n".join(lines)


def render_for_prompt(
    tables: list[TableSpec], include_global: bool = True, include_synonyms: bool = False
) -> str:
    """Render the full context block for the SQL generation prompt.

    Order is business rules, schema DDL, predefined metrics, example questions, then
    caveats: rules first because they constrain everything after them, caveats last
    because they are the thing the model should still be holding when it writes the
    query.

    Synonyms are omitted by default here, unlike in `render_ddl`. See its docstring for
    why; the practical effect is roughly a quarter off the rendered length, which on a
    local model is a quarter off the latency, since prompt evaluation dominates it.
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

    schema = [render_ddl(table, include_synonyms=include_synonyms) for table in tables]
    blocks.append(_section("## Schema", schema, separator="\n\n"))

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


# --- retrieval --------------------------------------------------------------


def caveats_for(name: str) -> list[str]:
    """Return the catalog caveats for one table, by bare or schema-qualified name.

    Caveats live in a module-scope side table rather than on TableSpec, which is a
    frozen PRD section 7 contract, so this is the accessor for everything outside
    this module.
    """
    if not _CAVEATS and not _BUSINESS_RULES:
        load_catalog()
    return list(_CAVEATS.get(name.strip().lower().split(".")[-1], []))


def composite_document(table: TableSpec) -> str:
    """Build the text that represents one table in the vector index.

    Embedding the description alone does not work. A question says "yearly revenue",
    the description says "one row per invoice", and the two share no vocabulary. What
    closes the gap is the rest of the table's surface area: column names, the synonyms
    written for exactly this purpose, and the example questions, which are the closest
    thing in the catalog to the shape of a real user question.
    """
    columns: list[str] = []
    for column in table.columns:
        synonyms = ", ".join(column.synonyms[:_MAX_SYNONYMS])
        columns.append(f"{column.name} ({synonyms})" if synonyms else column.name)

    lines = [
        table.name,
        table.description,
        f"Grain: {table.grain}",
        f"Columns: {', '.join(columns)}",
    ]
    if table.example_questions:
        lines.append(f"Answers questions like: {' '.join(table.example_questions)}")
    return "\n".join(lines)


def build_catalog_index(force: bool = False) -> int:
    """Embed one composite document per catalog table and return the rows indexed.

    Idempotent: a table is re-embedded only when its composite document has changed,
    tracked by hash. force=True drops the LanceDB table and rebuilds it. Embeddings go
    through the T02 disk cache, so even a forced rebuild is free after the first run.
    """
    catalog = load_catalog()
    documents = {table.name: composite_document(table) for table in catalog.tables}

    import lancedb

    settings = get_settings()
    settings.lancedb_path.mkdir(parents=True, exist_ok=True)
    db = lancedb.connect(str(settings.lancedb_path))

    if force and INDEX_TABLE_NAME in _table_names(db):
        db.drop_table(INDEX_TABLE_NAME)

    if INDEX_TABLE_NAME in _table_names(db):
        table = db.open_table(INDEX_TABLE_NAME)
    else:
        table = db.create_table(INDEX_TABLE_NAME, schema=_index_schema(llm.embedding_dim()))

    indexed = _indexed_hashes(table)

    for stale in sorted(set(indexed) - set(documents)):
        table.delete(f"name = '{_escape(stale)}'")

    pending = [
        {"name": name, "document": document, "doc_hash": _hash(document)}
        for name, document in sorted(documents.items())
        if indexed.get(name) != _hash(document)
    ]

    if pending:
        vectors = llm.embed([row["document"] for row in pending])
        for row, vector in zip(pending, vectors, strict=True):
            row["vector"] = vector
        for row in pending:
            if row["name"] in indexed:
                table.delete(f"name = '{_escape(row['name'])}'")
        table.add(pending)

    rows = table.count_rows()
    _LOG.info("catalog_index: %d tables, %d re-embedded", rows, len(pending))
    print(f"catalog_index: {rows} tables indexed, {len(pending)} re-embedded")
    return rows


def retrieve_tables(question: str, k: int = 3) -> list[TableSpec]:
    """Return the tables worth putting in the prompt for this question.

    Vector search picks the top k, then two corrections that pure similarity gets
    wrong: a join partner that also scores well rides along, because a question like
    "at-risk customers by sales rep" needs two tables even when only one of them looks
    like the question, and `dim_date` is pulled in on any temporal phrasing. The result
    is capped and sorted by score so the same question always renders the same prompt.
    """
    catalog = load_catalog()
    _LAST_SCORES.clear()
    _LAST_REASONS.clear()
    if not catalog.tables:
        return []

    limit = min(max(k * _CANDIDATE_MULTIPLIER, _MIN_CANDIDATES), len(catalog.tables))
    scores = _vector_scores(question, limit)
    if not scores:
        _LOG.warning("Catalog vector index unavailable or empty; falling back to keyword scoring.")
        scores = _keyword_scores(question, catalog, limit)

    ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
    selected = dict(ranked[:k])
    reasons = dict.fromkeys(selected, _REASON_SIMILARITY)
    budget = _MAX_EXTRA_TABLES

    # Always-include rule, as a keyword check rather than a vector match. dim_date is a
    # list of calendar attributes, so its document has almost no vocabulary in common
    # with "revenue by quarter" and it loses the vector competition to the fact table
    # carrying the measure - yet the join to it is exactly what grouping by a period
    # needs. The trigger word is in the question verbatim, so matching it directly is
    # both cheaper and more reliable than hoping similarity recovers it.
    if budget and _is_temporal(question) and "dim_date" not in selected:
        date_table = catalog.get("dim_date")
        if date_table is not None:
            selected["dim_date"] = scores.get(date_table.name, 0.0)
            reasons["dim_date"] = _REASON_TEMPORAL
            budget -= 1

    # Named-column rescue, before the score-based ride-along below, because a question
    # that says "industry" outright is a stronger signal than a table that merely scores
    # near the join floor.
    if budget:
        for partner in _column_partners(question, catalog, selected, scores, budget):
            selected[partner] = scores.get(partner, 0.0)
            reasons[partner] = _REASON_COLUMN
            budget -= 1

    if budget and selected:
        best, worst = max(scores.values()), min(scores.values())
        floor = worst + (best - worst) * _JOIN_SCORE_FRACTION
        partners: dict[str, float] = {}
        for name in list(selected):
            spec = catalog.get(name)
            if spec is None:
                continue
            for partner in _join_partners(spec, catalog):
                if partner in selected or scores.get(partner, 0.0) < floor:
                    continue
                partners[partner] = scores[partner]
        for partner, score in sorted(partners.items(), key=lambda item: (-item[1], item[0]))[
            :budget
        ]:
            selected[partner] = score
            reasons[partner] = _REASON_JOIN

    order = sorted(selected.items(), key=lambda item: (-item[1], item[0]))
    resolved = [catalog.get(name) for name, _ in order]
    tables = [table for table in resolved if table is not None]
    _LAST_SCORES.update({table.name: selected[table.name] for table in tables})
    _LAST_REASONS.update({table.name: reasons[table.name] for table in tables})
    return tables


def last_retrieval_scores() -> dict[str, float]:
    """Similarity scores from the most recent `retrieve_tables` call, highest first.

    Display only. Read it straight after the retrieval whose scores you want; nothing
    keys it to a question, so an interleaved call from another thread overwrites it.
    """
    return dict(sorted(_LAST_SCORES.items(), key=lambda item: (-item[1], item[0])))


def last_retrieval_reasons() -> dict[str, str]:
    """Why each table from the most recent `retrieve_tables` call was selected.

    Same display-only contract as `last_retrieval_scores`, and keyed the same way.
    """
    return dict(_LAST_REASONS)


def _vector_scores(question: str, limit: int) -> dict[str, float]:
    """Score catalog tables by cosine similarity, or return {} if that is not possible.

    Every failure mode here - lancedb missing, no index built yet, no embedding
    provider reachable - returns empty rather than raising. Retrieval falling back to
    keywords answers the question worse; retrieval raising answers nothing at all.
    """
    try:
        import lancedb

        db = lancedb.connect(str(get_settings().lancedb_path))
        if INDEX_TABLE_NAME not in _table_names(db):
            return {}
        table = db.open_table(INDEX_TABLE_NAME)
        if table.count_rows() == 0:
            return {}
        vector = llm.embed([question])[0]
        hits = table.search(vector).metric("cosine").limit(limit).to_list()
    except Exception as exc:  # noqa: BLE001 - retrieval must never hard-fail
        _LOG.warning("Catalog vector search failed (%s); falling back to keywords.", exc)
        return {}

    # LanceDB reports cosine distance; 1 - distance puts it back on a similarity scale
    # where larger is better, matching the keyword fallback.
    return {hit["name"]: 1.0 - float(hit["_distance"]) for hit in hits}


def _keyword_scores(question: str, catalog: Catalog, limit: int) -> dict[str, float]:
    """Score tables by term overlap against the same composite documents.

    Deliberately crude: the fallback exists so the system still answers when the index
    is missing, not to compete with embeddings. Scoring the identical text the vector
    path indexes means the join threshold, which is relative, keeps working unchanged.
    """
    terms = _terms(question)
    if not terms:
        return {}

    scores: dict[str, float] = {}
    for table in catalog.tables:
        document = _terms(composite_document(table))
        if not document:
            continue
        scores[table.name] = sum(1 for term in terms if term in document) / len(terms)

    ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))[:limit]
    return dict(ranked)


def _column_partners(
    question: str,
    catalog: Catalog,
    selected: dict[str, float],
    scores: dict[str, float],
    budget: int,
) -> list[str]:
    """Join partners carrying a column the question names that nothing selected has.

    Vector similarity scores a whole table document, so a question turning on one
    attribute of a large dimension loses that dimension to whatever is topically closer.
    "What is the average invoice amount by industry?" scored dim_customer at 0.50 against
    a 0.57 join floor, and the only tables carrying `industry` were left out of the
    prompt entirely - at which point the model reaches for a table it was never shown and
    joins it on a key nobody documented.

    The question naming the column is the signal, and it is a firm one: a term that
    matches a column name or one of its synonyms and appears nowhere in the selected
    tables means the prompt is missing the column the answer groups by. Partners only,
    so a rescued table is always reachable from something already selected.
    """
    wanted = _terms(question)
    if not wanted:
        return []

    covered: set[str] = set()
    candidates: list[str] = []
    for name in selected:
        spec = catalog.get(name)
        if spec is not None:
            covered |= _named_columns(spec, wanted)
            candidates.extend(_join_partners(spec, catalog))

    gains: dict[str, int] = {}
    for name in candidates:
        spec = catalog.get(name)
        if spec is None or name in selected or name in gains:
            continue
        gained = _named_columns(spec, wanted) - covered
        if gained:
            gains[name] = len(gained)

    # Most terms recovered first, then similarity as the tie-break: two dimensions can
    # both carry `industry`, and the closer one is the better guess at which was meant.
    ranked = sorted(gains.items(), key=lambda item: (-item[1], -scores.get(item[0], 0.0), item[0]))
    return [name for name, _ in ranked[:budget]]


def _named_columns(table: TableSpec, wanted: set[str]) -> set[str]:
    """Question terms that name a column on this table, by column name or by synonym.

    Underscores are split, so `plan_tier` is named by a question saying "plan tier". The
    match is on the whole label rather than any one of its words: "customer" alone must
    not count as naming `customer_since`, or every table would claim every term.
    """
    named: set[str] = set()
    for column in table.columns:
        for label in (column.name, *column.synonyms):
            terms = _terms(label.replace("_", " "))
            if terms and terms <= wanted:
                named |= terms
    return named


def _join_partners(table: TableSpec, catalog: Catalog) -> list[str]:
    """Names of catalog tables this table declares a join to.

    Join strings are `a.col = b.col`, so the partner is whichever qualifier is not this
    table. Qualifiers outside the catalog - joins into staging, for instance - are
    dropped: there is nothing to retrieve for them.
    """
    partners: list[str] = []
    for join in table.joins:
        for qualifier in re.findall(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\.", join):
            if qualifier.lower() == table.name.lower():
                continue
            spec = catalog.get(qualifier)
            if spec is not None and spec.name not in partners:
                partners.append(spec.name)
    return partners


def _is_temporal(question: str) -> bool:
    """True when the question asks for something over time."""
    return bool(_TEMPORAL_RE.search(question.lower()))


def _terms(text: str) -> set[str]:
    """Lowercase word set with stopwords and one-character tokens removed."""
    return {word for word in re.findall(r"[a-z0-9_]+", text.lower()) if _is_term(word)}


def _is_term(word: str) -> bool:
    return len(word) > 1 and word not in _STOPWORDS


def _index_schema(dim: int) -> Any:
    import pyarrow as pa

    return pa.schema(
        [
            pa.field("name", pa.string()),
            pa.field("document", pa.string()),
            pa.field("doc_hash", pa.string()),
            pa.field("vector", pa.list_(pa.float32(), dim)),
        ]
    )


def _indexed_hashes(table: Any) -> dict[str, str]:
    if table.count_rows() == 0:
        return {}
    rows = table.to_arrow().select(["name", "doc_hash"]).to_pylist()
    return {row["name"]: row["doc_hash"] for row in rows}


def _table_names(db: Any) -> list[str]:
    """List table names across lancedb versions.

    Older releases return a plain list from list_tables(); 0.36 returns a response
    object holding one. Reading through the attribute when it is there covers both.
    """
    listing = db.list_tables()
    return list(getattr(listing, "tables", listing))


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _escape(value: str) -> str:
    return value.replace("'", "''")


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


def _column_comment(column: ColumnSpec, include_synonyms: bool = True) -> str:
    """Build the trailing comment for one column: description, synonyms, PII marker."""
    parts = [_condense(column.description, _MAX_COLUMN_DESCRIPTION_CHARS)]
    synonyms = column.synonyms[:_MAX_SYNONYMS] if include_synonyms else []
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


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the catalog vector index.")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Drop the table and re-embed every catalog table.",
    )
    args = parser.parse_args()
    build_catalog_index(force=args.force)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
