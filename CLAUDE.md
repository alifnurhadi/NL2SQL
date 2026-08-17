# CLAUDE.md — InsightLayer

Repo conventions. Auto-loaded every session. Keep this file short.

## What this project is

A NL2SQL + RAG system over a dbt-modeled DuckDB warehouse. The data engineering layer is the point of the project, not scaffolding. Treat `warehouse/`, `catalog/semantic.yml`, and `evals/` as the highest-value surfaces.

## How to work

- Task specs are in `tasks/T01.md` … `tasks/T30.md`. Read **only** the task you are executing, plus this file.
- Execute in ascending ID order unless the task's `Depends on` allows otherwise.
- A task is done when its **Acceptance** commands run and exit 0. Run them. Do not assume.
- If blocked, stop and report. Never stub a function to make a check pass.
- Append one line to `PROGRESS.md` after each task: `T## | done | note | timestamp`.
 
## Verification policy
- Run each verification command at most ONCE per task.
- If a verification fails, print the output, state the failure, and STOP.
- Do not attempt fixes or re-runs unless I explicitly ask.
- Never re-run a command that already succeeded this session.

## Hard rules

- Code and comments in **English only**.
- **No emojis** in code, comments, or commit messages.
- No secrets in source. All config via `engine/config.py` reading env vars.
- All LLM and embedding calls go through `engine/llm.py`. Never import `openai` outside that file.
- All DuckDB connections for agent queries are **read-only** (`duckdb.connect(path, read_only=True)`).
- Do not add Postgres, Docker, Airflow, or any orchestration framework. Out of scope by decision.
- Do not change the function signatures in PRD.md §7. Other tasks depend on them.

## Commands

```bash
make install          # install deps
make seed             # generate raw CSVs into data/raw/
make ingest           # load CSVs into DuckDB raw_* tables
make build            # dbt run && dbt test
make docs             # dbt docs generate
make index            # build catalog + doc vector indexes
make ask Q="..."      # single question via CLI
make eval             # run golden set -> evals/scoreboard.md
make app              # launch Streamlit
make check            # ruff check && pytest
make all              # seed -> ingest -> build -> index
```

dbt commands run from `warehouse/`: `cd warehouse && dbt run`.

## Style

- Python 3.11+, type hints on all public functions.
- Dataclasses for structured returns, defined in `engine/types.py`.
- `ruff` for lint and format. Line length 100.
- Prefer Polars over pandas in scripts.
- SQL in dbt models: lowercase keywords, CTEs over subqueries, one CTE per logical step, trailing commas.
- Tests in `tests/`, pytest, fast and hermetic. Do not call the LLM in unit tests — mock `engine.llm`.

## Things that are easy to get wrong here

- `fct_usage_daily` is **incremental**. Test it by running `dbt run` twice and confirming the second run does not full-refresh.
- `dim_customer` is SCD-2. `customer_id` alone is not unique; the unique test goes on the surrogate key.
- The semantic catalog in `catalog/semantic.yml` must stay in sync with `warehouse/models/marts/schema.yml`. If you change a column description in one, change it in both. T30 verifies this.
- Guards must reject `INSERT`, `UPDATE`, `DELETE`, `DROP`, `ATTACH`, `COPY`, `PRAGMA`, and multi-statement input at the AST level, not by string matching.
