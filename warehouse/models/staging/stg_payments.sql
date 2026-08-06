with source as (

    select * from {{ source('raw', 'payments') }}

),

renamed as (

    select
        payment_id,
        invoice_id,
        paid_date,
        amount,
        method,
        _ingested_at,

    from source

),

cleaned as (

    select
        trim(payment_id) as payment_id,
        trim(invoice_id) as invoice_id,
        {{ parse_mixed_date('paid_date') }} as paid_date,
        cast(try_cast(amount as double) as decimal(18, 2)) as amount,
        lower(trim(method)) as method,
        _ingested_at,

    from renamed

),

flagged as (

    select
        *,

        -- 227 payments have a non-positive amount; keep and flag, as with invoices
        coalesce(amount > 0, false) as is_valid_amount,

    from cleaned

),

final as (

    select * from flagged

)

select * from final
