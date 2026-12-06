select
    cast(snapshot_date as date)        as snapshot_date,
    cast(branch_id as integer)    as branch_id,
    cast(product_code as bigint)    as product_code,
    cast(theoretical_stock as integer)  as theoretical_stock
from {{ source('raw', 'daily_branch_stock') }}
