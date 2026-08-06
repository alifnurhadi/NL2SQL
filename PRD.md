# PRD — InsightLayer

**A mini AI Operating Layer for Enterprise: NL2SQL + RAG grounded on a properly modeled warehouse.**

Version 1.0 · Owner: Lis · Build window: 48 hours · Status: ready to execute

---

## 1. Problem

Natural-language-to-SQL demos break in production. Not because the model is weak, but because they point an LLM at a raw, undocumented schema and hope. Real enterprise data is messy, denormalized in the wrong places, has no shared definition of "ARR," and grows past the point where the whole schema fits in a prompt.

InsightLayer's thesis: **the quality ceiling of NL2SQL is set by the data layer beneath it.** A modeled warehouse plus a governed semantic catalog is what makes the AI layer work.

## 2. Goals

| # | Goal | Measured by |
|---|---|---|
| G1 | A queryable warehouse built with real DE practice | dbt builds clean; all tests pass; lineage DAG renders |
| G2 | NL2SQL that is grounded, safe, and self-correcting | ≥80% execution accuracy on golden set; zero non-SELECT statements reach the DB |
| G3 | RAG over policy docs with citations | ≥90% citation precision on golden doc questions |
| G4 | Hybrid answers that fuse both sources | Hybrid questions in the golden set produce answers referencing both a SQL result and a doc |
| G5 | Measurable, honest quality reporting | `make eval` emits a scoreboard with per-category accuracy and a failure-mode table |

## 3. Non-Goals

- Multi-user auth, RBAC, or tenancy
- Real external data sources or production connectors
- Fine-tuning any model
- Postgres, Docker, Airflow, or Kubernetes — **explicitly out of scope**, they consume the budget without adding signal
- Conversational memory beyond the current session
- Mobile or responsive UI polish

## 4. Success Criteria (the demo must do this)

```
Q: "Which enterprise customers are at churn risk this quarter,
    and what does our playbook say I should do about them?"

→ Router classifies: hybrid
→ NL2SQL queries mart_customer_health, returns 7 at-risk accounts
→ RAG retrieves churn-playbook.md sections 2 and 4
→ Synthesizer returns a per-account recommendation with SQL + citations visible
```

If this single question works end to end with the SQL and sources exposed in the UI, the project has succeeded.

---

## 5. Technical Stack (locked — do not substitute)

| Layer | Technology | Notes |
|---|---|---|
| Warehouse | DuckDB (file: `warehouse/warehouse.duckdb`) | Read-only connection for all agent queries |
| Transform | dbt-core + dbt-duckdb | staging → marts, tests, docs |
| Dataframes | Polars | For generation and ingestion scripts |
| Vector store | LanceDB (dir: `.lancedb/`) | Two tables: `catalog_index`, `doc_index` |
| SQL safety | sqlglot | Parse, dialect=duckdb, AST-level validation |
| Generation | OpenAI `gpt-4o-mini` (default) | Switchable to Ollama via `LLM_PROVIDER` |
| Embeddings | OpenAI `text-embedding-3-small` (default) | Switchable to Ollama `nomic-embed-text` |
| UI | Streamlit | Transparency panels over aesthetics |
| Python | 3.11+, `uv` preferred | |

**Provider switching:** all model calls go through `engine/llm.py`. Setting `LLM_PROVIDER=ollama` must work without touching any other file. This is a hard requirement — it is the fallback if API quota runs out mid-build, and Lis has Ollama available locally on an M1.

---

## 6. Domain Model

**Domain:** B2B SaaS revenue operations.

### Raw sources (generated, deliberately messy)

`customers` · `subscriptions` · `invoices` · `payments` · `usage_events` · `support_tickets` · `sales_reps` · `products`

Injected data-quality defects — the staging layer exists to fix these:

| Defect | Where | Rate |
|---|---|---|
| Duplicate rows (same PK, different `updated_at`) | customers, subscriptions | ~3% |
| Inconsistent casing / whitespace | customer names, plan tiers, countries | ~15% |
| Nulls in nullable-but-important columns | `industry`, `region`, `close_date` | ~8% |
| Mixed date formats as strings | invoices | ~10% |
| Orphan FKs (invoice → missing customer) | invoices | ~1% |
| Negative / zero amounts | invoices, payments | ~2% |

### Marts (star schema)

