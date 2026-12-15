# Tools

Standalone scripts for downloading and analyzing GitHub Actions artifacts.

## `compare_code_review.py`

Compare **already scored** code-review runs locally. No model calls, rescoring or uploads.
Extract each `bcbench result summarize` artifact into its own directory containing
`evaluation_summary.json` and `bceval_results.jsonl`. Keep the exact dataset JSONL snapshot
and a study manifest beside the directories, outside source control. The paths below are
relative to the manifest. Pick the quality requirements **before** comparing; these are examples.

```json
{
  "dataset": "suite.jsonl",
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

- Use the exact model names in the summaries. List only planned runs, in the same repeat order for each arm.
  Use `null` for a missing run; never substitute a diagnostic replicate. Only listed directories are read.
  Use separate manifests for different suites, benchmark versions, judges, harness versions/settings,
  branches or BCQuality revisions. Verify the source commit and any settings not recorded by the artifacts
  (including prompts and ignored findings) yourself. A branch name is not a commit pin.
- Every run must agree with its export. Entries are checked against the declared suite by ID, patch
  and expected output. Missing, failed or invalid reviews leave the arm visible but **unranked**:
  no partial averages, reduced intersection or lift from surviving repeats.
- Macro F1 weights entries equally. The paired change compares the same entries within each repeat,
  then averages those changes. BCQuality **on** means configured, not necessarily used. The change
  is descriptive, not a significance test. Hits and expected findings
  are summed over repeats for recall. Noisy clean cases have no expected findings and at least one
  unmatched, non-ignored comment. Unmatched comments may still be useful findings.
- The frontier compares higher macro F1 and lower mean agent AI credits per review among configurations
  meeting all three limits. Both clean and positive cases are required. Agent credits exclude judging.
  Incomplete credits or latency give `n/a` for that mean; missing credits prevent cost ranking, not quality
  comparisons. Zero exported latency means unavailable; explicitly recorded zero credits count as zero.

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
