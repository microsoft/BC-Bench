from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from statistics import fmean
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, NonNegativeFloat, NonNegativeInt, PositiveInt, StrictBool

from bcbench.results.codereview import CodeReviewResultSummary
from bcbench.results.review_comparison import ComparisonKey, bcquality_revision, comparison_key_or_reason, paired_macro_f1_or_reason, task_set_id

type Rate = Annotated[float, Field(ge=0, le=1)]
type Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class SuitePin(BaseModel, extra="forbid"):
    name: str = Field(min_length=1)
    content_sha256: Digest


class FullRunPin(BaseModel, extra="forbid"):
    task_set_id: Digest
    total: PositiveInt


class Selection(BaseModel):
    scope: Literal["suite"]
    name: str
    content_sha256: Digest
    task_set_id: Digest
    instance_ids: tuple[str, ...] = Field(min_length=1)
    recall_defined: bool
    article_effect_eligible: bool | None = None


class SuiteArtifact(BaseModel, hide_input_in_errors=True):
    review_suite: Selection
    summary: dict[str, JsonValue]


class Arm(BaseModel, extra="forbid"):
    model: str = Field(min_length=1)
    bcquality: StrictBool
    runs: list[Path | None]


class Study(BaseModel, extra="forbid"):
    suite: SuitePin | FullRunPin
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
    metadata: Score


@dataclass
class Cohort:
    pin: SuitePin | FullRunPin
    selection: Selection | None = None
    run_ids: set[str] = field(default_factory=set)
    keys: set[ComparisonKey] = field(default_factory=set)
    branches: set[str | None] = field(default_factory=set)
    revisions: set[str] = field(default_factory=set)
    tasks: dict[str, tuple[str, str]] = field(default_factory=dict)
    expected: dict[str, int] = field(default_factory=dict)

    @property
    def task_set(self) -> FullRunPin:
        if isinstance(self.pin, FullRunPin):
            return self.pin
        if self.selection is None:
            raise ValueError("Need at least one named suite run")
        return FullRunPin(task_set_id=self.selection.task_set_id, total=len(self.selection.instance_ids))

    def load_summary(self, folder: Path, arm: Arm) -> CodeReviewResultSummary:
        named = folder / "review_suite_summary.json"
        full = folder / "evaluation_summary.json"
        if isinstance(self.pin, SuitePin):
            if full.exists():
                raise ValueError(f"{folder}: expected only a named suite summary")
            artifact = SuiteArtifact.model_validate_json(named.read_bytes())
            selection = artifact.review_suite
            if (selection.name, selection.content_sha256) != (self.pin.name, self.pin.content_sha256) or (self.selection and selection != self.selection):
                raise ValueError(f"{folder}: suite selection differs")
            ids = selection.instance_ids
            if task_set_id(ids, len(ids)) != selection.task_set_id:
                raise ValueError(f"{folder}: inconsistent suite task set")
            self.selection = selection
            # Clean-only suites deliberately omit undefined aggregate metrics. Only per-task scores are consumed.
            if not selection.recall_defined:
                for metric in ("recall", "f1", "f_beta_05", "f_beta_2", "macro_recall", "macro_f1", "macro_f_beta_05", "macro_f_beta_2"):
                    if artifact.summary.get(metric) is None:
                        artifact.summary.pop(metric, None)
            summary = CodeReviewResultSummary.model_validate(artifact.summary)
            if not summary.instance_results.keys() <= set(ids):
                raise ValueError(f"{folder}: unexpected suite entry")
        else:
            if named.exists():
                raise ValueError(f"{folder}: expected only a full run summary")
            summary = CodeReviewResultSummary.model_validate_json(full.read_bytes())
        key = comparison_key_or_reason(summary)
        if isinstance(key, str):
            raise ValueError(f"{folder}: {key}")  # noqa: TRY004 - the string describes invalid artifact data, not a type error
        if summary.model != arm.model:
            raise ValueError(f"{folder}: model differs from the manifest")
        if not summary.github_run_id:
            raise ValueError(f"{folder}: missing run ID")
        if summary.github_run_id in self.run_ids:
            raise ValueError(f"{folder}: reused run ID")
        self.run_ids.add(summary.github_run_id)
        revision = bcquality_revision(summary.experiment)
        if bool(revision) != arm.bcquality:
            raise ValueError(f"{folder}: wrong BCQuality arm")
        if revision:
            self.revisions.add(revision)
        # Partial runs only contribute coverage. Check membership against the declared set before reporting.
        tasks = self.task_set
        if summary.total > tasks.total or (summary.total == tasks.total and key.task_set_id != tasks.task_set_id):
            raise ValueError(f"{folder}: wrong task set")
        key = key._replace(task_set_id=tasks.task_set_id)
        if self.keys and (reason := next(iter(self.keys)).mismatch(key)):
            raise ValueError(f"{folder}: {reason}")
        self.keys.add(key)
        return summary


