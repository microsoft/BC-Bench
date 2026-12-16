# Tools

Standalone scripts for downloading and analyzing GitHub Actions artifacts.

## `compare_code_review.py`

Use the [public leaderboard](https://microsoft.github.io/BC-Bench/code-review.html) to browse published
results. Use this offline report to check a planned study against **already scored** per-entry exports:
which repeats are missing, whether the inputs match, and which configurations meet your quality
requirements at what cost. It does not run models, rescore reviews or publish results.

Extract each `bcbench result summarize` artifact into its own directory containing
`review_suite_summary.json` and `bceval_results.jsonl`. Copy the **name** (including any
article filter) and **content_sha256** from `review_suite` into the study manifest, not the
dataset itself. Keep all artifacts outside source control. Paths are relative to the manifest.
Choose the quality requirements **before** comparing; the digest and limits below are examples.

```json
{
  "suite": {
    "name": "quality-v1",
    "content_sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
  },
  "repeats": 2,
  "min_f1": 0.5,
  "min_recall": 0.6,
  "max_clean_noise": 0.2,
  "arms": [
    {"model": "model-a", "bcquality": false, "runs": ["a-off-1", "a-off-2"]},
    {"model": "model-a", "bcquality": true, "runs": ["a-on-1", "a-on-2"]},
    {"model": "model-b", "bcquality": false, "runs": ["b-off-1", null]}
  ]
}
```

```powershell
uv run python tools\compare_code_review.py C:\study\study.json > C:\study\comparison.md
```

- For **full runs** use `evaluation_summary.json` instead, and replace `suite` with
  `{"total": 145, "task_set_id": "<64 hex digits>"}` from a known complete reference.
  Calculate the ID with `bcbench.results.review_comparison.task_set_id(instance_results, total)`
  using the corresponding summary fields. This hashes sorted IDs, **not content**. Do not mix
  named and full runs. Verify the source commit, prompts and ignored findings yourself; these
  are not proven by a task-set ID or branch name.
- Use the exact model names in the summaries. List only planned runs; repeat order does not matter.
  Use `null` for a missing run; never substitute a diagnostic replicate. Only listed directories are read.
  Use separate manifests for different suites, benchmark versions, judges, harness versions/settings,
  branches or BCQuality revisions.
- Every run must agree with its export. Named selections must agree on ordered IDs and content digest.
  Patches and expected output must match across runs. Missing, failed or invalid reviews leave the arm visible but **unranked**:
  no partial averages, reduced intersection or lift from surviving repeats.
- Macro F1 weights tasks equally. Average each task's F1 over runs separately for on and off,
  then subtract off from on. The 95% BCa bootstrap interval resamples these **paired task differences**,
  not individual reviews or runs. It describes sensitivity to the task sample conditional on these runs,
  not reproducibility across model runs. The min-to-max range of run means shows observed variation.
  Constant differences or fewer than two tasks give no interval. Tiny, overlapping or hand-picked suites
  are diagnostics, not evidence of generalization. BCQuality **on** means configured, not necessarily used.
- Hits and expected findings are summed over repeats for recall. Noisy clean cases have no expected
  findings and at least one unmatched, non-ignored comment. Unmatched comments may still be useful findings.
- The frontier compares higher macro F1 and lower mean agent AI credits per review among configurations
  meeting all three limits. Both clean and positive cases are required for the frontier and paired change.
  Clean-only suites report noise, not recall or F1. Article filters must also be marked eligible to show
  a paired change. This measures the whole plugin on those cases, not the isolated article. Agent credits exclude judging.
  Incomplete credits or latency give `n/a` for that mean; missing credits prevent cost ranking, not quality
  comparisons. Zero exported latency means unavailable; explicitly recorded zero credits count as zero.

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
