-- The point-in-time join in fct_invoice hits an SCD-2 dimension where a customer
-- can have several rows. If the validity windows ever overlap, or if the join
-- predicate loses its date bound, one invoice matches several dimension rows and
-- the fact silently multiplies its own revenue. Row count against the staging
-- model is the cheapest way to catch that.

with fact as (

    select count(*) as row_count from {{ ref('fct_invoice') }}

),

staged as (

    select count(*) as row_count from {{ ref('stg_invoices') }}

)

select
    fact.row_count as fact_rows,
    staged.row_count as staging_rows,

from fact
cross join staged
where fact.row_count <> staged.row_count
