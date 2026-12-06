select
    ticket_id,
    cast(ticket_ts as timestamp)                    as ticket_ts,
    cast(ticket_ts as date)                         as sale_date,
    cast(branch_id as integer)                     as branch_id,
    cast(product_code as bigint)                     as product_code,
    cast(quantity as integer)                        as quantity,
    lower(trim(sale_type))                          as sale_type,
    cast(has_prescription as boolean)                    as has_prescription,
    cast(is_pickup_other_branch as boolean)         as is_pickup_other_branch,
    cast(pickup_branch_id as integer)              as pickup_branch_id,
    lower(trim(status))                              as status
from {{ source('raw', 'counter_sales') }}
