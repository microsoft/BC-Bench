import json
from hashlib import sha256
from unittest.mock import patch

import pytest
from bcbench_core.agent.experiment import ExperimentConfiguration
from bcbench_core.agent.metrics import AgentMetrics

from bcbench.analysis.code_review_comparison import compare
from bcbench.results.bceval_export import write_bceval_results
from bcbench.results.codereview import CodeReviewResultSummary
from bcbench.types import EvaluationCategory
from tests.conftest import create_codereview_entry, create_codereview_result


@pytest.fixture
def study(tmp_path):
    positive = create_codereview_entry(instance_id="sample__review-1")
    clean = create_codereview_entry(instance_id="sample__review-2", expected_comments=[], ignored_comments=positive.expected_comments[:1])
    dataset = tmp_path / "suite.jsonl"
    dataset.write_text("\n".join(entry.model_dump_json() for entry in (positive, clean)), encoding="utf-8")

    pin = {"name": "quality-v1", "content_sha256": "c" * 64}

    def run(name, *, model="one", revision=None, hit=True, noisy=False, cost=1.0, clean_cost=1.0, missing=False, invalid=False, failed=False, lsp=False, full=False, clean_only=False):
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
        results = [second] if clean_only else [first] if missing else [second, first]
        for result in results:
            result.experiment = ExperimentConfiguration(plugins=[f"BCQuality@{revision}"] if revision else None, al_lsp_enabled=lsp)
        summary = CodeReviewResultSummary.from_results(results, name)
        if full:
            summary.save(folder, "evaluation_summary.json")
        else:
            ids = [clean.instance_id] if clean_only else [positive.instance_id, clean.instance_id]
            selection = {
                **pin,
                "scope": "suite",
                "instance_ids": ids,
                "task_set_id": sha256(json.dumps(sorted(ids)).encode()).hexdigest(),
                "recall_defined": not clean_only,
            }
            payload = summary.to_dict()
            if clean_only:
                payload.update({"recall": None, "macro_recall": None, "f1": None, "macro_f1": None})
            (folder / "review_suite_summary.json").write_text(json.dumps({"review_suite": selection, "summary": payload}), encoding="utf-8")
        with patch.object(EvaluationCategory, "dataset_path", return_value=dataset):
            write_bceval_results(list(results), folder, name, "bceval_results.jsonl", EvaluationCategory.CODE_REVIEW)
        return name

    def report(*arms, repeats=1, **gates):
        manifest = tmp_path / "study.json"
        spec = {
            "suite": pin,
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
    assert "| one | 0.3333 to 0.5000 | 0.8333 to 0.8333 | +0.4167 | [+" in markdown
    assert markdown == report(("one", False, off[::-1]), ("one", True, on), repeats=2)
    assert "95% task interval" in markdown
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
    assert "Missing or incomplete off runs" in markdown
    assert "private failure details" not in markdown


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"lsp": True}, "Incompatible runs: different settings"),
        ({"revision": "b" * 40}, "Incompatible runs: BCQuality revision differs"),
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
    folders = [run("first"), run("second")]
    export = tmp_path / folders[1] / "bceval_results.jsonl"
    rows = [json.loads(line) for line in export.read_text(encoding="utf-8").splitlines()]
    rows[0]["input"] += "changed"
    export.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    with pytest.raises(ValueError, match="suite input"):
        report(("one", False, folders), repeats=2)


@pytest.mark.parametrize("changed", [{"name": "quality-v2"}, {"content_sha256": "b" * 64}, {"task_set_id": "b" * 64}, {"instance_ids": ["x", "x"]}])
def test_named_suite_requires_pinned_selection_and_verified_membership(study, tmp_path, changed):
    run, report = study
    folder = run("first")
    artifact = tmp_path / folder / "review_suite_summary.json"
    data = json.loads(artifact.read_text(encoding="utf-8"))
    data["review_suite"].update(changed)
    artifact.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="suite"):
        report(("one", False, [folder]))


def test_full_run_pin_is_not_a_suite_content_hash(study, tmp_path):
    run, report = study
    folder = run("full", full=True)
    summary = json.loads((tmp_path / folder / "evaluation_summary.json").read_text(encoding="utf-8"))
    task_hash = sha256(json.dumps(sorted(summary["instance_results"])).encode()).hexdigest()
    markdown = report(("one", False, [folder]), suite={"total": 2, "task_set_id": task_hash})
    assert "Full runs (no content pin)" in markdown
    with pytest.raises(ValueError, match="wrong task set"):
        report(("one", False, [folder]), suite={"total": 2, "task_set_id": "a" * 64})
    with pytest.raises(ValueError, match="expected only a named suite"):
        report(("one", False, [folder]))


def test_clean_only_suite_reports_noise_without_recall_f1_or_lift(study):
    run, report = study
    off = run("off", clean_only=True, noisy=True)
    on = run("on", revision="a" * 40, clean_only=True)
    markdown = report(("one", False, [off]), ("one", True, [on]))
    assert "n/a | 0/0 | n/a | 1/1 | 1 |" in markdown
    assert "missing stratum" in markdown
    assert "| one | n/a | n/a | n/a | Missing positive cases |" in markdown


def test_article_filter_requires_explicit_eligibility_for_effect(study, tmp_path):
    run, report = study
    off = run("off")
    on = run("on", revision="a" * 40)
    pin = {"name": "quality-v1:sample/topic", "content_sha256": "c" * 64}
    for folder in (off, on):
        artifact = tmp_path / folder / "review_suite_summary.json"
        data = json.loads(artifact.read_text(encoding="utf-8"))
        data["review_suite"].update(pin, article_effect_eligible=False)
        artifact.write_text(json.dumps(data), encoding="utf-8")
    markdown = report(("one", False, [off]), ("one", True, [on]), suite=pin)
    assert "Article filter not eligible for a paired comparison" in markdown


def test_constant_differences_keep_the_mean_and_explain_missing_interval(study):
    run, report = study
    markdown = report(("one", False, [run("off")]), ("one", True, [run("on", revision="a" * 40)]))
    assert "| +0.0000 | No variation or unstable bootstrap | 0.0000 |" in markdown


def test_missing_runs_are_not_reported_as_mixed_settings(study):
    _, report = study
    with pytest.raises(ValueError, match="Missing runs: supply at least one run directory"):
        report(("one", False, [None]))
