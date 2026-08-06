-- The wide, business-facing customer model. One row per current customer, joining
-- revenue, usage momentum, support load and billing friction into the single
-- table most natural-language questions will land on.
--
-- Every "as of" date in this model is derived from the warehouse itself -- the
-- latest usage_date in fct_usage_daily -- and never from current_date. A demo
-- pinned to current_date decays: the dataset stops moving, today keeps moving,
-- and within a month every customer reads as dormant and the churn cohort
-- dissolves. Deriving the anchor from the data keeps the answers stable.

with as_of as (

    select max(usage_date) as as_of_date from {{ ref('fct_usage_daily') }}

),

customers as (

    -- Current slice of the SCD-2 dimension. The historical rows stay in
    -- dim_customer for point-in-time joins; this mart is a snapshot of now.
    select
        customer_sk,
        customer_id,
        customer_name,
        plan_tier,
        industry,
        region,
        country,
        employee_count,
        signup_date,
        account_manager_id,

    from {{ ref('dim_customer') }}
    where is_current

),

revenue as (

    select
        customer_id,

        -- Only active subscriptions carry revenue. Paused and churned ones are
        -- excluded from MRR but still count toward customer_since, because a
        -- customer who churned a product was still a customer from the day they
        -- first bought one.
        sum(case when status = 'active' then mrr else 0 end) as mrr,
        min(start_date) as first_subscription_date,

    from {{ ref('stg_subscriptions') }}
    group by customer_id

),

usage as (

    -- Trends compare two adjacent windows of equal length. The denominator is the
    -- window length in calendar days, not the number of days the customer was
    -- active, and that choice is the whole point: a customer who drops from 30
    -- active days to 3 has collapsed, but their average per *active* day may not
    -- have moved at all. Dividing by the fixed window is what makes the decline
    -- visible.
    select
        fct_usage_daily.customer_id,
        max(fct_usage_daily.usage_date) as last_usage_date,

        sum(case
            when fct_usage_daily.usage_date > as_of.as_of_date - 30
            then fct_usage_daily.event_count_total else 0
        end) / 30.0 as avg_daily_events_last_30d,

        sum(case
            when fct_usage_daily.usage_date <= as_of.as_of_date - 30
             and fct_usage_daily.usage_date > as_of.as_of_date - 60
            then fct_usage_daily.event_count_total else 0
        end) / 30.0 as avg_daily_events_prior_30d,

        sum(case
            when fct_usage_daily.usage_date > as_of.as_of_date - 90
            then fct_usage_daily.event_count_total else 0
        end) / 90.0 as avg_daily_events_last_90d,

        sum(case
            when fct_usage_daily.usage_date <= as_of.as_of_date - 90
             and fct_usage_daily.usage_date > as_of.as_of_date - 180
            then fct_usage_daily.event_count_total else 0
        end) / 90.0 as avg_daily_events_prior_90d,

    from {{ ref('fct_usage_daily') }}
    cross join as_of
    group by fct_usage_daily.customer_id

),

tickets as (

    select
        fct_support_ticket.customer_id,

        count(*) filter (where not fct_support_ticket.is_resolved) as open_tickets,

        count(*) filter (
            where fct_support_ticket.opened_date > as_of.as_of_date - 90
        ) as tickets_last_90d,

        avg(fct_support_ticket.resolution_hours) as avg_ticket_resolution_hours,

        -- avg already skips nulls, so unrated tickets neither count as zero nor
        -- poison the average. A customer with no rated ticket at all stays null,
        -- which is different from a customer rated badly.
        avg(fct_support_ticket.satisfaction_score) as avg_satisfaction_score,

    from {{ ref('fct_support_ticket') }}
    cross join as_of
    group by fct_support_ticket.customer_id

),

invoicing as (

    select
        fct_invoice.customer_id,

        count(*) filter (
            where not fct_invoice.is_paid
              and fct_invoice.due_date < as_of.as_of_date
        ) as invoice_overdue_count,

        -- Non-positive invoice amounts are a known source defect. Including them
        -- would let a bad row net down a real outstanding balance, so the sum
        -- takes only the amounts staging judged valid.
        sum(case
            when not fct_invoice.is_paid
             and fct_invoice.due_date < as_of.as_of_date
             and fct_invoice.is_valid_amount
            then fct_invoice.amount else 0
        end) as overdue_amount,

    from {{ ref('fct_invoice') }}
    cross join as_of
    group by fct_invoice.customer_id

),

