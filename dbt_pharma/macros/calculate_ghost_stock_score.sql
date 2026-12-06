{#-
  Ghost-stock probability score, 0-100.
    +45  cart rejection (15d) without a later inventory adjustment
    +35  theoretical stock in critical zone (1-3) and not selling: >20 days (high rotation) / >45 (medium)
    +30  units in pending vouchers that consume theoretical stock
    -30  confirmed sales in the last 48 hours
-#}
{% macro calculate_ghost_stock_score(rejection_without_adjustment, theoretical_stock, days_since_last_sale, rotation_category, units_committed, units_confirmed_48h) -%}
greatest(0, least(100,
      (case when {{ rejection_without_adjustment }} then 45 else 0 end)
    + (case when {{ theoretical_stock }} between 1 and 3
             and (   ({{ rotation_category }} = 'high'  and {{ days_since_last_sale }} > 20)
                  or ({{ rotation_category }} = 'medium' and {{ days_since_last_sale }} > 45))
            then 35 else 0 end)
    + (case when {{ units_committed }} > 0 then 30 else 0 end)
    - (case when {{ units_confirmed_48h }} > 0 then 30 else 0 end)
))
{%- endmacro %}
