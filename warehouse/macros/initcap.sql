{#
    Title-case a string: "  eWING-mendoza corp " -> "Ewing-Mendoza Corp".

    DuckDB 1.10 has no initcap(), so lower-case the trimmed input, split it on
    spaces and then on hyphens, upper-case the first character of each part and
    join the parts back with their original separators. Hyphens matter here:
    many customer names in this dataset are hyphenated surnames.
#}
{% macro initcap(column_name) -%}
    list_reduce(
        list_transform(
            string_split(lower(trim({{ column_name }})), ' '),
            word -> list_reduce(
                list_transform(
                    string_split(word, '-'),
                    part -> case when part = '' then part else upper(part[1]) || part[2:] end
                ),
                (left_part, right_part) -> left_part || '-' || right_part
            )
        ),
        (left_word, right_word) -> left_word || ' ' || right_word
    )
{%- endmacro %}
