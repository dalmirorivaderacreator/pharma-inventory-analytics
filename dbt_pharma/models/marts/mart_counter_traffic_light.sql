{#- Snapshot of the latest available day: live lookup for the seller. -#}

with last_day as (
    select max(snapshot_date) as snapshot_date from {{ ref('int_stock_rotation_metrics') }}
),

detail as (

    select
        m.snapshot_date,
        m.branch_id,
        s.branch_name,
        m.product_code,
        p.brand_name,
        p.active_ingredient,
        p.presentation,
        p.rotation_category,
        m.theoretical_stock                              as system_stock,
        m.estimated_real_stock,
        m.last_sale_date                         as last_sale,
        m.days_since_last_sale,
        m.cart_rejections_last_15d,
        m.rejection_without_adjustment_15d,
        m.units_committed_pending_vouchers,
        m.units_confirmed_48h,
        {{ calculate_ghost_stock_score(
            'm.rejection_without_adjustment_15d', 'm.theoretical_stock', 'm.days_since_last_sale',
            'p.rotation_category', 'm.units_committed_pending_vouchers',
            'm.units_confirmed_48h') }}         as ghost_stock_score
    from {{ ref('int_stock_rotation_metrics') }} m
    join last_day u using (snapshot_date)
    join {{ ref('dim_products') }} p using (product_code)
    join {{ ref('dim_branches') }} s using (branch_id)

)

select
    *,
    case
        when system_stock <= 0    then '⚪ NO STOCK IN SYSTEM'
        when ghost_stock_score >= 60 then '🔴 PROBABLE GHOST STOCK'
        when ghost_stock_score >= 30 then '🟡 MEDIUM RISK (CRITICAL ZONE)'
        else '🟢 RELIABLE STOCK'
    end as reliability_level,
    case
        when system_stock <= 0    then 'No stock in system. Offer an alternative by active ingredient.'
        when ghost_stock_score >= 60 then 'Do not add to the cart or invoice. Offer an alternative by active ingredient.'
        when ghost_stock_score >= 30 then 'Phone the branch before adding to the cart or issuing a voucher.'
        else 'OK to order via cart, invoice and issue ticket photo + voucher.'
    end as seller_action,
    concat_ws(' | ',
        case when rejection_without_adjustment_15d then 'Cart rejection without inventory adjustment' end,
        case when system_stock between 1 and 3
              and ((rotation_category = 'high' and days_since_last_sale > 20)
                or (rotation_category = 'medium' and days_since_last_sale > 45))
             then 'Critical zone, no sales for ' || days_since_last_sale || ' days' end,
        case when units_committed_pending_vouchers > 0
             then units_committed_pending_vouchers || ' units in unclosed vouchers' end,
        case when units_confirmed_48h > 0 then 'Confirmed sales in last 48 h (-)' end
    ) as reasons
from detail
