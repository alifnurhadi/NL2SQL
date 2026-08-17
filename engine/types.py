"""Shared dataclasses and exceptions.

Every engine module returns one of these types. They are defined in one place so
the contracts in PRD section 7 stay stable as the modules behind them change.
"""

from __future__ import annotations

from dataclasses import dataclass


class SQLGuardError(Exception):
    """Generated SQL failed validation and must not reach the database."""


class LLMConfigError(RuntimeError):
    """The provider is unknown, or a required environment variable is missing."""


class CatalogError(Exception):
    """The semantic catalog is missing, malformed, or internally inconsistent."""


class RateLimitError(Exception):
    """Too many questions in the current window. The caller should retry later."""


@dataclass
class Citation:
    doc: str
    section: str
    chunk_id: str
    score: float


@dataclass
class ColumnSpec:
    name: str
    type: str
    description: str
    synonyms: list[str]
    is_pii: bool = False


@dataclass
class TableSpec:
    name: str
    description: str
    grain: str
    columns: list[ColumnSpec]
    joins: list[str]
    metrics: dict[str, str]
    example_questions: list[str]


@dataclass
class Catalog:
    tables: list[TableSpec]

    def get(self, name: str) -> TableSpec | None:
        """Return the table with this name, or None. Matching is case-insensitive."""
        target = name.strip().lower()
        for table in self.tables:
            if table.name.lower() == target:
                return table
        return None


@dataclass
class ValidatedSQL:
    sql: str
    tables_touched: list[str]
    is_readonly: bool


@dataclass
class SQLAnswer:
    sql: str | None
    rows: list[dict]
    columns: list[str]
    explanation: str
    attempts: int
    error: str | None = None


@dataclass
class DocAnswer:
    answer: str
    citations: list[Citation]
    chunks: list[str]


@dataclass
class Route:
    kind: str
    reason: str
    clarifying_question: str | None = None


@dataclass
class AgentAnswer:
    answer: str
    route: Route
    sql_answer: SQLAnswer | None
    doc_answer: DocAnswer | None
    trace: list[dict]
    latency_ms: int
