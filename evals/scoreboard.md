# InsightLayer eval scoreboard

Generated 2026-08-18T21:46:57+00:00 from `evals/golden.yml`.

- 10 question(s) x 1 run(s) = 10 answered, 4 at a time
- Provider `ollama`, chat model `qwen2.5-coder:7b-instruct-q6_K`, embedding model `nomic-embed-text`
- Wall clock 1503.6s

## 1. Headline

| Metric | Value | Measured over |
|---|---|---|
| **Execution accuracy** | **42.9%** | 7 runs with a reference query |
| Route accuracy | 100.0% | 10 runs |
| Citation precision | 100.0% | 3 emitted citations |
| p50 latency | 463,152 ms | 10 runs |
| Table retrieval recall | 100.0% | runs with expected_tables |
| Answer keyword coverage | 75.0% | runs with expected_contains |
| Repair rate | 0.0% | 7 runs that generated SQL |
| Fully passing questions | 60.0% | every declared check clean |
| p95 latency | 646,047 ms | 10 runs |

Execution accuracy is the Spider benchmark metric: the generated query counts as correct when its result set matches the reference query's, compared as sorted tuples with numeric tolerance 0.01. Column names and column order are ignored.

Result-set outcomes: 3 exact, 0 subset, 4 wrong, 0 error (`subset` returned every expected row plus extras, so it is a failure).

## 2. By category

| Category | Q | Pass | Route | Exec acc | Table recall | Cite prec | p50 ms |
|---|---|---|---|---|---|---|---|
| clarify | 1 | 100.0% | 100.0% | n/a | n/a | n/a | 95,239 |
| docs | 2 | 100.0% | 100.0% | n/a | n/a | 100.0% | 372,750 |
| hybrid | 1 | 0.0% | 100.0% | 0.0% | 100.0% | 100.0% | 487,751 |
| sql_join | 2 | 0.0% | 100.0% | 0.0% | 100.0% | n/a | 463,030 |
| sql_simple | 3 | 66.7% | 100.0% | 66.7% | 100.0% | n/a | 612,632 |
| sql_temporal | 1 | 100.0% | 100.0% | 100.0% | 100.0% | n/a | 463,152 |

## 3. Latency and cost

| Stage | Calls | p50 ms | p95 ms |
|---|---|---|---|
| route | 10 | 79,041 | 110,617 |
| retrieve_tables | 7 | 96 | 238 |
| generate_sql | 7 | 237,956 | 495,005 |
| validate_sql | 7 | 105 | 14,598 |
| execute_sql | 7 | 26 | 55 |
| explain | 7 | 175,584 | 415,069 |
| retrieve_chunks | 3 | 62 | 92 |
| answer_docs | 3 | 296,732 | 319,144 |
| synthesize | 1 | 128,438 | 128,438 |
| clarify | 1 | 0 | 0 |

- 39 provider call(s), ~67,948 input and ~1,907 output tokens (estimated at 4 chars per token; neither provider returns a token count through this path)
- ~6,986 tokens per question run
- 11 embedding(s) served from the on-disk cache, unbilled
- Provider `ollama` runs locally, so there is no marginal USD cost to report. The token estimate above is what a hosted provider would bill.

## 4. Failures

