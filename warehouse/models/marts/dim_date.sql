-- Calendar spine covering the full data range plus headroom, so joins from any
-- fact table land on a row rather than dropping it.

with spine as (

    select cast(day as date) as date_day
    from generate_series(
        date '2023-01-01',
        date '2026-12-31',
        interval 1 day
    ) as series(day)

),

final as (

    select
        date_day,

        -- ISO numbering: 1 is Monday through 7 is Sunday.
        isodow(date_day) as day_of_week,
        dayname(date_day) as day_name,
        cast(date_trunc('week', date_day) as date) as week_start,
        month(date_day) as month,
        monthname(date_day) as month_name,
        quarter(date_day) as quarter,
        year(date_day) as year,

        -- Fiscal year starts 1 February, so FQ1 is Feb-Apr.
        ((month(date_day) + 10) % 12) // 3 + 1 as fiscal_quarter,

        isodow(date_day) >= 6 as is_weekend,
        date_day = last_day(date_day) as is_month_end,

    from spine

)

select * from final
