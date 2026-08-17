# InsightLayer eval scoreboard

Generated 2026-08-17T10:43:16+00:00 from `evals/golden.yml`.

- 30 question(s) x 1 run(s) = 30 answered, 4 at a time
- Provider `ollama`, chat model `llama3`, embedding model `nomic-embed-text`
- Wall clock 6851.5s

## 1. Headline

| Metric | Value | Measured over |
|---|---|---|
| **Execution accuracy** | **23.8%** | 21 runs with a reference query |
| Route accuracy | 90.0% | 30 runs |
| Citation precision | 91.7% | 12 emitted citations |
| p50 latency | 791,101 ms | 30 runs |
| Table retrieval recall | 97.7% | runs with expected_tables |
| Answer keyword coverage | 61.5% | runs with expected_contains |
| Repair rate | 62.5% | 24 runs that generated SQL |
| Fully passing questions | 33.3% | every declared check clean |
| p95 latency | 1,877,493 ms | 30 runs |

Execution accuracy is the Spider benchmark metric: the generated query counts as correct when its result set matches the reference query's, compared as sorted tuples with numeric tolerance 0.01. Column names and column order are ignored.

Result-set outcomes: 5 exact, 0 subset, 13 wrong, 3 error (`subset` returned every expected row plus extras, so it is a failure).

## 2. By category

| Category | Q | Pass | Route | Exec acc | Table recall | Cite prec | p50 ms |
|---|---|---|---|---|---|---|---|
| clarify | 2 | 50.0% | 50.0% | n/a | n/a | n/a | 230,783 |
| docs | 6 | 66.7% | 83.3% | n/a | n/a | 100.0% | 436,187 |
| hybrid | 4 | 0.0% | 100.0% | 0.0% | 100.0% | 83.3% | 774,836 |
| sql_join | 6 | 16.7% | 83.3% | 16.7% | 91.7% | n/a | 1,590,686 |
| sql_simple | 8 | 37.5% | 100.0% | 42.9% | 100.0% | n/a | 518,608 |
| sql_temporal | 4 | 25.0% | 100.0% | 25.0% | 100.0% | n/a | 1,143,507 |

## 3. Latency and cost

| Stage | Calls | p50 ms | p95 ms |
|---|---|---|---|
| route | 30 | 199,892 | 459,580 |
| retrieve_tables | 24 | 51 | 358 |
| generate_sql | 24 | 438,226 | 1,222,463 |
| validate_sql | 24 | 42 | 126 |
| execute_sql | 20 | 16 | 41 |
| repair | 15 | 0 | 0 |
| explain | 20 | 178,543 | 410,637 |
| retrieve_chunks | 11 | 38 | 195 |
| answer_docs | 11 | 197,014 | 543,955 |
| synthesize | 6 | 106,040 | 906,209 |
| clarify | 1 | 0 | 0 |

- 152 provider call(s), ~354,687 input and ~10,405 output tokens (estimated at 4 chars per token; neither provider returns a token count through this path)
- ~12,170 tokens per question run
- 40 embedding(s) served from the on-disk cache, unbilled
- Provider `ollama` runs locally, so there is no marginal USD cost to report. The token estimate above is what a hosted provider would bill.

## 4. Failures

