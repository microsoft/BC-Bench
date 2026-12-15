import argparse
from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from statistics import fmean
from typing import Annotated, NamedTuple

from bcbench_core.agent.experiment import ExperimentConfiguration
from pydantic import BaseModel, ConfigDict, Field, NonNegativeFloat, NonNegativeInt, PositiveInt, StrictBool, TypeAdapter

from bcbench.cli_options import BCQUALITY_PLUGIN_NAME
from bcbench.dataset import CodeReviewEntry
from bcbench.results.codereview import CodeReviewResultSummary
from bcbench.types import CommitSha, EvaluationCategory

type Rate = Annotated[float, Field(ge=0, le=1)]


class Arm(BaseModel, extra="forbid"):
    model: str = Field(min_length=1)
    bcquality: StrictBool
    runs: list[Path | None]


class Study(BaseModel, extra="forbid"):
    dataset: Path
    repeats: PositiveInt
    min_f1: Rate
    min_recall: Rate
    max_clean_noise: Rate
    arms: list[Arm] = Field(min_length=1)


class Score(BaseModel):
    model_config = ConfigDict(strict=True, allow_inf_nan=False, hide_input_in_errors=True)

    valid_review_output: bool
    error_message: str | None
    f1: Rate
    expected_comment_count: NonNegativeInt
    matched_comment_count: NonNegativeInt
    incorrect_comment_count: NonNegativeInt
    ai_credits: NonNegativeFloat | None = None
    latency: NonNegativeFloat | None = None


class ExportMetadata(Score):
    run_id: str
    model: str
    agent_version: str
    judge_model: str
    benchmark_version: str
    experiment: dict[str, object] | None
    git_branch: str | None


class ExportRow(BaseModel, hide_input_in_errors=True):
    id: str
    input: str
    expected: str
    metadata: ExportMetadata


type Run = dict[str, Score]


class Cohort(NamedTuple):
    benchmark: str
    harness: str
    version: str
    judge: str
    settings: str
    branch: str | None


def _load_run(folder: Path, arm: Arm, entries: dict[str, CodeReviewEntry], run_ids: set[str]) -> tuple[Run, Cohort, str | None]:
    summary = CodeReviewResultSummary.model_validate_json((folder / "evaluation_summary.json").read_bytes())
    if summary.category != EvaluationCategory.CODE_REVIEW or summary.model != arm.model:
        raise ValueError(f"{folder}: wrong category or model")
    if not summary.agent_version or any(value in ("", "unknown") for value in (summary.agent_name, summary.agent_version, summary.judge_model, summary.benchmark_version)):
        raise ValueError(f"{folder}: missing harness, judge or benchmark version")
    if not summary.github_run_id or summary.github_run_id in run_ids:
        raise ValueError(f"{folder}: missing or reused run ID")
    run_ids.add(summary.github_run_id)

    experiment = summary.experiment or ExperimentConfiguration()
    plugins = experiment.plugins or []
    bcquality = [p for p in plugins if p.partition("@")[0] == BCQUALITY_PLUGIN_NAME]
    if len(bcquality) != int(arm.bcquality):
        raise ValueError(f"{folder}: wrong BCQuality arm")
    revision = TypeAdapter[str](CommitSha).validate_python(bcquality[0].partition("@")[2]) if bcquality else None
    settings = experiment.model_copy(update={"plugins": [p for p in plugins if p not in bcquality] or None})
    exported_experiment = summary.experiment.model_dump(mode="json") if summary.experiment else None

    scores: Run = {}
    branches: set[str | None] = set()
    with (folder / "bceval_results.jsonl").open(encoding="utf-8") as stream:
        for line in stream:
            row = ExportRow.model_validate_json(line)
            score = row.metadata
            if row.id in scores or row.id not in entries:
                raise ValueError(f"{folder}: duplicate or unexpected entry")
            entry = entries[row.id]
            if row.input != entry.get_task() or row.expected != entry.get_expected_output():
                raise ValueError(f"{folder}: suite input or expected findings changed")
            if (score.run_id, score.model, score.agent_version, score.judge_model, score.benchmark_version) != (
                summary.github_run_id,
                summary.model,
                summary.agent_version,
                summary.judge_model,
                summary.benchmark_version,
            ) or score.experiment != exported_experiment:
                raise ValueError(f"{folder}: row metadata differs from run summary")
            # The export rounds F1 to three decimals, the leaderboard keeps six.
            f1 = summary.instance_results.get(row.id)
            if f1 is None or not 0 <= f1 <= 1 or abs(f1 - score.f1) > 0.000501:
                raise ValueError(f"{folder}: entry score differs from run summary")
            if score.valid_review_output and not score.error_message and (score.expected_comment_count != len(entry.expected_comments) or score.matched_comment_count > score.expected_comment_count):
                raise ValueError(f"{folder}: inconsistent expected or matched counts")
            scores[row.id] = score.model_copy(update={"f1": f1})
            branches.add(score.git_branch)
    if len(branches) != 1 or summary.total != len(scores) or scores.keys() != summary.instance_results.keys():
        raise ValueError(f"{folder}: mixed branches, empty export or inconsistent summary coverage")
    cohort = Cohort(summary.benchmark_version, summary.agent_name, summary.agent_version, summary.judge_model, settings.model_dump_json(), branches.pop())
    return scores, cohort, revision


