from __future__ import annotations

import json
from collections.abc import Collection, Sequence
from hashlib import sha256
from math import isfinite
from statistics import fmean
from typing import TYPE_CHECKING, NamedTuple

from bcbench_core.agent.experiment import ExperimentConfiguration
from bcbench_core.stats import bootstrap_ci
from pydantic import TypeAdapter

from bcbench.types import CommitSha, EvaluationCategory, HarnessName

if TYPE_CHECKING:
    from bcbench.results.codereview import CodeReviewResultSummary


class ComparisonKey(NamedTuple):
    benchmark_version: str
    agent_name: str
    agent_version: str
    judge_model: str
    task_set_id: str
    settings: str

    def mismatch(self, other: ComparisonKey) -> str | None:
        for field, left, right in zip(self._fields, self, other, strict=True):
            if left != right:
                return f"Incompatible runs: different {field}"
        return None


class PairedEffect(NamedTuple):
    mean: float
    ci_low: float | None
    ci_high: float | None


def task_set_id(scores: Collection[str], total: int) -> str | None:
    if not scores or len(scores) != total or len(set(scores)) != total or not all(scores):
        return None
    return sha256(json.dumps(sorted(scores)).encode()).hexdigest()


def is_baseline(experiment: ExperimentConfiguration | None) -> bool:
    return experiment is None or experiment.is_empty()


def bcquality_revision(experiment: ExperimentConfiguration | None) -> str | None:
    plugins = experiment.plugins if experiment else None
    revisions = [plugin.partition("@")[2] for plugin in plugins or () if plugin.partition("@")[0] == "BCQuality"]
    if not revisions:
        return None
    if len(revisions) != 1:
        raise ValueError("Expected one pinned BCQuality revision")
    return TypeAdapter[str](CommitSha).validate_python(revisions[0])


def comparison_key(run: CodeReviewResultSummary) -> ComparisonKey | None:
    """Match recorded settings except model and BCQuality. Named suites additionally require identical selection metadata."""
    result = comparison_key_or_reason(run)
    return result if isinstance(result, ComparisonKey) else None


def comparison_key_or_reason(run: CodeReviewResultSummary) -> ComparisonKey | str:
    tasks = task_set_id(run.instance_results, run.total)
    if not tasks:
        return "Missing or incomplete task scores: expected one score per task ID"
    if run.category != EvaluationCategory.CODE_REVIEW:
        return "Incompatible category: expected code-review"
    if run.agent_name not in HarnessName:
        return "Incompatible harness: unsupported agent_name"
    if not run.agent_version:
        return "Missing agent_version"
    for field, value in (("model", run.model), ("agent_version", run.agent_version), ("judge_model", run.judge_model), ("benchmark_version", run.benchmark_version)):
        if not value.strip() or value.lower() == "unknown":
            return f"Missing or unknown {field}"
    experiment = run.experiment or ExperimentConfiguration()
    try:
        revision = bcquality_revision(experiment)
    except ValueError:
        return "Invalid BCQuality configuration: use one pinned commit SHA"
    if revision:
        remaining = [p for p in experiment.plugins or () if p != f"BCQuality@{revision}"]
        experiment = experiment.model_copy(update={"plugins": remaining or None})
    settings = "" if is_baseline(experiment) else experiment.model_dump_json()
    return ComparisonKey(run.benchmark_version, run.agent_name, run.agent_version, run.judge_model, tasks, settings)


def paired_macro_f1(off: Sequence[CodeReviewResultSummary], on: Sequence[CodeReviewResultSummary]) -> PairedEffect | None:
    """Bootstrap task differences conditional on the observed runs, not run-to-run uncertainty."""
    result = paired_macro_f1_or_reason(off, on)
    return result if isinstance(result, PairedEffect) else None


def paired_macro_f1_or_reason(off: Sequence[CodeReviewResultSummary], on: Sequence[CodeReviewResultSummary]) -> PairedEffect | str:
    if not off or not on:
        return "Missing runs: need both BCQuality off and on"
    if len(off) != len(on):
        return "Incomplete repeats: need equal off and on run counts"
    runs = [*off, *on]
    reference: ComparisonKey | None = None
    for run in runs:
        key = comparison_key_or_reason(run)
        if isinstance(key, str):
            return key
        if reference is None:
            reference = key
        elif reason := reference.mismatch(key):
            return reason
        if run.model != off[0].model:
            return "Incompatible runs: model differs"
        if not run.github_run_id:
            return "Missing run ID"
        if run.valid_review_output_rate != 1:
            return "Incomplete coverage: invalid reviews"
        if any(not 0 <= score <= 1 for score in run.instance_results.values()):
            return "Invalid task F1: expected scores between 0 and 1"
    if len({run.github_run_id for run in runs}) != len(runs):
        return "Duplicate run ID: use distinct runs"
    revisions = {bcquality_revision(run.experiment) for run in on}
    if None in revisions or any(bcquality_revision(run.experiment) for run in off):
        return "Incompatible BCQuality arms: expected the plugin only in on runs"
    if len(revisions) != 1:
        return "Incompatible runs: BCQuality revision differs"

    differences = [fmean(run.instance_results[task] for run in on) - fmean(run.instance_results[task] for run in off) for task in sorted(off[0].instance_results)]
    interval = bootstrap_ci(differences)
    low, high = interval["ci_low"], interval["ci_high"]
    if low is None or high is None or not isfinite(low) or not isfinite(high):
        return PairedEffect(fmean(differences), None, None)
    return PairedEffect(fmean(differences), low, high)
