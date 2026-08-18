# The data and semantic layers

The detail behind the two layers the README summarizes. This is where the modeling
decisions are argued rather than stated.

## The data layer

![dbt lineage](img/dbt_lineage.png)

17 dbt models and 210 data tests over DuckDB: 8 sources to 8 staging models to 9 marts,
in a star schema of four dimensions, four facts and one wide consumption mart.

The generated source data carries deliberate defects — duplicate primary keys,
`dd/mm/yyyy` dates mixed with ISO, non-positive invoice amounts, orphan foreign keys —
because a pipeline that has never met bad data proves nothing.

Two modeling decisions carry most of the weight.

### `dim_customer` is SCD-2 on `plan_tier`

Instead of overwriting a customer's plan when it changes, the table keeps one row per
plan period: 895 rows over 800 customers, with contiguous validity windows and exactly
one current row each.

That choice is made because the interesting question — did revenue move because customers
upgraded, or because we signed more of them — is unanswerable against a dimension that
overwrites. It has two consequences worth knowing before reading the models:

- `customer_id` is no longer unique, so the uniqueness test goes on the surrogate key.
- `fct_invoice` joins point-in-time, on `invoice_date between valid_from and valid_to`,
  rather than on `customer_id`. Getting that join wrong fans out rows silently, which is
  why there is a test asserting 14,000 invoices in and 14,000 out.

This is also a live source of model error. In the qwen eval run, Q12 joined
`dim_customer` on `customer_id` alone — valid SQL, wrong numbers, because the join
multiplies rows across plan periods.

### `fct_usage_daily` is incremental

143,123 rows at a grain of one row per customer per day, materialized with a `merge`
strategy and a three-day lookback rather than a strict `>` watermark.

- *Merge*, because it is the idempotent write for an incremental tick: keyed
  update-or-insert, and the target is never briefly missing rows the way delete+insert
  leaves it.
- *A lookback*, because late-arriving usage events are the normal case, and a strict
  watermark drops them permanently.

A rerun reprocesses 1,041 rows and the count holds at 143,123. Test it by running
`dbt run` twice and confirming the second run does not full-refresh.

### Time is anchored, not current

Every window in `mart_customer_health` is anchored to `as_of_date = max(usage_date)` in
the warehouse, never `current_date`, so the demo does not quietly decay into a system
that returns zero rows six months from now.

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

### Where the catalog is doing the real work

The `customer_name` description above is not decoration. It exists because a model asked
"which customers" will otherwise select `customer_id`, and no amount of prompt tuning
fixes that as reliably as writing the rule down next to the column.

The reverse is also visible in the evals. Q01 asks for ARR by plan tier and the model
grouped by `churn_risk_band` instead — two categorical columns in the same table, both
plausible from their descriptions. That failure is filed against the catalog before the
model, because the catalog side is deterministic and therefore fixable.

### The known weak spot

The descriptions are kept in sync with `warehouse/models/marts/schema.yml` by hand today,
and T30 verifies they agree. A CI check that fails the build when a model changes without
its catalog entry changing is the real fix; see `at-scale.md`.
