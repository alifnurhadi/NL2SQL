{#
    Parse a date string that arrives in either ISO (2025-11-04) or European
    (04/11/2025) format. Roughly 10 percent of raw invoice_date values use the
    European form; a plain cast returns null for those and silently loses them.
#}
{% macro parse_mixed_date(column_name) -%}
    coalesce(
        try_strptime({{ column_name }}, '%Y-%m-%d'),
        try_strptime({{ column_name }}, '%d/%m/%Y')
    )::date
{%- endmacro %}
