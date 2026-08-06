-- The defining invariant of an SCD-2 dimension: exactly one open row per natural
-- key. Zero means a customer disappeared from the current view; more than one
-- means overlapping validity windows. A `unique` test on customer_sk cannot catch
-- either, which is why this test exists separately.

select
    customer_id,
    count(*) as current_rows,

from {{ ref('dim_customer') }}
where is_current
group by customer_id
having count(*) <> 1
