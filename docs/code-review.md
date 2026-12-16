---
layout: default
title: Code Review - BC-Bench
---

# Code Review

How well does a reviewer find expected issues in a Business Central (AL) pull request? [All published results](code-review-history.html) include older benchmarks and models without a matching baseline.

## BCQuality on and off

Each table compares the same model and reviewer on the same tasks, with BCQuality **off** (baseline) and **on**. Macro F1 weights tasks equally. Micro F1 pools comments. AI credits and time are per-review averages where recorded. A dash means unavailable, not zero.

{% assign rows = site.data.code-review.aggregate %}
{% assign comparisons = rows | where_exp: "row", "row.bcquality_macro_f1_change != nil" %}
{% assign shown = 0 %}
{% for on in comparisons %}
{% assign change = on.bcquality_macro_f1_change %}
{% if on.num_runs < 2 or change.mean == nil or change.ci_low == nil or change.ci_high == nil %}{% continue %}{% endif %}
{% assign controls = rows | where: "baseline", true | where: "model", on.model | where: "benchmark_version", on.benchmark_version %}
{% assign controls = controls | where: "agent_name", on.agent_name | where: "agent_version", on.agent_version | where: "judge_model", on.judge_model %}
{% assign controls = controls | where: "task_set_id", on.task_set_id | where: "num_runs", on.num_runs %}
{% unless controls.size == 1 %}{% continue %}{% endunless %}
{% assign off = controls.first %}
{% assign revision = on.experiment.plugins.first | split: "@" | last %}
{% assign shown = shown | plus: 1 %}

### {{ on.model | escape }} · {{ on.agent_name | escape }} {{ on.agent_version | escape }}

BC-Bench {{ on.benchmark_version | escape }} · {{ on.total }} tasks · {{ on.num_runs }} runs per setup · [BCQuality {{ revision | slice: 0, 8 }}](https://github.com/microsoft/BCQuality/commit/{{ revision }})

Task set {{ on.task_set_id | slice: 0, 10 }} · Judge: {{ on.judge_model | escape }}

| Metric | Off | On |
|:---|---:|---:|
| Macro F1 | {% include review-metric.md value=off.macro_f1 %} | {% include review-metric.md value=on.macro_f1 %} |
| Micro F1 | {% include review-metric.md value=off.f1 %} | {% include review-metric.md value=on.f1 %} |
| Precision | {% include review-metric.md value=off.precision %} | {% include review-metric.md value=on.precision %} |
| Recall | {% include review-metric.md value=off.recall %} | {% include review-metric.md value=on.recall %} |
| Valid output | {% include review-metric.md value=off.valid_review_output_rate %} | {% include review-metric.md value=on.valid_review_output_rate %} |
| AI credits | {% include review-metric.md value=off.average_ai_credits unit="credits" %} | {% include review-metric.md value=on.average_ai_credits unit="credits" %} |
| Elapsed time | {% include review-metric.md value=off.average_duration unit="seconds" %} | {% include review-metric.md value=on.average_duration unit="seconds" %} |

**Macro F1 change:** {% if change.mean > 0 %}+{% endif %}{{ change.mean | times: 100.0 | round: 1 }} percentage points (95% confidence interval: {{ change.ci_low | times: 100.0 | round: 1 }} to {{ change.ci_high | times: 100.0 | round: 1 }} points).

{% endfor %}
{% if shown == 0 %}
No published runs currently support a paired comparison.
{% endif %}

### Reading the difference

We compare a pinned BCQuality plugin with the default setup, holding the benchmark, reviewer version, model, judge, task IDs and other recorded settings fixed. Both setups need the same number of complete, valid runs (at least two each) and enough variation to estimate an interval.

For each task, we average F1 across repeats with the plugin and subtract the average without it. We resample those differences to estimate the interval. It reflects **variation across tasks, not run-to-run noise**. An interval spanning zero is consistent with no change.

## Matching comments

Given a diff, the agent produces structured review comments, which are scored against an expected (gold) set of findings. An unmatched comment is not necessarily a false alarm. Every same-file expected/generated pair is sent to an LLM judge before one-to-one assignment; only pairs confirmed to describe the same underlying issue are eligible. There is no line-distance threshold or top-k pruning: a nearby unrelated finding must not hide a farther semantic match. Matched comments are additionally scored on how closely the agent's **severity** classification tracks the expected severity.

A gold entry may also declare **`ignored_comments`** — legitimate-but-optional observations (out-of-scope nitpicks, maintainer-judgment calls) that should be neither required nor penalized. All same-file ignored/generated pairs are judged in the same single pass as the expected candidates, using the fixed judge model rather than the experiment model. The final joint assignment first maximizes expected matches, then ignored matches, then minimizes total line distance. Each gold and generated comment can be used at most once; equal-value duplicate comments remain distinct. An assigned ignored match is dropped from scoring entirely: it earns no recall and does not count against precision. Thus expected credit takes precedence, but equally creditable assignments preserve as much ignored neutralization as possible.

The judge receives `sum((expected_in_file + ignored_in_file) * generated_in_file)` candidates. This deliberate increase in judge input avoids irreversible location-only pruning; entries without candidates need no judge call. Judge failures propagate rather than falling back to structural matches.

`CodeReviewResult.create` requires explicit expected and ignored match lists from the caller. It only computes metrics from those established matches; it never infers matches from comment locations or invokes the judge itself.

Each scored result also records a **`match_trace`** so it can be explained and rescored without calling the judge again. The trace references comments only by index into the result's own `expected_comments`, `ignored_comments` and `generated_comments`; it stores no comment text or judge reasoning. It is written to the saved result after the agent has finished, never into the reviewed workspace.

- **`candidates`** — every judged pair in judge order (expected candidates first, then ignored). Each pair carries:
  - the judge `decision`: `match`, `no_match`, or `missing` when the judge returned no verdict for the pair;
  - the `line_distance`;
  - the assignment `outcome`: `assigned`, `confirmed_unassigned` (confirmed, but one-to-one assignment used either comment elsewhere), `rejected` or `missing_verdict`.
- **`generated`** — one outcome per generated comment: `matched_expected` or `matched_ignored` (with the gold index), otherwise `confirmed_unassigned`, `missing_verdict`, `rejected`, or `no_candidate` when no gold comment is in the same file.

A `missing` verdict is recorded separately but scored exactly like `no_match`, so metrics are unchanged. `CodeReviewResult.replay()` recomputes the assignment and every score from the recorded decisions and must equal the saved result. Results saved before this field existed still load, with `match_trace` set to `None`, but cannot be replayed.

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
- **95% CI** — for individual scores in the history, the micro F1 interval resamples runs; the macro F1 interval resamples task scores across runs and can be available even for a single run.
- **Valid output rate** — fraction of tasks whose output parsed into a structured review.
- **Fβ (β=0.5)** — precision-leaning F-score; use when false positives are costly (noisy reviews waste reviewer time).
- **Fβ (β=2)** — recall-leaning F-score; weights catching issues more than avoiding noise.
- **Severity MAE** — mean absolute error between the agent's and the expected severity levels, over matched comments only. Lower is better; `0` means every matched comment got the severity exactly right.
- **Ignored** — generated comments that matched an entry's `ignored_comments` set. These are excluded from precision (they are neither correct nor incorrect); the count is surfaced for transparency only.

[← Back to Home](index.md)
