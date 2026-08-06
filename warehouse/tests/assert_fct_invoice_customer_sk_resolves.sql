-- customer_sk is nullable in fct_invoice, but only for one reason: the invoice
-- names a customer_id that does not exist in the source at all, which staging
-- already flagged as has_valid_customer = false. Any other null means the
-- point-in-time join missed a date it should have covered -- a gap in the SCD-2
-- validity windows, or an invoice dated before its customer's first window opens.
-- A plain not_null test cannot express that distinction, so it lives here.

select
    invoice_id,
    customer_id,
    invoice_date,
    has_valid_customer,
    customer_sk,

from {{ ref('fct_invoice') }}
where (customer_sk is null) <> (has_valid_customer = false)
