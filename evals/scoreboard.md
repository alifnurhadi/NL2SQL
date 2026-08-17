# InsightLayer eval scoreboard

Generated 2026-08-16T23:45:46+00:00 from `evals/golden.yml`.

- 30 question(s) x 1 run(s) = 30 answered, 4 at a time
- Provider `ollama`, chat model `llama3`, embedding model `nomic-embed-text`
- Wall clock 2410.8s

## 1. Headline

| Metric | Value | Measured over |
|---|---|---|
| **Execution accuracy** | **28.6%** | 21 runs with a reference query |
| Route accuracy | 93.3% | 30 runs |
| Citation precision | 100.0% | 12 emitted citations |
| p50 latency | 300,392 ms | 30 runs |
| Table retrieval recall | 97.7% | runs with expected_tables |
| Answer keyword coverage | 73.1% | runs with expected_contains |
| Repair rate | 30.4% | 23 runs that generated SQL |
| Fully passing questions | 40.0% | every declared check clean |
| p95 latency | 570,762 ms | 30 runs |

Execution accuracy is the Spider benchmark metric: the generated query counts as correct when its result set matches the reference query's, compared as sorted tuples with numeric tolerance 0.01. Column names and column order are ignored.

Result-set outcomes: 6 exact, 0 subset, 12 wrong, 3 error (`subset` returned every expected row plus extras, so it is a failure).

## 2. By category

| Category | Q | Pass | Route | Exec acc | Table recall | Cite prec | p50 ms |
|---|---|---|---|---|---|---|---|
| clarify | 2 | 50.0% | 50.0% | n/a | n/a | n/a | 121,679 |
| docs | 6 | 83.3% | 100.0% | n/a | n/a | 100.0% | 71,913 |
| hybrid | 4 | 0.0% | 100.0% | 0.0% | 100.0% | 100.0% | 485,513 |
| sql_join | 6 | 33.3% | 83.3% | 33.3% | 91.7% | n/a | 430,039 |
| sql_simple | 8 | 37.5% | 100.0% | 42.9% | 100.0% | n/a | 300,392 |
| sql_temporal | 4 | 25.0% | 100.0% | 25.0% | 100.0% | n/a | 241,027 |

## 3. Latency and cost

| Stage | Calls | p50 ms | p95 ms |
|---|---|---|---|
| route | 30 | 42,968 | 147,687 |
| retrieve_tables | 23 | 129 | 620 |
| generate_sql | 23 | 146,102 | 444,728 |
| validate_sql | 23 | 16 | 83 |
| execute_sql | 20 | 5 | 20 |
| repair | 7 | 0 | 0 |
| explain | 20 | 87,009 | 200,699 |
| retrieve_chunks | 11 | 114 | 665 |
| answer_docs | 11 | 82,101 | 265,255 |
| synthesize | 5 | 120,697 | 281,360 |
| clarify | 1 | 0 | 0 |

- 138 provider call(s), ~275,258 input and ~8,542 output tokens (estimated at 4 chars per token; neither provider returns a token count through this path)
- ~9,460 tokens per question run
- 9 embedding(s) served from the on-disk cache, unbilled
- Provider `ollama` runs locally, so there is no marginal USD cost to report. The token estimate above is what a hosted provider would bill.

## 4. Failures

