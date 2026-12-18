---
layout: default
title: Code Review - BC-Bench
---

# Code Review

How well does a reviewer find expected issues in a Business Central (AL) pull request? [All published results](code-review-history.html) include older benchmarks and models without a matching baseline.

## BCQuality on and off

**Off** is the reviewer's default setup. **On** adds only the pinned BCQuality plugin. AI credits and time are per-review averages where recorded. A dash means unavailable, not zero.

{% assign rows = site.data.code-review.aggregate %}
{% assign identity = "r.benchmark_version | append: '|' | append: r.agent_name | append: '|' | append: r.agent_version | append: '|' | append: r.model | append: '|' | append: r.judge_model" %}
{% assign groups = rows | group_by_exp: "r", identity %}
{% assign published = site.data.code-review.runs | group_by_exp: "r", identity %}
{% assign shown = 0 %}
{% for group in groups %}
{% assign controls = "" | split: "," %}
{% assign candidates = "" | split: "," %}
{% for row in group.items %}
  {% assign exp = row.experiment %}
  {% if exp.custom_instructions or exp.skills_enabled or exp.custom_agent or exp.al_lsp_enabled or exp.mcp_servers.size > 0 %}{% continue %}{% endif %}
  {% assign plugin_count = exp.plugins | size %}
  {% if exp.is_experiment != true and plugin_count == 0 %}
    {% assign controls = controls | push: row %}
  {% elsif plugin_count == 1 %}
    {% assign plugin = exp.plugins.first | split: "@" %}
    {% assign pin = "BCQuality@" | append: plugin.last %}
    {% unless exp.plugins.first == pin and plugin.last.size == 40 %}{% continue %}{% endunless %}
    {% assign digits = plugin.last | downcase | split: "" | uniq %}
    {% assign pinned = true %}
    {% for digit in digits %}
      {% unless "0123456789abcdef" contains digit %}{% assign pinned = false %}{% break %}{% endunless %}
    {% endfor %}
    {% if pinned %}{% assign candidates = candidates | push: row %}{% endif %}
  {% endif %}
{% endfor %}
{% unless controls.size == 1 and candidates.size == 1 %}{% continue %}{% endunless %}
{% assign off = controls.first %}
{% assign on = candidates.first %}
{% unless on.agent_name == "GitHub Copilot" or on.agent_name == "Claude Code" %}{% continue %}{% endunless %}
{% assign fields = group.name | downcase | split: "|" %}
{% if fields.size != 5 or fields contains "" or fields contains "unknown" %}{% continue %}{% endif %}
{% unless off.total == on.total and on.total > 0 and off.num_runs == on.num_runs and on.num_runs > 1 %}{% continue %}{% endunless %}
{% unless off.valid_review_output_rate == 1 and on.valid_review_output_rate == 1 %}{% continue %}{% endunless %}

{% comment %}Only full runs are published. Check the task IDs too: equal counts alone are not enough.{% endcomment %}
{% assign batch = published | where: "name", group.name | first %}
{% assign runs = batch.items %}
{% assign defaults = runs | where_exp: "run", "run.experiment == off.experiment" %}
{% assign enabled = runs | where_exp: "run", "run.experiment == on.experiment" %}
{% unless defaults.size == off.num_runs and enabled.size == on.num_runs %}{% continue %}{% endunless %}
{% assign selected = defaults | concat: enabled %}
{% assign ids = selected | map: "github_run_id" | compact | uniq %}
{% if ids.size != selected.size or ids contains "" %}{% continue %}{% endif %}
{% assign reference = defaults.first.instance_results %}
{% assign complete = true %}
{% for run in selected %}
  {% if run.review_suite or run.total != on.total or run.instance_results.size != on.total or run.valid_review_output_rate != 1 %}
    {% assign complete = false %}
    {% break %}
  {% endif %}
  {% for task in run.instance_results %}
    {% assign id = task.first %}
    {% if reference[id] == nil or task.last == nil or task.last < 0 or task.last > 1 %}{% assign complete = false %}{% break %}{% endif %}
  {% endfor %}
{% endfor %}
{% unless complete %}{% continue %}{% endunless %}
{% assign revision = on.experiment.plugins.first | split: "@" | last %}
{% assign shown = shown | plus: 1 %}
{% assign setups = controls | concat: candidates %}
{% assign metrics = "macro_f1:Macro F1,f1:Micro F1,precision:Precision,recall:Recall,valid_review_output_rate:Valid output,average_ai_credits:AI credits,average_duration:Elapsed time" | split: "," %}

### {{ on.model | escape }} · {{ on.agent_name | escape }} {{ on.agent_version | escape }}

