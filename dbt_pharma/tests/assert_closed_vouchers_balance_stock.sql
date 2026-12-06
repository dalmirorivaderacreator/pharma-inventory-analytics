{#-
  A closed voucher must balance both stocks: same product and quantity as the ticket, consistent
  branches (delivering = pickup branch, invoicing = ticket branch), closing after issuing, and the
  sale must be classified as `balanced_ok`. Returns the rows that do NOT balance.
-#}
select v.voucher_id, v.sale_ticket_id, 'inconsistent' as motivo
from {{ ref('stg_internal_vouchers') }} v
join {{ ref('stg_sales') }} t on t.ticket_id = v.sale_ticket_id
where v.voucher_status = 'closed'
  and (   v.product_code <> t.product_code
       or v.quantity <> t.quantity
       or v.delivering_branch <> t.pickup_branch_id
       or v.invoicing_branch <> t.branch_id
       or v.closed_at < v.issued_at)

union all

select v.voucher_id, v.sale_ticket_id, 'not_classified_balanced_ok' as motivo
from {{ ref('stg_internal_vouchers') }} v
join {{ ref('int_voucher_reconciliation') }} r on r.ticket_id = v.sale_ticket_id
where v.voucher_status = 'closed' and r.classification <> 'balanced_ok'
