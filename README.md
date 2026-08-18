# InsightLayer

Ask a question in plain English. Get an answer from a real data warehouse, with the SQL it
ran, the documents it cited and the time each step took shown right next to it.

Everything runs on one machine against a local model. No API key, no cloud account, no
Docker.

This page is the tour. It covers what the project is, how the pieces fit together, and how
to run it. The deep material — the modeling decisions, the threat model, the honest
limitations — lives in [`docs/`](#where-to-read-more), linked from each section.

## Contents

- [What it is](#what-it-is)
- [The demo question](#the-demo-question)
- [The big picture](#the-big-picture)
- [Run it yourself](#run-it-yourself)
- [How well does it work](#how-well-does-it-work)
- [Where to read more](#where-to-read-more)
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

So the warehouse, the semantic catalog and the eval harness are the substance here. The
language model is the thin part on top.

## The demo question

> Which enterprise customers are at high churn risk and what should I do about them?

This is a *hybrid* question: the **which** comes from the warehouse, the **what should I
do** comes from the policy documents, and neither half answers it alone. The router sends
it to both engines at the same time and the synthesizer fuses them into one answer, with
the SQL, the retrieved tables, the cited chunks and the per-step timings all visible
underneath in the Streamlit UI (`make app`).

Below is one real run of exactly that question, drawn from its own trace: 11 enterprise
accounts in the high-risk band, one attempt, one citation, 345 seconds end to end on a
local model.

![Timeline of one real hybrid answer, from its trace](docs/img/answer_flow.png)

Two things are worth reading off that chart.

**Concurrency is real rather than claimed.** The document engine finishes inside the
warehouse engine's wait: 216 seconds of wall clock against 405 seconds of work.

**The bars too thin to draw are the interesting ones.** Table retrieval takes 1.6s, guard
validation 0.06s, and the warehouse query itself 0.02s. **Inference is the entire cost of
this system; the database is free.** That is the argument for pushing work down into the
warehouse and the catalog, where it is fast and testable, rather than up into the prompt.

## The big picture

![System architecture](docs/img/architecture.png)

**What a question actually does, in order:**

1. **Route** — decide whether this is a warehouse question, a document question, both, or
   too vague to answer without asking back.
2. **Retrieve tables** — vector search over the semantic catalog picks the handful of
   tables the question needs, not all nine.
3. **Generate** — those tables render into the prompt as `CREATE TABLE` blocks with their
   descriptions, and the model returns SQL.
4. **Validate** — the guard parses the SQL and rejects anything that is not a plain read.
5. **Execute and repair** — up to three attempts, feeding the database's own error back
   verbatim when one fails.
6. **Retrieve and answer from documents** — for the document half, retrieve the relevant
   chunks and answer only from them, with citations that must resolve to real chunks.
7. **Synthesize** — fuse both halves into one answer.

**Two structural rules, both enforced in code rather than by convention:**

- A question reaches the warehouse only through the semantic catalog and the guard.
  `execute_sql` accepts a validated query object and nothing else, and the connection it
  opens is read-only regardless.
- Every surface — CLI, Streamlit, eval runner — calls `engine/agent.py: ask()` and nothing
  else, so routing, repair, fusion and failure handling exist in exactly one place.

**Where things live:**

| Path | What is in it |
|---|---|
| `warehouse/` | The dbt project: sources, staging models, marts, and 210 data tests |
| `catalog/semantic.yml` | The semantic catalog — what every table and column means |
| `engine/` | The application: `agent.py` (entrypoint), `router.py`, `nl2sql.py`, `rag.py`, `guards.py`, `synthesize.py`, `llm.py` |
| `evals/` | The golden question set, the eval runner, and the scoreboard it writes |
| `docs/` | Architecture, data model, security, provider guide, and the corpus the document engine reads |
| `scripts/` | The CLI (`ask.py`), the seeder, the ingester, the diagram generators |
| `app/` | The Streamlit UI |
| `tests/` | 415 hermetic unit tests; none of them call a model |

## Run it yourself

**You need:** Python 3.11+, and [Ollama](https://ollama.com) running locally.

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
make eval       # the golden set -> evals/scoreboard.md
make check      # ruff + 415 tests
```

**When an answer looks wrong, ask again with `--explain`:**

```bash
make ask Q="Which enterprise customers are at high churn risk?" ASK_FLAGS=--explain
```

That prints the rendered prompt, the SQL, the retrieved tables with their scores, and the
per-step timings, which is the fastest way to see why a particular answer came out the way
it did.

**A note on speed.** A local model is slow. A single hybrid question can take minutes, and
that is inference time, not database time. To run on OpenAI instead, or to add Anthropic,
read [`docs/providers.md`](docs/providers.md) first — it is env-only for OpenAI, but
changing the embedding model requires rebuilding both vector indexes, and accuracy figures
do not carry across providers.

## How well does it work

Questions are scored by execution accuracy: the generated query counts as correct when
running it returns the same rows as a hand-written reference query, however the SQL is
phrased. The current scoreboard is [`evals/scoreboard.md`](evals/scoreboard.md).

| Metric | Value | Measured over |
|---|---|---|
| **Execution accuracy** | **42.9%** | 7 questions with a reference query |
| Route accuracy | 100.0% | 10 questions |
| Table retrieval recall | 100.0% | questions with expected tables |
| Citation precision | 100.0% | 3 emitted citations |
| Fully passing questions | 60.0% | every declared check clean |

**Read that as a sample, not a score.** It is a 10-question subset of the 30-question
golden set, run once on `qwen2.5-coder`, so a single question moves execution accuracy by
14 points. The full 30-question set on the previous default model scored 23.8%, and the
identical set run three times scored 28.6%, 23.8% and 23.8% — that spread is itself a
result, and it is why one headline number from an LLM system should never be read as a
measurement.

**It is not good enough for unsupervised use, and saying so is the point.** What the
numbers do show is *where* it fails: routing and table retrieval are clean, so the system
finds the right tables and takes the right path. The misses are in SQL generation, and
they are small — grouping by a neighbouring column, adding a filter the reference does not
have, selecting two columns where three were wanted. Those are catalog and prompt problems
rather than architecture problems, which is a much better place to be failing.

The scoreboard prints the generated query next to the reference for every failure, so you
can check that claim rather than take it. What the numbers cannot tell you is in
[`docs/at-scale.md`](docs/at-scale.md).

## Where to read more

| Document | What it covers |
|---|---|
| [`docs/data-model.md`](docs/data-model.md) | The warehouse and the catalog: the SCD-2 dimension, the incremental fact table, and what the semantic layer buys |
| [`docs/architecture.md`](docs/architecture.md) | The system diagram in mermaid source, and the reasoning behind each boundary |
| [`docs/security.md`](docs/security.md) | The full threat model: every attack considered, the control that stops it, and what each control does not cover |
| [`docs/at-scale.md`](docs/at-scale.md) | What would have to change to run this against a real company's warehouse |
| [`docs/providers.md`](docs/providers.md) | Switching between Ollama, OpenAI and Anthropic |
| [`evals/scoreboard.md`](evals/scoreboard.md) | The current run in full, including the SQL behind every failure |

On safety specifically, the short version is that **every control is enforced in code,
never in a prompt** — a system prompt is a request, the guard is a gate. Validation runs on
the parsed query tree rather than its text, because string matching is defeated by
comments, casing and string literals, and any guard built on it is decorative.

## Glossary

Terms used above, in the order a newcomer is likely to hit them.

**Star schema** — a warehouse layout where measurements (*facts*, like invoices) sit in the
middle and the things you slice them by (*dimensions*, like customers or dates) hang off
the edges. Named for the shape it draws.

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

**NL2SQL** — turning a natural-language question into a SQL query.

**RAG** (retrieval-augmented generation) — retrieve the few documents relevant to a
question, then ask the model to answer using only those, with citations.

**Embedding / vector search** — text converted to a list of numbers, so "closeness in
meaning" becomes distance you can sort by.

**Chunk** — one retrievable slice of a document. Answers cite chunks, not whole files.

**AST** (abstract syntax tree) — the parsed structure of a SQL query, as opposed to its raw
text. Checking the tree is what makes the guard resistant to tricks that defeat string
matching.

**Execution accuracy** — the eval metric: a generated query counts as correct when running
it returns the same rows as the reference query, regardless of how the SQL is written.

**Temperature 0** — the model's least random setting. Used for routing and SQL so the same
question gives the same query twice.
