with source as (

    select * from {{ source('raw', 'subscriptions') }}

),

renamed as (

    select
        subscription_id,
        customer_id,
        product_id,
        plan_tier,
        seats,
        mrr,
        start_date,
        end_date,
        status,
        updated_at,
        _ingested_at,

    from source

),

cleaned as (

    select
        trim(subscription_id) as subscription_id,
        trim(customer_id) as customer_id,
        trim(product_id) as product_id,
        lower(trim(plan_tier)) as plan_tier,
        lower(trim(status)) as status,
        try_cast(seats as integer) as seats,
        cast(try_cast(mrr as double) as decimal(18, 2)) as mrr,
        {{ parse_mixed_date('start_date') }} as start_date,

        -- a null end_date means the subscription is still running, which is a
        -- real fact, not a missing value
        {{ parse_mixed_date('end_date') }} as end_date,

        try_cast(updated_at as timestamp) as updated_at,
        _ingested_at,

    from renamed

),

deduped as (

    -- raw carries 33 duplicate subscription_id rows
    select *
    from cleaned
    qualify row_number() over (partition by subscription_id order by updated_at desc) = 1

),

final as (

    select * from deduped

)

select * from final
