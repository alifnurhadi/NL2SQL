-- One row per payment. The invoice foreign key is taken from fct_invoice rather
-- than recomputed from invoice_id, so the two facts cannot drift apart if the
-- surrogate key formula ever changes.

with payments as (

    select * from {{ ref('stg_payments') }}

),

invoices as (

    select
        invoice_sk,
        invoice_id,
        customer_id,
        invoice_date,

    from {{ ref('fct_invoice') }}

),

joined as (

    select
        payments.*,
        invoices.invoice_sk,

        -- Carried down from the invoice so payment volume can be sliced by
        -- customer without a second join. Every payment in the source resolves
        -- to an invoice, so this is never null in practice.
        invoices.customer_id,
        invoices.invoice_date,

    from payments
    inner join invoices
        on payments.invoice_id = invoices.invoice_id

),

final as (

    select
        md5(joined.payment_id) as payment_sk,
        joined.payment_id,
        joined.invoice_sk,
        joined.invoice_id,
        joined.customer_id,
        joined.paid_date,
        joined.amount,
        joined.method,
        joined.is_valid_amount,

        -- Negative means the payment landed before the invoice date, which the
        -- source does produce. Kept visible rather than clamped.
        date_diff('day', joined.invoice_date, joined.paid_date) as days_to_payment,

    from joined

)

select * from final
