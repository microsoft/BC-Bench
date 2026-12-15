---
layout: default
title: Code Review - BC-Bench
---

<style>
  .main-content { max-width: 84rem; }
  .review-board { font-size: 0.95rem; font-variant-numeric: tabular-nums; }
  .review-board table { display: table; width: 100%; margin-bottom: 1.8rem; }
  .review-board caption { text-align: left; padding-bottom: 0.65rem; overflow-wrap: anywhere; }
  .review-board caption strong { color: #155e59; font-size: 1.1rem; margin-right: 0.6rem; }
  .review-board table th, .review-board table td { padding: 0.55rem; text-align: right; }
  .review-board th:first-child, .review-board td:first-child, .review-board tr > :nth-child(2) { text-align: left; }
  .review-board thead { background: #eff7f5; color: #234d4d; }
  .review-board tbody th { overflow-wrap: anywhere; }
  .review-board small, .review-board details { display: block; font-size: 0.83rem; font-weight: normal; }
  .review-board summary { color: #1e6bb8; cursor: pointer; }
  .review-board .interval { white-space: nowrap; }
  .review-controls { display: flex; flex-wrap: wrap; gap: 0.5rem 0.75rem; align-items: center; margin-bottom: 1.5rem; }
  .review-controls label { margin-left: auto; }
  .review-controls select { padding: 0.3rem; }
  @media (max-width: 68rem) {
    .review-board table, .review-board caption, .review-board tbody { display: block; }
    .review-board thead { position: absolute; clip-path: inset(50%); width: 1px; height: 1px; overflow: hidden; }
    .review-board tbody tr { display: grid; grid-template-columns: repeat(6, minmax(0, 1fr)); margin-bottom: 1rem; }
    .review-board tr > * { grid-column: span 2; }
    .review-board tr > :nth-child(-n+6) { grid-column: span 3; }
    .review-board tr > :nth-child(-n+2) { background: #eff7f5; }
    .review-board table td, .review-board table th { text-align: left; padding: 0.4rem; overflow-wrap: anywhere; }
    .review-controls label { margin-left: 0; }
    .review-board caption strong { display: block; }
    .review-board td::before { display: block; content: attr(data-label); font-size: 0.8rem; font-weight: bold; }
    .review-board .interval { white-space: normal; }
  }
</style>

# Code Review

How well does a reviewer find expected issues in a Business Central (AL) pull request? **Micro F1** pools comments. **Macro F1** weights tasks equally. An unmatched comment is not necessarily a false alarm. [How scoring works](#how-metrics-are-computed)

## Quality and cost per review

Compare rows **within a table**. For a given quality target, look for lower AI credits and elapsed time. Both are averages over available measurements, not totals. **—** means unavailable, not zero.

Ranges under F1 scores are 95% confidence intervals for those scores. **Macro F1 vs. baseline** shows the separate, task-paired difference in percentage points (pp) when available. [How to read the difference](#reading-the-comparisons)

{% assign rows = site.data.code-review.aggregate %}
{% if rows.size > 0 %}
{% assign versions = rows | map: "benchmark_version" | uniq %}
{% if site.data.code-review.runs.size > 0 %}
  {% assign recent = site.data.code-review.runs | sort: "date" | reverse | map: "benchmark_version" %}
  {% assign versions = recent | concat: versions | uniq %}
{% endif %}
<div class="review-controls">
  <strong>BC-Bench</strong>
  {% for version in versions %}
    <a href="#review-{{ version | slugify }}">{{ version | escape }}</a>
  {% endfor %}
  <label hidden>Sort each table by
    <select id="review-order">
      <option value="micro">Micro F1 (highest)</option>
      <option value="macro">Macro F1 (highest)</option>
      <option value="credits">AI credits (lowest)</option>
      <option value="time">Time (fastest)</option>
    </select>
  </label>
</div>

<div class="review-board">
{% for version in versions %}
  {% assign results = rows | where: "benchmark_version", version %}
  {% if results.size == 0 %}{% continue %}{% endif %}
  <h3 id="review-{{ version | slugify }}">BC-Bench {{ version | escape }}</h3>
  {% assign groups = results | group_by_exp: "r", "r.agent_name | append: '|' | append: r.agent_version | append: '|' | append: r.judge_model | append: '|' | append: r.task_set_id | append: '|' | append: r.total | append: '|' | append: r.num_runs" %}
  {% for group in groups %}
    {% assign first = group.items.first %}
    <table>
      <caption>
        <strong>{{ first.agent_name | escape }} {{ first.agent_version | default: "(version unknown)" | escape }}</strong>
        {{ first.total | default: "—" }} tasks per run &middot; {{ first.num_runs | default: "—" }} {% if first.num_runs == 1 %}run{% else %}runs{% endif %}
        <small>Task set {{ first.task_set_id | slice: 0, 10 | default: "unknown" | escape }} &middot; Judge: {{ first.judge_model | default: "unknown" | escape }}</small>
      </caption>
      <thead>
        <tr>
          <th scope="col">Model / setup</th>
          <th scope="col">BCQuality</th>
          <th scope="col">Micro F1</th>
          <th scope="col">Macro F1</th>
          <th scope="col">AI credits</th>
          <th scope="col">Time</th>
          <th scope="col">Precision</th>
          <th scope="col">Recall</th>
          <th scope="col">Valid output</th>
        </tr>
      </thead>
      <tbody>
      {% assign ordered = group.items | sort: "f1" | reverse %}
      {% for row in ordered %}
        <tr data-micro="{{ row.f1 }}" data-macro="{{ row.macro_f1 }}" data-credits="{{ row.average_ai_credits }}" data-time="{% if row.average_duration > 0 %}{{ row.average_duration }}{% endif %}">
          {% include review-setup.html %}
          <td data-label="Micro F1">{% include review-score.html value=row.f1 low=row.f1_ci_low high=row.f1_ci_high %}</td>
          <td data-label="Macro F1">{% include review-score.html value=row.macro_f1 low=row.macro_f1_ci_low high=row.macro_f1_ci_high %}</td>
          <td data-label="AI credits">{% if row.average_ai_credits != nil %}{{ row.average_ai_credits | round: 4 }}{% else %}—{% endif %}</td>
          <td data-label="Time">{% if row.average_duration > 0 %}{{ row.average_duration | round: 1 }}s{% else %}—{% endif %}</td>
          <td data-label="Precision">{% include review-score.html value=row.precision %}</td>
          <td data-label="Recall">{% include review-score.html value=row.recall %}</td>
          <td data-label="Valid output">{% include review-score.html value=row.valid_review_output_rate %}</td>
        </tr>
      {% endfor %}
      </tbody>
    </table>
  {% endfor %}
{% endfor %}
</div>

<script>
  document.querySelector(".review-controls label").hidden = false;
  document.getElementById("review-order").addEventListener("change", event => {
    const metric = event.target.value;
    const direction = metric === "credits" || metric === "time" ? 1 : -1;
    const key = row => row.dataset[metric] === "" ? Infinity : direction * Number(row.dataset[metric]);
    for (const body of document.querySelectorAll(".review-board tbody")) {
      body.append(...Array.from(body.rows).sort((a, b) => key(a) - key(b)));
    }
  });
</script>
{% else %}
No review results have been published yet.
{% endif %}

### Reading the comparisons

- **Macro F1 vs. baseline** compares the same model with and without a pinned BCQuality plugin. We require matching recorded settings and task IDs, equal numbers of complete, valid runs (at least two per setup), and an estimable interval. We average each task's F1 across repeats for each setup, subtract the baseline, then resample those task differences for a 95% interval. This reflects variation across tasks, **not** uncertainty from rerunning the model. An interval spanning zero is consistent with no change.
- **Baseline** means the reviewer's default setup. The retired BC PR Review harness used BCQuality internally. Its baseline is not a plugin-off control. Older runs may lack reviewer or plugin metadata.
- **Experiment** means a changed setup. The BCQuality column shows the recorded plugin revision when available.
- **Inline knowledge (pre-#8700)** means the review checklists BCApps shipped before adopting BCQuality, supplied as custom instructions in the 0.6.1 and 0.7.1 experiments. This was not a BCQuality plugin run.
- **Task set** fingerprints the task IDs, not their contents. It does not identify a versioned suite. Equal task counts or unknown versions do not establish comparability. Historical results have not been rescored.

### Matching comments

Given a diff, the agent produces structured review comments, which are scored against an expected (gold) set of findings. Every same-file expected/generated pair is sent to an LLM judge before one-to-one assignment; only pairs confirmed to describe the same underlying issue are eligible. There is no line-distance threshold or top-k pruning: a nearby unrelated finding must not hide a farther semantic match. Matched comments are additionally scored on how closely the agent's **severity** classification tracks the expected severity.

A gold entry may also declare **`ignored_comments`** — legitimate-but-optional observations (out-of-scope nitpicks, maintainer-judgment calls) that should be neither required nor penalized. All same-file ignored/generated pairs are judged in the same single pass as the expected candidates, using the fixed judge model rather than the experiment model. The final joint assignment first maximizes expected matches, then ignored matches, then minimizes total line distance. Each gold and generated comment can be used at most once; equal-value duplicate comments remain distinct. An assigned ignored match is dropped from scoring entirely: it earns no recall and does not count against precision. Thus expected credit takes precedence, but equally creditable assignments preserve as much ignored neutralization as possible.

The judge receives `sum((expected_in_file + ignored_in_file) * generated_in_file)` candidates. This deliberate increase in judge input avoids irreversible location-only pruning; entries without candidates need no judge call. Judge failures propagate rather than falling back to structural matches.

`CodeReviewResult.create` requires explicit expected and ignored match lists from the caller. It only computes metrics from those established matches; it never infers matches from comment locations or invokes the judge itself.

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
