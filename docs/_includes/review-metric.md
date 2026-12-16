{%- if include.value == nil -%}
  —
{%- elsif include.unit == "credits" -%}
  {{ include.value | round: 4 }}
{%- elsif include.unit == "seconds" -%}
  {% if include.value > 0 %}{{ include.value | round: 1 }}s{% else %}—{% endif %}
{%- else -%}
  {{ include.value | times: 100.0 | round: 1 }}%
  {%- if include.low != nil and include.high != nil %} ({{ include.low | times: 100.0 | round: 1 }}–{{ include.high | times: 100.0 | round: 1 }}%){% endif -%}
{%- endif -%}
