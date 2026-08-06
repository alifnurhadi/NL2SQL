-- One row per invoice, at the grain of stg_invoices. The customer foreign key is
-- resolved point-in-time against the SCD-2 dimension: an invoice is attributed to
-- the customer record that was in force on its invoice_date, not to whatever the
-- customer looks like today. Revenue by plan tier is only honest that way.
--
-- The point-in-time predicate cannot fan out because dim_customer's validity
-- windows are contiguous and non-overlapping, so at most one row matches any
-- given date. The assert_fct_invoice_no_fanout test pins that invariant.

with invoices as (

    select * from {{ ref('stg_invoices') }}

),

customer_history as (

    select
        customer_sk,
        customer_id,
        valid_from,
        valid_to,

    from {{ ref('dim_customer') }}

),

payment_rollup as (

    -- Settlement facts, needed to age a paid invoice against its due date.
    -- Non-positive payments are excluded from the total but still counted, so a
    -- refund does not silently inflate what was collected.
    select
        invoice_id,
        sum(case when is_valid_amount then amount else 0 end) as amount_paid,
        max(paid_date) as last_payment_date,
        count(*) as payment_count,

    from {{ ref('stg_payments') }}
    group by invoice_id

),

joined as (

    select
        invoices.*,

        -- Null for the 124 invoices whose customer_id has no match at all. The
        -- row is kept and flagged by has_valid_customer rather than dropped,
        -- matching how staging handles the same defect.
        customer_history.customer_sk,

        payment_rollup.amount_paid,
        payment_rollup.last_payment_date,
        coalesce(payment_rollup.payment_count, 0) as payment_count,

    from invoices
    left join customer_history
        on invoices.customer_id = customer_history.customer_id
        and invoices.invoice_date between customer_history.valid_from and customer_history.valid_to
    left join payment_rollup
        on invoices.invoice_id = payment_rollup.invoice_id

),

final as (

    select
        md5(joined.invoice_id) as invoice_sk,
        joined.invoice_id,
        joined.customer_sk,
        joined.customer_id,
        joined.subscription_id,
        joined.invoice_date,
        joined.due_date,
        joined.amount,
        joined.currency,
        joined.status,
        joined.amount_paid,
        joined.last_payment_date,
        joined.payment_count,
        joined.is_valid_amount,
        joined.has_valid_customer,
        joined.status = 'paid' as is_paid,

        -- Aging. A settled invoice is aged against the day it was actually paid,
        -- so an invoice paid 30 days late still reads as 30 days overdue. An
        -- unsettled one is aged against today and keeps growing. Zero means the
        -- invoice was never late, not that it was never due.
        case
            when joined.status = 'paid'
                then greatest(
                    date_diff('day', joined.due_date, coalesce(joined.last_payment_date, current_date)),
                    0
                )
            else greatest(date_diff('day', joined.due_date, current_date), 0)
        end as days_overdue,

    from joined

)

select * from final