| ID | Category | Route | Result | Diagnosis |
|---|---|---|---|---|
| Q01 | sql_simple | sql (want sql) | wrong | Grouped or filtered on a different column: it returned high, low, medium where the answer is about enterprise, growth, starter. |
| Q03 | sql_simple | sql (want sql) | wrong | Selected the key column, not the name: it returned c00043 where the answer reads ewing-mendoza. |
| Q05 | sql_simple | sql (want sql) | wrong | Right shape (5 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values. |
| Q07 | sql_simple | sql (want sql) | wrong | Right shape (1 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values. |
| Q08 | sql_simple | sql (want sql) | - | The answer never says 'does not', 'channel'. |
| Q09 | sql_join | hybrid (want sql) | wrong | Routed to hybrid but this is a sql question, so the engine that could answer it never ran. |
| Q10 | sql_join | sql (want sql) | wrong | Selected the key column, not the name: it returned r001 where the answer reads abigail shaffer. |
| Q13 | sql_join | sql (want sql) | error | No executable query after 3 attempt(s): Your SQL failed to execute: Binder Error: Referenced table "mi" not found! Candidate tables: "fi", "mh" LINE 12: mi.industry ^ |
| Q14 | sql_join | sql (want sql) | error | No executable query after 3 attempt(s): Your SQL failed to execute: Binder Error: Table "d" does not have a column named "account_manager_id" Candidate bindings: : "rep_id" LINE 6: ON d.account_manag... |
| Q16 | sql_temporal | sql (want sql) | wrong | Returned 1 row(s) against 2: the grouping column was dropped, so the answer aggregates the whole table - or the groups were pivoted into columns of one row, which reads correctly and compares wrong. |
| Q17 | sql_temporal | sql (want sql) | wrong | The same periods in a different format: 2026-01 against 2026-01-01T00:00:00. The rows line up and the comparison still counts it wrong, because it compares values, not intentions. |
| Q18 | sql_temporal | sql (want sql) | wrong | Returned nothing where the answer is 22 rows: the filter matched no row at all, which is a different mistake from filtering too tightly. |
| Q24 | docs | docs (want docs) | - | The answer never says '4 business hours'. |
| Q25 | hybrid | hybrid (want hybrid) | wrong | Right shape (11 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values. |
| Q26 | hybrid | hybrid (want hybrid) | error | No executable query after 3 attempt(s): Your SQL failed to execute: Binder Error: Referenced column "days_to_payment" not found in FROM clause! Candidate bindings: "last_payment_date", "days_overdue"... |
| Q27 | hybrid | hybrid (want hybrid) | wrong | Selected the key column, not the name: it returned c00001 where the answer reads ballard ltd. |
| Q28 | hybrid | hybrid (want hybrid) | wrong | Selected the key column, not the name: it returned c00005 where the answer reads arnold and sons. |
| Q30 | clarify | sql (want clarify) | - | Routed to sql but this is a clarify question, so the engine that could answer it never ran. |

### Failed queries

**Q01 (sql_simple)** - What is total ARR by plan tier?

*Grouped or filtered on a different column: it returned high, low, medium where the answer is about enterprise, growth, starter.*

Generated (3 rows, 1 attempt(s)):

```sql
SELECT
  churn_risk_band,
  SUM(arr) AS total_arr_by_plan_tier
FROM marts.mart_customer_health
GROUP BY
  churn_risk_band
LIMIT 500
```

Reference (3 rows):

```sql
select plan_tier, sum(arr) as total_arr
from marts.mart_customer_health
group by 1
order by 2 desc
```

**Q03 (sql_simple)** - Which 10 customers have the highest ARR?

*Selected the key column, not the name: it returned c00043 where the answer reads ewing-mendoza.*

Generated (10 rows, 1 attempt(s)):

```sql
SELECT
  customer_id,
  SUM(arr) AS total_arr
FROM marts.mart_customer_health
GROUP BY
  customer_id
ORDER BY
  total_arr DESC
LIMIT 10
```

Reference (10 rows):

```sql
select customer_name, arr
from marts.mart_customer_health
order by arr desc
limit 10
```

**Q05 (sql_simple)** - What is the average customer satisfaction score by region?

*Right shape (5 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values.*

Generated (5 rows, 2 attempt(s)):

```sql
SELECT
  AVG(satisfaction_score) AS avg_csat,
  dim_customer.region
FROM fct_support_ticket
JOIN dim_customer
  ON fct_support_ticket.customer_sk = dim_customer.customer_sk
GROUP BY
  dim_customer.region
LIMIT 500
```

Reference (5 rows):

```sql
select region, avg(avg_satisfaction_score) as mean_satisfaction
from marts.mart_customer_health
where avg_satisfaction_score is not null
group by 1
order by 2 desc
```

**Q07 (sql_simple)** - What is the total overdue amount across all customers?

*Right shape (1 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values.*

Generated (1 rows, 1 attempt(s)):

```sql
SELECT
  SUM(overdue_amount) AS total_overdue
FROM marts.mart_customer_health
WHERE
  churn_risk_band = 'high'
LIMIT 500
```

Reference (1 rows):

```sql
select sum(overdue_amount) as total_overdue
from marts.mart_customer_health
```

**Q08 (sql_simple)** - Which marketing channel brought in our highest-ARR customers?

*The answer never says 'does not', 'channel'.*

Generated (1 rows, 2 attempt(s)):

```sql
SELECT
  dsr.region,
  SUM(mch.arr) AS total_arr
FROM marts.mart_customer_health AS mch
JOIN marts.dim_sales_rep AS dsr
  ON mch.account_manager_id = dsr.rep_id
GROUP BY
  dsr.region
ORDER BY
  SUM(mch.arr) DESC
LIMIT 1
```

Reference: none - this question is not scored on a result set.

**Q09 (sql_join)** - Which sales reps manage the most at-risk ARR?

*Routed to hybrid but this is a sql question, so the engine that could answer it never ran.*

Generated (25 rows, 1 attempt(s)):

```sql
SELECT
  dr.rep_name,
  SUM(mh.arr) AS total_at_risk_arr
FROM marts.dim_sales_rep AS dr
JOIN marts.mart_customer_health AS mh
  ON dr.rep_id = mh.account_manager_id
WHERE
  mh.churn_risk_band = 'high'
GROUP BY
  dr.rep_name
ORDER BY
  total_at_risk_arr DESC
LIMIT 500
```

Reference (25 rows):

```sql
select
  r.rep_name,
  sum(h.arr) as at_risk_arr,
  count(*) as at_risk_customers
from marts.mart_customer_health as h
join marts.dim_sales_rep as r
  on h.account_manager_id = r.rep_id
where h.churn_risk_band = 'high'
group by 1
order by 2 desc
```

**Q10 (sql_join)** - For enterprise customers in EMEA, what is the total invoiced amount by sales rep?

*Selected the key column, not the name: it returned r001 where the answer reads abigail shaffer.*

Generated (15 rows, 1 attempt(s)):

```sql
SELECT
  d.rep_id,
  SUM(f.amount) AS total_invoiced
FROM marts.mart_customer_health AS c
JOIN marts.dim_sales_rep AS d
  ON c.account_manager_id = d.rep_id
JOIN marts.fct_invoice AS f
  ON c.customer_id = f.customer_id
WHERE
  c.plan_tier = 'enterprise' AND c.region = 'emea'
GROUP BY
  d.rep_id
LIMIT 500
```

Reference (15 rows):

```sql
select
  r.rep_name,
  sum(i.amount) as invoiced_amount
from marts.mart_customer_health as h
join marts.dim_sales_rep as r
  on h.account_manager_id = r.rep_id
join marts.fct_invoice as i
  on i.customer_sk = h.customer_sk
where h.plan_tier = 'enterprise'
  and h.region = 'emea'
group by 1
order by 2 desc
```

**Q13 (sql_join)** - What is the total paid invoice amount by customer industry?

*No executable query after 3 attempt(s): Your SQL failed to execute: Binder Error: Referenced table "mi" not found! Candidate tables: "fi", "mh" LINE 12: mi.industry ^*

Generated: no query was produced.

Reference (11 rows):

```sql
select
  c.industry,
  sum(i.amount) as paid_amount
from marts.fct_invoice as i
join marts.dim_customer as c
  on i.customer_sk = c.customer_sk
where i.status = 'paid'
group by 1
order by 2 desc
```

**Q14 (sql_join)** - How many customers does each sales rep manage, and what is their total ARR?

*No executable query after 3 attempt(s): Your SQL failed to execute: Binder Error: Table "d" does not have a column named "account_manager_id" Candidate bindings: : "rep_id" LINE 6: ON d.account_manag...*

Generated: no query was produced.

Reference (25 rows):

```sql
select
  r.rep_name,
  r.region,
  count(*) as customer_count,
  sum(h.arr) as total_arr
from marts.mart_customer_health as h
join marts.dim_sales_rep as r
  on h.account_manager_id = r.rep_id
group by 1, 2
order by 4 desc
```

**Q16 (sql_temporal)** - Compare total usage events in July 2026 against June 2026.

*Returned 1 row(s) against 2: the grouping column was dropped, so the answer aggregates the whole table - or the groups were pivoted into columns of one row, which reads correctly and compares wrong.*

Generated (1 rows, 1 attempt(s)):

```sql
SELECT
  SUM(event_count_total) AS july_usage,
  (
    SELECT
      SUM(event_count_total)
    FROM marts.fct_usage_daily
    WHERE
      EXTRACT(MONTH FROM usage_date) = 6 AND EXTRACT(YEAR FROM usage_date) = 2026
  ) AS june_usage
FROM marts.fct_usage_daily
WHERE
  EXTRACT(MONTH FROM usage_date) = 7 AND EXTRACT(YEAR FROM usage_date) = 2026
LIMIT 500
```

Reference (2 rows):

```sql
with monthly as (
  select
    date_trunc('month', usage_date) as usage_month,
    sum(event_count_total) as total_events
  from marts.fct_usage_daily
  where usage_date between date '2026-06-01' and date '2026-07-31'
  group by 1
)
select
  usage_month,
  total_events,
  total_events - lag(total_events) over (order by usage_month) as change_vs_prior_month
from monthly
order by usage_month
```

**Q17 (sql_temporal)** - What was the total invoiced amount each month in 2026?

*The same periods in a different format: 2026-01 against 2026-01-01T00:00:00. The rows line up and the comparison still counts it wrong, because it compares values, not intentions.*

Generated (8 rows, 1 attempt(s)):

```sql
SELECT
  STRFTIME(mart_date.date_day, '%Y-%m') AS month,
  SUM(amount) FILTER(WHERE
    is_valid_amount) AS total_invoiced
FROM marts.fct_invoice
JOIN marts.dim_date AS mart_date
  ON fct_invoice.invoice_date = mart_date.date_day
WHERE
  mart_date.year = 2026
GROUP BY
  STRFTIME(mart_date.date_day, '%Y-%m')
LIMIT 500
```

Reference (8 rows):

```sql
select
  date_trunc('month', invoice_date) as invoice_month,
  sum(amount) as invoiced_amount
from marts.fct_invoice
where invoice_date >= date '2026-01-01'
  and invoice_date < date '2027-01-01'
group by 1
order by 1
```

**Q18 (sql_temporal)** - Which customers have had no activity in the last 30 days?

*Returned nothing where the answer is 22 rows: the filter matched no row at all, which is a different mistake from filtering too tightly.*

Generated (0 rows, 1 attempt(s)):

```sql
SELECT
  customer_id
FROM marts.fct_usage_daily
WHERE
  usage_date <= (
    SELECT
      MAX(usage_date)
    FROM marts.fct_usage_daily
  ) - INTERVAL '30' DAY
  AND event_count_total = 0
LIMIT 500
```

Reference (22 rows):

```sql
select
  customer_name,
  plan_tier,
  last_usage_date,
  days_since_last_activity,
  arr
from marts.mart_customer_health
where days_since_last_activity > 30
order by arr desc
```

**Q24 (docs)** - What is our first response target for an urgent ticket on the growth plan?

*The answer never says '4 business hours'.*

Generated: no query was produced.

Reference: none - this question is not scored on a result set.

**Q25 (hybrid)** - Which enterprise customers are at high churn risk and what should I do about them?

*Right shape (11 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values.*

Generated (11 rows, 1 attempt(s)):

```sql
SELECT
  dc.customer_name,
  mc.churn_risk_band
FROM marts.dim_customer AS dc
JOIN marts.mart_customer_health AS mc
  ON dc.customer_sk = mc.customer_sk
WHERE
  dc.plan_tier = 'enterprise' AND mc.churn_risk_band = 'high'
LIMIT 500
```

Reference (11 rows):

```sql
select customer_name, churn_risk_score, arr
from marts.mart_customer_health
where plan_tier = 'enterprise'
  and churn_risk_band = 'high'
order by arr desc
```

**Q26 (hybrid)** - Which customers have more than one overdue invoice, and how long does a refund take to pay out once approved?

*No executable query after 3 attempt(s): Your SQL failed to execute: Binder Error: Referenced column "days_to_payment" not found in FROM clause! Candidate bindings: "last_payment_date", "days_overdue"...*

Generated: no query was produced.

Reference (291 rows):

```sql
select
  customer_name,
  invoice_overdue_count,
  overdue_amount
from marts.mart_customer_health
where invoice_overdue_count > 1
order by overdue_amount desc
```

**Q27 (hybrid)** - List our enterprise customers in EMEA and tell me what uptime we owe them.

*Selected the key column, not the name: it returned c00001 where the answer reads ballard ltd.*

Generated (31 rows, 1 attempt(s)):

```sql
SELECT
  d.customer_id,
  SUM(st.resolution_hours) AS total_uptime
FROM marts.dim_customer AS d
JOIN marts.fct_support_ticket AS st
  ON d.customer_sk = st.customer_sk
WHERE
  d.region = 'emea' AND d.plan_tier = 'enterprise'
GROUP BY
  d.customer_id
LIMIT 500
```

Reference (28 rows):

```sql
select customer_name, region, arr
from marts.mart_customer_health
where plan_tier = 'enterprise'
  and region = 'emea'
order by arr desc
```

**Q28 (hybrid)** - Which accounts have an average satisfaction score below 3, and what does the playbook say to do about low satisfaction?

*Selected the key column, not the name: it returned c00005 where the answer reads arnold and sons.*

Generated (90 rows, 3 attempt(s)):

```sql
SELECT
  customer_id
FROM marts.mart_customer_health
WHERE
  avg_satisfaction_score < 3
LIMIT 500
```

Reference (90 rows):

```sql
select
  customer_name,
  avg_satisfaction_score,
  tickets_last_90d,
  arr
from marts.mart_customer_health
where avg_satisfaction_score < 3.0
order by avg_satisfaction_score
```

**Q30 (clarify)** - Show me the top customers.

*Routed to sql but this is a clarify question, so the engine that could answer it never ran.*

Generated (10 rows, 1 attempt(s)):

```sql
SELECT
  customer_id,
  churn_risk_score
FROM mart_customer_health
ORDER BY
  churn_risk_score DESC
LIMIT 10
```

Reference: none - this question is not scored on a result set.

## 5. Failure analysis

| Theme | Failures | Questions | Owned by |
|---|---|---|---|
| Showed the key column instead of the name | 4 | Q03, Q10, Q27, Q28 | catalog |
| Right labels, wrong numbers | 3 | Q05, Q07, Q25 | model |
| No executable SQL produced | 3 | Q13, Q14, Q26 | model |
| Answer omits what the question asked for | 2 | Q08, Q24 | model |
| Routed to the wrong engine | 2 | Q09, Q30 | router prompt |
| Grouped or filtered on the wrong column | 1 | Q01 | catalog and model |
| Aggregation grain wrong | 1 | Q16 | model |
| Same periods, different format | 1 | Q17 | this harness |
| Query returned no rows at all | 1 | Q18 | model |

### Showed the key column instead of the name (4) - catalog

The rows are right and the column shown is the key rather than the name. This is the clearest catalog gap the run surfaces: `catalog/semantic.yml` describes every column but never says which one a person should be shown for an entity, so the model picks the column it grouped by. One `display_column` per table would close the whole class, and it is a deterministic fix rather than a prompt experiment.

- `Q03` Selected the key column, not the name: it returned c00043 where the answer reads ewing-mendoza.
- `Q10` Selected the key column, not the name: it returned r001 where the answer reads abigail shaffer.
- `Q27` Selected the key column, not the name: it returned c00001 where the answer reads ballard ltd.
- `Q28` Selected the key column, not the name: it returned c00005 where the answer reads arnold and sons.

### Right labels, wrong numbers (3) - model

The result groups by the right thing and reports different numbers. Usually a filter value that does not exist in the column ('EMEA' against a lowercased region), or the neighbouring measure column picked instead of the one asked for.

- `Q05` Right shape (5 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values.
- `Q07` Right shape (1 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values.
- `Q25` Right shape (11 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values.

### No executable SQL produced (3) - model

Three attempts produced nothing the guard and the database would both accept. The repair loop feeds the error back verbatim, so a question that still fails here is one where the model cannot use the error - usually a column it keeps inventing, or a join it cannot express against the schema it was shown.

- `Q13` No executable query after 3 attempt(s): Your SQL failed to execute: Binder Error: Referenced table "mi" not found! Candidate tables: "fi", "mh" LINE 12: mi.industry ^
- `Q14` No executable query after 3 attempt(s): Your SQL failed to execute: Binder Error: Table "d" does not have a column named "account_manager_id" Candidate bindings: : "rep_id" LINE 6: ON d.account_manag...
- `Q26` No executable query after 3 attempt(s): Your SQL failed to execute: Binder Error: Referenced column "days_to_payment" not found in FROM clause! Candidate bindings: "last_payment_date", "days_overdue"...

### Answer omits what the question asked for (2) - model

The pipeline found the right material and the prose did not carry it through. This is the synthesis and explanation layer, not retrieval: the figure or the term the question asked about is missing from the sentence the user reads.

- `Q08` The answer never says 'does not', 'channel'.
- `Q24` The answer never says '4 business hours'.

### Routed to the wrong engine (2) - router prompt

The router chose the wrong engine, so nothing downstream had a chance. These are prompt problems in `prompts/router.md`, not model capability problems: the question either names a document while asking for rows, or asks for a measure without naming one. Fixing them means adding a discriminating rule, and every rule added risks pulling a currently correct question the other way.

- `Q09` Routed to hybrid but this is a sql question, so the engine that could answer it never ran.
- `Q30` Routed to sql but this is a clarify question, so the engine that could answer it never ran.

### Grouped or filtered on the wrong column (1) - catalog and model

The query aggregated a real measure over the wrong dimension - the labels it returned share nothing with the expected ones. Two causes look identical from here and are told apart by reading the retrieved tables: either the catalog gave the model several plausible grouping columns with overlapping descriptions, or the model picked the first categorical column it saw. The catalog side is the one worth fixing first, because it is deterministic.

- `Q01` Grouped or filtered on a different column: it returned high, low, medium where the answer is about enterprise, growth, starter.

### Aggregation grain wrong (1) - model

The query ran and the columns are plausible, but it aggregates at the wrong level - a group-by dropped, or added where the question wanted one number. The catalog states each table's grain; this is the model not applying it.

- `Q16` Returned 1 row(s) against 2: the grouping column was dropped, so the answer aggregates the whole table - or the groups were pivoted into columns of one row, which reads correctly and compares wrong.

### Same periods, different format (1) - this harness

The query found the same periods and wrote them differently - a month formatted as a string against a truncated date. These are counted as failures on purpose. Accepting them would mean comparing values loosely enough that genuinely wrong numbers start passing too, and the honest place to record the cost is here, in the analysis, rather than by weakening the metric until the score improves.

- `Q17` The same periods in a different format: 2026-01 against 2026-01-01T00:00:00. The rows line up and the comparison still counts it wrong, because it compares values, not intentions.

### Query returned no rows at all (1) - model

The query was accepted, ran, and matched nothing. Almost always a predicate written against a value or a table shape that does not exist - filtering a fact table for the rows it does not store, rather than looking for their absence.

- `Q18` Returned nothing where the answer is 22 rows: the filter matched no row at all, which is a different mistake from filtering too tightly.

### Question set integrity

No question was removed or edited for this run; all 30 entries in `golden.yml` are scored as written. A question that is genuinely unfair should be deleted and the deletion recorded here, never quietly reworded until it passes.

## 6. What this scoreboard does not measure

- **Prose quality.** Keyword coverage checks that a string appears, not that the sentence around it is true or useful.
- **Partial SQL credit.** A query is exact or it is not. A near-miss that differs by one row scores the same as a query about the wrong table.
- **Citation recall.** Precision measures whether emitted citations point at the expected document; it does not penalise an answer that cites one relevant passage and ignores three others.
- **Uncontended latency.** Every latency here was measured with 4 questions in flight against one provider. A local Ollama serves generations more or less one at a time, so per-question latency scales with concurrency and these figures are several times the single-question number `make ask` shows. Compare runs at equal concurrency, and read the wall clock for throughput.
- **Determinism.** Temperature is 0.0 everywhere, but a local model is not bit-reproducible. This run used --repeat 1; use a higher value before reading a single-point change as a real one.
- **Token counts.** Estimated at four characters per token from the text actually sent and received, not reported by the provider.