def _mean(values: list[float | None]) -> float | None:
    known = [value for value in values if value is not None]
    return fmean(known) if known and len(known) == len(values) else None


@dataclass(frozen=True)
class Result:
    model: str
    on: bool
    missing: int
    failed: int
    invalid: int
    repeats: list[float]
    hits: int
    unmatched: int
    noisy: int
    credits: float | None
    seconds: float | None

    @property
    def f1(self) -> float:
        return fmean(self.repeats)


def summarize(arm: Arm, runs: Sequence[Run], expected: dict[str, int]) -> Result:
    rows = [row for run in runs for row in run.values()]
    missing = len(expected) * len(runs) - len(rows)
    failed = sum(bool(row.error_message) for row in rows)
    invalid = sum(not row.valid_review_output and not row.error_message for row in rows)
    if missing or failed or invalid:
        return Result(arm.model, arm.bcquality, missing, failed, invalid, [], 0, 0, 0, None, None)
    return Result(
        arm.model,
        arm.bcquality,
        0,
        0,
        0,
        [fmean(run[key].f1 for key in expected) for run in runs],
        sum(row.matched_comment_count for row in rows),
        sum(row.incorrect_comment_count for row in rows),
        sum(row.expected_comment_count == 0 and row.incorrect_comment_count > 0 for row in rows),
        _mean([row.ai_credits for row in rows]),
        _mean([row.latency or None for row in rows]),  # The export writes zero for unknown latency.
    )


def _format(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.4f}"


