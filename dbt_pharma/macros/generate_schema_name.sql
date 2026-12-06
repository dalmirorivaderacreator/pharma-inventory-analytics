{#- The whole dbt project lives in the `analytics` schema (raw is only for ingestion). -#}
{% macro generate_schema_name(custom_schema_name, node) -%}
    {{ target.schema }}
{%- endmacro %}
