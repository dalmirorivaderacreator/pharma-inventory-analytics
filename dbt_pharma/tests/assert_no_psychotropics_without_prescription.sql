{#- No invoiced sale of a prescription-only product (psychotropics included) may lack a prescription. -#}
select v.ticket_id, v.ticket_ts, v.branch_id, p.brand_name
from {{ ref('stg_sales') }} v
join {{ ref('stg_products') }} p using (product_code)
where v.status = 'invoiced'
  and p.requires_prescription
  and not v.has_prescription
