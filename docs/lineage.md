# Warehouse lineage

Generated from `warehouse/target/manifest.json` by `scripts/generate_lineage_doc.py`.
Regenerate with `make docs && make lineage` after any model change; do not edit by hand.

8 raw sources feed 17 models carrying 210 data tests.
Every model has at least one test.

## The path to `mart_customer_health`

This is the model business questions land on first. Everything below is upstream
of it, from the raw CSV landing tables through staging to the star schema.

```mermaid
graph LR
  dim_customer[dim_customer]
  fct_invoice[fct_invoice]
  fct_support_ticket[fct_support_ticket]
  fct_usage_daily[fct_usage_daily]
  mart_customer_health[mart_customer_health]:::focus
  stg_customers[stg_customers]
  stg_invoices[stg_invoices]
  stg_payments[stg_payments]
  stg_subscriptions[stg_subscriptions]
  stg_support_tickets[stg_support_tickets]
  stg_usage_events[stg_usage_events]
  src_customers([customers])
  src_invoices([invoices])
  src_payments([payments])
  src_subscriptions([subscriptions])
  src_support_tickets([support_tickets])
  src_usage_events([usage_events])
  stg_customers --> dim_customer
  stg_subscriptions --> dim_customer
  dim_customer --> fct_invoice
  stg_invoices --> fct_invoice
  stg_payments --> fct_invoice
  dim_customer --> fct_support_ticket
  stg_support_tickets --> fct_support_ticket
  dim_customer --> fct_usage_daily
  stg_usage_events --> fct_usage_daily
  dim_customer --> mart_customer_health
  fct_invoice --> mart_customer_health
  fct_support_ticket --> mart_customer_health
  fct_usage_daily --> mart_customer_health
  stg_subscriptions --> mart_customer_health
  src_customers --> stg_customers
  stg_customers --> stg_invoices
  src_invoices --> stg_invoices
  src_payments --> stg_payments
  src_subscriptions --> stg_subscriptions
  src_support_tickets --> stg_support_tickets
  src_usage_events --> stg_usage_events
  classDef focus stroke-width:3px;
```

## Full project DAG

```mermaid
graph LR
  subgraph raw[raw sources]
    src_customers([customers])
    src_invoices([invoices])
    src_payments([payments])
    src_products([products])
    src_sales_reps([sales_reps])
    src_subscriptions([subscriptions])
    src_support_tickets([support_tickets])
    src_usage_events([usage_events])
  end
  subgraph staging[staging]
    stg_customers[stg_customers]
    stg_invoices[stg_invoices]
    stg_payments[stg_payments]
    stg_products[stg_products]
    stg_sales_reps[stg_sales_reps]
    stg_subscriptions[stg_subscriptions]
    stg_support_tickets[stg_support_tickets]
    stg_usage_events[stg_usage_events]
  end
  subgraph marts[marts]
    dim_customer[dim_customer]
    dim_date[dim_date]
    dim_product[dim_product]
    dim_sales_rep[dim_sales_rep]
    fct_invoice[fct_invoice]
    fct_payment[fct_payment]
    fct_support_ticket[fct_support_ticket]
    fct_usage_daily[fct_usage_daily]
    mart_customer_health[mart_customer_health]
  end
  stg_customers --> dim_customer
  stg_subscriptions --> dim_customer
  stg_products --> dim_product
  stg_sales_reps --> dim_sales_rep
  dim_customer --> fct_invoice
  stg_invoices --> fct_invoice
  stg_payments --> fct_invoice
  fct_invoice --> fct_payment
  stg_payments --> fct_payment
  dim_customer --> fct_support_ticket
  stg_support_tickets --> fct_support_ticket
  dim_customer --> fct_usage_daily
  stg_usage_events --> fct_usage_daily
  dim_customer --> mart_customer_health
  fct_invoice --> mart_customer_health
  fct_support_ticket --> mart_customer_health
  fct_usage_daily --> mart_customer_health
  stg_subscriptions --> mart_customer_health
  src_customers --> stg_customers
  stg_customers --> stg_invoices
  src_invoices --> stg_invoices
  src_payments --> stg_payments
  src_products --> stg_products
  src_sales_reps --> stg_sales_reps
  src_subscriptions --> stg_subscriptions
  src_support_tickets --> stg_support_tickets
  src_usage_events --> stg_usage_events
```

## Layers

Raw CSVs land in `raw_*` tables untouched. Staging is where every planted defect
is handled: duplicate primary keys deduplicated, two date formats parsed into
one, non-positive amounts and orphan foreign keys flagged rather than dropped.
Marts are the only schema the agent is permitted to query.

### Staging

Views over the raw tables. One staging model per source, no joins between them,
so a failure here is always attributable to a single source.

| Model | Materialisation | Tests | Grain |
| --- | --- | --- | --- |
| `stg_customers` | view | 17 | One row per customer, deduplicated on customer_id keeping the most recently updated version. |
| `stg_invoices` | view | 16 | One row per invoice. |
| `stg_payments` | view | 9 | One row per payment. |
| `stg_products` | view | 6 | One row per product in the catalog. |
| `stg_sales_reps` | view | 7 | One row per sales representative. |
| `stg_subscriptions` | view | 14 | One row per subscription, deduplicated on subscription_id keeping the most recently updated version. |
| `stg_support_tickets` | view | 8 | One row per support ticket. |
| `stg_usage_events` | view | 8 | One row per customer, day and event type, with the event count for that day. |

### Marts

| Model | Materialisation | Tests | Grain |
| --- | --- | --- | --- |
| `dim_customer` | table | 20 | One row per customer per plan-tier validity window. |
| `dim_date` | table | 19 | One row per calendar day from 2023-01-01 to 2026-12-31. |
| `dim_product` | table | 8 | One row per product in the catalogue. |
| `dim_sales_rep` | table | 8 | One row per sales representative. |
| `fct_invoice` | table | 26 | One row per invoice issued. |
| `fct_payment` | table | 16 | One row per payment received, keyed to the invoice it settles. |
| `fct_support_ticket` | table | 16 | One row per support ticket raised. |
| `fct_usage_daily` | incremental | 14 | One row per customer per day on which they generated any product usage. |
| `mart_customer_health` | table | 24 | One row per current customer, combining revenue, usage momentum, support load and billing friction into a single churn risk assessment. |

## Notes on the graph

- `dim_customer` is a type 2 slowly-changing dimension. The fact tables resolve
  `customer_sk` point-in-time against it, so a fact is attributed to the customer
  record in force on its own date rather than to the current record.
- `fct_usage_daily` is the only incremental model. It merges on a three-day
  lookback window, so a rerun updates recent days in place instead of rebuilding
  the table or duplicating rows.
- `mart_customer_health` depends on all four fact tables plus `dim_customer`. It
  is the widest node in the graph and the one most affected by an upstream change.
- Interactive lineage with column-level detail is available from the dbt docs
  site: run `make docs` then `cd warehouse && dbt docs serve`.