BC-Bench {{ on.benchmark_version | escape }} · {{ on.total }} tasks · {{ on.num_runs }} runs per setup · Judge: {{ on.judge_model | escape }} · [BCQuality {{ revision | slice: 0, 8 | escape }}](https://github.com/microsoft/BCQuality/commit/{{ revision | url_encode }})

| Metric | Off | On |
|:---|---:|---:|
{% for metric in metrics -%}
{% assign parts = metric | split: ":" -%}
{% assign key = parts.first -%}
{% assign low = key | append: "_ci_low" -%}
{% assign high = key | append: "_ci_high" -%}
| {{ parts.last }} |{% for row in setups -%}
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
{% if shown == 0 %}
No published full runs currently meet the comparison criteria.
{% endif %}

### What these results tell you

Macro F1 weights tasks equally. Micro F1 pools comments. The ranges are **95% confidence intervals for each setup separately**, not a paired test or an interval for the difference. The scores alone do not establish a plugin effect.

The benchmark includes tasks labelled against BCQuality articles. Each comparison covers one model and one revision of the whole plugin. It does not isolate any article's contribution or predict performance on unrelated pull requests, other models or other revisions.

We show only unambiguous on/off configurations with the same benchmark version, model, reviewer version, judge, task IDs and number of complete runs (at least two per setup). Other results remain in the [archive](code-review-history.html).

## Matching comments

Given a diff, the agent produces structured review comments, which are scored against an expected (gold) set of findings. An unmatched comment is not necessarily a false alarm. Every same-file expected/generated pair is sent to an LLM judge before one-to-one assignment; only pairs confirmed to describe the same underlying issue are eligible. There is no line-distance threshold or top-k pruning: a nearby unrelated finding must not hide a farther semantic match. Matched comments are additionally scored on how closely the agent's **severity** classification tracks the expected severity.

A gold entry may also declare **`ignored_comments`** — legitimate-but-optional observations (out-of-scope nitpicks, maintainer-judgment calls) that should be neither required nor penalized. All same-file ignored/generated pairs are judged in the same single pass as the expected candidates, using the fixed judge model rather than the experiment model. The final joint assignment first maximizes expected matches, then ignored matches, then minimizes total line distance. Each gold and generated comment can be used at most once; equal-value duplicate comments remain distinct. An assigned ignored match is dropped from scoring entirely: it earns no recall and does not count against precision. Thus expected credit takes precedence, but equally creditable assignments preserve as much ignored neutralization as possible.

The judge receives `sum((expected_in_file + ignored_in_file) * generated_in_file)` candidates. This deliberate increase in judge input avoids irreversible location-only pruning; entries without candidates need no judge call. Judge failures propagate rather than falling back to structural matches.

`CodeReviewResult.create` requires explicit expected and ignored match lists from the caller. It only computes metrics from those established matches; it never infers matches from comment locations or invokes the judge itself.

Each scored result also saves the judge's answers as **`judge_verdicts`**: one entry per judged pair, `true`, `false` or `null` when the judge returned no verdict. A `null` entry is scored like `false` and logged as a warning, so metrics are unchanged, but it stays distinguishable from a rejection. The verdict list adds no comment text or judge reasoning; the comments themselves are already in the result's comment lists. The verdicts are written to the saved result after the agent has finished, never into the reviewed workspace.

The order is part of the saved format. It is the order of `candidate_review_pairs` over the result's own `expected_comments`, `ignored_comments` and `generated_comments`: every same-file pair for the first expected comment against the generated comments in output order, then for the next expected comment, and so on, followed by the ignored comments in the same way. Everything else can be derived again from the saved result without calling the judge: `assign_judged_candidates(result.expected_comments, result.ignored_comments, result.generated_comments, result.judge_verdicts)` returns the matched and ignored pairs, and rejects a verdict count that does not fit the comments. Use the result's own comment lists, not the current dataset.

When the whole field is `null` or absent, verdicts are unavailable: for invalid output, for results saved before the field existed, and for results created without verdict data. This is not zero matches, and it differs from `[]` (no candidate pairs to judge) and from a `null` entry (no verdict for that one pair). Results saved with the earlier `match_trace` field still load, but that field is ignored rather than converted.

## Category and runners

`code-review` is the evaluation contract: it owns the dataset, structured `review.json` output, scorer, result schema, and leaderboard schema. A runner is the system under test. The same entries can be evaluated through the generic GitHub Copilot CLI and Claude Code runners, allowing direct cross-system comparisons under one scorer.

```text
bcbench evaluate copilot <entry> --category code-review
bcbench evaluate copilot <entry> --category code-review --bcquality pinned
bcbench evaluate claude <entry> --category code-review
```

Unavailable AI credits remain `null` in bceval exports; observed zero remains zero. The pinned bc-eval 0.6.1 consumer requires numeric prompt/completion tokens, so its existing zero fallbacks for missing tokens remain unchanged. Use the original per-entry result metrics, not bceval token fields, to distinguish unknown usage from measured zero.

## How metrics are computed

- **Precision** — of the scorable comments the agent generated (generated minus ignored), the fraction that matched an expected finding.
- **Recall** — of the expected findings, the fraction the agent caught.
- **F1** — harmonic mean of precision and recall; balances both equally (the β=1 case of Fβ).
- **Micro vs. macro** — micro pools comments within each run and averages run scores. Precision and recall in the tables are also micro. Macro F1 averages per-task F1 so each task counts equally.
- **95% CI** — the micro F1 interval resamples runs; the macro F1 interval resamples task scores across runs and can be available even for a single run.
- **Valid output rate** — fraction of tasks whose output parsed into a structured review.
- **Fβ (β=0.5)** — precision-leaning F-score; use when false positives are costly (noisy reviews waste reviewer time).
- **Fβ (β=2)** — recall-leaning F-score; weights catching issues more than avoiding noise.
- **Severity MAE** — mean absolute error between the agent's and the expected severity levels, over matched comments only. Lower is better; `0` means every matched comment got the severity exactly right.
- **Ignored** — generated comments that matched an entry's `ignored_comments` set. These are excluded from precision (they are neither correct nor incorrect); the count is surfaced for transparency only.

[← Back to Home](index.md)
