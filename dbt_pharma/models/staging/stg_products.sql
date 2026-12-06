select
    cast(product_code as bigint)                                  as product_code,
    trim(brand_name)                                        as brand_name,
    upper(trim(regexp_replace(active_ingredient, '\s+', ' ', 'g')))       as active_ingredient,
    trim(presentation)                                            as presentation,
    trim(laboratory)                                             as laboratory,
    cast(unit_price as decimal(12, 2))                       as unit_price,
    lower(trim(rotation_category))                               as rotation_category,
    cast(requires_prescription as boolean)                              as requires_prescription
from {{ source('raw', 'product_master') }}