| ID | Category | Route | Result | Diagnosis |
|---|---|---|---|---|
| Q01 | sql_simple | sql (want sql) | wrong | Grouped or filtered on a different column: it returned high, low, medium where the answer is about enterprise, growth, starter. |
| Q03 | sql_simple | sql (want sql) | wrong | Right shape (10 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values. |
| Q05 | sql_simple | sql (want sql) | wrong | Right shape (5 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values. |
| Q07 | sql_simple | sql (want sql) | wrong | Right shape (1 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values. |
| Q08 | sql_simple | sql (want sql) | - | The answer never says 'does not', 'channel'. |
| Q09 | sql_join | hybrid (want sql) | wrong | Routed to hybrid but this is a sql question, so the engine that could answer it never ran. |
| Q10 | sql_join | sql (want sql) | wrong | Selected the key column, not the name: it returned r001 where the answer reads abigail shaffer. |
| Q12 | sql_join | sql (want sql) | wrong | Returned nothing where the answer is 3 rows: the filter matched no row at all, which is a different mistake from filtering too tightly. |
| Q13 | sql_join | sql (want sql) | error | No executable query after 3 attempt(s): Your SQL failed to execute: Catalog Error: Table with name dim_industry does not exist! Did you mean "dim_customer"? LINE 9: JOIN marts.dim_industry AS di ^ |
| Q14 | sql_join | sql (want sql) | error | No executable query after 3 attempt(s): Your SQL failed to execute: Binder Error: Referenced table "m" not found! Candidate tables: "c" LINE 4: SUM(m.arr) AS total_arr ^ |
| Q16 | sql_temporal | sql (want sql) | wrong | Grouped or filtered on a different column: it returned 2026-06-01t00:00:00, 2026-07-01t00:00:00 where the answer is about 2026-06-01T00:00:00, 2026-07-01T00:00:00. |
| Q17 | sql_temporal | sql (want sql) | wrong | Right shape (8 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values. |
| Q18 | sql_temporal | sql (want sql) | wrong | Returned nothing where the answer is 22 rows: the filter matched no row at all, which is a different mistake from filtering too tightly. |
| Q20 | docs | hybrid (want docs) | - | Routed to hybrid but this is a docs question, so the engine that could answer it never ran. |
| Q23 | docs | docs (want docs) | - | The answer never says 'invoice date'. |
| Q25 | hybrid | hybrid (want hybrid) | wrong | Right shape (11 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values. |
| Q26 | hybrid | hybrid (want hybrid) | error | No executable query after 3 attempt(s): Your SQL failed to execute: Binder Error: Referenced column "customer_name" not found in FROM clause! Candidate bindings: "customer_id", "customer_sk", "due_da... |
| Q27 | hybrid | hybrid (want hybrid) | wrong | Returned nothing where the answer is 28 rows: the filter matched no row at all, which is a different mistake from filtering too tightly. |
| Q28 | hybrid | hybrid (want hybrid) | wrong | Right shape (90 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values. |
| Q30 | clarify | sql (want clarify) | - | Routed to sql but this is a clarify question, so the engine that could answer it never ran. |

### Failed queries

**Q01 (sql_simple)** - What is total ARR by plan tier?

*Grouped or filtered on a different column: it returned high, low, medium where the answer is about enterprise, growth, starter.*

Generated (3 rows, 1 attempt(s)):

```sql
SELECT
  churn_risk_band,
  SUM(arr) AS total_arr
FROM mart_customer_health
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

*Right shape (10 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values.*

Generated (10 rows, 1 attempt(s)):

```sql
SELECT
  customer_name,
  SUM(arr) AS total_arr
FROM marts.mart_customer_health
GROUP BY
  customer_name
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
  d.region
FROM marts.fct_support_ticket AS ft
JOIN marts.dim_customer AS d
  ON ft.customer_id = d.customer_id
GROUP BY
  d.region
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
  SUM(overdue_amount)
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

Generated: no query was produced.

Reference: none - this question is not scored on a result set.

**Q09 (sql_join)** - Which sales reps manage the most at-risk ARR?

*Routed to hybrid but this is a sql question, so the engine that could answer it never ran.*

Generated (25 rows, 1 attempt(s)):

```sql
SELECT
  rep_name,
  SUM(arr) AS total_arr
FROM marts.mart_customer_health
JOIN marts.dim_sales_rep
  ON mart_customer_health.account_manager_id = dim_sales_rep.rep_id
WHERE
  churn_risk_band = 'high'
GROUP BY
  rep_name
ORDER BY
  total_arr DESC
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

Generated (15 rows, 3 attempt(s)):

```sql
SELECT
  h.account_manager_id,
  SUM(f.amount) AS total_invoiced
FROM marts.mart_customer_health AS h
JOIN marts.fct_invoice AS f
  ON h.customer_id = f.customer_id
WHERE
  h.plan_tier = 'enterprise' AND h.region = 'emea'
GROUP BY
  h.account_manager_id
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

**Q12 (sql_join)** - What is the average number of days customers take to pay, by plan tier?

*Returned nothing where the answer is 3 rows: the filter matched no row at all, which is a different mistake from filtering too tightly.*

Generated (0 rows, 3 attempt(s)):

```sql
SELECT
  m.plan_tier,
  AVG(f.days_to_payment) AS avg_days_to_payment
FROM marts.mart_customer_health AS m
JOIN marts.fct_payment AS f
  ON m.customer_sk = f.customer_id
GROUP BY
  m.plan_tier
LIMIT 500
```

Reference (3 rows):

```sql
select
  h.plan_tier,
  avg(p.days_to_payment) as mean_days_to_payment
from marts.fct_payment as p
join marts.mart_customer_health as h
  on p.customer_id = h.customer_id
group by 1
order by 2 desc
```

**Q13 (sql_join)** - What is the total paid invoice amount by customer industry?

*No executable query after 3 attempt(s): Your SQL failed to execute: Catalog Error: Table with name dim_industry does not exist! Did you mean "dim_customer"? LINE 9: JOIN marts.dim_industry AS di ^*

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

*No executable query after 3 attempt(s): Your SQL failed to execute: Binder Error: Referenced table "m" not found! Candidate tables: "c" LINE 4: SUM(m.arr) AS total_arr ^*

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

*Grouped or filtered on a different column: it returned 2026-06-01t00:00:00, 2026-07-01t00:00:00 where the answer is about 2026-06-01T00:00:00, 2026-07-01T00:00:00.*

Generated (2 rows, 2 attempt(s)):

```sql
SELECT
  DATE_TRUNC('MONTH', fct_usage_daily.usage_date) AS month,
  SUM(event_count_total) AS total_usage
FROM marts.fct_usage_daily
WHERE
  DATE_TRUNC('MONTH', fct_usage_daily.usage_date) IN ('2026-07-01', '2026-06-01')
GROUP BY
  DATE_TRUNC('MONTH', fct_usage_daily.usage_date)
ORDER BY
  month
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

*Right shape (8 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values.*

Generated (8 rows, 1 attempt(s)):

```sql
SELECT
  SUM(amount) AS total_invoiced
FROM marts.fct_invoice
WHERE
  is_valid_amount
  AND EXTRACT(YEAR FROM invoice_date) = 2026
  AND EXTRACT(MONTH FROM invoice_date) IN (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12)
GROUP BY
  EXTRACT(MONTH FROM invoice_date)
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

Generated (0 rows, 2 attempt(s)):

```sql
SELECT
  customer_name
FROM marts.fct_usage_daily AS fd
JOIN marts.mart_customer_health AS mc
  ON fd.customer_sk = mc.customer_sk
WHERE
  fd.usage_date <= (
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

**Q20 (docs)** - How quickly must we notify a customer about a data breach?

*Routed to hybrid but this is a docs question, so the engine that could answer it never ran.*

Generated (500 rows, 2 attempt(s)):

```sql
SELECT
  customer_name,
  churn_risk_score
FROM marts.mart_customer_health
JOIN marts.fct_support_ticket
  ON marts.mart_customer_health.customer_sk = marts.fct_support_ticket.customer_sk
WHERE
  churn_risk_band = 'high' AND open_tickets > 0
LIMIT 500
```

Reference: none - this question is not scored on a result set.

**Q23 (docs)** - How long does a customer have to request a refund on a monthly subscription charge?

*The answer never says 'invoice date'.*

Generated: no query was produced.

Reference: none - this question is not scored on a result set.

**Q25 (hybrid)** - Which enterprise customers are at high churn risk and what should I do about them?

*Right shape (11 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values.*

Generated (11 rows, 1 attempt(s)):

```sql
SELECT
  customer_name,
  churn_risk_band
FROM marts.mart_customer_health
WHERE
  plan_tier = 'enterprise' AND churn_risk_band = 'high'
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

*No executable query after 3 attempt(s): Your SQL failed to execute: Binder Error: Referenced column "customer_name" not found in FROM clause! Candidate bindings: "customer_id", "customer_sk", "due_da...*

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

*Returned nothing where the answer is 28 rows: the filter matched no row at all, which is a different mistake from filtering too tightly.*

Generated (0 rows, 2 attempt(s)):

```sql
SELECT
  d.customer_name,
  SUM(fs.resolution_hours) AS total_uptime
FROM marts.fct_support_ticket AS fs
JOIN marts.dim_customer AS d
  ON fs.customer_sk = d.customer_sk
WHERE
  fs.priority = 'urgent' AND d.plan_tier = 'enterprise' AND d.region = 'EMEA'
GROUP BY
  d.customer_name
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

*Right shape (90 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values.*

Generated (90 rows, 2 attempt(s)):

```sql
SELECT
  customer_name,
  'Improve communication' AS playbook
FROM marts.mart_customer_health
INNER JOIN (
  SELECT
    customer_id,
    AVG(satisfaction_score) AS avg_satisfaction
  FROM marts.fct_support_ticket
  GROUP BY
    customer_id
) AS satisfaction_scores
  ON mart_customer_health.customer_id = satisfaction_scores.customer_id
WHERE
  avg_satisfaction < 3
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

Generated (10 rows, 2 attempt(s)):

```sql
SELECT
  customer_name,
  AVG(churn_risk_score) AS avg_churn_score
FROM mart_customer_health
GROUP BY
  customer_name
ORDER BY
  avg_churn_score DESC
LIMIT 10
```

Reference: none - this question is not scored on a result set.

## 5. Failure analysis

| Theme | Failures | Questions | Owned by |
|---|---|---|---|
| Right labels, wrong numbers | 6 | Q03, Q05, Q07, Q17, Q25, Q28 | model |
| Routed to the wrong engine | 3 | Q09, Q20, Q30 | router prompt |
| Query returned no rows at all | 3 | Q12, Q18, Q27 | model |
| No executable SQL produced | 3 | Q13, Q14, Q26 | model |
| Grouped or filtered on the wrong column | 2 | Q01, Q16 | catalog and model |
| Answer omits what the question asked for | 2 | Q08, Q23 | model |
| Showed the key column instead of the name | 1 | Q10 | catalog |

### Right labels, wrong numbers (6) - model

The result groups by the right thing and reports different numbers. Usually a filter value that does not exist in the column ('EMEA' against a lowercased region), or the neighbouring measure column picked instead of the one asked for.

- `Q03` Right shape (10 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values.
- `Q05` Right shape (5 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values.
- `Q07` Right shape (1 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values.
- `Q17` Right shape (8 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values.
- `Q25` Right shape (11 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values.
- `Q28` Right shape (90 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values.

### Routed to the wrong engine (3) - router prompt

The router chose the wrong engine, so nothing downstream had a chance. These are prompt problems in `prompts/router.md`, not model capability problems: the question either names a document while asking for rows, or asks for a measure without naming one. Fixing them means adding a discriminating rule, and every rule added risks pulling a currently correct question the other way.

- `Q09` Routed to hybrid but this is a sql question, so the engine that could answer it never ran.
- `Q20` Routed to hybrid but this is a docs question, so the engine that could answer it never ran.
- `Q30` Routed to sql but this is a clarify question, so the engine that could answer it never ran.

### Query returned no rows at all (3) - model

The query was accepted, ran, and matched nothing. Almost always a predicate written against a value or a table shape that does not exist - filtering a fact table for the rows it does not store, rather than looking for their absence.

- `Q12` Returned nothing where the answer is 3 rows: the filter matched no row at all, which is a different mistake from filtering too tightly.
- `Q18` Returned nothing where the answer is 22 rows: the filter matched no row at all, which is a different mistake from filtering too tightly.
- `Q27` Returned nothing where the answer is 28 rows: the filter matched no row at all, which is a different mistake from filtering too tightly.

### No executable SQL produced (3) - model

Three attempts produced nothing the guard and the database would both accept. The repair loop feeds the error back verbatim, so a question that still fails here is one where the model cannot use the error - usually a column it keeps inventing, or a join it cannot express against the schema it was shown.

- `Q13` No executable query after 3 attempt(s): Your SQL failed to execute: Catalog Error: Table with name dim_industry does not exist! Did you mean "dim_customer"? LINE 9: JOIN marts.dim_industry AS di ^
- `Q14` No executable query after 3 attempt(s): Your SQL failed to execute: Binder Error: Referenced table "m" not found! Candidate tables: "c" LINE 4: SUM(m.arr) AS total_arr ^
- `Q26` No executable query after 3 attempt(s): Your SQL failed to execute: Binder Error: Referenced column "customer_name" not found in FROM clause! Candidate bindings: "customer_id", "customer_sk", "due_da...

### Grouped or filtered on the wrong column (2) - catalog and model

The query aggregated a real measure over the wrong dimension - the labels it returned share nothing with the expected ones. Two causes look identical from here and are told apart by reading the retrieved tables: either the catalog gave the model several plausible grouping columns with overlapping descriptions, or the model picked the first categorical column it saw. The catalog side is the one worth fixing first, because it is deterministic.

- `Q01` Grouped or filtered on a different column: it returned high, low, medium where the answer is about enterprise, growth, starter.
- `Q16` Grouped or filtered on a different column: it returned 2026-06-01t00:00:00, 2026-07-01t00:00:00 where the answer is about 2026-06-01T00:00:00, 2026-07-01T00:00:00.

### Answer omits what the question asked for (2) - model

The pipeline found the right material and the prose did not carry it through. This is the synthesis and explanation layer, not retrieval: the figure or the term the question asked about is missing from the sentence the user reads.

- `Q08` The answer never says 'does not', 'channel'.
- `Q23` The answer never says 'invoice date'.

### Showed the key column instead of the name (1) - catalog

The rows are right and the column shown is the key rather than the name. This is the clearest catalog gap the run surfaces: `catalog/semantic.yml` describes every column but never says which one a person should be shown for an entity, so the model picks the column it grouped by. One `display_column` per table would close the whole class, and it is a deterministic fix rather than a prompt experiment.

- `Q10` Selected the key column, not the name: it returned r001 where the answer reads abigail shaffer.

### Question set integrity

No question was removed or edited for this run; all 30 entries in `golden.yml` are scored as written. A question that is genuinely unfair should be deleted and the deletion recorded here, never quietly reworded until it passes.

## 6. What this scoreboard does not measure

- **Prose quality.** Keyword coverage checks that a string appears, not that the sentence around it is true or useful.
- **Partial SQL credit.** A query is exact or it is not. A near-miss that differs by one row scores the same as a query about the wrong table.
- **Citation recall.** Precision measures whether emitted citations point at the expected document; it does not penalise an answer that cites one relevant passage and ignores three others.
- **Uncontended latency.** Every latency here was measured with 4 questions in flight against one provider. A local Ollama serves generations more or less one at a time, so per-question latency scales with concurrency and these figures are several times the single-question number `make ask` shows. Compare runs at equal concurrency, and read the wall clock for throughput.
- **Determinism.** Temperature is 0.0 everywhere, but a local model is not bit-reproducible. This run used --repeat 1; use a higher value before reading a single-point change as a real one.
- **Token counts.** Estimated at four characters per token from the text actually sent and received, not reported by the provider.
