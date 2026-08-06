{#
    Use the custom schema verbatim instead of dbt's default
    <target_schema>_<custom_schema> concatenation, so models land in
    staging.* and marts.* rather than main_staging.* and main_marts.*.
#}
{% macro generate_schema_name(custom_schema_name, node) -%}
    {%- if custom_schema_name is none -%}
        {{ target.schema | trim }}
    {%- else -%}
        {{ custom_schema_name | trim }}
    {%- endif -%}
{%- endmacro %}