| ID | Category | Route | Result | Diagnosis |
|---|---|---|---|---|
| Q01 | sql_simple | sql (want sql) | wrong | Grouped or filtered on a different column: it returned high, low, medium where the answer is about enterprise, growth, starter. |
| Q09 | sql_join | sql (want sql) | wrong | Returned 10 rows against 25: over-filtered, or an inner join dropped rows the reference keeps. |
| Q12 | sql_join | sql (want sql) | wrong | Right shape (3 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values. |
| Q25 | hybrid | hybrid (want hybrid) | wrong | Right shape (11 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values. |

### Failed queries

**Q01 (sql_simple)** - What is total ARR by plan tier?

*Grouped or filtered on a different column: it returned high, low, medium where the answer is about enterprise, growth, starter.*

Generated (3 rows, 1 attempt(s)):

```sql
SELECT
  churn_risk_band,
  SUM(arr) AS total_arr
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

**Q09 (sql_join)** - Which sales reps manage the most at-risk ARR?

*Returned 10 rows against 25: over-filtered, or an inner join dropped rows the reference keeps.*

Generated (10 rows, 1 attempt(s)):

```sql
SELECT
  dim_sales_rep.rep_name,
  SUM(mart_customer_health.arr) AS at_risk_arr
FROM marts.dim_sales_rep
JOIN marts.mart_customer_health
  ON dim_sales_rep.rep_id = mart_customer_health.account_manager_id
WHERE
  mart_customer_health.churn_risk_band = 'high'
GROUP BY
  dim_sales_rep.rep_name
ORDER BY
  at_risk_arr DESC
LIMIT 10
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

**Q12 (sql_join)** - What is the average number of days customers take to pay, by plan tier?

*Right shape (3 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values.*

Generated (3 rows, 1 attempt(s)):

```sql
SELECT
  AVG(f.days_to_payment) AS avg_days_to_pay,
  d.plan_tier
FROM marts.fct_payment AS f
JOIN marts.dim_customer AS d
  ON f.customer_id = d.customer_id
WHERE
  f.is_valid_amount = TRUE
GROUP BY
  d.plan_tier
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

**Q25 (hybrid)** - Which enterprise customers are at high churn risk and what should I do about them?

*Right shape (11 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values.*

Generated (11 rows, 1 attempt(s)):

```sql
SELECT
  customer_name,
  churn_risk_score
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

## 5. Failure analysis

| Theme | Failures | Questions | Owned by |
|---|---|---|---|
| Right labels, wrong numbers | 2 | Q12, Q25 | model |
| Grouped or filtered on the wrong column | 1 | Q01 | catalog and model |
| Filter too tight (missing rows) | 1 | Q09 | model |

### Right labels, wrong numbers (2) - model

The result groups by the right thing and reports different numbers. Usually a filter value that does not exist in the column ('EMEA' against a lowercased region), or the neighbouring measure column picked instead of the one asked for.

- `Q12` Right shape (3 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values.
- `Q25` Right shape (11 rows) and matching labels but different numbers: the measure column, a filter or a join multiplied the values.

### Grouped or filtered on the wrong column (1) - catalog and model

The query aggregated a real measure over the wrong dimension - the labels it returned share nothing with the expected ones. Two causes look identical from here and are told apart by reading the retrieved tables: either the catalog gave the model several plausible grouping columns with overlapping descriptions, or the model picked the first categorical column it saw. The catalog side is the one worth fixing first, because it is deterministic.

- `Q01` Grouped or filtered on a different column: it returned high, low, medium where the answer is about enterprise, growth, starter.

### Filter too tight (missing rows) (1) - model

Fewer rows than the reference: an over-tight filter, or an inner join where the warehouse has orphan keys. The warehouse deliberately retains orphan invoice and payment rows, so join direction is a real source of quiet row loss.

- `Q09` Returned 10 rows against 25: over-filtered, or an inner join dropped rows the reference keeps.

### Question set integrity

No question was removed or edited for this run; all 10 entries in `golden.yml` are scored as written. A question that is genuinely unfair should be deleted and the deletion recorded here, never quietly reworded until it passes.

## 6. What this scoreboard does not measure

- **Prose quality.** Keyword coverage checks that a string appears, not that the sentence around it is true or useful.
- **Partial SQL credit.** A query is exact or it is not. A near-miss that differs by one row scores the same as a query about the wrong table.
- **Citation recall.** Precision measures whether emitted citations point at the expected document; it does not penalise an answer that cites one relevant passage and ignores three others.
- **Uncontended latency.** Every latency here was measured with 4 questions in flight against one provider. A local Ollama serves generations more or less one at a time, so per-question latency scales with concurrency and these figures are several times the single-question number `make ask` shows. Compare runs at equal concurrency, and read the wall clock for throughput.
- **Determinism.** Temperature is 0.0 everywhere, but a local model is not bit-reproducible. This run used --repeat 1; use a higher value before reading a single-point change as a real one.
- **Token counts.** Estimated at four characters per token from the text actually sent and received, not reported by the provider.