| Model | Grain | Materialization |
|---|---|---|
| `dim_customer` | one row per customer per plan-tier validity window (SCD-2) | table |
| `dim_product` | one row per product | table |
| `dim_sales_rep` | one row per rep | table |
| `dim_date` | one row per calendar day, 2023-01-01 → 2026-12-31 | table |
| `fct_invoice` | one row per invoice line | table |
| `fct_payment` | one row per payment | table |
| `fct_usage_daily` | one row per customer per day | **incremental** |
| `fct_support_ticket` | one row per ticket | table |
| `mart_customer_health` | one row per customer | table |

`mart_customer_health` columns: `customer_id`, `customer_name`, `plan_tier`, `industry`, `region`, `arr`, `mrr`, `usage_trend_30d`, `usage_trend_90d`, `open_tickets`, `avg_ticket_resolution_hours`, `days_since_last_login`, `invoice_overdue_count`, `churn_risk_score`, `churn_risk_band`.

`churn_risk_score` is a documented, deterministic weighted formula — **not** a model. It must be explained in `schema.yml` and in `semantic.yml` so NL2SQL can answer "how is churn risk calculated?" correctly.

### Doc corpus (for RAG)

`refund-policy.md` · `sla-tiers.md` · `discount-approval-matrix.md` · `churn-playbook.md` · `data-dictionary.md` · `security-faq.md` · `escalation-procedure.md` · `renewal-process.md`

---

## 7. Component Contracts

These interfaces are fixed. Tasks depend on them, so do not rename.

```python
# engine/llm.py
def complete(prompt: str, system: str = "", temperature: float = 0.0,
             max_tokens: int = 2000) -> str: ...
def embed(texts: list[str]) -> list[list[float]]: ...

# engine/catalog.py
def load_catalog() -> Catalog: ...
def retrieve_tables(question: str, k: int = 3) -> list[TableSpec]: ...
def render_for_prompt(tables: list[TableSpec]) -> str: ...

# engine/guards.py
def validate_sql(sql: str) -> ValidatedSQL: ...   # raises SQLGuardError
# ValidatedSQL: .sql (rewritten, LIMIT-injected) .tables_touched .is_readonly

# engine/nl2sql.py
def answer_sql(question: str) -> SQLAnswer: ...
# SQLAnswer: .sql .rows (list[dict]) .columns .explanation .attempts .error

# engine/rag.py
def answer_docs(question: str, k: int = 5) -> DocAnswer: ...
# DocAnswer: .answer .citations (list[Citation]) .chunks

# engine/router.py
def route(question: str) -> Route: ...
# Route: .kind in {"sql","docs","hybrid","clarify"} .reason .clarifying_question

# engine/agent.py
def ask(question: str) -> AgentAnswer: ...
# AgentAnswer: .answer .route .sql_answer .doc_answer .trace .latency_ms
```

All returned objects are dataclasses defined in `engine/types.py`. Every engine function must be importable and callable without Streamlit running.

---

## 8. Repository Layout

```
insightlayer/
├── PRD.md
├── CLAUDE.md
├── README.md
├── Makefile
├── pyproject.toml
├── .env.example
├── tasks/                    # T01..T30 execution specs
├── scripts/
│   ├── generate_sources.py
│   └── ingest.py
├── data/raw/                 # generated CSVs (gitignored)
├── warehouse/                # dbt project
│   ├── dbt_project.yml
│   ├── profiles.yml
│   └── models/{staging,marts}/
├── catalog/
│   └── semantic.yml
├── docs/
│   ├── corpus/               # 8 policy markdown docs
│   ├── architecture.md
│   └── img/
├── engine/
│   ├── types.py  llm.py  config.py  catalog.py  guards.py
│   ├── nl2sql.py  rag.py  router.py  synthesize.py  agent.py
├── evals/
│   ├── golden.yml
│   └── run_eval.py
├── app/
│   └── streamlit_app.py
└── tests/                    # pytest, unit-level
```

## 9. Make Targets (every task's acceptance criteria uses these)

```
make install     # deps
make seed        # generate raw CSVs
make ingest      # load raw CSVs into DuckDB
make build       # dbt run + dbt test
make docs        # dbt docs generate
make index       # build catalog + doc vector indexes
make ask Q="..." # CLI single question
make eval        # run golden set, write evals/scoreboard.md
make app         # streamlit
make check       # ruff + pytest
make all         # seed → ingest → build → index
```

---

## 10. Execution Protocol for Claude Code

