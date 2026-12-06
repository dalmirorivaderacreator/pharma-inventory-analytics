{#- Daily metrics per requesting -> supplying branch pair. -#}

with orders as (

    select
        c.*,
        p.rotation_category,
        m.theoretical_stock                                  as prev_day_stock,
        m.rejection_without_adjustment_15d                         as rejection_without_adjustment_prev,
        m.days_since_last_sale                        as days_without_sale_prev,
        m.units_committed_pending_vouchers        as committed_prev,
        m.units_confirmed_48h                       as confirmed_48h_prev
    from {{ ref('stg_cart_orders') }} c
    join {{ ref('dim_products') }} p using (product_code)
    left join {{ ref('int_stock_rotation_metrics') }} m
      on m.snapshot_date  = c.request_date - interval 1 day
     and m.branch_id = c.supplying_branch
     and m.product_code = c.product_code

),

orders_scored as (

    select
        *,
        {{ calculate_ghost_stock_score(
            'coalesce(rejection_without_adjustment_prev, false)', 'coalesce(prev_day_stock, 0)',
            'coalesce(days_without_sale_prev, 0)', 'rotation_category',
            'coalesce(committed_prev, 0)', 'coalesce(confirmed_48h_prev, 0)') }} as prior_score
    from orders

),

cart_daily as (

    select
        request_date                                                       as metric_date,
        requesting_branch,
        supplying_branch,
        count(*)                                                              as total_orders,
        count(*) filter (where status = 'accepted')                           as accepted_orders,
        count(*) filter (where status = 'rejected_no_stock')                as rejected_no_stock_orders,
        count(*) filter (where status = 'cancelled_timeout')               as cancelled_timeout_orders,
        count(*) filter (where is_critical_zone)                               as critical_zone_orders,
        count(*) filter (where status = 'rejected_no_stock' and is_critical_zone) as critical_zone_rejections,
        -- avoidable: the traffic light (score >= 30) would have warned the seller before loading the order
        count(*) filter (where status = 'rejected_no_stock' and prior_score >= 30) as avoidable_rejections,
        sum(response_time_minutes)                                         as total_wait_minutes,
        avg(response_time_minutes)                                         as avg_wait_minutes
    from orders_scored
    group by 1, 2, 3

),

rescued as (

    select
        sale_date                              as metric_date,
        invoicing_branch                         as requesting_branch,
        delivering_branch                         as supplying_branch,
        count(*)                                 as rescued_tickets,
        sum(sale_amount)                         as rescued_sales_amount
    from {{ ref('int_voucher_reconciliation') }}
    group by 1, 2, 3

)

select
    c.*,
    round(c.accepted_orders * 1.0 / c.total_orders, 4)                   as acceptance_rate,
    round(c.rejected_no_stock_orders * 1.0 / c.total_orders, 4)        as ghost_stock_rejection_rate,
    coalesce(r.rescued_tickets, 0)                                         as rescued_tickets,
    coalesce(r.rescued_sales_amount, 0)                                    as rescued_sales_amount
from cart_daily c
left join rescued r using (metric_date, requesting_branch, supplying_branch)
