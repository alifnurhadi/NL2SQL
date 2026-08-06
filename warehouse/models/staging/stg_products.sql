with source as (

    select * from {{ source('raw', 'products') }}

),

renamed as (

    select
        product_id,
        product_name,
        product_line,
        cast(list_price_monthly as decimal(12, 2)) as list_price_monthly,

    from source

)

select * from renamed
