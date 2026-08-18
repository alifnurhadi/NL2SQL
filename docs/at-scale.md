# What I would do differently at scale

InsightLayer is a single-machine demonstration. This document says what would have to
change to run it against a real company's warehouse, and which parts of the design would
not survive the move.

## DuckDB is single-node, and that is a scope decision, not a recommendation

A real deployment targets the warehouse the company already has — Snowflake, BigQuery,
Databricks. What ports across is the semantic catalog and the guard; what does not is
every assumption about a local file and a process-level lock.

The AST guard would need a dialect per target and, more importantly, would stop being the
primary control: warehouse-native row-level security and a service account with `SELECT`
on one schema are stronger than anything enforced in the application. The application
guard becomes defence in depth rather than the wall.

## The semantic catalog is hand-authored, and that does not survive 200 tables

The realistic version generates a draft from dbt metadata — descriptions, tests, column
types, and the `meta` tags already in `schema.yml` — and puts a human on review rather
than authorship.

It also needs a CI check that fails the build when a model changes without its catalog
entry changing, because the failure mode here is silent: a renamed column leaves the
catalog describing a table that no longer exists, retrieval still returns it confidently,
and the binder error surfaces three steps later looking like a model problem. Today that
sync is enforced by one task's verification script and my own discipline, which is not a
control.

## Execution accuracy in this range means analyst-in-the-loop, always

The deployment pattern this supports is one where the SQL is visible next to every answer,
the analyst reads it before trusting the number, and corrections are cheap.

It does not support a Slack bot that answers revenue questions for executives, and
building that on these numbers would be the actual mistake. The gap is closable — a larger
model, few-shot examples drawn from a query log, and a catalog with richer join semantics
would each move it — but it should be closed and re-measured before the interaction
pattern changes.

## Retrieval over table descriptions degrades when tables are semantically similar

With nine tables the vector scores separate cleanly. With two hundred, `fct_order`,
`fct_order_line` and `fct_order_shipment` will not, and a flat top-k over descriptions
will pick confidently among near-identical documents.

The fix is hierarchical — route to a subject area first, then to tables within it —
combined with a usage prior from the query log, because the table that answered this
question last month is a far stronger signal than cosine similarity to its description.

## There is no feedback loop and no semantic cache

Two phrasings of the same question pay full inference twice, and a user correcting a wrong
answer teaches the system nothing.

Both are ordinary to build and both were out of scope here. The second matters more,
because catalog quality is the binding constraint and user corrections are the cheapest
source of catalog improvements that exists.
