select
    order_id,
    cast(requested_at as timestamp)                               as requested_at,
    cast(requested_at as date)                                    as request_date,
    cast(requesting_branch as integer)                         as requesting_branch,
    cast(supplying_branch as integer)                          as supplying_branch,
    cast(product_code as bigint)                                  as product_code,
    cast(quantity_ordered as integer)                              as quantity_ordered,
    cast(on_screen_theoretical_stock as integer)                    as on_screen_theoretical_stock,
    cast(responded_at as timestamp)                               as responded_at,
    lower(trim(status))                                           as status,
    datediff('minute', requested_at, responded_at)                as response_time_minutes,
    on_screen_theoretical_stock between 1 and 3                     as is_critical_zone
from {{ source('raw', 'cart_orders') }}
