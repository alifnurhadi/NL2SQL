-- Slowly-changing dimension, type 2, tracking plan_tier over time.
--
-- The grain is one row per customer per period during which their tier held
-- steady. A customer who upgrades from growth to enterprise has two rows: the
-- growth row closed the day before the upgrade, and an open enterprise row.
-- customer_id is therefore NOT unique here; customer_sk is.

with customers as (

    select * from {{ ref('stg_customers') }}

),

subscriptions as (

    select * from {{ ref('stg_subscriptions') }}

),

tier_observations as (

    -- One tier reading per customer per date a subscription took effect. Two
    -- subscriptions starting on the same day cannot disagree about the tier in
    -- force, so the day collapses to a single observation. Allowing both through
    -- would open a validity window of negative length.
    select
        subscriptions.customer_id,
        subscriptions.start_date as effective_date,
        subscriptions.plan_tier,

    from subscriptions
    inner join customers
        on subscriptions.customer_id = customers.customer_id
    where subscriptions.start_date is not null
    qualify row_number() over (
        partition by subscriptions.customer_id, subscriptions.start_date
        order by subscriptions.subscription_id desc
    ) = 1

),

first_observed_tier as (

    select
        customer_id,
        plan_tier,

    from tier_observations
    qualify row_number() over (
        partition by customer_id
        order by effective_date
    ) = 1

),

signup_observations as (

    -- Every customer is on some tier from the day they sign up, including those
    -- who never appear in the subscription book. Without this seed those
    -- customers would produce no dimension row at all and fail the
    -- one-current-row-per-customer test.
    select
        customers.customer_id,
        customers.signup_date as effective_date,
        coalesce(first_observed_tier.plan_tier, customers.plan_tier) as plan_tier,

    from customers
    left join first_observed_tier
        on customers.customer_id = first_observed_tier.customer_id

),

observations as (

    select customer_id, effective_date, plan_tier from signup_observations

    union all

    select customer_id, effective_date, plan_tier from tier_observations

),

per_effective_date as (

    -- Collapses the signup seed against a subscription starting the same day.
    select
        customer_id,
        effective_date,
        plan_tier,

    from observations
    qualify row_number() over (
        partition by customer_id, effective_date
        order by plan_tier
    ) = 1

),

with_previous_tier as (

    select
        customer_id,
        effective_date,
        plan_tier,
        lag(plan_tier) over (
            partition by customer_id
            order by effective_date
        ) as previous_tier,

    from per_effective_date

),

changes as (

    -- Only a genuine move opens a new row. A repeated reading of the tier already
    -- in force belongs to the row that is currently open.
    select
        customer_id,
        effective_date,
        plan_tier,

    from with_previous_tier
    where previous_tier is null
       or plan_tier <> previous_tier

),

windowed as (

    select
        customer_id,
        plan_tier,
        effective_date as valid_from,

        -- A row stays valid up to the day before the next change. The open row
        -- gets the far-future sentinel rather than null, so range predicates like
        -- `between valid_from and valid_to` need no special case for it.
        coalesce(
            lead(effective_date) over (
                partition by customer_id
                order by effective_date
            ) - 1,
            date '9999-12-31'
        ) as valid_to,

    from changes

),

final as (

    select
        md5(windowed.customer_id || '-' || cast(windowed.valid_from as varchar)) as customer_sk,
        windowed.customer_id,
        customers.customer_name,
        customers.industry,
        customers.region,
        customers.country,
        customers.employee_count,
        customers.signup_date,
        windowed.plan_tier,
        customers.account_manager_id,
        windowed.valid_from,
        windowed.valid_to,
        windowed.valid_to = date '9999-12-31' as is_current,

    from windowed
    inner join customers
        on windowed.customer_id = customers.customer_id

)

select * from final
