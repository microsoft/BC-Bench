# Tools

Standalone scripts for downloading and analyzing GitHub Actions artifacts.

## `compare_code_review.py`

Use the [public leaderboard](https://microsoft.github.io/BC-Bench/code-review.html) to browse published
results. Use this offline report to check a planned study against **already scored** per-entry exports:
which repeats are missing, whether the inputs match, and which configurations meet your quality
requirements at what cost. It does not run models, rescore reviews or publish results.

### Set up a study

1. Extract each `bcbench result summarize` artifact into a separate folder outside source control.
   This synthetic example uses two repeats with BCQuality off and two with it on.

```text
C:\study\
  study.json
  off-1\
    review_suite_summary.json
    bceval_results.jsonl
  off-2\    (same two files)
  on-1\     (same two files)
  on-2\     (same two files)
```

2. Create `study.json`. Copy `name` (including any article filter) and `content_sha256` from
   `review_suite` and use the exact model name from the summary. Choose limits before comparing.
   Paths are relative to the manifest. Use `null` for a missing repeat, never a diagnostic substitute.

```json
{
  "suite": {
    "name": "example-v1",
    "content_sha256": "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"
  },
  "repeats": 2,
  "min_f1": 0.5,
  "min_recall": 0.5,
  "max_clean_noise": 0.2,
  "arms": [
    {"model": "model-a", "bcquality": false, "runs": ["off-1", "off-2"]},
    {"model": "model-a", "bcquality": true, "runs": ["on-1", "on-2"]}
  ]
}
```

For **full runs**, use `evaluation_summary.json` instead of `review_suite_summary.json` and set
`suite` to `{"total": 145, "task_set_id": "<64 hex digits>"}` using a known complete reference.
Compute the ID with `bcbench.results.review_comparison.task_set_id(instance_results, total)`
from that summary. It hashes sorted IDs, not content. Never mix named and full runs.

3. From the repository root, generate the report:

```powershell
uv run python tools\compare_code_review.py C:\study\study.json > C:\study\comparison.md
```

### Interpret the results

Sample output (selected columns, two synthetic tasks):

| Model | BCQuality | Valid | Macro F1 | Hits / expected | Recall | Noisy / clean | Credits/review | Tradeoff |
|---|---|---:|---:|---:|---:|---:|---:|---|
| model-a | off | 4/4 | 0.4167 | 1/4 | 0.2500 | 1/2 | 1.0000 | below gate |
| model-a | on | 4/4 | 0.8333 | 2/4 | 0.5000 | 0/2 | 2.0000 | frontier |

Here, only **on** meets all three limits. Recall pools hits and expected findings across repeats.
A noisy clean review has no expected findings but at least one unmatched, non-ignored comment.
Unmatched comments are not verified false alarms.

The **frontier** keeps eligible configurations that no other option beats on macro F1 or cost
without doing worse on the other. Agent credits exclude judging. Missing credits or latency yield
`n/a` for that mean; missing credits prevent cost ranking. Zero latency means unavailable, but
explicit zero credits count as zero.

**Incomplete** configurations show missing, failed and invalid counts but get no ranking or paired
change. For **incompatible** runs, split studies by suite, benchmark, judge, harness settings,
branch or plugin revision. Check ordered suite IDs, content digest, patches and expected outputs.
Verify the source commit, prompts and ignored findings separately.

### Statistical limitations

Macro F1 weights tasks equally. For each task, average repeats separately for on and off, then
subtract off from on. Repeat order does not matter. The 95% BCa bootstrap interval resamples
paired task differences, not runs. Run ranges show observed variation. Constant differences or
fewer than two tasks give no interval. Tiny, overlapping or hand-picked suites are diagnostic only.

Both positive and clean cases are required for the frontier and paired change. Clean-only studies
report noise, not recall or F1. Article filters must be marked eligible for a paired change.
BCQuality **on** means configured, not necessarily used; it does not isolate an article's effect.

### Preview leaderboard data locally (optional)

For a separate preview of the leaderboard JSON, use the existing CLI with one authorized
`evaluation_summary.json` per **full** code-review run. Do not import named suites, test runs,
per-entry exports or the study report. Start with an empty directory outside the checkout and
always pass `--leaderboard-dir`; the default targets the repository's leaderboard data.

```powershell
$preview = [System.IO.Directory]::CreateTempSubdirectory('bcbench-preview-').FullName
foreach ($run in 'run-1', 'run-2') {
    uv run bcbench result update "C:\study\$run\evaluation_summary.json" --leaderboard-dir $preview
    if ($LASTEXITCODE -ne 0) { throw "Preview failed for $run" }
}
(Get-Content (Join-Path $preview 'code-review.json') -Raw | ConvertFrom-Json).aggregate
```

Import each run once. `update` rebuilds aggregates after each import and keeps five runs per
combination by default. Discard the temporary directory after inspection. This does not update
the public page or configure automatic publication.

## `altest/`

Scripts for analyzing AL test results from BC-Bench GitHub Actions runs:

- **`Get-WorkflowSummary.ps1`** — Fetches workflow run summaries from GitHub Actions, downloads run artifacts, and extracts JSONL result files (even from nested zips).
- **`bcbench_analyze_artifacts.py`** — Extracts, collects, and summarizes test results from downloaded artifact zips or pre-extracted folders. Outputs failure rankings, error variations, and extracted test code.
- **`group_errors_from_summary.py`** — Groups error messages from `errors_summary.csv` into high-level categories for easier triage.

### Usage

Run the scripts from the `tools/altest/` directory. All paths below use placeholders — replace them with your own local paths.

#### 1. Download workflow artifacts

```powershell
cd tools/altest

.\Get-WorkflowSummary.ps1 `
    -Last <N> `
    -Status completed `
    -Category <category> `
    -JsonlOutputRoot <output-dir>
```

| Parameter | Description |
|---|---|
| `-Last` | Number of recent runs to fetch (default: 1) |
| `-Status` | Filter by run status (`completed`, `in_progress`, `queued`, etc.) |
| `-Category` | Filter by evaluation category (e.g. `test-generation`, `bug-fix`) |
| `-JsonlOutputRoot` | Directory to copy discovered JSONL files into (organized by run ID) |
| `-RunId` | Fetch a specific run instead of recent ones |
| `-Branch` | Filter runs by branch name |
| `-KeepArtifacts` | Keep temp artifact download folders (useful for debugging) |

Example:

```powershell
.\Get-WorkflowSummary.ps1 `
    -Last 5 `
    -Status completed `
    -Category test-generation `
    -JsonlOutputRoot C:\Repos\BC-Bench\out2
```

#### 2. Analyze downloaded artifacts

```powershell
python .\bcbench_analyze_artifacts.py `
    --zips-dir <output-dir> `
    --out <analysis-output-dir> `
    --category <category> `
    --top <N>
```

| Parameter | Description |
|---|---|
| `--zips-dir` | Directory from step 1 (the `JsonlOutputRoot`), or any folder with artifact zips |
| `--out` | Directory for analysis output (CSVs, extracted test code, etc.) |
| `--category` | Filter records by category (default: `test-generation`) |
| `--top` | Number of top failing tests to extract (default: 10) |
| `--zip` | Path to a single artifact `.zip` (repeatable) |
| `--extracted-dir` | Directory with already-extracted artifact content |

Example:

```powershell
python .\bcbench_analyze_artifacts.py `
    --zips-dir C:\Repos\BC-Bench\out2 `
    --out C:\Repos\BC-Bench\out `
    --category test-generation `
    --top 10
```

#### 3. Group errors for triage

```powershell
python .\group_errors_from_summary.py <errors-summary-csv> <output-dir>
```

| Argument | Description |
|---|---|
| `<errors-summary-csv>` | Path to `errors_summary.csv` produced by step 2 |
| `<output-dir>` | Directory to write grouped error output |

Example:

```powershell
python .\group_errors_from_summary.py `
    C:\Repos\BC-Bench\out\errors_summary.csv `
    C:\Repos\BC-Bench\out
```
