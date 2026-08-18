# InsightLayer

A natural-language question answered over a dbt-modeled warehouse is only as good as
the layer underneath it. The model is not the hard part: given a clean star schema, a
column called `churn_risk_score` whose definition is written down, and a catalog that
says which of nine tables to look at, a small local model writes usable SQL. Given a
pile of raw tables and no semantics, no model recovers. This project is built to show
that argument rather than assert it — the warehouse, the semantic catalog and the eval
harness are the substance, and the language model is the thin part on top. It runs
end to end on one machine against a local model, and it reports its own accuracy
honestly, including where that accuracy is not good enough.

## The demo question

> Which enterprise customers are at high churn risk and what should I do about them?

This is a hybrid question: the *which* comes from the warehouse, the *what should I do*
comes from the policy corpus, and neither half answers it alone. The router sends it to
both engines concurrently and the synthesizer fuses them into one answer, with the SQL,
the retrieved tables, the cited chunks and the per-step timings all visible underneath
in the Streamlit UI (`make app`).

Below is one real run of exactly that question, drawn from its own trace — 11 enterprise
accounts in the high-risk band, one attempt, one citation, 345 seconds end to end on a
local `llama3`:

![Timeline of one real hybrid answer, from its trace](docs/img/answer_flow.png)

Two things worth reading off it. The document engine finishes inside the warehouse
engine's wait, so concurrency is real rather than claimed: 216 seconds of wall clock
against 405 seconds of work. And the bars too thin to draw are the interesting ones —
table retrieval at 1.6s, guard validation at 0.06s, the warehouse query itself at
0.02s. **Inference is the entire cost of this system; the database is free.** That is
the argument for pushing work down into the warehouse and the catalog, where it is fast
and testable, rather than up into the prompt.

`docs/answer_flow.json` holds the captured trace; `make diagrams` redraws from it and
`python scripts/generate_diagrams.py --capture` answers the question again for real.

## Architecture

![System architecture](docs/img/architecture.png)

Two claims the diagram makes, both enforced in code rather than by convention:

- A question reaches the warehouse only through the semantic catalog and the guard.
  `execute_sql` accepts a `ValidatedSQL` and nothing else, and the connection it opens
  is `read_only=True` regardless.
- Every surface — CLI, Streamlit, eval runner — calls `engine/agent.py: ask()` and
  nothing else, so routing, repair, fusion and failure handling exist once.

`docs/architecture.md` has the mermaid source and the reasoning behind the boundaries.

## The data layer

![dbt lineage](docs/img/dbt_lineage.png)

17 dbt models and 210 data tests over DuckDB: 8 sources to 8 staging models to 9 marts,
in a star schema — four dimensions, four facts, one wide consumption mart. The generated
sources carry deliberate defects (duplicate primary keys, `dd/mm/yyyy` dates mixed with
ISO, non-positive invoice amounts, orphan foreign keys) because a pipeline that has
never met bad data proves nothing.

Two modeling decisions carry most of the weight:

**`dim_customer` is SCD-2 on `plan_tier`.** 895 rows over 800 customers, with contiguous
validity windows and exactly one current row each. Chosen because the interesting
question — did revenue move because customers upgraded, or because we signed more of
them — is unanswerable against a dimension that overwrites. The consequence is that
`customer_id` is not unique, so the uniqueness test goes on the surrogate key, and
`fct_invoice` joins point-in-time on `invoice_date between valid_from and valid_to`
rather than on `customer_id`. Getting that join wrong fans out rows silently, which is
why there is a test asserting 14,000 invoices in and 14,000 out.

**`fct_usage_daily` is incremental.** 143,123 rows at a grain of one row per customer
per day, materialized with a `merge` strategy and a three-day lookback rather than a
strict `>` watermark. Merge because it is the idempotent write for an incremental tick —
keyed update-or-insert, and the target is never briefly missing rows the way delete+insert
leaves it. The lookback because late-arriving usage events are the normal case, and a
strict watermark drops them permanently. A rerun reprocesses 1,041 rows and the count
holds at 143,123.

Every window in `mart_customer_health` is anchored to `as_of_date = max(usage_date)` in
the warehouse, never `current_date`, so the demo does not quietly decay into a system
that returns zero rows six months from now.

## The semantic layer

`catalog/semantic.yml` is the contract between natural language and SQL. Nine tables,
each column carrying a type, a description, synonyms and a PII flag:

