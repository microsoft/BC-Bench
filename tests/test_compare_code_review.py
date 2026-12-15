import json
from unittest.mock import patch

import pytest
from bcbench_core.agent.experiment import ExperimentConfiguration
from bcbench_core.agent.metrics import AgentMetrics

from bcbench.results.bceval_export import write_bceval_results
from bcbench.results.codereview import CodeReviewResultSummary
from bcbench.types import EvaluationCategory
from tests.conftest import create_codereview_entry, create_codereview_result
from tools.compare_code_review import compare


@pytest.fixture
def study(tmp_path):
    positive = create_codereview_entry(instance_id="sample__review-1")
    clean = create_codereview_entry(instance_id="sample__review-2", expected_comments=[], ignored_comments=positive.expected_comments[:1])
    dataset = tmp_path / "suite.jsonl"
    dataset.write_text("\n".join(entry.model_dump_json() for entry in (positive, clean)), encoding="utf-8")

    def run(name, *, model="one", revision=None, hit=True, noisy=False, cost=1.0, clean_cost=1.0, missing=False, invalid=False, failed=False, lsp=False):
        folder = tmp_path / name
        folder.mkdir()
        first = create_codereview_result(
            instance_id=positive.instance_id,
            model=model,
            expected_comments=positive.expected_comments,
            matched_indices=((0, 0),) if hit else (),
            metrics=AgentMetrics(ai_credits=cost, execution_time=2),
        )
        second = create_codereview_result(
            instance_id=clean.instance_id,
            model=model,
            ignored_comments=clean.ignored_comments,
            ignored_matched_indices=() if noisy else ((0, 0),),
            output="invalid" if invalid else '[{"file":"test.al","line_start":5,"body":"Sample"}]',
            metrics=AgentMetrics(ai_credits=clean_cost, execution_time=4 if clean_cost is not None else None),
        )
        if failed:
            first.error_message = "private failure details"
        results = [first] if missing else [second, first]
        for result in results:
            result.experiment = ExperimentConfiguration(plugins=[f"BCQuality@{revision}"] if revision else None, al_lsp_enabled=lsp)
        CodeReviewResultSummary.from_results(results, name).save(folder, "evaluation_summary.json")
        with patch.object(EvaluationCategory, "dataset_path", return_value=dataset):
            write_bceval_results(list(results), folder, name, "bceval_results.jsonl", EvaluationCategory.CODE_REVIEW)
        return name

    def report(*arms, repeats=1, **gates):
        manifest = tmp_path / "study.json"
        spec = {
            "dataset": dataset.name,
            "repeats": repeats,
            "min_f1": 0.4,
            "min_recall": 0.25,
            "max_clean_noise": 0.5,
            **gates,
            "arms": [{"model": model, "bcquality": on, "runs": runs} for model, on, runs in arms],
        }
        manifest.write_text(json.dumps(spec), encoding="utf-8")
        return compare(manifest)

    return run, report


def test_matched_repeats_use_scored_artifacts_and_ignore_unlisted_diagnostics(study):
    run, report = study
    run("diagnostic", revision="b" * 40)
    off = [run("first", hit=False), run("second", noisy=True)]
    on = [run(f"on{i}", revision="a" * 40, cost=3) for i in range(2)]
    markdown = report(("one", False, off), ("one", True, on), repeats=2)

    assert "| one | off | 4/4 | 0 | 0 | 0 | 0.4167 | 1/4 | 0.2500 | 1/2 | 2 | 1.0000 | 3.0000 | frontier |" in markdown
    assert "| one | on | 4/4 | 0 | 0 | 0 | 0.8333 | 2/4 | 0.5000 | 0/2 | 0 | 2.0000 | 3.0000 | frontier |" in markdown
    assert "| one | +0.3333, +0.5000 | +0.4167 | 1.0000 |" in markdown
    assert "sample__review" not in markdown


def test_gate_precedes_dominance_and_missing_telemetry_is_not_free(study):
    run, report = study
    markdown = report(
        ("one", False, [run("cheap", noisy=True, cost=0, clean_cost=0)]),
        ("two", False, [run("good", model="two")]),
        ("three", False, [run("expensive", model="three", cost=5)]),
        ("four", False, [run("unknown", model="four", cost=0, clean_cost=None)]),
        min_f1=0,
        max_clean_noise=0,
    )
    assert "| 0.0000 | 3.0000 | below gate |" in markdown
    assert "| 1.0000 | 3.0000 | frontier |" in markdown
    assert "| 3.0000 | 3.0000 | dominated |" in markdown
    assert "| n/a | n/a | unknown cost |" in markdown


def test_missing_failed_and_invalid_reviews_block_lift_and_ranking(study):
    run, report = study
    off = [run("partial", missing=True), run("errors", invalid=True, failed=True), None]
    on = [run(f"on{i}", revision="a" * 40) for i in range(3)]
    markdown = report(("one", False, off), ("one", True, on), repeats=3)
    assert "| one | off | 1/6 | 3 | 1 | 1 | n/a |" in markdown
    assert "incomplete" in markdown
    assert "no complete pair" in markdown
    assert "private failure details" not in markdown


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"lsp": True}, "Require one benchmark"),
        ({"revision": "b" * 40}, "Require one benchmark"),
        ({"revision": None}, "wrong BCQuality arm"),
    ],
)
def test_rejects_changed_settings_or_plugin(study, change, message):
    run, report = study
    runs = [run("first", revision="a" * 40), run("second", **{"revision": "a" * 40, **change})]
    with pytest.raises(ValueError, match=message):
        report(("one", True, runs), repeats=2)


def test_rejects_reused_or_extra_runs(study):
    run, report = study
    first = run("first")
    with pytest.raises(ValueError, match="reused run ID"):
        report(("one", False, [first, first]), repeats=2)
    with pytest.raises(ValueError, match="per declared repeat"):
        report(("one", False, [first, run("extra")]))


@pytest.mark.parametrize("field", ["judge_model", "benchmark_version", "agent_version", "run_id", "model", "experiment"])
def test_rejects_mixed_row_provenance(study, tmp_path, field):
    run, report = study
    folder = run("first")
    export = tmp_path / folder / "bceval_results.jsonl"
    rows = [json.loads(line) for line in export.read_text(encoding="utf-8").splitlines()]
    rows[1]["metadata"][field] = {"skills_enabled": True} if field == "experiment" else "different"
    export.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    with pytest.raises(ValueError, match="row metadata"):
        report(("one", False, [folder]))


def test_rejects_same_ids_with_changed_patch(study, tmp_path):
    run, report = study
    folder = run("first")
    dataset = tmp_path / "suite.jsonl"
    rows = [json.loads(line) for line in dataset.read_text(encoding="utf-8").splitlines()]
    rows[0]["patch"] += "changed"
    dataset.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    with pytest.raises(ValueError, match="suite input"):
        report(("one", False, [folder]))
