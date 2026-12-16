---
layout: default
title: Code Review History - BC-Bench
---

# All published code reviews

[BCQuality on and off](code-review.html) shows only matched comparisons. This archive includes all configurations, not a ranking. Different versions can change the tasks or scoring. A task set identifies task IDs, not their contents. Historical results have not been rescored.

- **Baseline** means the reviewer's default setup. The retired BC PR Review harness used BCQuality internally, so its baseline is not a plugin-off control. Older runs may lack reviewer or plugin versions.
- **Inline knowledge (pre-#8700)** refers to BCApps review checklists supplied as custom instructions in the 0.6.1 and 0.7.1 experiments, not a BCQuality plugin.
- Ranges are 95% intervals for [individual F1 scores](code-review.html#how-metrics-are-computed). AI credits and time are averages per review. A dash means unavailable, not zero. [Published data, including token usage](https://github.com/microsoft/BC-Bench/blob/main/docs/_data/code-review.json)

{% assign versions = site.data.code-review.aggregate | group_by: "benchmark_version" | reverse %}
{% for version in versions %}
## BC-Bench {{ version.name | escape }}

{% assign groups = version.items | group_by_exp: "r", "r.agent_name | append: '|' | append: r.agent_version | append: '|' | append: r.judge_model | append: '|' | append: r.task_set_id | append: '|' | append: r.total | append: '|' | append: r.num_runs" %}
{% for group in groups %}
{% assign first = group.items.first %}
### {{ first.agent_name | escape }} {{ first.agent_version | default: "(version unknown)" | escape }}

{{ first.total | default: "—" }} tasks per run · {{ first.num_runs | default: "—" }} runs · Task set {{ first.task_set_id | slice: 0, 10 | default: "unknown" | escape }} · Judge: {{ first.judge_model | default: "unknown" | escape }}

| Model | Setup | Macro F1 | Micro F1 | AI credits | Time | Precision | Recall | Valid output |
|:---|:---|---:|---:|---:|---:|---:|---:|---:|
{% for row in group.items -%}
| {{ row.model | escape }} | {% include review-setup.md %} | {% include review-metric.md value=row.macro_f1 low=row.macro_f1_ci_low high=row.macro_f1_ci_high %} | {% include review-metric.md value=row.f1 low=row.f1_ci_low high=row.f1_ci_high %} | {% include review-metric.md value=row.average_ai_credits unit="credits" %} | {% include review-metric.md value=row.average_duration unit="seconds" %} | {% include review-metric.md value=row.precision %} | {% include review-metric.md value=row.recall %} | {% include review-metric.md value=row.valid_review_output_rate %} |
{% endfor %}
{% endfor %}
{% else %}
No review results have been published yet.
{% endfor %}

[Back to Code Review](code-review.html)