```yaml
  - name: mart_customer_health
    description: >
      One row per current customer with revenue, usage, support, and billing
      signals combined into a churn risk assessment.
    grain: one row per customer_id
    columns:
      - name: customer_name
        type: varchar
        description: Legal account name. The human-readable label for a customer, so
          when a question asks which, who, or to list customers, select this column
          and not customer_id alone.
        synonyms: ["customer", "account", "company", "client", "who"]
        is_pii: true
      - name: churn_risk_score
        type: integer
        description: >
          Rules-based weighted sum from 0 to 100. Not a machine learning
          prediction and not a calibrated probability.
```

Retrieval runs over an index of this file — one composite document per table — not over
the warehouse. That is the mechanism that keeps prompts small as the warehouse grows:
the model is shown the three tables a question needs, not the schema of all nine, and
the same approach still works at two hundred. The catalog is also the guard's table
allowlist and the source of the PII flags, so it earns its keep three times.

The descriptions are kept in sync with `warehouse/models/marts/schema.yml` by hand
today, and T30 verifies they agree. That is a weak spot, and it is named again below.

## The AI layer

1. **Route.** One call at temperature 0 over an inventory of the nine catalog tables and
   nine corpus documents. Four outcomes: `sql`, `docs`, `hybrid`, `clarify`. A vague
   question is asked about rather than guessed at, and the fallback path never clarifies
   twice.
2. **Retrieve tables.** Vector search over `catalog_index`, with a keyword rescue for
   named columns and a join-partner floor derived from the score distribution rather
   than fixed, because unrelated tables score 0.44–0.55 and the right one scores
   0.66–0.73 — any constant threshold is meaningless across questions.
3. **Generate.** The retrieved tables render to `CREATE TABLE` blocks with descriptions,
   metrics and caveats; the model returns `{"reasoning": ..., "sql": ...}`.
4. **Validate.** `engine/guards.py` on the sqlglot AST. See below.
5. **Execute and repair.** Up to three attempts, with the guard's or the database's error
   fed back verbatim — a binder error names the column it could not resolve, and a
   paraphrase of it throws away the only part that identifies the mistake.
6. **Retrieve and answer from documents.** Hybrid scoring, 0.7 vector and 0.3 keyword
   over the heading path, capped at two chunks per document so one verbose file cannot
   take every slot. Citations resolve back to real chunks; a fabricated one is dropped
   and logged.
7. **Synthesize.** Fuses both halves. Three properties are enforced in code, not asked
   for in the prompt: entity names, citations, and every figure traceable to a result
   cell or an excerpt.

## Safety

Full threat model in `docs/security.md`. The design rule is that every control is
enforced in code, never in a prompt — a system prompt is a request, `validate_sql` is a
gate.

| Threat | Control |
|---|---|
| Data modification (`DELETE`, or a write hidden in a CTE) | Root must be `SELECT`; write/DDL/admin nodes rejected **anywhere in the AST**; connection is `read_only=True` |
| Multi-statement injection | Input must parse to exactly one statement |
| Filesystem reads via DuckDB (`read_csv('/etc/passwd')`, `read_parquet('s3://...')`) | Function names matching `^read_`, `_auto$`, `_scan$`, plus `glob`/`sniff_csv`, refused |
| Reading outside the published layer (`staging.*`, `raw_*`) | Tables must resolve to `marts` or to the catalog; cross-database names refused |
| Reconnaissance (`duckdb_settings()`, `information_schema`) | `duckdb_`/`pg_` prefixed functions refused; `information_schema` outside allowed schemas |
| Exfiltration through a large result | `LIMIT` injected or lowered to `MAX_ROWS` on the AST |
| Denial of service via a cartesian product | `EXPLAIN (FORMAT JSON)` before execution; largest estimated cardinality must be under `MAX_ESTIMATED_ROWS` |
| Denial of service via a slow query | Query runs on a worker thread; connection interrupted at `QUERY_TIMEOUT_S` |
| Personal data leaving the warehouse | `MASK_PII=true` redacts `is_pii` columns **after** execution, so aggregates and filters stay correct |
| Prompt injection through ingested documents | Retrieved bodies fenced as untrusted content; pattern detector flags and logs; a planted payload in the corpus tests it |
| No record of what was asked | Every question appends a line to `logs/audit.jsonl` |

Validation is on the parsed tree, not on the text. String matching is defeated by
comments, casing and string literals — `select 1 /* drop */`, `SeLeCt ... rEaD_csv(...)`,
`select 'drop table x'` — and any guard built on it is decorative.

## Results

30 golden questions in `evals/golden.yml`, scored by the Spider execution-accuracy
metric: the generated query is correct when its result set matches the reference
query's, compared as sorted tuples. Full scoreboard in `evals/scoreboard.md`.

