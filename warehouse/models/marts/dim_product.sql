with products as (

    select * from {{ ref('stg_products') }}

),

final as (

    select
        md5(product_id) as product_sk,
        product_id,
        product_name,
        product_line,
        list_price_monthly,

    from products

)

select * from final
