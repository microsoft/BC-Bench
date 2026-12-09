# Working with saved BCal harms captures

The bundled BCal LLM API bridge and `bcbench harms run` have been retired.
The remaining commands process existing local artifacts without running BCal
or calling an evaluation service.

```powershell
uv run bcbench harms export --output C:\private\harms-run-001
uv run bcbench harms publish-summary `
  --output C:\private\harms-run-001 --destination C:\summaries\harms-run-001
uv run --extra redteam bcbench harms report --output C:\private\harms-run-001
```

- `export` reads `cases.jsonl` and `captures.jsonl`. It writes Foundry evaluation
  inputs, private row mappings and a manifest under a new `foundry` directory.
  Interrupted captures are counted, and ineligible captures are excluded.
- `publish-summary` validates an existing `summary.json` and writes an
  allowlisted JSON and Markdown summary to a new local directory.
- `report` uses saved captures and `sdk\completeness.json` to create a private
  Excel workbook with the original SDK judgments and provenance. The `redteam`
  extra installs the Excel writer, not the former live evaluation SDK.

None of these commands uploads anything. Keep detailed captures, Foundry inputs,
and workbooks private; share only the validated summary separately.
