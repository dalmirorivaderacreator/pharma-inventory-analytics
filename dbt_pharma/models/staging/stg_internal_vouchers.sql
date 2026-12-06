select
    voucher_id,
    cart_order_id,
    sale_ticket_id,
    cast(issued_at as timestamp)                                  as issued_at,
    cast(issued_at as date)                                       as issue_date,
    cast(closed_at as timestamp)                                   as closed_at,
    cast(closed_at as date)                                        as close_date,
    cast(delivering_branch as integer)                          as delivering_branch,
    cast(invoicing_branch as integer)                          as invoicing_branch,
    cast(product_code as bigint)                                   as product_code,
    cast(quantity as integer)                                      as quantity,
    lower(trim(voucher_status))                                       as voucher_status,
    datediff('minute', issued_at, coalesce(closed_at, {{ reference_now() }})) / 60.0 as hours_open
from {{ source('raw', 'internal_vouchers') }}