def _load_scores(folder: Path, summary: CodeReviewResultSummary, cohort: Cohort) -> list[Score]:
    exported_experiment = summary.experiment.model_dump(mode="json") if summary.experiment else None

    scores: dict[str, Score] = {}
    with (folder / "bceval_results.jsonl").open(encoding="utf-8") as stream:
        for line in stream:
            row = ExportRow.model_validate_json(line)
            score = row.metadata
            if row.id in scores or row.id not in summary.instance_results:
                raise ValueError(f"{folder}: duplicate or unexpected entry")
            task = (row.input, row.expected)
            if cohort.tasks.setdefault(row.id, task) != task:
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
            if score.valid_review_output and not score.error_message:
                count = score.expected_comment_count
                if cohort.expected.setdefault(row.id, count) != count or bool(row.expected) != bool(count) or score.matched_comment_count > count:
                    raise ValueError(f"{folder}: inconsistent expected or matched counts")
            scores[row.id] = score
            cohort.branches.add(score.git_branch)
    if scores.keys() != summary.instance_results.keys() or round(fmean(score.valid_review_output for score in scores.values()), 3) != summary.valid_review_output_rate:
        raise ValueError(f"{folder}: inconsistent summary coverage")
    return list(scores.values())


def _mean(values: list[float | None]) -> float | None:
    known = [value for value in values if value is not None]
    return fmean(known) if known and len(known) == len(values) else None


@dataclass(frozen=True)
class Result:
    model: str
    on: bool
    observed: int
    failed: int
    invalid: int
    runs: list[CodeReviewResultSummary]
    hits: int
    unmatched: int
    noisy: int
    credits: float | None
    seconds: float | None

    @property
    def f1(self) -> float:
        return fmean(self.run_means)

    @property
    def run_means(self) -> list[float]:
        return [fmean(run.instance_results.values()) for run in self.runs]


def _summarize(arm: Arm, root: Path, cohort: Cohort) -> Result:
    runs: list[CodeReviewResultSummary] = []
    rows: list[Score] = []
    for path in arm.runs:
        if path is not None:
            summary = cohort.load_summary(root / path, arm)
            runs.append(summary)
            rows.extend(_load_scores(root / path, summary, cohort))
    failed = sum(bool(row.error_message) for row in rows)
    invalid = sum(not row.valid_review_output and not row.error_message for row in rows)
    if not runs or len(rows) != cohort.task_set.total * len(arm.runs) or failed or invalid:
        return Result(arm.model, arm.bcquality, len(rows), failed, invalid, [], 0, 0, 0, None, None)
    return Result(
        arm.model,
        arm.bcquality,
        len(rows),
        0,
        0,
        runs,
        sum(row.matched_comment_count for row in rows),
        sum(row.incorrect_comment_count for row in rows),
        sum(row.expected_comment_count == 0 and row.incorrect_comment_count > 0 for row in rows),
        _mean([row.ai_credits for row in rows]),
        _mean([row.latency or None for row in rows]),  # The export writes zero for unknown latency.
    )


def _format(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.4f}"


