# Code-review diagnostics

Generate native JSONL from the [pinned selections](../../dataset/codereview-suites.json) without independently editing copies of the [canonical dataset](../../dataset/codereview.jsonl). Run from the repository root. Both commands require a **new** output directory.

```powershell
uv run python tools\code-review\export_suite.py export canary-v1 .bcbench\canary
uv run python tools\code-review\export_suite.py package .bcbench\canary .bcbench\downloaded-summary .bcbench\comparison
```

`export` writes `codereview.jsonl` in manifest order and a separate `review_suite.json` for offline comparison. Keep the latter outside the reviewed workspace. Select `canary-v1` (two positives and two clean controls), `functional-v1` (three upgrade cases), `functional-v1:upgrade/enum-values-additive-at-end` (one exact article), or `quality-v1` (six cases including the canary). These overlapping public diagnostics are not holdouts or model rankings.

Article filters select whole cases by expected-comment or entry metadata, not ignored comments. No v1 article has a verified positive and clean pair. Only list an article in `verified_articles` after independently verifying both cases. Clean-only summaries have no defined recall.

The stock Copilot pipeline **does not accept a dataset path**. For an authorized smoke run only, use a disposable ref with the generated four-row canary in place of `dataset/codereview.jsonl`, `category: code-review` and `test_run: true`. Check the four IDs before dispatch. This samples all four in random order and skips Kusto. Never merge that ref or run it in full mode. A larger selection would be sampled down to four.

Keep the stock `evaluation_summary.json` out of `result update`: it is still shaped like a full run. From the original source checkout, use `package` with the original export and the downloaded folder containing that summary and `bceval_results.jsonl`. It checks the selection, task inputs, expected text, run ID and benchmark version, then writes only `review_suite_summary.json` and `bceval_results.jsonl` for offline comparison. Retain the source revision and original export: the stock results do not attest to every source field.

The content pin is SHA-256 of `json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()` over source rows in manifest order, not the JSONL file bytes. Even an article filter verifies its entire parent suite. Give changed membership or content a new version. `task_set_id` identifies only the unordered set of IDs. Compare matching selections and content pins within one benchmark version and evaluation configuration.
