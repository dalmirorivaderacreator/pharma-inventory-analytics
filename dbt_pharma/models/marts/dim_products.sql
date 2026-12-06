select
    p.product_code,
    p.brand_name,
    p.active_ingredient,
    p.presentation,
    p.laboratory,
    p.unit_price,
    p.rotation_category,
    p.requires_prescription,
    count(*) over (partition by p.active_ingredient) as presentations_same_ingredient
from {{ ref('stg_products') }} p
