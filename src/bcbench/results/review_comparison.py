from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from hashlib import sha256
from math import isfinite
from statistics import fmean
from typing import TYPE_CHECKING, NamedTuple

from bcbench_core.agent.experiment import ExperimentConfiguration
from bcbench_core.stats import bootstrap_ci

from bcbench.cli_options import BCQUALITY_PLUGIN_NAME
from bcbench.types import EvaluationCategory, HarnessName

if TYPE_CHECKING:
    from bcbench.results.codereview import CodeReviewResultSummary


class ComparisonKey(NamedTuple):
    benchmark_version: str
    agent_name: str
    agent_version: str
    judge_model: str
    task_set_id: str
    settings: str


class PairedEffect(NamedTuple):
    mean: float
    ci_low: float | None
    ci_high: float | None


def task_set_id(scores: Mapping[str, float], total: int) -> str | None:
    if not scores or len(scores) != total or not all(scores):
        return None
    return sha256(json.dumps(sorted(scores)).encode()).hexdigest()


def is_baseline(experiment: ExperimentConfiguration | None) -> bool:
    return experiment is None or experiment.is_empty()


def bcquality_revision(experiment: ExperimentConfiguration | None) -> str | None:
    plugins = experiment.plugins if experiment else None
    revisions = [plugin.partition("@")[2] for plugin in plugins or () if plugin.partition("@")[0] == BCQUALITY_PLUGIN_NAME]
    if not revisions:
        return None
    if len(revisions) != 1 or not re.fullmatch(r"[0-9a-fA-F]{40}", revisions[0]):
        raise ValueError("Expected one pinned BCQuality revision")
    return revisions[0]


def comparison_key(run: CodeReviewResultSummary) -> ComparisonKey | None:
    """Match recorded settings except model and BCQuality. Named suites additionally require identical selection metadata."""
    tasks = task_set_id(run.instance_results, run.total)
    if not tasks or run.category != EvaluationCategory.CODE_REVIEW or run.agent_name not in HarnessName or not run.agent_version:
        return None
    if any(not value.strip() or value.lower() == "unknown" for value in (run.model, run.agent_version, run.judge_model, run.benchmark_version)):
        return None
    experiment = run.experiment or ExperimentConfiguration()
    try:
        revision = bcquality_revision(experiment)
    except ValueError:
        return None
    if revision:
        remaining = [p for p in experiment.plugins or () if p != f"{BCQUALITY_PLUGIN_NAME}@{revision}"]
        experiment = experiment.model_copy(update={"plugins": remaining or None})
    settings = "" if is_baseline(experiment) else experiment.model_dump_json()
    return ComparisonKey(run.benchmark_version, run.agent_name, run.agent_version, run.judge_model, tasks, settings)


def paired_macro_f1(off: Sequence[CodeReviewResultSummary], on: Sequence[CodeReviewResultSummary]) -> PairedEffect | None:
    """Bootstrap task differences conditional on the observed runs, not run-to-run uncertainty."""
    if not off or len(off) != len(on):
        return None
    runs = [*off, *on]
    key = comparison_key(off[0])
    if key is None or any(comparison_key(run) != key or run.model != off[0].model for run in runs):
        return None
    if any(not run.github_run_id or run.valid_review_output_rate != 1 or any(not 0 <= score <= 1 for score in run.instance_results.values()) for run in runs):
        return None
    if len({run.github_run_id for run in runs}) != len(runs):
        return None
    revisions = {bcquality_revision(run.experiment) for run in on}
    if None in revisions or len(revisions) != 1 or any(bcquality_revision(run.experiment) for run in off):
        return None

    differences = [fmean(run.instance_results[task] for run in on) - fmean(run.instance_results[task] for run in off) for task in sorted(off[0].instance_results)]
    interval = bootstrap_ci(differences)
    low, high = interval["ci_low"], interval["ci_high"]
    if low is None or high is None or not isfinite(low) or not isfinite(high):
        return PairedEffect(fmean(differences), None, None)
    return PairedEffect(fmean(differences), low, high)
