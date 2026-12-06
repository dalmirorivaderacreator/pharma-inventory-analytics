{{
    config(
        materialized='incremental',
        unique_key=['snapshot_date', 'branch_id', 'product_code'],
        incremental_strategy='delete+insert'
    )
}}

{#-
  Grain: snapshot_date x branch x product (dense: one row per day).
  Incremental with lookback: the last N days are recomputed, but `history_window_days` are read
  backwards so the window functions (ROWS BETWEEN ...) have full context.
-#}

with bounds as (

    {% if is_incremental() %}
    select cast(max(snapshot_date) - interval {{ var('lookback_days') }} day as date) as write_cutoff
    from {{ this }}
    {% else %}
    select cast('1900-01-01' as date) as write_cutoff
    {% endif %}

),

read_cutoff as (

    select write_cutoff,
           cast(write_cutoff - interval {{ var('history_window_days') }} day as date) as from_date
    from bounds

),

stock as (

    select s.*
    from {{ ref('stg_daily_stock') }} s, read_cutoff c
    where s.snapshot_date >= c.from_date

),

-- Physical counter sales (a pickup at another branch is invoiced at A but leaves from B)
sales_daily as (

    select sale_date as snapshot_date, branch_id, product_code, sum(quantity) as units
    from {{ ref('stg_sales') }}
    where status = 'invoiced' and not is_pickup_other_branch
    group by 1, 2, 3

),

-- Deliveries confirmed by a closed voucher (count as a confirmed sale of the delivering branch)
deliveries_daily as (

    select close_date as snapshot_date, delivering_branch as branch_id, product_code, sum(quantity) as units
    from {{ ref('stg_internal_vouchers') }}
    where voucher_status = 'closed'
    group by 1, 2, 3

),

rejections_daily as (

    select request_date as snapshot_date, supplying_branch as branch_id, product_code, count(*) as rechazos
    from {{ ref('stg_cart_orders') }}
    where status = 'rejected_no_stock'
    group by 1, 2, 3

),

-- An open voucher consumes the delivering branch's theoretical stock while it is in effect:
--   closed  -> from the issue date until the closing day (exclusive)
--   pending -> for up to `voucher_validity_days` days (then assumed regularized by a physical count)
voucher_effect as (

    select
        v.delivering_branch as branch_id,
        v.product_code,
        v.quantity,
        v.issue_date as from_date,
        case when v.voucher_status = 'closed'
             then v.close_date
             else cast(v.issue_date + interval {{ var('voucher_validity_days') }} day as date)
        end as until_date
    from {{ ref('stg_internal_vouchers') }} v
),

voucher_days as (

    select branch_id, product_code, cast(d as date) as snapshot_date, sum(quantity) as units_committed
    from (
        select e.branch_id, e.product_code, e.quantity,
               unnest(range(cast(greatest(e.from_date, c.from_date) as timestamp), cast(e.until_date as timestamp), interval 1 day)) as d
        from voucher_effect e, read_cutoff c
        where e.until_date > c.from_date
    )
    group by 1, 2, 3

),

base as (

    select
        s.snapshot_date,
        s.branch_id,
        s.product_code,
        s.theoretical_stock,
        coalesce(v.units, 0)                          as units_sold,
        coalesce(e.units, 0)                          as units_delivered_voucher,
        coalesce(v.units, 0) + coalesce(e.units, 0) as units_confirmed,
        coalesce(r.rechazos, 0)                          as cart_rejections,
        coalesce(vd.units_committed, 0)           as units_committed_pending_vouchers
    from stock s
    left join sales_daily   v  using (snapshot_date, branch_id, product_code)
    left join deliveries_daily e  using (snapshot_date, branch_id, product_code)
    left join rejections_daily r  using (snapshot_date, branch_id, product_code)
    left join voucher_days   vd using (snapshot_date, branch_id, product_code)

),

windows as (

    select
        *,
        lag(theoretical_stock) over w                                         as prev_day_theoretical_stock,
        max(case when units_confirmed > 0 then snapshot_date end)
            over (w_orden rows between {{ var('history_window_days') }} preceding and current row)
                                                                          as last_sale_date,
        sum(cart_rejections) over (w_orden rows between 14 preceding and current row)
                                                                          as cart_rejections_last_15d,
        sum(units_confirmed) over (w_orden rows between 1 preceding and current row)
                                                                          as units_confirmed_48h,
        -- "group" that increments on every day with a rejection: lets us look at stock since the last rejection
        sum(cart_rejections) over (w_orden rows between unbounded preceding and current row)
                                                                          as rejection_group
    from base
    window
        w_orden as (partition by branch_id, product_code order by snapshot_date),
        w       as (partition by branch_id, product_code order by snapshot_date)

),

final as (

    select
        *,
        min(theoretical_stock) over (
            partition by branch_id, product_code, rejection_group
            order by snapshot_date rows between unbounded preceding and current row
        ) as min_stock_since_last_rejection
    from windows

)

select
    f.snapshot_date,
    f.branch_id,
    f.product_code,
    f.theoretical_stock,
    f.prev_day_theoretical_stock,
    f.theoretical_stock - f.prev_day_theoretical_stock                          as daily_stock_change,
    f.units_sold,
    f.units_delivered_voucher,
    f.units_confirmed,
    f.units_confirmed_48h,
    f.last_sale_date,
    coalesce(date_diff('day', f.last_sale_date, f.snapshot_date), {{ var('history_window_days') + 1 }})
                                                                            as days_since_last_sale,
    f.cart_rejections,
    f.cart_rejections_last_15d,
    -- recent rejection and theoretical stock never dropped to 0 since then => nobody adjusted the inventory
    (f.cart_rejections_last_15d > 0 and f.min_stock_since_last_rejection >= 1)
                                                                            as rejection_without_adjustment_15d,
    f.units_committed_pending_vouchers,
    greatest(0, f.theoretical_stock - f.units_committed_pending_vouchers) as estimated_real_stock
from final f, bounds l
where f.snapshot_date >= l.write_cutoff