def _render(study: Study, cohort: Cohort, results: list[Result], provenance: str) -> str:
    total = cohort.task_set.total * study.repeats
    findings = sum(cohort.expected.values()) * study.repeats
    clean = sum(count == 0 for count in cohort.expected.values()) * study.repeats
    lines = [
        "# Code review comparison",
        "",
        provenance,
        "",
        (
            f"{cohort.task_set.total} entries x {study.repeats} repeats. Required: complete valid coverage, macro F1 >= {study.min_f1}, "
            f"pooled recall >= {study.min_recall}, noisy clean fraction <= {study.max_clean_noise}."
        ),
        "",
        "| Model | BCQuality | Valid | Missing | Failed | Invalid | Macro F1 | Hits / expected | Recall | Noisy / clean | Unmatched | Credits/review | Seconds/review | Tradeoff |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    complete = {(r.model, r.on): r for r in results if r.runs}
    if complete and cohort.selection and cohort.selection.recall_defined != bool(findings):
        raise ValueError("Suite recall metadata differs from observed findings")
    eligible = [r for r in complete.values() if findings and clean and r.f1 >= study.min_f1 and r.hits / findings >= study.min_recall and r.noisy / clean <= study.max_clean_noise]
    for result in results:
        valid = result.observed - result.failed - result.invalid
        prefix = f"| {result.model} | {'on' if result.on else 'off'} | {valid}/{total} | {total - result.observed} | {result.failed} | {result.invalid} |"
        if not result.runs:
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
        quality = _format(result.f1 if findings else None)
        lines.append(f"{prefix} {quality} | {result.hits}/{findings} | {recall} | {result.noisy}/{clean} | {result.unmatched} | {_format(result.credits)} | {_format(result.seconds)} | {status} |")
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
            (
                "Average each task within each arm, then bootstrap the matched differences. The 95% interval describes task sampling, not run variability. "
                "Run ranges are descriptive. One run cannot show spread; few tasks can give unstable intervals. An unavailable interval does not imply zero effect."
            ),
            "",
            "| Model | Off run F1 range | On run F1 range | Macro F1 change | 95% task interval | Extra credits/review |",
            "|---|---|---|---:|---|---:|",
        ]
    )
    for model in sorted({r.model for r in results}):
        off, on = complete.get((model, False)), complete.get((model, True))
        ranges = f"{_spread(off) if off and findings else 'n/a'} | {_spread(on) if on and findings else 'n/a'}"
        if not off or not on:
            missing = " and ".join(label for label, arm in (("off", off), ("on", on)) if not arm)
            lines.append(f"| {model} | {ranges} | n/a | Missing or incomplete {missing} runs | n/a |")
            continue
        selection = cohort.selection
        if not findings or not clean:
            effect = "Missing positive cases" if not findings else "Missing clean cases"
        elif selection and ":" in selection.name and selection.article_effect_eligible is not True:
            effect = "Article filter not eligible for a paired comparison"
        else:
            effect = paired_macro_f1_or_reason(off.runs, on.runs)
        cost = on.credits - off.credits if on.credits is not None and off.credits is not None else None
        if isinstance(effect, str):
            change, interval = "n/a", effect
        else:
            change = f"{effect.mean:+.4f}"
            interval = "No variation or unstable bootstrap" if effect.ci_low is None or effect.ci_high is None else f"[{effect.ci_low:+.4f}, {effect.ci_high:+.4f}]"
        lines.append(f"| {model} | {ranges} | {change} | {interval} | {_format(cost)} |")
    return "\n".join(lines)


def _spread(result: Result) -> str:
    means = result.run_means
    return f"{min(means):.4f} to {max(means):.4f}" if len(means) > 1 else "one run"


def compare(manifest: Path) -> str:
    study = Study.model_validate_json(manifest.read_bytes())
    if len({(a.model, a.bcquality) for a in study.arms}) != len(study.arms):
        raise ValueError("Duplicate model and BCQuality arm")
    if any(len(arm.runs) != study.repeats for arm in study.arms):
        raise ValueError("Supply one directory or null per declared repeat")
    cohort = Cohort(study.suite)
    results = [_summarize(arm, manifest.parent, cohort) for arm in study.arms]
    if not cohort.keys:
        raise ValueError("Missing runs: supply at least one run directory")
    if len(cohort.branches) != 1:
        raise ValueError("Incompatible runs: git_branch differs")
    if len(cohort.revisions) > 1:
        raise ValueError("Incompatible runs: BCQuality revision differs")
    key = next(iter(cohort.keys))
    if isinstance(study.suite, FullRunPin) and task_set_id(cohort.tasks, study.suite.total) != study.suite.task_set_id:
        raise ValueError("Cannot verify full task set against observed IDs")
    suite = f"Suite `{study.suite.name}`; content `{study.suite.content_sha256}`" if isinstance(study.suite, SuitePin) else "Full runs (no content pin)"
    provenance = (
        f"{suite}; task set `{key.task_set_id}`; BC-Bench {key.benchmark_version}; {key.agent_name} {key.agent_version}; "
        f"judge {key.judge_model}; settings `{sha256(key.settings.encode()).hexdigest()[:12]}`; BCQuality `{next(iter(cohort.revisions), 'off')}`."
    )
    return _render(study, cohort, results, provenance)
