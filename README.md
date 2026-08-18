# InsightLayer

Ask a question in plain English. Get an answer from a real data warehouse, with the SQL
it ran, the documents it cited and the time each step took shown right next to it.

Everything runs on one machine against a local model. No API key, no cloud account.

**New here?** Read [What it is](#what-it-is) for the idea, then go straight to
[Run it yourself](#run-it-yourself). If a term like *SCD-2*, *grain* or *star schema* is
unfamiliar, the [Glossary](#glossary) at the bottom defines every one used here.

## Contents

- [What it is](#what-it-is)
- [The demo question](#the-demo-question)
- [Architecture](#architecture)
- [The data layer](#the-data-layer)
- [The semantic layer](#the-semantic-layer)
- [The AI layer](#the-ai-layer)
- [Safety](#safety)
- [Results](#results)
- [What I would do differently at scale](#what-i-would-do-differently-at-scale)
- [Run it yourself](#run-it-yourself)
- [Where things live](#where-things-live)
- [Glossary](#glossary)

## What it is

Three pieces, stacked:

1. **A warehouse.** A small company's worth of fake-but-messy data, cleaned and modeled
   with dbt into tables that mean something.
2. **A semantic catalog.** A written-down description of what every table and column
   actually means, in words a person would use.
3. **A language model on top**, which reads the catalog, writes SQL, runs it behind a
   safety gate, and explains the result.

The argument the project exists to make is about the order of those layers.

A natural-language question answered over a dbt-modeled warehouse is only as good as the
layer underneath it. The model is not the hard part: given a clean star schema, a column
called `churn_risk_score` whose definition is written down, and a catalog that says which
of nine tables to look at, a small local model writes usable SQL. Given a pile of raw
tables and no semantics, no model recovers.

This project is built to show that argument rather than assert it. The warehouse, the
semantic catalog and the eval harness are the substance; the language model is the thin
part on top. It reports its own accuracy honestly, including where that accuracy is not
good enough.

## The demo question

> Which enterprise customers are at high churn risk and what should I do about them?

This is a *hybrid* question: the **which** comes from the warehouse, the **what should I
do** comes from the policy documents, and neither half answers it alone. The router sends
it to both engines at the same time and the synthesizer fuses them into one answer, with
the SQL, the retrieved tables, the cited chunks and the per-step timings all visible
underneath in the Streamlit UI (`make app`).

Below is one real run of exactly that question, drawn from its own trace: 11 enterprise
accounts in the high-risk band, one attempt, one citation, 345 seconds end to end on a
local `llama3`.

![Timeline of one real hybrid answer, from its trace](docs/img/answer_flow.png)

Two things are worth reading off that chart.

**Concurrency is real rather than claimed.** The document engine finishes inside the
warehouse engine's wait: 216 seconds of wall clock against 405 seconds of work.

**The bars too thin to draw are the interesting ones.** Table retrieval takes 1.6s, guard
validation 0.06s, and the warehouse query itself 0.02s. **Inference is the entire cost of
this system; the database is free.** That is the argument for pushing work down into the
warehouse and the catalog, where it is fast and testable, rather than up into the prompt.

`docs/answer_flow.json` holds the captured trace. `make diagrams` redraws from it, and
`python scripts/generate_diagrams.py --capture` answers the question again for real.

## Architecture

![System architecture](docs/img/architecture.png)

Two claims the diagram makes, both enforced in code rather than by convention:

- A question reaches the warehouse only through the semantic catalog and the guard.
  `execute_sql` accepts a `ValidatedSQL` and nothing else, and the connection it opens is
  `read_only=True` regardless.
- Every surface (CLI, Streamlit, eval runner) calls `engine/agent.py: ask()` and nothing
  else, so routing, repair, fusion and failure handling exist once.

`docs/architecture.md` has the mermaid source and the reasoning behind the boundaries.

## The data layer

![dbt lineage](docs/img/dbt_lineage.png)

17 dbt models and 210 data tests over DuckDB: 8 sources to 8 staging models to 9 marts,
in a [star schema](#glossary) of four dimensions, four facts and one wide consumption
mart.

The generated source data carries deliberate defects — duplicate primary keys,
`dd/mm/yyyy` dates mixed with ISO, non-positive invoice amounts, orphan foreign keys —
because a pipeline that has never met bad data proves nothing.

Two modeling decisions carry most of the weight.

**`dim_customer` is [SCD-2](#glossary) on `plan_tier`.** Instead of overwriting a
customer's plan when it changes, the table keeps one row per plan period: 895 rows over
800 customers, with contiguous validity windows and exactly one current row each.

That choice is made because the interesting question — did revenue move because customers
upgraded, or because we signed more of them — is unanswerable against a dimension that
overwrites. It has two consequences worth knowing before you read the models:

- `customer_id` is no longer unique, so the uniqueness test goes on the surrogate key.
- `fct_invoice` joins point-in-time, on `invoice_date between valid_from and valid_to`,
  rather than on `customer_id`. Getting that join wrong fans out rows silently, which is
  why there is a test asserting 14,000 invoices in and 14,000 out.

**`fct_usage_daily` is [incremental](#glossary).** 143,123 rows at a
[grain](#glossary) of one row per customer per day, materialized with a `merge` strategy
and a three-day lookback rather than a strict `>` watermark.

- *Merge*, because it is the idempotent write for an incremental tick: keyed
  update-or-insert, and the target is never briefly missing rows the way delete+insert
  leaves it.
- *A lookback*, because late-arriving usage events are the normal case, and a strict
  watermark drops them permanently.

A rerun reprocesses 1,041 rows and the count holds at 143,123.

Every window in `mart_customer_health` is anchored to `as_of_date = max(usage_date)` in
the warehouse, never `current_date`, so the demo does not quietly decay into a system that
returns zero rows six months from now.

## The semantic layer

`catalog/semantic.yml` is the contract between natural language and SQL. It is the file
that tells the model what a column *means*, which is exactly what a database schema does
not record. Nine tables, each column carrying a type, a description, synonyms and a PII
flag:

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
the warehouse itself. That is the mechanism that keeps prompts small as the warehouse
grows: the model is shown the three tables a question needs, not the schema of all nine,
and the same approach still works at two hundred.

The catalog is also the guard's table allowlist and the source of the PII flags, so it
earns its keep three times over.

The descriptions are kept in sync with `warehouse/models/marts/schema.yml` by hand today,
and T30 verifies they agree. That is a weak spot, and it is named again
[below](#what-i-would-do-differently-at-scale).

## The AI layer

What happens between your question and the answer, in order:

1. **Route.** One call at temperature 0 over an inventory of the nine catalog tables and
   nine corpus documents. Four outcomes: `sql`, `docs`, `hybrid`, `clarify`. A vague
   question is asked about rather than guessed at, and the fallback path never clarifies
   twice.
2. **Retrieve tables.** Vector search over `catalog_index`, with a keyword rescue for
   named columns and a join-partner floor derived from the score distribution rather than
   fixed — unrelated tables score 0.44–0.55 and the right one scores 0.66–0.73, so any
   constant threshold is meaningless across questions.
3. **Generate.** The retrieved tables render to `CREATE TABLE` blocks with descriptions,
   metrics and caveats; the model returns `{"reasoning": ..., "sql": ...}`.
4. **Validate.** `engine/guards.py` checks the query on the parsed [AST](#glossary). See
   [Safety](#safety).
5. **Execute and repair.** Up to three attempts, with the guard's or the database's error
   fed back verbatim. A binder error names the column it could not resolve, and a
   paraphrase of it throws away the only part that identifies the mistake.
6. **Retrieve and answer from documents.** Hybrid scoring, 0.7 vector and 0.3 keyword over
   the heading path, capped at two chunks per document so one verbose file cannot take
   every slot. Citations resolve back to real chunks; a fabricated one is dropped and
   logged.
7. **Synthesize.** Fuses both halves. Three properties are enforced in code, not asked for
   in the prompt: entity names, citations, and every figure traceable to a result cell or
   an excerpt.

## Safety

Full threat model in `docs/security.md`. The design rule is that every control is enforced
in code, never in a prompt — a system prompt is a request, `validate_sql` is a gate.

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

Validation runs on the parsed tree, not on the text. String matching is defeated by
comments, casing and string literals — `select 1 /* drop */`, `SeLeCt ... rEaD_csv(...)`,
`select 'drop table x'` — and any guard built on it is decorative.

## Results

30 golden questions in `evals/golden.yml`, scored by the Spider
[execution-accuracy](#glossary) metric: the generated query is correct when its result set
matches the reference query's, compared as sorted tuples. Full scoreboard in
`evals/scoreboard.md`.

| Metric | Value | Measured over |
|---|---|---|
| **Execution accuracy** | **23.8%** | 21 questions with a reference query |
| Route accuracy | 90.0% | 30 questions |
| Table retrieval recall | 97.7% | questions with expected tables |
| Citation precision | 91.7% | emitted citations |
| Repair rate | 62.5% | questions that generated SQL |
| Fully passing questions | 33.3% | every declared check clean |

**That accuracy is not good enough for unsupervised use, and the number is the point of
reporting it.** Two things are worth saying plainly about it.

**One headline number from an LLM system is a sample, not a measurement.** The identical
golden set has been run three times against the same local `llama3` and scored 28.6%,
23.8% and 23.8%. That spread is itself a result.

**The failures are diagnosed by cause rather than bucketed.** Retrieval recall is 97.7%
and route accuracy 90.0%, so the system is finding the right tables and taking the right
path. It is the SQL generation that misses, most often by selecting a key column where a
name was wanted, or by inventing a filter. Those are catalog and prompt problems, not
architecture problems, which is a much better place to be failing.

## What I would do differently at scale

**DuckDB is single-node and that is a deliberate scope decision, not a recommendation.** A
real deployment targets the warehouse the company already has — Snowflake, BigQuery,
Databricks. What ports across is the semantic catalog and the guard; what does not is every
assumption about a local file and a process-level lock. The AST guard would need a dialect
per target and, more importantly, would stop being the primary control: warehouse-native
row-level security and a service account with `SELECT` on one schema are stronger than
anything enforced in the application, and the application guard becomes defence in depth
rather than the wall.

**The semantic catalog is hand-authored, and that does not survive contact with 200
tables.** The realistic version generates a draft from dbt metadata — descriptions, tests,
column types, and the `meta` tags already in `schema.yml` — and puts a human on review
rather than authorship. It also needs a CI check that fails the build when a model changes
without its catalog entry changing, because the failure mode here is silent: a renamed
column leaves the catalog describing a table that no longer exists, retrieval still returns
it confidently, and the binder error surfaces three steps later looking like a model
problem. Today that sync is enforced by one task's verification script and my own
discipline, which is not a control.

**Execution accuracy in the twenties means analyst-in-the-loop, always.** The deployment
pattern this supports is one where the SQL is visible next to every answer, the analyst
reads it before trusting the number, and corrections are cheap. It does not support a Slack
bot that answers revenue questions for executives, and building that on these numbers would
be the actual mistake. The gap is closable — a larger model, few-shot examples drawn from a
query log, and a catalog with richer join semantics would each move it — but it should be
closed and re-measured before the interaction pattern changes.

**Retrieval over table descriptions degrades when tables are semantically similar.** With
nine tables the vector scores separate cleanly. With two hundred, `fct_order`,
`fct_order_line` and `fct_order_shipment` will not, and a flat top-k over descriptions will
pick confidently among near-identical documents. The fix is hierarchical — route to a
subject area first, then to tables within it — combined with a usage prior from the query
log, because the table that answered this question last month is a far stronger signal than
cosine similarity to its description.

**There is no feedback loop and no semantic cache.** Two phrasings of the same question pay
full inference twice, and a user correcting a wrong answer teaches the system nothing. Both
are ordinary to build and both were out of scope here; the second matters more, because
catalog quality is the binding constraint and user corrections are the cheapest source of
catalog improvements that exists.

## Run it yourself

**You need:** Python 3.11+, and [Ollama](https://ollama.com) running locally. Nothing else
— no API key, no database server, no Docker.

**Step 1 — pull the two models.** One writes SQL and prose, the other turns text into
vectors for search. They are a few GB, so this is the slow step.

```bash
ollama pull qwen2.5-coder:7b-instruct-q6_K && ollama pull nomic-embed-text
```

**Step 2 — create your config.** The defaults point at Ollama, so there is nothing to edit
unless you want to change providers.

```bash
cp .env.example .env
```

**Step 3 — build the warehouse and the indexes, then open the UI.**

```bash
make install    # dependencies into .venv
make all        # seed -> ingest -> dbt build -> build both vector indexes
make app        # Streamlit UI on localhost:8501
```

`make all` generates the raw CSVs, loads them into DuckDB, runs dbt with its 210 tests, and
builds the two vector indexes. It is the one command that has to succeed before anything
else works.

**Or skip the UI and use the terminal:**

```bash
make ask Q="Which enterprise customers are at high churn risk?"
make eval       # 30 golden questions -> evals/scoreboard.md
make check      # ruff + 415 tests
```

**When an answer looks wrong, ask again with `--explain`:**

```bash
make ask Q="Which enterprise customers are at high churn risk?" ASK_FLAGS=--explain
```

That prints the rendered prompt, the SQL, the retrieved tables with their scores, and the
per-step timings, which is the fastest way to see why a particular answer came out the way
it did.

**A note on speed and on the numbers above.** A local model is slow — a single hybrid
question can take minutes, and that is inference time, not database time. Every figure in
[Results](#results) was measured on `llama3` with the same `nomic-embed-text`, before the
default chat model moved to `qwen2.5-coder`; the scoreboard has not been re-run since, so
read those figures as belonging to the older pair. To run on OpenAI instead, or to add
Anthropic, read `docs/providers.md` first — it is env-only for OpenAI, but changing the
embedding model requires rebuilding both vector indexes, and the accuracy figures do not
carry across providers.

## Where things live

| Path | What is in it |
|---|---|
| `warehouse/` | The dbt project: sources, staging models, marts, and the 210 data tests |
| `catalog/semantic.yml` | The semantic catalog — what every table and column means |
| `engine/` | The application: `agent.py` (entrypoint), `router.py`, `nl2sql.py`, `rag.py`, `guards.py`, `synthesize.py`, `llm.py` |
| `evals/` | The golden question set, the eval runner, and the scoreboard it writes |
| `docs/` | Architecture, security model, provider guide, and the document corpus the RAG side reads |
| `scripts/` | The CLI (`ask.py`), the seeder, the ingester, and the diagram generators |
| `app/` | The Streamlit UI |
| `tests/` | 415 hermetic unit tests; none of them call a model |

## Glossary

Terms used above, in the order a newcomer is likely to hit them.

**Star schema** — a warehouse layout where measurements (*facts*, like invoices) sit in the
middle and the things you slice them by (*dimensions*, like customers or dates) hang off the
edges. Named for the shape it draws.

**Grain** — what exactly one row of a table represents. "One row per customer per day" is a
grain. Getting it wrong is how totals silently double.

**Fact / dimension** — `fct_*` tables hold events and measurements; `dim_*` tables hold the
descriptive entities you group and filter by.

**SCD-2** (slowly changing dimension, type 2) — instead of overwriting a value when it
changes, you close the old row and open a new one with a validity window. It lets you ask
what a customer's plan was *at the time* of an invoice, rather than only what it is now.

**Surrogate key** — an artificial unique key for a row, needed here because SCD-2 means a
real-world id like `customer_id` appears on several rows.

**Incremental model** — a dbt model that processes only new or changed rows on each run
instead of rebuilding the whole table.

**Idempotent** — running it twice produces the same result as running it once. The property
that makes a rerun safe.

**Watermark / lookback** — a watermark is the high-water timestamp a run starts from. A
lookback deliberately reaches back past it, so events that arrived late are not skipped
forever.

**NL2SQL** — turning a natural-language question into a SQL query.

**RAG** (retrieval-augmented generation) — retrieve the few documents relevant to a
question, then ask the model to answer using only those, with citations.

**Embedding / vector search** — text converted to a list of numbers, so "closeness in
meaning" becomes distance you can sort by. Cosine similarity is the usual measure.

**Chunk** — one retrievable slice of a document. Answers cite chunks, not whole files.

**AST** (abstract syntax tree) — the parsed structure of a SQL query, as opposed to its
raw text. Checking the tree is what makes the guard resistant to tricks that defeat
string matching.

**Execution accuracy** — the eval metric: a generated query counts as correct when running
it returns the same rows as the reference query, regardless of how the SQL is written.

**Temperature 0** — the model's least random setting. Used for routing and SQL so the same
question gives the same query twice.
