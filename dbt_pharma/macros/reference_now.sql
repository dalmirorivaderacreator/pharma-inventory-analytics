{#- Reference timestamp: var as_of_ts (reproducible dataset) or current_timestamp if null. -#}
{% macro reference_now() -%}
    {%- if var('as_of_ts', none) is not none -%}
        cast('{{ var("as_of_ts") }}' as timestamp)
    {%- else -%}
        cast(current_timestamp as timestamp)
    {%- endif -%}
{%- endmacro %}
