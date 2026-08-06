-- The grain of fct_usage_daily is one row per customer per day. Because the model
-- is incremental, this is not a static property of the query: a filter that
-- reprocesses a day without replacing its existing rows would duplicate the
-- grain, and only a rerun would reveal it. This test is what makes the second
-- `dbt run` meaningful.

select
    customer_id,
    usage_date,
    count(*) as rows_at_grain,

from {{ ref('fct_usage_daily') }}
group by customer_id, usage_date
having count(*) > 1
