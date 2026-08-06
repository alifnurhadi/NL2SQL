-- One row per support ticket, at the grain of stg_support_tickets. Unresolved
-- tickets are kept: they are the population that matters most for churn risk, and
-- filtering them out would make average resolution time look better the worse
-- support actually gets.

with tickets as (

    select * from {{ ref('stg_support_tickets') }}

),

customer_history as (

    select
        customer_sk,
        customer_id,
        valid_from,
        valid_to,

    from {{ ref('dim_customer') }}

),

joined as (

    -- Point-in-time customer key on the day the ticket was opened.
    select
        tickets.*,
        customer_history.customer_sk,

    from tickets
    inner join customer_history
        on tickets.customer_id = customer_history.customer_id
        and cast(tickets.opened_at as date)
            between customer_history.valid_from and customer_history.valid_to

),

final as (

    select
        md5(joined.ticket_id) as ticket_sk,
        joined.ticket_id,
        joined.customer_sk,
        joined.customer_id,
        joined.opened_at,
        cast(joined.opened_at as date) as opened_date,
        joined.resolved_at,
        joined.priority,
        joined.category,
        joined.satisfaction_score,
        joined.resolved_at is not null as is_resolved,

        -- Null rather than zero when the ticket is still open. A zero here would
        -- read as "resolved instantly" and pull every average toward nothing.
        case
            when joined.resolved_at is null then null
            else cast(
                date_diff('minute', joined.opened_at, joined.resolved_at) / 60.0
                as decimal(10, 2)
            )
        end as resolution_hours,

    from joined

)

select * from final
