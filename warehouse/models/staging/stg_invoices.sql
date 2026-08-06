with source as (

    select * from {{ source('raw', 'invoices') }}

),

renamed as (

    select
        invoice_id,
        customer_id,
        subscription_id,
        invoice_date,
        due_date,
        amount,
        currency,
        status,
        _ingested_at,

    from source

),

cleaned as (

    select
        trim(invoice_id) as invoice_id,
        trim(customer_id) as customer_id,
        trim(subscription_id) as subscription_id,

        -- about 10 percent of invoice_date values are dd/mm/yyyy
        {{ parse_mixed_date('invoice_date') }} as invoice_date,
        {{ parse_mixed_date('due_date') }} as due_date,

        cast(try_cast(amount as double) as decimal(18, 2)) as amount,
        upper(trim(currency)) as currency,
        lower(trim(status)) as status,
        _ingested_at,

    from renamed

),

flagged as (

    select
        cleaned.*,

        -- 287 invoices have a non-positive amount. Flag them so downstream
        -- models can exclude them explicitly and anyone can count what was
        -- excluded. Dropping the rows here would hide the problem.
        coalesce(cleaned.amount > 0, false) as is_valid_amount,

        -- 124 invoices point at a customer_id that does not exist. Same
        -- reasoning: keep the row, mark it. The relationship test belongs on
        -- the mart, where the orphans have been resolved.
        customers.customer_id is not null as has_valid_customer,

    from cleaned
    left join {{ ref('stg_customers') }} as customers
        on cleaned.customer_id = customers.customer_id

),

final as (

    select * from flagged

)

select * from final
