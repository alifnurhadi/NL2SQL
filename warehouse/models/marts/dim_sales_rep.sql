with sales_reps as (

    select * from {{ ref('stg_sales_reps') }}

),

final as (

    select
        md5(rep_id) as sales_rep_sk,
        rep_id,
        rep_name,
        region,
        hire_date,

    from sales_reps

)

select * from final