joined as (

    -- Left joins throughout: a customer with no subscription, no ticket or no
    -- usage is still a customer and still belongs in this table.
    select
        customers.*,
        as_of.as_of_date,

        coalesce(revenue.mrr, 0) as mrr,
        coalesce(revenue.first_subscription_date, customers.signup_date) as customer_since,

        usage.last_usage_date,
        usage.avg_daily_events_last_30d,
        usage.avg_daily_events_prior_30d,
        usage.avg_daily_events_last_90d,
        usage.avg_daily_events_prior_90d,

        coalesce(tickets.open_tickets, 0) as open_tickets,
        coalesce(tickets.tickets_last_90d, 0) as tickets_last_90d,
        tickets.avg_ticket_resolution_hours,
        tickets.avg_satisfaction_score,

        coalesce(invoicing.invoice_overdue_count, 0) as invoice_overdue_count,
        coalesce(invoicing.overdue_amount, 0) as overdue_amount,

    from customers
    cross join as_of
    left join revenue
        on customers.customer_id = revenue.customer_id
    left join usage
        on customers.customer_id = usage.customer_id
    left join tickets
        on customers.customer_id = tickets.customer_id
    left join invoicing
        on customers.customer_id = invoicing.customer_id

),

measured as (

    select
        joined.*,

        joined.mrr * 12 as arr,

        -- Null when the prior window had no activity to compare against. A ratio
        -- against zero is undefined, not a 100 percent drop, and coalescing it to
        -- zero would read as "flat" on exactly the customers who just arrived.
        (joined.avg_daily_events_last_30d - joined.avg_daily_events_prior_30d)
            / nullif(joined.avg_daily_events_prior_30d, 0) as usage_trend_30d,

        (joined.avg_daily_events_last_90d - joined.avg_daily_events_prior_90d)
            / nullif(joined.avg_daily_events_prior_90d, 0) as usage_trend_90d,

        -- Measured against the warehouse anchor, so it does not drift with the
        -- calendar. Falls back to the signup date for a customer who has never
        -- produced a usage event at all.
        date_diff(
            'day',
            coalesce(joined.last_usage_date, joined.customer_since),
            joined.as_of_date
        ) as days_since_last_activity,

    from joined

),

scored as (

    -- Rules-based churn score. Five weighted boolean signals summing to at most
    -- 100. Each term is a case expression rather than a cast boolean so that a
    -- null signal contributes nothing instead of nulling the whole score.
    select
        measured.*,

        (
            case when measured.usage_trend_90d < -0.20 then 30 else 0 end
          + case when measured.days_since_last_activity > 14 then 20 else 0 end
          + case when measured.invoice_overdue_count > 0 then 20 else 0 end
          + case when measured.tickets_last_90d > 5 then 15 else 0 end
          + case when measured.avg_satisfaction_score < 3.0 then 15 else 0 end
        ) as churn_risk_score,

    from measured

),

final as (

    select
        scored.customer_sk,
        scored.customer_id,
        scored.customer_name,
        scored.plan_tier,
        scored.industry,
        scored.region,
        scored.country,
        scored.employee_count,
        scored.account_manager_id,
        scored.as_of_date,

        scored.customer_since,
        scored.mrr,
        scored.arr,

        scored.usage_trend_30d,
        scored.usage_trend_90d,
        scored.last_usage_date,
        scored.days_since_last_activity,

        scored.open_tickets,
        scored.tickets_last_90d,
        scored.avg_ticket_resolution_hours,
        scored.avg_satisfaction_score,

        scored.invoice_overdue_count,
        scored.overdue_amount,

        scored.churn_risk_score,

        case
            when scored.churn_risk_score >= 60 then 'high'
            when scored.churn_risk_score >= 30 then 'medium'
            else 'low'
        end as churn_risk_band,

    from scored

)

select * from final
