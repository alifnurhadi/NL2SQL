# Build Progress

| Task | Status | Note | Timestamp |
|---|---|---|---|
| T01 | done | Scaffold, pyproject, Makefile, .env.example, .gitignore, package dirs; venv on Python 3.11 via uv | 2026-08-06 |
| T02 | done | engine/llm.py shim with retry, batching, disk embedding cache. Acceptance verified on LLM_PROVIDER=ollama (llama3, nomic-embed-text, dim 768); openai path unverified pending an API key | 2026-08-06 |
| T03 | done | engine/config.py (frozen Settings, cached get_settings, read-only-by-default get_db) and engine/types.py (PRD s7 dataclasses + 3 exceptions). LLMConfigError moved to types.py, llm.py now imports it; embedding cache anchored to repo root | 2026-08-06 |
| T04 | done | scripts/generate_sources.py emits 8 CSVs at spec volumes, seeded SEED=42, byte-reproducible. All 6 defect rates within tolerance; 60-customer churn cohort verified detectable (0.38% vs 7.11% last-30d usage, 4.8x tickets, 7x overdue) | 2026-08-06 |
| T05 | done | scripts/ingest.py loads 8 raw_* tables, idempotent over 3 runs, watermarks + dq_report written. Note: req 4 upsert dedupes customers/subscriptions at ingest (824->800, 1133->1100), so the T04 duplicate-PK defect no longer reaches staging - conflicts with PRD s6 which assigns dedup to staging. Open item for T07 | 2026-08-06 |
| T06 | done | dbt project wired to warehouse/warehouse.duckdb, 8 raw sources declared, stg_products smoke model + 4 tests green, make build/docs implemented. profiles.yml path is `warehouse.duckdb` (not `../warehouse.duckdb` as the task drafted) since dbt runs with cwd=warehouse/; generate_schema_name overridden so schemas are `staging`/`marts` not `main_staging`/`main_marts` | 2026-08-06 |
