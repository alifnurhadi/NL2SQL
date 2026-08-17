"""Central settings and the single place database connections are opened.

Relative paths in the environment are resolved against the repository root, not the
current working directory, so the same values work from the repo root, from tests,
and from inside the dbt project directory.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import duckdb
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent

load_dotenv(REPO_ROOT / ".env")


@dataclass(frozen=True)
class Settings:
    duckdb_path: Path
    lancedb_path: Path
    catalog_path: Path
    corpus_path: Path
    dbt_schema_path: Path
    audit_log_path: Path
    max_rows: int
    query_timeout_s: int
    max_estimated_rows: int
    rate_limit_per_minute: int
    mask_pii: bool
    llm_provider: str


def _resolve(value: str) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else (REPO_ROOT / path)


def _flag(name: str, default: str = "false") -> bool:
    return os.environ.get(name, default).strip().lower() in {"1", "true", "yes", "on"}


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the cached settings singleton, built from the environment."""
    return Settings(
        duckdb_path=_resolve(os.environ.get("DUCKDB_PATH", "warehouse/warehouse.duckdb")),
        lancedb_path=_resolve(os.environ.get("LANCEDB_PATH", ".lancedb")),
        catalog_path=_resolve(os.environ.get("CATALOG_PATH", "catalog/semantic.yml")),
        corpus_path=_resolve(os.environ.get("CORPUS_PATH", "docs/corpus")),
        dbt_schema_path=_resolve(
            os.environ.get("DBT_SCHEMA_PATH", "warehouse/models/marts/schema.yml")
        ),
        audit_log_path=_resolve(os.environ.get("AUDIT_LOG_PATH", "logs/audit.jsonl")),
        max_rows=int(os.environ.get("MAX_ROWS", "500")),
        query_timeout_s=int(os.environ.get("QUERY_TIMEOUT_S", "30")),
        max_estimated_rows=int(os.environ.get("MAX_ESTIMATED_ROWS", "10000000")),
        rate_limit_per_minute=int(os.environ.get("RATE_LIMIT_PER_MINUTE", "20")),
        mask_pii=_flag("MASK_PII"),
        llm_provider=os.environ.get("LLM_PROVIDER", "openai").strip().lower(),
    )


def get_db(read_only: bool = True) -> duckdb.DuckDBPyConnection:
    """Open a DuckDB connection. Read-only by default.

    Only ingestion passes read_only=False. Every agent query path must take the
    default, so no LLM-generated statement can reach a writable handle.

    A new connection is returned on each call rather than a cached one: DuckDB locks
    the file per process, and a lingering handle blocks the next writer.
    """
    settings = get_settings()
    path = settings.duckdb_path

    if read_only:
        if not path.exists():
            raise FileNotFoundError(
                f"No DuckDB database at {path}. Run 'make ingest' to create it."
            )
        return duckdb.connect(str(path), read_only=True)

    path.parent.mkdir(parents=True, exist_ok=True)
    return duckdb.connect(str(path), read_only=False)
