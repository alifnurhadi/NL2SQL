with source as (

    select * from {{ source('raw', 'customers') }}

),

renamed as (

    select
        customer_id,
        customer_name,
        industry,
        region,
        country,
        employee_count,
        signup_date,
        plan_tier,
        account_manager_id,
        updated_at,
        _ingested_at,

    from source

),

cleaned as (

    select
        trim(customer_id) as customer_id,
        {{ initcap('customer_name') }} as customer_name,

        -- categoricals arrive with mixed casing and padding; normalize, then
        -- label the genuinely missing ones instead of leaving a null category
        coalesce(nullif(lower(trim(industry)), ''), 'unknown') as industry,
        coalesce(nullif(lower(trim(region)), ''), 'unknown') as region,
        lower(trim(country)) as country,
        lower(trim(plan_tier)) as plan_tier,

        -- an unknown headcount stays null: inventing a number would corrupt
        -- every average built on top of it
        try_cast(employee_count as integer) as employee_count,

        {{ parse_mixed_date('signup_date') }} as signup_date,
        trim(account_manager_id) as account_manager_id,
        try_cast(updated_at as timestamp) as updated_at,
        _ingested_at,

    from renamed

),

deduped as (

    -- raw carries 24 duplicate customer_id rows; keep the most recently
    -- updated version of each
    select *
    from cleaned
    qualify row_number() over (partition by customer_id order by updated_at desc) = 1

),

final as (

    select * from deduped

)

select * from final
