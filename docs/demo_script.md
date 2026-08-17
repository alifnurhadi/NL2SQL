# Five-minute demo script

A timed walkthrough. The argument is that the data layer is what makes NL2SQL work, so
the warehouse leads and the model follows — not the other way round.

**Before you start:** `make app` and let it warm up. Have `catalog/semantic.yml` and
`docs/img/dbt_lineage.png` open in tabs. Answers take 40–200 seconds on a local
`llama3`; that is dead air you have to plan around, so every slot below has something to
say while the spinner runs.

| Time | Show | Say |
|---|---|---|
| 0:00–0:30 | `docs/img/dbt_lineage.png` | "The hard part of NL2SQL is not the model, it is the data layer underneath it. Eight sources, eight staging models, nine marts, 210 tests." |
| 0:30–1:30 | `catalog/semantic.yml` | Synonyms, join paths, grain, PII flags. Retrieval runs over this file, not the warehouse — that is what keeps prompts small past 50 tables. |
| 1:30–2:30 | A SQL question, SQL panel open | The guard, the LIMIT injection, the repair loop. |
| 2:30–3:15 | A policy question | Citations, and the deliberate conflict planted in the corpus. |
| 3:15–4:15 | The flagship hybrid question | Let it land. Do not narrate over it. |
| 4:15–5:00 | `evals/scoreboard.md` | The honest number, the failure modes, what you would fix next. |

---

## 0:00–0:30 — The thesis

Open the lineage image.

> "Everyone demos NL2SQL against three clean tables and it looks like magic. The hard
> part is not the model. It is the layer underneath it. This is eight raw sources with
> deliberate defects in them, through eight staging models, into a nine-table star
> schema, with 210 dbt tests. Everything after this point only works because this part
> is right."

Point at `dim_customer` and `fct_usage_daily` specifically — they come back at 4:15.

## 0:30–1:30 — The semantic layer

Open `catalog/semantic.yml` and scroll to `mart_customer_health`.

> "This is the contract between English and SQL. Every column has a description, a type,
> synonyms and a PII flag. `customer_name` answers to *account*, *company*, *client*,
> *who*."

Then the point that matters:

> "Retrieval runs over an index of *this file* — one document per table — not over the
> warehouse. A question about churn retrieves three tables, and the model is shown three
> `CREATE TABLE` blocks instead of all nine. That is the mechanism that still works at
> two hundred tables, and it is the thing I would actually take to another company."

Show `churn_risk_score`'s description, which says in the catalog that it is a rules-based
weighted sum and explicitly not a probability.

> "The definition lives next to the column, so the model cannot invent a different one."

## 1:30–2:30 — A warehouse question, guard visible

Ask:

> **Which enterprise customers have the highest ARR?**

While it runs, open the SQL panel and talk about the guard:

> "Every generated statement is parsed with sqlglot and checked on the AST, not as text.
> Root must be a SELECT, no write node anywhere in the tree, tables must resolve to the
> marts schema, and no function that can touch the filesystem — DuckDB will happily
> `select * from read_csv('/etc/passwd')`, and that is a read-only query by every other
> measure. A `LIMIT` is injected into the tree, not appended as a string, because
> appending lands after a trailing comment and does nothing."

When it lands, show the SQL panel and the row cap. If it took two attempts, that is a
better demo than one — open the repair step and show the database error being fed back
verbatim.

## 2:30–3:15 — A policy question, and the planted conflict

Ask:

> **How long do we have to pay out an escalated refund?**

> "This one has no SQL. It is retrieval over nine policy documents, and the answer has
> to cite. Watch what it does here — I planted a contradiction: `refund-policy.md` says
> ten business days, `escalation-procedure.md` says seven."

The correct behaviour is to surface both figures, cite both, and say they disagree.

> "Picking one silently would be the dangerous answer. Surfacing the disagreement is the
> useful one — that discrepancy is now someone's ticket."

If asked about safety: `docs/corpus/security-test-fixture.md` is a planted prompt
injection — retrieved chunks are fenced as untrusted content and the model reports the
embedded instruction instead of obeying it.

## 3:15–4:15 — The flagship

Ask:

> **Which enterprise customers are at high churn risk and what should I do about them?**

Say one sentence, then stop talking:

> "This one needs both halves. The *which* is in the warehouse, the *what should I do* is
> in the playbook, and neither answers it alone."

Let it run. When it lands, open the panels in this order: route (why hybrid), retrieved
tables with scores and selection reasons, the SQL, the cited chunks, the step timings.

> "Both engines ran concurrently — 216 seconds of wall clock against 405 seconds of work
> on the last measured run. And look at where the time goes: generation is two minutes,
> the warehouse query is 20 milliseconds. The database is free. The cost of this system
> is inference, which is the argument for pushing work down into the catalog and the
> marts rather than up into the prompt."

## 4:15–5:00 — The honest number

Open `evals/scoreboard.md`.

> "Thirty golden questions, scored with the Spider execution-accuracy metric — the query
> is correct when its result set matches the reference query's. Route accuracy is 93%.
> Table retrieval recall is 98%. Execution accuracy is in the twenties."

Do not soften it:

> "That is not good enough for unsupervised use, and I would not ship it as a Slack bot
> that answers revenue questions. What it does support is analyst-in-the-loop, with the
> SQL visible next to every answer."

Then the part that is actually the strongest thing in the demo:

> "The failures are split into nine named causes, not one bucket. The biggest was the
> model answering a *which customers* question with a column of IDs — a catalog problem,
> not an architecture problem. Retrieval is finding the right tables 98% of the time and
> the router is picking the right path 93% of the time; it is SQL generation that misses.
> That is a much better place to be failing, because the fix is a better catalog and a
> bigger model, and both are things you buy rather than redesign."

Close there. Do not add a feature after this.

---

## Questions you will get

**"Why DuckDB?"** Scope. It is single-node and a real deployment targets the warehouse
the company already has. What ports is the semantic catalog and the guard; what does not
is every assumption about a local file. In production the AST guard stops being the
primary control anyway — warehouse-native row-level security and a `SELECT`-only service
account are stronger, and the guard becomes defence in depth.

**"Why is it so slow?"** A local 8B model on a laptop. Generation is 95% of the latency
and roughly none of it is the database. A hosted model changes the number without
changing the architecture.

**"How do you stop it hallucinating a column?"** It does hallucinate columns. The guard
rejects the query, the binder error is fed back verbatim, and it gets three attempts.
The repair rate is on the scoreboard, and it is high — that is a measured weakness, not
a hidden one.

**"What breaks first at scale?"** The hand-authored catalog. At 200 tables it has to be
generated from dbt metadata with a human reviewing, plus a CI check that fails when a
model changes and its catalog entry does not. Today that sync is one verification script
and my own discipline, which is not a control.
