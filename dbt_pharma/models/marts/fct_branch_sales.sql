{{
    config(
        materialized='incremental',
        unique_key=['sale_date', 'branch_id', 'product_code'],
        incremental_strategy='delete+insert'
    )
}}

select
    v.sale_date,
    v.branch_id,
    v.product_code,
    count(*)                                                                          as tickets,
    sum(v.quantity)                                                                   as units,
    sum(v.quantity * p.unit_price)                                               as sales_amount,
    sum(case when v.is_pickup_other_branch then v.quantity else 0 end)               as pickup_other_branch_units,
    sum(case when v.is_pickup_other_branch then v.quantity * p.unit_price else 0 end)
                                                                                      as pickup_other_branch_amount,
    sum(case when v.sale_type = 'health_insurance' then v.quantity * p.unit_price else 0 end)
                                                                                      as health_insurance_amount
from {{ ref('stg_sales') }} v
join {{ ref('dim_products') }} p using (product_code)
where v.status = 'invoiced'
{% if is_incremental() %}
  and v.sale_date >= (select max(sale_date) from {{ this }}) - interval {{ var('lookback_days') }} day
{% endif %}
group by 1, 2, 3
