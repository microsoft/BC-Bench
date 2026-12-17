import pytest
from bcbench_core.agent.experiment import ExperimentConfiguration
from bcbench_core.stats import bootstrap_ci

from bcbench.results.codereview import CodeReviewResultSummary
from bcbench.results.review_comparison import comparison_key, is_baseline, paired_macro_f1, paired_macro_f1_or_reason, task_set_id
from tests.conftest import create_codereview_result


def _run(name, scores, *, on=False, **updates):
    summary = CodeReviewResultSummary.from_results([create_codereview_result()], name)
    experiment = ExperimentConfiguration(plugins=[f"BCQuality@{'a' * 40}"]) if on else None
    return summary.model_copy(update={"total": len(scores), "instance_results": scores, "experiment": experiment, **updates})


def test_bootstrap_pairs_tasks_after_averaging_within_arms():
    off = [_run("a", {"x": 0, "y": 1, "z": 0.5}), _run("b", {"x": 1, "y": 1, "z": 0.5})]
    on = [_run("c", {"z": 0.5, "y": 0, "x": 1}, on=True), _run("d", {"x": 1, "y": 0.5, "z": 0.5}, on=True)]
    effect = paired_macro_f1(off, on)
    expected = bootstrap_ci([0.5, -0.75, 0.0])
    assert effect is not None
    assert effect.mean == pytest.approx(-1 / 12)
    assert (effect.ci_low, effect.ci_high) == (expected["ci_low"], expected["ci_high"])
    assert paired_macro_f1(off, on[::-1]) == paired_macro_f1(off[::-1], on) == effect


def test_constant_task_differences_are_not_evidence_of_certainty():
    off = _run("a", {"x": 0, "y": 0}, experiment=ExperimentConfiguration())
    on = _run("b", {"x": 1, "y": 1}, on=True)
    assert is_baseline(off.experiment)
    assert is_baseline(None)
    assert not is_baseline(on.experiment)
    assert paired_macro_f1([off], [on]) == (1, None, None)
    assert paired_macro_f1([off, off], [on]) is None
    assert paired_macro_f1([off], [off.model_copy(update={"github_run_id": "c"})]) is None


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"agent_name": "BC PR Review"}, "unsupported agent_name"),
        ({"judge_model": "unknown"}, "Missing or unknown judge_model"),
        ({"judge_model": "another-judge"}, "different judge_model"),
        ({"model": "other"}, "model differs"),
        ({"agent_version": "2"}, "different agent_version"),
        ({"benchmark_version": "other"}, "different benchmark_version"),
        ({"valid_review_output_rate": 0.5}, "invalid reviews"),
        ({"github_run_id": None}, "Missing run ID"),
        ({"github_run_id": "a"}, "Duplicate run ID"),
        ({"experiment": ExperimentConfiguration(plugins=["BCQuality@local"])}, "pinned commit SHA"),
        ({"experiment": ExperimentConfiguration(plugins=[f"BCQuality@{'a' * 40}"], skills_enabled=True)}, "different settings"),
        ({"instance_results": {}}, "incomplete task scores"),
        ({"instance_results": {"y": 1}}, "different task_set_id"),
        ({"instance_results": {"x": float("nan")}}, "Invalid task F1"),
    ],
)
def test_incomparable_or_incomplete_pairs_are_withheld(changes, reason):
    off = _run("a", {"x": 0})
    on = _run("b", {"x": 1}, on=True).model_copy(update=changes)
    assert paired_macro_f1([off], [on]) is None
    diagnosis = paired_macro_f1_or_reason([off], [on])
    assert isinstance(diagnosis, str)
    assert reason in diagnosis


def test_task_set_identity_requires_full_coverage_and_ignores_order_and_scores():
    run = _run("a", {"b": 0, "a": 1})
    key = comparison_key(run)
    assert key is not None
    assert key.task_set_id == task_set_id({"a": 0, "b": 1}, 2)
    assert task_set_id({"a": 0}, 2) is None
    assert task_set_id({}, 0) is None
