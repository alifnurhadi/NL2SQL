with source as (

    select * from {{ source('raw', 'products') }}

),

renamed as (

    select
        product_id,
        product_name,
        product_line,
        list_price_monthly,
        _ingested_at,

    from source

),

cleaned as (

    select
        trim(product_id) as product_id,
        trim(product_name) as product_name,
        lower(trim(product_line)) as product_line,
        cast(try_cast(list_price_monthly as double) as decimal(18, 2)) as list_price_monthly,
        _ingested_at,

    from renamed

),

final as (

    select * from cleaned

)

select * from final
