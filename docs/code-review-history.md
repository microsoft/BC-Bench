---
layout: default
title: Code Review History - BC-Bench
---

# All published code reviews

[BCQuality on and off](code-review.html) shows only comparable full runs. This archive lists all published configurations, not a ranking. Different versions can change the tasks or scoring. Equal task counts alone do not establish comparability. Historical results have not been rescored.

- **Baseline** means the reviewer's default setup. The retired BC PR Review harness used BCQuality internally, so its baseline is not a plugin-off control. Older runs may lack reviewer or plugin versions.
- **Custom instructions** in the 0.6.1 and 0.7.1 experiments supplied BCApps' inline review checklists (pre-#8700). Those runs did not load the BCQuality plugin.
- Ranges are 95% intervals for [individual F1 scores](code-review.html#how-metrics-are-computed). AI credits and time are averages per review. A dash means unavailable, not zero. [Published data, including token usage](https://github.com/microsoft/BC-Bench/blob/main/docs/_data/code-review.json)

{% assign versions = site.data.code-review.aggregate | group_by: "benchmark_version" | reverse %}
{% for version in versions %}
## BC-Bench {{ version.name | escape }}

{% assign groups = version.items | group_by_exp: "r", "r.agent_name | append: '|' | append: r.agent_version | append: '|' | append: r.judge_model | append: '|' | append: r.total | append: '|' | append: r.num_runs" %}
{% for group in groups %}
{% assign first = group.items.first %}
### {{ first.agent_name | escape }} {{ first.agent_version | default: "(version unknown)" | escape }}

{{ first.total | default: "—" }} tasks per run · {{ first.num_runs | default: "—" }} runs · Judge: {{ first.judge_model | default: "unknown" | escape }}

| Model | Setup | Macro F1 | Micro F1 | AI credits | Time | Precision | Recall | Valid output |
|:---|:---|---:|---:|---:|---:|---:|---:|---:|
{% for row in group.items -%}
{% assign exp = row.experiment -%}
{% capture setup -%}
  {% unless exp.is_experiment or exp.custom_instructions or exp.skills_enabled or exp.custom_agent or exp.al_lsp_enabled or exp.mcp_servers.size > 0 or exp.plugins.size > 0 -%}
    Baseline{% if row.agent_name == "BC PR Review" %} · Built-in BCQuality{% endif %}
  {%- else -%}
    Experiment
    {%- if exp.custom_instructions %} · Custom instructions{% endif -%}
    {%- if exp.skills_enabled %} · Skills{% endif -%}
    {%- if exp.custom_agent %} · Custom agent{% endif -%}
    {%- if exp.al_lsp_enabled %} · AL LSP{% endif -%}
    {%- if exp.mcp_servers.size > 0 %} · MCP{% endif -%}
    {%- for plugin in exp.plugins -%}
      {%- assign parts = plugin | split: "@" -%}
      {%- if parts.first == "BCQuality" %} · BCQuality {{ parts[1] | slice: 0, 8 | default: "(revision unknown)" | escape }}{% else %} · Other plugin{% endif -%}
    {%- endfor -%}
  {%- endunless -%}
{%- endcapture -%}
{% assign metrics = "macro_f1,f1,average_ai_credits,average_duration,precision,recall,valid_review_output_rate" | split: "," -%}
| {{ row.model | escape }} | {{ setup }} |{% for key in metrics -%}
  {% assign low = key | append: "_ci_low" -%}
  {% assign high = key | append: "_ci_high" -%}
  {% if row[key] == nil -%}
    —
  {%- elsif key == "average_ai_credits" -%}
    {{ row[key] | round: 4 }}
  {%- elsif key == "average_duration" -%}
    {% if row[key] > 0 %}{{ row[key] | round: 1 }}s{% else %}—{% endif %}
  {%- else -%}
    {{ row[key] | times: 100.0 | round: 1 }}%
    {%- if row[low] and row[high] %} ({{ row[low] | times: 100.0 | round: 1 }}–{{ row[high] | times: 100.0 | round: 1 }}%){% endif -%}
  {%- endif -%}
|{% endfor %}
{% endfor %}
{% endfor %}
{% else %}
No review results have been published yet.
{% endfor %}

[Back to Code Review](code-review.html)