| Metric | Value | Measured over |
|---|---|---|
| **Execution accuracy** | **23.8%** | 21 questions with a reference query |
| Route accuracy | 90.0% | 30 questions |
| Table retrieval recall | 97.7% | questions with expected tables |
| Citation precision | 91.7% | emitted citations |
| Repair rate | 62.5% | questions that generated SQL |
| Fully passing questions | 33.3% | every declared check clean |

**That accuracy is not good enough for unsupervised use, and the number is the point of
reporting it.** Two things are worth saying plainly about it. First, the identical
golden set has been run three times against the same local `llama3` and scored 28.6%,
23.8% and 23.8%; that spread is itself a result, and it is why a single headline number
from an LLM system should be read as a sample rather than a measurement. Second, the
failures are diagnosed by cause rather than
bucketed: retrieval recall is 97.7% and route accuracy 90.0%, so the system is finding
the right tables and taking the right path — it is the SQL generation that misses, most
often by selecting a key column where a name was wanted, or by inventing a filter. Those
are catalog and prompt problems, not architecture problems, which is a much better place
to be failing.

## What I would do differently at scale

**DuckDB is single-node and that is a deliberate scope decision, not a recommendation.**
A real deployment targets the warehouse the company already has — Snowflake, BigQuery,
Databricks. What ports across is the semantic catalog and the guard; what does not is
every assumption about a local file and a process-level lock. The AST guard would need
a dialect per target and, more importantly, would stop being the primary control:
warehouse-native row-level security and a service account with `SELECT` on one schema
are stronger than anything enforced in the application, and the application guard
becomes defence in depth rather than the wall.

**The semantic catalog is hand-authored, and that does not survive contact with 200
tables.** The realistic version generates a draft from dbt metadata — descriptions,
tests, column types, and the `meta` tags already in `schema.yml` — and puts a human on
review rather than authorship. It also needs a CI check that fails the build when a
model changes without its catalog entry changing, because the failure mode here is
silent: a renamed column leaves the catalog describing a table that no longer exists,
retrieval still returns it confidently, and the binder error surfaces three steps later
looking like a model problem. Today that sync is enforced by one task's verification
script and my own discipline, which is not a control.

**Execution accuracy in the twenties means analyst-in-the-loop, always.** The deployment
pattern this supports is one where the SQL is visible next to every answer, the analyst
reads it before trusting the number, and corrections are cheap. It does not support a
Slack bot that answers revenue questions for executives, and building that on these
numbers would be the actual mistake. The gap is closable — a larger model, few-shot
examples drawn from a query log, and a catalog with richer join semantics would each
move it — but it should be closed and re-measured before the interaction pattern
changes.

**Retrieval over table descriptions degrades when tables are semantically similar.**
With nine tables the vector scores separate cleanly. With two hundred, `fct_order`,
`fct_order_line` and `fct_order_shipment` will not, and a flat top-k over descriptions
will pick confidently among near-identical documents. The fix is hierarchical — route to
a subject area first, then to tables within it — combined with a usage prior from the
query log, because the table that answered this question last month is a far stronger
signal than cosine similarity to its description.

**There is no feedback loop and no semantic cache.** Two phrasings of the same question
pay full inference twice, and a user correcting a wrong answer teaches the system
nothing. Both are ordinary to build and both were out of scope here; the second matters
more, because catalog quality is the binding constraint and user corrections are the
cheapest source of catalog improvements that exists.

## Run it yourself

Requires Python 3.11+ and a local [Ollama](https://ollama.com):

```bash
ollama pull qwen2.5-coder:7b-instruct-q6_K && ollama pull nomic-embed-text
cp .env.example .env          # defaults to ollama; no API key needed
```

Every number above was measured on `llama3` with the same `nomic-embed-text`, before the
default chat model moved to `qwen2.5-coder`; the scoreboard has not been re-run since, so
read those figures as belonging to the older pair. To run it on OpenAI instead, or to
add Anthropic, read `docs/providers.md` first — it is env-only for OpenAI, but changing
the embedding model requires rebuilding both vector indexes, and the accuracy figures do
not carry across providers.

```bash
make install    # dependencies into .venv
make all        # seed -> ingest -> dbt build -> build both vector indexes
make app        # Streamlit UI on localhost:8501
```

Then, without the UI:

```bash
make ask Q="Which enterprise customers are at high churn risk?"
make eval       # 30 golden questions -> evals/scoreboard.md
make check      # ruff + 415 tests
```

```bash
make ask Q="Which enterprise customers are at high churn risk?" ASK_FLAGS=--explain
```

`--explain` prints the rendered prompt, the SQL, the retrieved tables with their scores,
and the per-step timings, which is the fastest way to see why a particular answer came
out the way it did.
