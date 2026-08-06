with source as (

    select * from {{ source('raw', 'usage_events') }}

),

renamed as (

    select
        event_id,
        customer_id,
        event_date,
        event_type,
        event_count,
        _ingested_at,

    from source

),

cleaned as (

    select
        trim(event_id) as event_id,
        trim(customer_id) as customer_id,
        {{ parse_mixed_date('event_date') }} as event_date,
        lower(trim(event_type)) as event_type,
        try_cast(event_count as integer) as event_count,
        _ingested_at,

    from renamed

),

final as (

    select * from cleaned

)

select * from final