def render(study: Study, expected: dict[str, int], results: list[Result], provenance: str) -> str:
    total = len(expected) * study.repeats
    findings = sum(expected.values()) * study.repeats
    clean = sum(count == 0 for count in expected.values()) * study.repeats
    lines = [
        "# Code review comparison",
        "",
        provenance,
        "",
        (
            f"{len(expected)} entries x {study.repeats} repeats. Required: complete valid coverage, macro F1 >= {study.min_f1}, "
            f"pooled recall >= {study.min_recall}, noisy clean fraction <= {study.max_clean_noise}."
        ),
        "",
        "| Model | BCQuality | Valid | Missing | Failed | Invalid | Macro F1 | Hits / expected | Recall | Noisy / clean | Unmatched | Credits/review | Seconds/review | Tradeoff |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    complete = {(r.model, r.on): r for r in results if r.repeats}
    eligible = [r for r in complete.values() if findings and clean and r.f1 >= study.min_f1 and r.hits / findings >= study.min_recall and r.noisy / clean <= study.max_clean_noise]
    for result in results:
        valid = total - result.missing - result.failed - result.invalid
        prefix = f"| {result.model} | {'on' if result.on else 'off'} | {valid}/{total} | {result.missing} | {result.failed} | {result.invalid} |"
        if not result.repeats:
            lines.append(prefix + " n/a | n/a | n/a | n/a | n/a | n/a | n/a | incomplete |")
            continue
        if not findings or not clean:
            status = "missing stratum"
        elif result not in eligible:
            status = "below gate"
        elif result.credits is None:
            status = "unknown cost"
        elif any(other.credits is not None and other.credits <= result.credits and other.f1 >= result.f1 and (other.credits < result.credits or other.f1 > result.f1) for other in eligible):
            status = "dominated"
        else:
            status = "frontier"
        recall = _format(result.hits / findings if findings else None)
        lines.append(
            f"{prefix} {result.f1:.4f} | {result.hits}/{findings} | {recall} | {result.noisy}/{clean} | {result.unmatched} | {_format(result.credits)} | {_format(result.seconds)} | {status} |"
        )
    lines.extend(
        [
            "",
            (
                "Unmatched means outside the benchmark matches, not verified false alarms. Ignored comments are neutral. "
                "Frontier = no other eligible option with at least as high F1 and at most as many agent credits, one strictly better."
            ),
            "",
            "## Paired BCQuality lift (on minus off)",
            "",
            "| Model | Macro F1 change by repeat | Mean change | Extra credits/review |",
            "|---|---|---:|---:|",
        ]
    )
    for model in sorted({r.model for r in results}):
        off, on = complete.get((model, False)), complete.get((model, True))
        if not off or not on:
            lines.append(f"| {model} | no complete pair | n/a | n/a |")
            continue
        deltas = [b - a for a, b in zip(off.repeats, on.repeats, strict=True)]
        cost = on.credits - off.credits if on.credits is not None and off.credits is not None else None
        lines.append(f"| {model} | {', '.join(f'{d:+.4f}' for d in deltas)} | {fmean(deltas):+.4f} | {_format(cost)} |")
    return "\n".join(lines)


def compare(manifest: Path) -> str:
    study = Study.model_validate_json(manifest.read_bytes())
    dataset = manifest.parent / study.dataset
    suite = CodeReviewEntry.load(dataset)
    entries = {entry.instance_id: entry for entry in suite}
    if not entries or len(entries) != len(suite):
        raise ValueError("Empty suite or duplicate entry IDs")
    expected = {key: len(entry.expected_comments) for key, entry in entries.items()}
    if len({(a.model, a.bcquality) for a in study.arms}) != len(study.arms):
        raise ValueError("Duplicate model and BCQuality arm")
    run_ids: set[str] = set()
    cohorts: set[Cohort] = set()
    revisions: set[str] = set()
    results: list[Result] = []
    for arm in study.arms:
        if len(arm.runs) != study.repeats:
            raise ValueError("Supply one directory or null per declared repeat")
        runs: list[Run] = []
        for folder in arm.runs:
            if folder is None:
                runs.append({})
                continue
            scores, cohort, revision = _load_run(manifest.parent / folder, arm, entries, run_ids)
            cohorts.add(cohort)
            if revision:
                revisions.add(revision)
            runs.append(scores)
        results.append(summarize(arm, runs, expected))
    if len(cohorts) != 1 or len(revisions) > 1:
        raise ValueError("Require one benchmark, harness, experiment, branch, judge and BCQuality revision")
    cohort = cohorts.pop()
    provenance = (
        f"Suite `{sha256(dataset.read_bytes()).hexdigest()[:12]}`; BC-Bench {cohort.benchmark}; {cohort.harness} {cohort.version}; "
        f"judge {cohort.judge}; settings `{sha256(cohort.settings.encode()).hexdigest()[:12]}`; BCQuality `{next(iter(revisions), 'off')}`."
    )
    return render(study, expected, results, provenance)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Compare matched code review summary artifacts as Markdown.")
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    try:
        print(compare(args.manifest))
    except (OSError, ValueError) as error:
        parser.error(str(error))
