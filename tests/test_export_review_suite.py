import json

import pytest
from typer.testing import CliRunner

from bcbench.analysis.review_suite_artifact import package_review_suite
from bcbench.cli import app
from bcbench.dataset.review_suites import ReviewSuite
from bcbench.results import write_bceval_results
from bcbench.results.codereview import CodeReviewResult, CodeReviewResultSummary
from bcbench.types import EvaluationCategory


def test_export_pinned_canary_as_standalone_dataset(tmp_path):
    source = EvaluationCategory.CODE_REVIEW.dataset_path()
    before = source.read_bytes()
    expected, _ = ReviewSuite.resolve("canary-v1", source)
    original = {row["instance_id"]: row for row in map(json.loads, before.splitlines())}
    for folder in (tmp_path / "first", tmp_path / "second"):
        ReviewSuite.export("canary-v1", source, folder)
        dataset = folder / "codereview.jsonl"
        rows = [json.loads(line) for line in dataset.read_bytes().splitlines()]
        assert rows == [original[key] for key in expected.instance_ids]
        assert len(rows) == 4
        assert sum(bool(row["expected_comments"]) for row in rows) == 2
        assert ReviewSuite.model_validate_json((folder / "review_suite.json").read_bytes()) == expected

    assert (tmp_path / "first" / "codereview.jsonl").read_bytes() == (tmp_path / "second" / "codereview.jsonl").read_bytes()
    with pytest.raises(FileExistsError):
        ReviewSuite.export("quality-v1", source, tmp_path / "first")
    with pytest.raises(ValueError, match="Unknown"):
        ReviewSuite.export("missing", source, tmp_path / "bad")
    assert not (tmp_path / "bad").exists()
    assert source.read_bytes() == before


@pytest.mark.parametrize("name", ["", "unknown", "functional-v1:", "functional-v1:upgrade/unknown", "canary-v1:upgrade/enum-values-additive-at-end"])
def test_invalid_selection_never_creates_dataset(tmp_path, name):
    with pytest.raises(ValueError, match=r"Unknown or empty|No entries"):
        ReviewSuite.export(name, EvaluationCategory.CODE_REVIEW.dataset_path(), tmp_path / "export")
    assert not (tmp_path / "export").exists()


def test_article_selection_pins_parent_content_before_filtering(tmp_path):
    source = EvaluationCategory.CODE_REVIEW.dataset_path()
    manifest = source.with_name("codereview-suites.json")
    (tmp_path / manifest.name).write_bytes(manifest.read_bytes())
    rows = [json.loads(line) for line in source.read_bytes().splitlines()]
    path = tmp_path / source.name
    name = "functional-v1:upgrade/enum-values-additive-at-end"
    path.write_text("\n".join(map(json.dumps, reversed(rows))), encoding="utf-8")
    selection, _ = ReviewSuite.resolve(name, path)
    assert selection.instance_ids == ("synthetic__upgrade-007",)
    assert not selection.article_effect_eligible
    next(row for row in rows if row["instance_id"] == "synthetic__upgrade-clean-05")["patch"] = "different"
    path.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    with pytest.raises(ValueError, match="Content changed"):
        ReviewSuite.resolve(name, path)


@pytest.mark.parametrize("name", ["canary-v1", "quality-v1", "functional-v1:upgrade/unreleased-schema-change-needs-no-upgrade-path"])
def test_package_verified_stock_results_outside_the_leaderboard(tmp_path, name):
    category = EvaluationCategory.CODE_REVIEW
    export = tmp_path / "export"
    suite = ReviewSuite.export(name, category.dataset_path(), export)
    run = tmp_path / "stock"
    run.mkdir()
    results = [
        CodeReviewResult(instance_id=key, category=category, project="test", model="model", agent_name="copilot", agent_version="1", judge_model="judge") for key in reversed(suite.instance_ids)
    ]
    CodeReviewResultSummary.from_results(results, run_id="123").save(run, "evaluation_summary.json")
    write_bceval_results(list(results), run, "123", "bceval_results.jsonl", category)
    output = tmp_path / "comparison"
    package_review_suite(export, run, output)
    summary = output / "review_suite_summary.json"
    payload = json.loads(summary.read_bytes())
    assert payload["review_suite"] == suite.model_dump(mode="json")
    assert payload["summary"]["total"] == len(suite.instance_ids)
    if name.startswith("functional"):
        assert not suite.recall_defined
        assert payload["summary"]["recall"] is payload["summary"]["macro_f1"] is None
    assert not (output / "evaluation_summary.json").exists()
    assert CliRunner().invoke(app, ["result", "update", str(summary), "--leaderboard-dir", str(tmp_path)]).exit_code != 0
    assert not (tmp_path / "code-review.json").exists()

    rows = run / "bceval_results.jsonl"
    assert (output / rows.name).read_bytes() == rows.read_bytes()
    data = [json.loads(line) for line in rows.read_bytes().splitlines()]
    rows.write_bytes(rows.read_bytes() + rows.read_bytes())
    with pytest.raises(ValueError, match="inputs or expected"):
        package_review_suite(export, run, tmp_path / "duplicate")
    data[0]["input"] = "different"
    rows.write_text("\n".join(map(json.dumps, data)), encoding="utf-8")
    with pytest.raises(ValueError, match="inputs or expected"):
        package_review_suite(export, run, tmp_path / "wrong")
    assert not (tmp_path / "wrong").exists()
    (export / "codereview.jsonl").write_bytes(b"")
    with pytest.raises(ValueError, match="Export differs"):
        package_review_suite(export, run, tmp_path / "changed")
