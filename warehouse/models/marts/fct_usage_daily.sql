{{ config(
    materialized='incremental',
    unique_key=['customer_id', 'usage_date'],
    incremental_strategy=var('usage_incremental_strategy', 'merge')
) }}

-- Daily usage rollup, one row per customer per day they were active. Days with no
-- events produce no row; join through dim_date if a dense series is needed.
--
-- Why merge, and when to switch to delete+insert
-- ----------------------------------------------
-- The default is `merge`: match the incoming batch against the target on
-- (customer_id, usage_date), update the days that already exist, insert the ones
-- that do not. It is idempotent by construction -- rerunning the same batch
-- converges on the same table rather than growing it -- and it touches only the
-- rows that actually changed, so the target is never briefly missing rows that
-- are about to be reinserted. DuckDB executes it as a native MERGE INTO.
--
-- delete+insert is the better tool for the opposite shape of work: a large
-- backfill or a whole-partition replacement, where the incoming batch covers
-- essentially every row in range and matching row-by-row is wasted effort. There
-- a bulk delete of the range followed by a bulk insert is the cheaper plan. It is
-- equally idempotent at the grain, but it is not atomic in the same way -- the
-- deleted range is absent until the insert lands -- which is a fine trade for a
-- backfill and a poor one for an incremental tick.
--
-- The strategy is a var rather than a hardcoded string so a backfill can pick the
-- other plan without editing the model:
--
--     dbt run --select fct_usage_daily --full-refresh
--     dbt run --select fct_usage_daily --vars '{usage_incremental_strategy: delete+insert}'
--
-- Late-arriving data, and why the filter is >= with a lookback rather than >
-- ---------------------------------------------------------------------------
-- The obvious incremental filter is `where usage_date > (select max(usage_date)
-- from this)`. It is also wrong in a way that does not announce itself. Once
-- 2026-08-01 has been processed, the watermark sits at 2026-08-01, and any event
-- for 2026-08-01 that lands afterwards -- a delayed batch, a client that buffered
-- offline, a backfill from a broken collector -- is never read again. The day's
-- totals stay permanently short, nothing errors, and the only symptom is a number
-- that quietly disagrees with the source.
--
-- The standard mitigation is a lookback window: reprocess the last N days on
-- every run instead of only what is strictly newer than the watermark. That is
-- what is implemented below, with N = 3. It works because the model recomputes
-- each day's aggregate from scratch over the whole day's events and then resolves
-- the batch against the target by key -- merge updating the day in place,
-- delete+insert replacing it -- so reprocessing is idempotent rather than
-- additive. The same filter under an append strategy would duplicate the grain
-- every single run, which is the pairing to watch for: a lookback window is only
-- safe when the write is keyed.
--
-- The tradeoff is a real one in both directions. The lookback costs three extra
-- days of scan and rewrite on every run, which is cheap here and is not cheap on
-- a billion-row table. And it only moves the cliff: an event arriving four days
-- late is still lost. Choosing N means knowing the arrival-delay distribution of
-- the source, not picking a round number. Sources without a bounded delay need a
-- different design -- an event-time watermark carried in the source itself, or a
-- periodic full refresh to reconcile the drift.

with usage_events as (

    select
        customer_id,
        event_date,
        event_type,
        event_count,

    from {{ ref('stg_usage_events') }}

    {% if is_incremental() %}
    -- Lookback window, per the note above. `>` alone here would be the bug.
    where event_date >= (
        select coalesce(max(usage_date), date '1900-01-01') - interval '3 days'
        from {{ this }}
    )
    {% endif %}

),

daily as (

    select
        customer_id,
        event_date as usage_date,

        sum(event_count) as event_count_total,
        count(distinct event_type) as active_event_types,

        sum(case when event_type = 'api_call' then event_count else 0 end) as api_call_events,
        sum(case when event_type = 'dashboard_view' then event_count else 0 end) as dashboard_view_events,
        sum(case when event_type = 'export' then event_count else 0 end) as export_events,
        sum(case when event_type = 'login' then event_count else 0 end) as login_events,
        sum(case when event_type = 'query_run' then event_count else 0 end) as query_run_events,

    from usage_events
    group by customer_id, event_date

),

customer_history as (

    select
        customer_sk,
        customer_id,
        valid_from,
        valid_to,

    from {{ ref('dim_customer') }}

),

final as (

    -- Point-in-time customer key, so usage is attributed to the tier the customer
    -- was actually on that day. Note this inherits the same late-arrival caveat:
    -- a tier change backdated into a window already processed does not rewrite
    -- the keys of rows outside the lookback.
    select
        daily.customer_id,
        daily.usage_date,
        customer_history.customer_sk,
        daily.event_count_total,
        daily.active_event_types,
        daily.api_call_events,
        daily.dashboard_view_events,
        daily.export_events,
        daily.login_events,
        daily.query_run_events,

    from daily
    inner join customer_history
        on daily.customer_id = customer_history.customer_id
        and daily.usage_date between customer_history.valid_from and customer_history.valid_to

)

select * from final