**Read this section before starting any task.**

1. Tasks live in `tasks/T01.md` … `tasks/T30.md`. Execute in ascending ID order unless a task's `Depends on` field allows parallelism.
2. **One task per session.** Read only that task file plus `CLAUDE.md`. Do not read all 30 — that is what the per-task files exist to prevent.
3. Every task file ends with an **Acceptance** block containing shell commands. A task is complete only when every command exits 0 and produces the stated output. Do not self-certify without running them.
4. If a task cannot be completed, **stop and report** rather than stubbing. Do not fabricate passing output.
5. After completing a task, append one line to `PROGRESS.md`: `T## | done | <one-line note> | <timestamp>`.
6. Never write API keys into source. Read from env via `engine/config.py`.
7. Code and comments in **English only**. No emojis in code or comments.
8. Priority tiers: **P0** tasks must never be skipped. If the schedule slips, drop P2 first, then P1. Tiers are marked in each task file.

### Dependency graph

```
T01 ─┬─ T02 ─── T03
     └─ T04 ─── T05 ─── T06 ─── T07 ─┬─ T08 ─┬─ T10 ─── T11
                                     └─ T09 ─┘
T11 ─── T12 ─── T13 ─── T14
T03 ─── T15
T14 + T15 ─── T16 ─── T17 ─── T18
T02 ─── T19 ─── T20 ─── T21
T18 + T21 ─── T22 ─── T23 ─── T24
T24 ─── T25 ─── T26
T24 ─── T27
T24 ─── T28
T26 + T27 + T28 ─── T29 ─── T30
```

### Task index

| ID | Task | Tier | Est |
|---|---|---|---|
| T01 | Repo scaffold, deps, Makefile | P0 | 30m |
| T02 | LLM + embedding provider shim | P0 | 40m |
| T03 | Config and typed dataclasses | P0 | 25m |
| T04 | Synthetic source generator | P0 | 60m |
| T05 | Ingestion with watermark and DQ checks | P0 | 50m |
| T06 | dbt project init | P0 | 25m |
| T07 | dbt staging models and tests | P0 | 60m |
| T08 | dbt dimension models incl. SCD-2 | P0 | 50m |
| T09 | dbt fact models incl. incremental | P1 | 50m |
| T10 | mart_customer_health | P0 | 45m |
| T11 | schema.yml descriptions, tests, docs | P0 | 40m |
| T12 | Author semantic.yml catalog | P0 | 60m |
| T13 | Catalog loader and prompt renderer | P0 | 35m |
| T14 | Catalog embedding index and retrieval | P0 | 40m |
| T15 | SQL guards | P0 | 45m |
| T16 | NL2SQL generation | P0 | 45m |
| T17 | Execution and repair loop | P0 | 40m |
| T18 | NL2SQL end-to-end and CLI | P0 | 30m |
| T19 | Author doc corpus | P1 | 45m |
| T20 | Doc chunk, embed, index | P1 | 40m |
| T21 | RAG retrieval with citations | P1 | 40m |
| T22 | Router | P1 | 35m |
| T23 | Hybrid synthesizer | P1 | 35m |
| T24 | Agent entrypoint | P1 | 30m |
| T25 | Golden question set | P0 | 50m |
| T26 | Eval runner and scoreboard | P0 | 60m |
| T27 | Streamlit UI | P1 | 70m |
| T28 | Guardrail hardening and PII masking | P2 | 45m |
| T29 | README, diagrams, writeup | P0 | 60m |
| T30 | Final verification pass | P0 | 40m |

**Total: ~22 hours of build time** across a 48-hour window, leaving room for debugging, the demo recording, and sleep.

---

## 11. Risks

| Risk | Mitigation |
|---|---|
| dbt learning curve stalls Day 1 | T06–T08 specs include exact file contents; if `dbt run` fails twice, drop SCD-2 (T08) to a plain dim and continue |
| LLM API quota or cost | `LLM_PROVIDER=ollama` fallback is built in T02, not retrofitted |
| Eval accuracy comes out low | Low accuracy honestly reported with a failure-mode analysis is a *stronger* interview artifact than a suspicious 100%. Do not tune the golden set to flatter the system |
| Scope creep into UI polish | T27 is capped at 70 minutes and is P1 |
| Synthetic data too clean to be interesting | T04 acceptance explicitly asserts defect rates are present in the raw layer |
