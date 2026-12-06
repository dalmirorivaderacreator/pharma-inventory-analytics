{#-
  Branch manager work list, per branch:
    PENDING_VOUCHER      : vouchers open for > 24 h (the delivering branch must close them)
    SALE_WITHOUT_VOUCHER : recent cross-branch sales invoiced without issuing a voucher
    PHYSICAL_COUNT       : top 15 products with the highest ghost-stock score, for cycle counting
-#}

with ref_ts as (select {{ reference_now() }} as reference_now),

vouchers as (

    select
        'PENDING_VOUCHER'                                          as item_type,
        r.delivering_branch                                        as branch_id,
        r.invoicing_branch                                        as counterpart_branch_id,
        r.product_code,
        r.voucher_id                                                 as reference,
        r.ticket_id,
        r.quantity                                                as units,
        round(r.voucher_hours_open, 1)                            as hours_open,
        r.issued_at,
        (cast(r.issued_at as date) + interval {{ var('voucher_validity_days') }} day) > t.reference_now
                                                                  as miscalibrates_stock_today,
        r.sale_amount
    from {{ ref('int_voucher_reconciliation') }} r, ref_ts t
    where r.classification = 'voucher_pending_close'
      and r.voucher_hours_open > 24
      and r.issued_at >= t.reference_now - interval {{ var('voucher_audit_window_days') }} day

    union all

    select
        'SALE_WITHOUT_VOUCHER', r.delivering_branch, r.invoicing_branch, r.product_code,
        r.ticket_id, r.ticket_id, r.quantity,
        round(date_diff('minute', r.sale_ts, t.reference_now) / 60.0, 1),
        r.sale_ts, true, r.sale_amount
    from {{ ref('int_voucher_reconciliation') }} r, ref_ts t
    where r.classification = 'sale_without_voucher'
      and r.sale_ts >= t.reference_now - interval 30 day

),

vouchers_enriched as (

    select
        v.item_type,
        v.branch_id,
        s.branch_name,
        row_number() over (
            partition by v.branch_id, v.item_type
            order by v.miscalibrates_stock_today desc, v.hours_open desc
        )                                                         as priority_rank,
        v.product_code,
        p.brand_name,
        p.active_ingredient,
        v.reference,
        v.ticket_id,
        v.counterpart_branch_id,
        v.units,
        v.hours_open,
        v.issued_at,
        v.miscalibrates_stock_today,
        cast(null as integer)                                     as system_stock,
        cast(null as integer)                                     as estimated_real_stock,
        cast(null as integer)                                     as ghost_stock_score,
        cast(null as varchar)                                     as reliability_level,
        case
            when v.item_type = 'SALE_WITHOUT_VOUCHER'
                then 'Issue the missing voucher and adjust stock at both branches.'
            when v.miscalibrates_stock_today
                then 'Close the voucher in the system (the box was already handed over) to balance stock.'
            else 'Old voucher: already regularized by a count; close administratively.'
        end                                                       as recommended_action
    from vouchers v
    join {{ ref('dim_products') }} p using (product_code)
    join {{ ref('dim_branches') }} s using (branch_id)

),

count_list as (

    select
        'PHYSICAL_COUNT'                                           as item_type,
        branch_id,
        branch_name,
        row_number() over (partition by branch_id order by ghost_stock_score desc, system_stock desc, product_code) as priority_rank,
        product_code,
        brand_name,
        active_ingredient,
        cast(null as varchar)                                     as reference,
        cast(null as varchar)                                     as ticket_id,
        cast(null as integer)                                     as counterpart_branch_id,
        cast(null as integer)                                     as units,
        cast(null as double)                                      as hours_open,
        cast(null as timestamp)                                   as issued_at,
        cast(null as boolean)                                     as miscalibrates_stock_today,
        system_stock,
        estimated_real_stock,
        ghost_stock_score,
        reliability_level,
        'Physical shelf count and inventory adjustment. Reasons: ' || reasons as recommended_action
    from {{ ref('mart_counter_traffic_light') }}
    where system_stock > 0 and ghost_stock_score > 0

)

select * from vouchers_enriched
union all
select * from count_list
where priority_rank <= 15
