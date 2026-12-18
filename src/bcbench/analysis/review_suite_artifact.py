import json
from pathlib import Path

from pydantic import BaseModel

from bcbench.dataset.review_suites import ReviewSuite
from bcbench.results.codereview import CodeReviewResultSummary
from bcbench.types import EvaluationCategory


class _RunMetadata(BaseModel):
    run_id: str
    benchmark_version: str


class _ExportRow(BaseModel):
    id: str
    input: str
    expected: str
    metadata: _RunMetadata


def package_review_suite(export: Path, run: Path, output: Path) -> None:
    selection = ReviewSuite.model_validate_json((export / "review_suite.json").read_bytes())
    suite, source = ReviewSuite.resolve(selection.name, EvaluationCategory.CODE_REVIEW.dataset_path())
    dataset = export / "codereview.jsonl"
    if suite != selection or dataset.read_bytes() != source:
        raise ValueError("Export differs from the pinned code-review suite")

    summary = CodeReviewResultSummary.model_validate_json((run / "evaluation_summary.json").read_bytes())
    if summary.category != EvaluationCategory.CODE_REVIEW or summary.total != len(suite.instance_ids) or summary.instance_results.keys() != set(suite.instance_ids):
        raise ValueError("Expected one code-review result per selected entry")

    data = (run / "bceval_results.jsonl").read_bytes()
    exported = [_ExportRow.model_validate_json(line) for line in data.splitlines() if line.strip()]
    if any(row.metadata.run_id != summary.github_run_id or row.metadata.benchmark_version != summary.benchmark_version for row in exported):
        raise ValueError("Exported rows and summary belong to different runs or benchmark versions")
    actual = {row.id: (row.input, row.expected) for row in exported}
    expected = {entry.instance_id: (entry.get_task(), entry.get_expected_output()) for entry in EvaluationCategory.CODE_REVIEW.entry_class.load(dataset)}
    if len(exported) != len(expected) or actual != expected:
        raise ValueError("Run inputs or expected findings differ from the code-review selection")

    metrics = summary.to_dict()
    if not suite.recall_defined:
        for key in ("recall", "macro_recall", "f1", "macro_f1", "f_beta_05", "macro_f_beta_05", "f_beta_2", "macro_f_beta_2"):
            metrics[key] = None
    payload = {"review_suite": suite.model_dump(mode="json"), "summary": metrics}
    output.mkdir(parents=True, exist_ok=False)
    (output / "bceval_results.jsonl").write_bytes(data)
    (output / "review_suite_summary.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
