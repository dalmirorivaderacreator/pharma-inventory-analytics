{{
    config(
        materialized='incremental',
        unique_key='ticket_id',
        incremental_strategy='delete+insert'
    )
}}

{#- Matches cross-branch sales (pickup at another branch) with their internal voucher and cart order. -#}

with sales as (

    select v.*, p.unit_price
    from {{ ref('stg_sales') }} v
    join {{ ref('stg_products') }} p using (product_code)
    where v.is_pickup_other_branch
      and v.status = 'invoiced'

),

vouchers as (

    select * from {{ ref('stg_internal_vouchers') }}

),

-- Accepted order that originated the sale when there is no voucher (match by branches, product and a 30-min window)
order_by_match as (

    select v.ticket_id, c.order_id
    from sales v
    join {{ ref('stg_cart_orders') }} c
      on c.requesting_branch = v.branch_id
     and c.supplying_branch  = v.pickup_branch_id
     and c.product_code         = v.product_code
     and c.status = 'accepted'
     and v.ticket_ts between c.responded_at and c.responded_at + interval 30 minute
    qualify row_number() over (partition by v.ticket_id order by c.responded_at desc) = 1

),

joined as (

    select
        v.ticket_id,
        v.sale_date,
        v.ticket_ts                                      as sale_ts,
        v.branch_id                                     as invoicing_branch,
        v.pickup_branch_id                              as delivering_branch,
        v.product_code,
        v.quantity,
        cast(v.quantity * v.unit_price as decimal(14, 2)) as sale_amount,
        va.voucher_id,
        va.voucher_status,
        va.issued_at,
        va.closed_at,
        va.close_date,
        va.hours_open                                  as voucher_hours_open,
        coalesce(va.cart_order_id, pm.order_id)      as cart_order_id,
        case
            when va.voucher_id is null              then 'sale_without_voucher'
            when va.voucher_status = 'closed'      then 'balanced_ok'
            else                                      'voucher_pending_close'
        end                                               as classification
    from sales v
    left join vouchers va           on va.sale_ticket_id = v.ticket_id
    left join order_by_match pm on pm.ticket_id = v.ticket_id

)

select
    c.*,
    -- pending voucher: the invoicing branch goes negative and the delivering branch keeps ghost stock
    case when classification <> 'balanced_ok' then quantity else 0 end as units_miscalibrated,
    ped.on_screen_theoretical_stock,
    ped.response_time_minutes
from joined c
left join {{ ref('stg_cart_orders') }} ped on ped.order_id = c.cart_order_id

{% if is_incremental() %}
-- lookback: reprocess recent sales and vouchers that closed recently (late status change)
where greatest(c.sale_date, coalesce(c.close_date, c.sale_date))
      >= (select max(sale_date) from {{ this }}) - interval {{ var('lookback_days') }} day
{% endif %}
