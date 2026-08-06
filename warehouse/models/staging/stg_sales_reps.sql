with source as (

    select * from {{ source('raw', 'sales_reps') }}

),

renamed as (

    select
        rep_id,
        rep_name,
        region,
        hire_date,
        _ingested_at,

    from source

),

cleaned as (

    select
        trim(rep_id) as rep_id,
        {{ initcap('rep_name') }} as rep_name,
        coalesce(nullif(lower(trim(region)), ''), 'unknown') as region,
        {{ parse_mixed_date('hire_date') }} as hire_date,
        _ingested_at,

    from renamed

),

final as (

    select * from cleaned

)

select * from final
