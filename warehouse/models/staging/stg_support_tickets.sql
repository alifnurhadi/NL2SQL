with source as (

    select * from {{ source('raw', 'support_tickets') }}

),

renamed as (

    select
        ticket_id,
        customer_id,
        opened_at,
        resolved_at,
        priority,
        category,
        satisfaction_score,
        _ingested_at,

    from source

),

cleaned as (

    select
        trim(ticket_id) as ticket_id,
        trim(customer_id) as customer_id,
        try_cast(opened_at as timestamp) as opened_at,

        -- null resolved_at means the ticket is still open (700 of 4200)
        try_cast(resolved_at as timestamp) as resolved_at,

        lower(trim(priority)) as priority,
        lower(trim(category)) as category,

        -- an unrated ticket stays null rather than becoming a zero, which
        -- would drag every satisfaction average down
        try_cast(satisfaction_score as integer) as satisfaction_score,

        _ingested_at,

    from renamed

),

final as (

    select * from cleaned

)

select * from final
