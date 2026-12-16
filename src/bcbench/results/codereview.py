from collections.abc import Sequence
from enum import StrEnum
from typing import Any, Literal, NamedTuple, Self, override

import numpy as np
from bcbench_core.agent.harness import AgentResult
from bcbench_core.scoring import f1_score, f_beta_score, precision_recall
from pydantic import BaseModel, ConfigDict, Field
from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.table import Table
from scipy.optimize import linear_sum_assignment

from bcbench.dataset import BaseDatasetEntry, ReviewComment
from bcbench.results.base import BaseEvaluationResult, JudgeScoredEvaluationResult
from bcbench.results.summary import JudgeBasedEvaluationResultSummary
from bcbench.types import EvaluationContext

_METRIC_EXPLANATIONS = """\
<details>
<summary>📖 How to read these metrics</summary>

- **Micro** — sums matched, scorable generated (generated minus ignored), and expected across all tasks and computes one score; tasks with many comments dominate.
- **Macro** — computes P/R/F1 per task and averages the scores; every task counts equally regardless of comment volume. Macro precision averages over tasks where the agent commented plus negative tasks (no expected findings), where correct silence scores as perfect precision; silence on a positive task is still not rewarded. Macro recall averages only over positive tasks, since negative tasks have nothing to recall.
- **Matched comment** — a generated comment assigned one-to-one to an expected finding after an LLM judge confirms the same underlying issue. All same-file pairs are candidates; line distance only breaks assignment ties.
- **Ignored comment** — a generated comment that matched the entry's `ignored_comments` set (acceptable-but-not-required findings). Neutral: removed from the scored generated set, so it neither earns recall nor counts against precision. Precision's denominator is scorable generated (generated minus ignored).
- **F1** — harmonic mean of precision and recall; balances both equally. (Special case of Fβ at β=1.)
- **Fβ** — generalized F-score with a tunable precision/recall trade-off:

  ```
  F_β = (1 + β²) · (P · R) / (β² · P + R)
  ```

  where *P* = precision, *R* = recall. β < 1 favors precision; β > 1 favors recall.
- **Fβ (β=0.5)** — precision-leaning; use when false positives are costly (noisy reviews waste reviewer time).
- **Fβ (β=2)** — recall-leaning; use when missing issues is costly.
- **Severity MAE** — mean absolute error between generated and expected severity levels (matched comments only). Lower is better; `0` = exact match.
- **Valid review output rate** — fraction of runs whose output parsed into a structured review. Failures score 0 on every other metric.

</details>
"""


_CONSOLE_METRIC_EXPLANATIONS = (
    "[bold]Micro[/bold] — volume-weighted across all comments; sums matched, scorable generated (generated minus ignored), and expected, so tasks with many comments dominate.\n"
    "[bold]Macro[/bold] — per-task P/R/F1 averaged equally; every task counts the same. Macro precision rewards correct silence on negative tasks but not on positive ones; macro recall averages only over positive tasks.\n"
    "[bold]Matched comment[/bold] — assigned one-to-one after an LLM judge confirms the same underlying issue; all same-file pairs are candidates, with line distance only breaking assignment ties.\n"
    "[bold]Ignored comment[/bold] — matched the entry's ignored_comments set; neutral, so it is removed from the scored generated set (no recall, no precision hit). Precision's denominator is scorable generated (generated minus ignored).\n"
    "[bold]F1[/bold] — harmonic mean of precision and recall (special case of Fβ at β=1).\n"
    "[bold]Fβ[/bold] — F_β = (1 + β²) · (P · R) / (β² · P + R); β<1 favors precision, β>1 favors recall.\n"
    "[bold]Fβ (β=0.5)[/bold] — precision-leaning; use when false positives are costly.\n"
    "[bold]Fβ (β=2)[/bold] — recall-leaning; use when missing issues is costly.\n"
    "[bold]Severity MAE[/bold] — mean absolute error of severity levels for matched comments; lower is better, 0 = exact match.\n"
    "[bold]Valid review output rate[/bold] — fraction of runs whose output parsed into a structured review."
)


def _build_console_table(title: str, columns: list[str], row: list[str]) -> Table:
    table = Table(title=title, title_justify="left", title_style="bold cyan", show_header=True, header_style="bold")
    for column in columns:
        table.add_column(column, justify="right")
    table.add_row(*row)
    return table


def _normalize_path(path: str) -> str:
    return path.replace("\\", "/").lstrip("./").lstrip("/")


def _line_distance(line: int, start: int, end: int | None) -> int:
    effective_end = end if end is not None else start
    if start <= line <= effective_end:
        return 0
    if line < start:
        return start - line
    return line - effective_end


def _candidate_indices(gold_comments: list[ReviewComment], generated_comments: list[ReviewComment]) -> list[tuple[int, int]]:
    return [
        (gold_index, generated_index)
        for gold_index, gold in enumerate(gold_comments)
        for generated_index, generated in enumerate(generated_comments)
        if _normalize_path(gold.file) == _normalize_path(generated.file)
    ]


def candidate_comment_pairs(
    expected_comments: list[ReviewComment],
    generated_comments: list[ReviewComment],
) -> list[tuple[ReviewComment, ReviewComment]]:
    """All same-file pairs, preserving comment identity and input order without line pruning."""
    return [(expected_comments[gold], generated_comments[generated]) for gold, generated in _candidate_indices(expected_comments, generated_comments)]


def candidate_review_pairs(
    expected_comments: list[ReviewComment],
    ignored_comments: list[ReviewComment],
    generated_comments: list[ReviewComment],
) -> list[tuple[ReviewComment, ReviewComment]]:
    """The judge's input: all expected candidates, then all ignored candidates."""
    return candidate_comment_pairs(expected_comments, generated_comments) + candidate_comment_pairs(ignored_comments, generated_comments)


def assign_comment_matches(
    expected_pairs: list[tuple[ReviewComment, ReviewComment]],
    ignored_pairs: list[tuple[ReviewComment, ReviewComment]],
) -> tuple[list[tuple[ReviewComment, ReviewComment]], list[tuple[ReviewComment, ReviewComment]]]:
    """Assign eligible edges by expected count, then ignored count, then total line distance."""
    pairs = expected_pairs + ignored_pairs
    if not pairs:
        return [], []

    # Identity, not value equality: identical-looking findings are still separate comments.
    gold_ids = dict.fromkeys(id(gold) for gold, _ in pairs)
    generated_ids = dict.fromkeys(id(generated) for _, generated in pairs)
    rows = {key: index for index, key in enumerate(gold_ids)}
    columns = {key: index for index, key in enumerate(generated_ids)}
    edges = {(rows[id(gold)], columns[id(generated)]): (gold, generated) for gold, generated in pairs}
    expected_edges = {(rows[id(gold)], columns[id(generated)]) for gold, generated in expected_pairs}
    distances = {key: _line_distance(generated.line_start, gold.line_start, gold.line_end) for key, (gold, generated) in edges.items()}
    num_gold, num_generated = len(rows), len(columns)

    # One ignored match outweighs ALL possible distance savings; one expected match
    # outweighs ALL ignored matches plus distance savings. Ineligible edges stay forbidden.
    ignored_reward = max(distances.values()) * min(num_gold, num_generated) + 1
    expected_reward = (num_gold + 1) * ignored_reward
    cost = np.full((num_gold, num_generated + num_gold), np.inf)
    cost[:, num_generated:] = 0  # Dummy columns let every gold comment remain unmatched.
    for key, distance in distances.items():
        cost[key] = distance - (expected_reward if key in expected_edges else ignored_reward)

    row_indices, column_indices = linear_sum_assignment(cost)
    selected = [(row, column) for row, column in zip(row_indices, column_indices, strict=True) if column < num_generated]
    return (
        [edges[key] for key in selected if key in expected_edges],
        [edges[key] for key in selected if key not in expected_edges],
    )


class GoldKind(StrEnum):
    EXPECTED = "expected"
    IGNORED = "ignored"


class JudgeDecision(StrEnum):
    MATCH = "match"
    NO_MATCH = "no_match"
    # The judge returned no verdict for the pair; scored exactly like NO_MATCH.
    MISSING = "missing"

    @classmethod
    def from_verdict(cls, verdict: bool | None) -> "JudgeDecision":
        if verdict is None:
            return cls.MISSING
        return cls.MATCH if verdict else cls.NO_MATCH


class CandidateOutcome(StrEnum):
    ASSIGNED = "assigned"
    # Confirmed by the judge, but the one-to-one assignment used the gold or generated comment elsewhere.
    CONFIRMED_UNASSIGNED = "confirmed_unassigned"
    REJECTED = "rejected"
    MISSING_VERDICT = "missing_verdict"


class GeneratedOutcome(StrEnum):
    MATCHED_EXPECTED = "matched_expected"
    MATCHED_IGNORED = "matched_ignored"
    # Unmatched outcomes, from strongest to weakest evidence of a near-match.
    CONFIRMED_UNASSIGNED = "confirmed_unassigned"
    MISSING_VERDICT = "missing_verdict"
    REJECTED = "rejected"
    NO_CANDIDATE = "no_candidate"


class MatchCandidate(BaseModel):
    """One judged same-file pair, referencing comments by index into the result's comment lists."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    gold_kind: GoldKind
    gold_index: int = Field(ge=0)
    generated_index: int = Field(ge=0)
    decision: JudgeDecision
    line_distance: int = Field(ge=0)
    outcome: CandidateOutcome


class GeneratedCommentMatch(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: GeneratedOutcome
    # Index into expected_comments or ignored_comments (per outcome) when the comment was matched.
    gold_index: int | None = Field(default=None, ge=0)


CommentRole = Literal["expected", "ignored", "generated"]


class CommentAlias(BaseModel):
    """A list position that holds the same comment object as an earlier position.

    Assignment treats one object as one comment, so the trace records such aliases explicitly: a saved and
    reloaded result has distinct objects and would otherwise be replayed differently. Gold aliases may span
    the expected and ignored lists; generated aliases stay within the generated list.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    role: CommentRole
    index: int = Field(ge=0)
    of_role: CommentRole
    of_index: int = Field(ge=0)


class CodeReviewMatchTrace(BaseModel):
    """Replayable record of how generated comments were matched; holds indices and decisions only, no comment text or judge prose."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: Literal[1] = 1
    # In judge order: expected candidates first, then ignored candidates.
    candidates: list[MatchCandidate] = Field(default_factory=list)
    # One per generated comment, in review output order.
    generated: list[GeneratedCommentMatch] = Field(default_factory=list)
    # Positions that repeat an earlier comment object; empty for parsed reviews and loaded datasets.
    aliases: list[CommentAlias] = Field(default_factory=list)

    @property
    def missing_verdict_count(self) -> int:
        return sum(candidate.decision is JudgeDecision.MISSING for candidate in self.candidates)


class JudgedReview(NamedTuple):
    matched_pairs: list[tuple[ReviewComment, ReviewComment]]
    ignored_matched_pairs: list[tuple[ReviewComment, ReviewComment]]
    trace: CodeReviewMatchTrace


_UNMATCHED_PRECEDENCE: dict[CandidateOutcome, GeneratedOutcome] = {
    CandidateOutcome.CONFIRMED_UNASSIGNED: GeneratedOutcome.CONFIRMED_UNASSIGNED,
    CandidateOutcome.MISSING_VERDICT: GeneratedOutcome.MISSING_VERDICT,
    CandidateOutcome.REJECTED: GeneratedOutcome.REJECTED,
}


def _candidate_outcome(decision: JudgeDecision, assigned: bool) -> CandidateOutcome:
    if assigned:
        return CandidateOutcome.ASSIGNED
    return {
        JudgeDecision.MATCH: CandidateOutcome.CONFIRMED_UNASSIGNED,
        JudgeDecision.NO_MATCH: CandidateOutcome.REJECTED,
        JudgeDecision.MISSING: CandidateOutcome.MISSING_VERDICT,
    }[decision]


def _generated_match(candidates: list[MatchCandidate]) -> GeneratedCommentMatch:
    for candidate in candidates:
        if candidate.outcome is CandidateOutcome.ASSIGNED:
            outcome = GeneratedOutcome.MATCHED_EXPECTED if candidate.gold_kind is GoldKind.EXPECTED else GeneratedOutcome.MATCHED_IGNORED
            return GeneratedCommentMatch(outcome=outcome, gold_index=candidate.gold_index)
    outcomes = {candidate.outcome for candidate in candidates}
    return GeneratedCommentMatch(outcome=next((generated for outcome, generated in _UNMATCHED_PRECEDENCE.items() if outcome in outcomes), GeneratedOutcome.NO_CANDIDATE))


def _comment_aliases(expected_comments: list[ReviewComment], ignored_comments: list[ReviewComment], generated_comments: list[ReviewComment]) -> list[CommentAlias]:
    aliases: list[CommentAlias] = []
    for group in ((("expected", expected_comments), ("ignored", ignored_comments)), (("generated", generated_comments),)):
        first: dict[int, tuple[CommentRole, int]] = {}
        for role, comments in group:
            for index, comment in enumerate(comments):
                if (seen := first.setdefault(id(comment), (role, index))) != (role, index):
                    aliases.append(CommentAlias(role=role, index=index, of_role=seen[0], of_index=seen[1]))
    return aliases


def _restore_aliases(
    expected_comments: list[ReviewComment], ignored_comments: list[ReviewComment], generated_comments: list[ReviewComment], aliases: list[CommentAlias]
) -> tuple[list[ReviewComment], list[ReviewComment], list[ReviewComment]]:
    lists: dict[CommentRole, list[ReviewComment]] = {"expected": list(expected_comments), "ignored": list(ignored_comments), "generated": list(generated_comments)}
    for alias in aliases:
        target, source = lists[alias.role], lists[alias.of_role]
        if alias.index >= len(target) or alias.of_index >= len(source) or target[alias.index] != source[alias.of_index]:
            raise ValueError(f"comment alias {alias.role}[{alias.index}] -> {alias.of_role}[{alias.of_index}] does not fit the result's comments")
        target[alias.index] = source[alias.of_index]
    return lists["expected"], lists["ignored"], lists["generated"]


def assign_judged_candidates(
    expected_comments: list[ReviewComment],
    ignored_comments: list[ReviewComment],
    generated_comments: list[ReviewComment],
    verdicts: Sequence[bool | None],
) -> JudgedReview:
    """Assign matches from per-candidate judge verdicts and record a replayable trace.

    Args:
        verdicts: One per pair of ``candidate_review_pairs``, in order; ``None`` means the judge returned no verdict.

    Raises:
        ValueError: If the verdict count does not equal the candidate count.
    """
    keys = [(GoldKind.EXPECTED, *indices) for indices in _candidate_indices(expected_comments, generated_comments)] + [
        (GoldKind.IGNORED, *indices) for indices in _candidate_indices(ignored_comments, generated_comments)
    ]
    if len(verdicts) != len(keys):
        raise ValueError(f"Got {len(verdicts)} judge verdicts for {len(keys)} candidate pairs")

    gold_lists = {GoldKind.EXPECTED: expected_comments, GoldKind.IGNORED: ignored_comments}
    pairs = [(gold_lists[kind][gold], generated_comments[generated]) for kind, gold, generated in keys]
    decisions = [JudgeDecision.from_verdict(verdict) for verdict in verdicts]
    confirmed = {kind: [pair for pair, (pair_kind, *_), decision in zip(pairs, keys, decisions, strict=True) if pair_kind is kind and decision is JudgeDecision.MATCH] for kind in GoldKind}
    matched_pairs, ignored_matched_pairs = assign_comment_matches(confirmed[GoldKind.EXPECTED], confirmed[GoldKind.IGNORED])

    # Map assignments back by (kind, gold identity, generated identity). A comment object may repeat in a
    # list, so only an assigned candidate consumes its key; a rejected or missing one never does.
    unclaimed = {(GoldKind.EXPECTED, id(gold), id(gen)) for gold, gen in matched_pairs} | {(GoldKind.IGNORED, id(gold), id(gen)) for gold, gen in ignored_matched_pairs}
    candidates: list[MatchCandidate] = []
    for (kind, gold, generated), (gold_comment, generated_comment), decision in zip(keys, pairs, decisions, strict=True):
        key = (kind, id(gold_comment), id(generated_comment))
        assigned = decision is JudgeDecision.MATCH and key in unclaimed
        if assigned:
            unclaimed.discard(key)
        candidates.append(
            MatchCandidate(
                gold_kind=kind,
                gold_index=gold,
                generated_index=generated,
                decision=decision,
                line_distance=_line_distance(generated_comment.line_start, gold_comment.line_start, gold_comment.line_end),
                outcome=_candidate_outcome(decision, assigned),
            )
        )
    generated = [_generated_match([c for c in candidates if c.generated_index == index]) for index in range(len(generated_comments))]
    aliases = _comment_aliases(expected_comments, ignored_comments, generated_comments)
    return JudgedReview(matched_pairs, ignored_matched_pairs, CodeReviewMatchTrace(candidates=candidates, generated=generated, aliases=aliases))


def _severity_mean_absolute_error(matched_pairs: list[tuple[ReviewComment, ReviewComment]]) -> float:
    """Mean absolute difference between expected and generated severity levels over matched pairs.

    Pairs where either side has no severity are skipped, since prod keeps unknown-severity findings
    rather than defaulting them. Returns 0.0 when there are no scorable pairs.
    """
    errors = [abs(expected.severity.level - generated.severity.level) for expected, generated in matched_pairs if expected.severity is not None and generated.severity is not None]
    if not errors:
        return 0.0
    return sum(errors) / len(errors)


class _ScoreCounts(NamedTuple):
    matched: int
    incorrect: int
    missed: int
    ignored: int
    precision: float
    recall: float


def _score_counts(matched_count: int, generated_count: int, expected_count: int, ignored_count: int) -> _ScoreCounts:
    """Derive the code-review scoring counts and precision/recall from raw match counts.

    Ignored comments are neutral: they leave the scored generated set (``generated - ignored``) so
    they neither earn recall (they are not expected) nor cost precision (they are not false
    positives). Extracted as a pure function so this critical metric math can be unit-tested
    independently of comment matching, the LLM judge, and I/O.
    """
    scored_generated_count = generated_count - ignored_count
    precision, recall = precision_recall(matched_count, scored_generated_count, expected_count)
    return _ScoreCounts(
        matched=matched_count,
        incorrect=scored_generated_count - matched_count,
        missed=expected_count - matched_count,
        ignored=ignored_count,
        precision=precision,
        recall=recall,
    )


class CodeReviewResult(JudgeScoredEvaluationResult):
    """Result for the code-review category."""

    generated_comments: list[ReviewComment] = Field(default_factory=list)
    expected_comments: list[ReviewComment] = Field(default_factory=list)
    ignored_comments: list[ReviewComment] = Field(default_factory=list)
    valid_review_output: bool = False

    matched_comment_count: int = Field(default=0, ge=0)
    missed_comment_count: int = Field(default=0, ge=0)
    incorrect_comment_count: int = Field(default=0, ge=0)
    ignored_matched_comment_count: int = Field(default=0, ge=0)

    precision: float = Field(default=0.0, ge=0.0, le=1.0)
    recall: float = Field(default=0.0, ge=0.0, le=1.0)
    f1: float = Field(default=0.0, ge=0.0, le=1.0)
    f_beta_05: float = Field(default=0.0, ge=0.0, le=1.0)
    f_beta_2: float = Field(default=0.0, ge=0.0, le=1.0)
    severity_mae: float = 0.0

    # None for invalid output and for results recorded before match traces existed.
    match_trace: CodeReviewMatchTrace | None = None

    @staticmethod
    def _scored_fields(
        expected_comments: list[ReviewComment],
        generated_comments: list[ReviewComment],
        matched_pairs: list[tuple[ReviewComment, ReviewComment]],
        ignored_matched_pairs: list[tuple[ReviewComment, ReviewComment]],
    ) -> dict[str, Any]:
        scores = _score_counts(
            matched_count=len(matched_pairs),
            generated_count=len(generated_comments),
            expected_count=len(expected_comments),
            ignored_count=len(ignored_matched_pairs),
        )
        return {
            "matched_comment_count": scores.matched,
            "incorrect_comment_count": scores.incorrect,
            "missed_comment_count": scores.missed,
            "ignored_matched_comment_count": scores.ignored,
            "precision": scores.precision,
            "recall": scores.recall,
            "f1": f1_score(scores.precision, scores.recall),
            "f_beta_05": f_beta_score(scores.precision, scores.recall, beta=0.5),
            "f_beta_2": f_beta_score(scores.precision, scores.recall, beta=2.0),
            "severity_mae": _severity_mean_absolute_error(matched_pairs),
        }

    @classmethod
    def create[E: BaseDatasetEntry](
        cls,
        context: EvaluationContext[E],
        agent_result: AgentResult,
        output: str,
        expected_comments: list[ReviewComment],
        generated_comments: list[ReviewComment],
        *,
        matched_pairs: list[tuple[ReviewComment, ReviewComment]],
        ignored_comments: list[ReviewComment],
        ignored_matched_pairs: list[tuple[ReviewComment, ReviewComment]],
        match_trace: CodeReviewMatchTrace | None = None,
    ) -> Self:
        return cls(
            **cls._base_fields(context, agent_result),
            output=output,
            expected_comments=expected_comments,
            generated_comments=generated_comments,
            ignored_comments=ignored_comments,
            valid_review_output=True,
            match_trace=match_trace,
            **cls._scored_fields(expected_comments, generated_comments, matched_pairs, ignored_matched_pairs),
        )

    def replay(self) -> Self:
        """Rescore from the recorded judge decisions without calling the judge.

        Raises:
            ValueError: If there is no match trace, or it does not fit this result's comments.
        """
        if self.match_trace is None:
            raise ValueError(f"{self.instance_id}: no match trace to replay (invalid output, or recorded before match traces)")
        verdicts = [None if c.decision is JudgeDecision.MISSING else c.decision is JudgeDecision.MATCH for c in self.match_trace.candidates]
        # Saving and loading breaks object identity, so recorded aliases are restored before assignment.
        try:
            expected, ignored, generated = _restore_aliases(self.expected_comments, self.ignored_comments, self.generated_comments, self.match_trace.aliases)
        except ValueError as exc:
            raise ValueError(f"{self.instance_id}: {exc}") from exc
        judged = assign_judged_candidates(expected, ignored, generated, verdicts)
        recorded = [(c.gold_kind, c.gold_index, c.generated_index) for c in self.match_trace.candidates]
        if [(c.gold_kind, c.gold_index, c.generated_index) for c in judged.trace.candidates] != recorded:
            raise ValueError(f"{self.instance_id}: match trace candidates do not fit the result's comments")
        return self.model_copy(
            update={
                "match_trace": judged.trace,
                **self._scored_fields(expected, generated, judged.matched_pairs, judged.ignored_matched_pairs),
            }
        )

    @classmethod
    def create_invalid[E: BaseDatasetEntry](
        cls,
        context: EvaluationContext[E],
        agent_result: AgentResult,
        output: str,
        expected_comments: list[ReviewComment],
    ) -> Self:
        """Result for output that could not be parsed into a review — scored zero."""
        return cls(
            **cls._base_fields(context, agent_result),
            output=output,
            expected_comments=expected_comments,
            valid_review_output=False,
        )

    @property
    @override
    def category_metrics(self) -> dict[str, int | float | bool]:
        return {
            "generated_comment_count": len(self.generated_comments),
            "expected_comment_count": len(self.expected_comments),
            "matched_comment_count": self.matched_comment_count,
            "incorrect_comment_count": self.incorrect_comment_count,
            "missed_comment_count": self.missed_comment_count,
            "ignored_matched_comment_count": self.ignored_matched_comment_count,
            "precision": round(self.precision, 3),
            "recall": round(self.recall, 3),
            "f1": round(self.f1, 3),
            "f_beta_05": round(self.f_beta_05, 3),
            "f_beta_2": round(self.f_beta_2, 3),
            "severity_mae": round(self.severity_mae, 3),
            "valid_review_output": self.valid_review_output,
        }

    @property
    @override
    def display_row(self) -> dict[str, str]:
        return {
            "Generated": str(len(self.generated_comments)),
            "Matched": str(self.matched_comment_count),
            "Expected": str(len(self.expected_comments)),
            "Precision": f"{self.precision:.2f}",
            "Recall": f"{self.recall:.2f}",
            "F1": f"{self.f1:.2f}",
        }


class CodeReviewResultSummary(JudgeBasedEvaluationResultSummary):
    """
    Summary for the code-review category.

    Micro metrics aggregate matched/expected/generated comment counts across all results (volume-weighted).
    Macro metrics average per-task scores (each task weighted equally).
    """

    average_prompt_tokens: float | None = None
    average_completion_tokens: float | None = None

    generated_comment_count: int = Field(default=0, ge=0)
    expected_comment_count: int = Field(default=0, ge=0)
    matched_comment_count: int = Field(default=0, ge=0)
    incorrect_comment_count: int = Field(default=0, ge=0)
    missed_comment_count: int = Field(default=0, ge=0)
    ignored_matched_comment_count: int = Field(default=0, ge=0)

    precision: float = Field(default=0.0, ge=0.0, le=1.0)
    recall: float = Field(default=0.0, ge=0.0, le=1.0)
    f1: float = Field(default=0.0, ge=0.0, le=1.0)
    f_beta_05: float = Field(default=0.0, ge=0.0, le=1.0)
    f_beta_2: float = Field(default=0.0, ge=0.0, le=1.0)

    macro_precision: float = Field(default=0.0, ge=0.0, le=1.0)
    macro_recall: float = Field(default=0.0, ge=0.0, le=1.0)
    macro_f1: float = Field(default=0.0, ge=0.0, le=1.0)
    macro_f_beta_05: float = Field(default=0.0, ge=0.0, le=1.0)
    macro_f_beta_2: float = Field(default=0.0, ge=0.0, le=1.0)

    severity_mae: float = 0.0
    valid_review_output_rate: float = Field(default=0.0, ge=0.0, le=1.0)

    average_total_tokens: float | None = None

    # Per-task F1 keyed by instance_id, retained so the leaderboard can bootstrap a confidence
    # interval over tasks (meaningful even for a single run) instead of only over runs.
    instance_results: dict[str, float] = Field(default_factory=dict)

    def _performance_markdown(self) -> str:
        def metric(value: float | None, digits: int = 1) -> str:
            return f"{value:.{digits}f}" if value is not None else "n/a"

        return (
            "## Performance\n"
            "\n"
            "| Avg duration (s) | Avg prompt tokens | Avg completion tokens | Avg total tokens | Avg AI credits |\n"
            "|-----------------:|------------------:|----------------------:|-----------------:|---------------:|\n"
            f"| {self.average_duration:.1f} | {metric(self.average_prompt_tokens)} | {metric(self.average_completion_tokens)} | "
            f"{metric(self.average_total_tokens)} | {metric(self.average_ai_credits, 4)} |\n"
            "\n"
        )

    @override
    def render_github_metrics_markdown(self) -> str:
        micro_p = self.precision * 100
        micro_r = self.recall * 100
        micro_f1 = self.f1 * 100
        micro_f05 = self.f_beta_05 * 100
        micro_f2 = self.f_beta_2 * 100
        macro_p = self.macro_precision * 100
        macro_r = self.macro_recall * 100
        macro_f1 = self.macro_f1 * 100
        macro_f05 = self.macro_f_beta_05 * 100
        macro_f2 = self.macro_f_beta_2 * 100
        valid_rate = self.valid_review_output_rate * 100
        return (
            "## Comment counts\n"
            "\n"
            "| Generated | Expected | Matched | Incorrect | Missed | Ignored |\n"
            "|----------:|---------:|--------:|----------:|-------:|--------:|\n"
            f"| {self.generated_comment_count} | {self.expected_comment_count} | {self.matched_comment_count} | {self.incorrect_comment_count} | {self.missed_comment_count} | {self.ignored_matched_comment_count} |\n"
            "\n"
            "## Micro metrics (volume-weighted across all comments)\n"
            "\n"
            "| Precision | Recall | F1 | Fβ (β=0.5) | Fβ (β=2) |\n"
            "|----------:|-------:|---:|-----------:|---------:|\n"
            f"| {micro_p:.1f}% | {micro_r:.1f}% | {micro_f1:.1f}% | {micro_f05:.1f}% | {micro_f2:.1f}% |\n"
            "\n"
            "## Macro metrics (averaged per task)\n"
            "\n"
            "| Precision | Recall | F1 | Fβ (β=0.5) | Fβ (β=2) |\n"
            "|----------:|-------:|---:|-----------:|---------:|\n"
            f"| {macro_p:.1f}% | {macro_r:.1f}% | {macro_f1:.1f}% | {macro_f05:.1f}% | {macro_f2:.1f}% |\n"
            "\n"
            "## Quality\n"
            "\n"
            "| Severity MAE | Valid review output rate |\n"
            "|-------------:|-------------------------:|\n"
            f"| {self.severity_mae:.3f} | {valid_rate:.1f}% |\n"
            "\n"
            f"{self._performance_markdown()}"
            f"{_METRIC_EXPLANATIONS}"
        )

    @override
    def render_console_metrics(self) -> RenderableType:
        metric_columns = ["Precision", "Recall", "F1", "Fβ (β=0.5)", "Fβ (β=2)"]

        return Group(
            _build_console_table(
                "Comment counts",
                ["Generated", "Expected", "Matched", "Incorrect", "Missed", "Ignored"],
                [
                    str(self.generated_comment_count),
                    str(self.expected_comment_count),
                    str(self.matched_comment_count),
                    str(self.incorrect_comment_count),
                    str(self.missed_comment_count),
                    str(self.ignored_matched_comment_count),
                ],
            ),
            _build_console_table(
                "Micro metrics (volume-weighted across all comments)",
                metric_columns,
                [
                    f"{self.precision * 100:.1f}%",
                    f"{self.recall * 100:.1f}%",
                    f"{self.f1 * 100:.1f}%",
                    f"{self.f_beta_05 * 100:.1f}%",
                    f"{self.f_beta_2 * 100:.1f}%",
                ],
            ),
            _build_console_table(
                "Macro metrics (averaged per task)",
                metric_columns,
                [
                    f"{self.macro_precision * 100:.1f}%",
                    f"{self.macro_recall * 100:.1f}%",
                    f"{self.macro_f1 * 100:.1f}%",
                    f"{self.macro_f_beta_05 * 100:.1f}%",
                    f"{self.macro_f_beta_2 * 100:.1f}%",
                ],
            ),
            _build_console_table(
                "Quality",
                ["Severity MAE", "Valid review output rate"],
                [f"{self.severity_mae:.3f}", f"{self.valid_review_output_rate * 100:.1f}%"],
            ),
            _build_console_table(
                "Performance",
                ["Avg duration (s)", "Prompt", "Completion", "Total", "AI credits"],
                [
                    f"{self.average_duration:.1f}",
                    f"{self.average_prompt_tokens:.1f}" if self.average_prompt_tokens is not None else "n/a",
                    f"{self.average_completion_tokens:.1f}" if self.average_completion_tokens is not None else "n/a",
                    f"{self.average_total_tokens:.1f}" if self.average_total_tokens is not None else "n/a",
                    f"{self.average_ai_credits:.4f}" if self.average_ai_credits is not None else "n/a",
                ],
            ),
            Panel(
                _CONSOLE_METRIC_EXPLANATIONS,
                title="📖 How to read these metrics",
                title_align="left",
                border_style="dim",
                padding=(1, 2),
            ),
        )

    @classmethod
    @override
    def from_results(cls, results: Sequence[BaseEvaluationResult], run_id: str) -> "CodeReviewResultSummary":
        summary = super().from_results(results, run_id)
        assert isinstance(summary, CodeReviewResultSummary)

        code_review_results: list[CodeReviewResult] = [r for r in results if isinstance(r, CodeReviewResult)]
        total_results: int = len(code_review_results)

        generated_total: int = sum(len(r.generated_comments) for r in code_review_results)
        expected_total: int = sum(len(r.expected_comments) for r in code_review_results)
        matched_total: int = sum(r.matched_comment_count for r in code_review_results)
        incorrect_total: int = sum(r.incorrect_comment_count for r in code_review_results)
        missed_total: int = sum(r.missed_comment_count for r in code_review_results)
        ignored_total: int = sum(r.ignored_matched_comment_count for r in code_review_results)

        # Ignored comments are neutral, so they leave the scored generated set exactly as each
        # per-task precision already does -- keeping micro precision consistent with macro.
        scored_generated_total: int = generated_total - ignored_total
        precision, recall = precision_recall(matched_total, scored_generated_total, expected_total)
        f1: float = f1_score(precision, recall)
        f_beta_05: float = f_beta_score(precision, recall, beta=0.5)
        f_beta_2: float = f_beta_score(precision, recall, beta=2.0)

        # Precision is only defined where the agent actually commented, so silent tasks are normally
        # excluded from macro precision (rewarding silence would inflate precision on positive tasks).
        # "Commented" means scorable comments (matched + incorrect); a positive task whose only output
        # was neutralized as ignored is treated like silence, not rewarded. Exception: negative tasks
        # (no expected findings) ARE scored when silent -- staying quiet earns precision=1.0, while any
        # scorable comment is a false positive (precision=0).
        results_for_macro_precision = [r for r in code_review_results if (r.matched_comment_count + r.incorrect_comment_count) > 0 or not r.expected_comments]
        macro_precision: float = sum(r.precision for r in results_for_macro_precision) / len(results_for_macro_precision) if results_for_macro_precision else 0.0
        # Recall measures the ability to find planted issues, so it only averages over positive tasks.
        # Negative tasks (no expected findings) have a vacuous recall of 1.0 that would otherwise inflate
        # the metric; when a run is all-negative there is nothing to recall, so recall defaults to 1.0.
        positive_results = [r for r in code_review_results if r.expected_comments]
        macro_recall: float = sum(r.recall for r in positive_results) / len(positive_results) if positive_results else 1.0
        macro_f1: float = sum(r.f1 for r in code_review_results) / total_results
        macro_f_beta_05: float = sum(r.f_beta_05 for r in code_review_results) / total_results
        macro_f_beta_2: float = sum(r.f_beta_2 for r in code_review_results) / total_results

        weighted_mae_numerator: float = sum(r.severity_mae * r.matched_comment_count for r in code_review_results)
        weighted_mae_denominator: int = sum(r.matched_comment_count for r in code_review_results)
        severity_mae: float = weighted_mae_numerator / weighted_mae_denominator if weighted_mae_denominator > 0 else 0.0

        valid_output_count: int = sum(1 for r in code_review_results if r.valid_review_output)
        valid_output_rate: float = valid_output_count / total_results

        def average_metric(values: Sequence[int | float | None]) -> float | None:
            available = [value for value in values if value is not None]
            return sum(available) / len(available) if available else None

        return summary.model_copy(
            update={
                "generated_comment_count": generated_total,
                "expected_comment_count": expected_total,
                "matched_comment_count": matched_total,
                "incorrect_comment_count": incorrect_total,
                "missed_comment_count": missed_total,
                "ignored_matched_comment_count": ignored_total,
                "precision": round(precision, 3),
                "recall": round(recall, 3),
                "f1": round(f1, 3),
                "f_beta_05": round(f_beta_05, 3),
                "f_beta_2": round(f_beta_2, 3),
                "macro_precision": round(macro_precision, 3),
                "macro_recall": round(macro_recall, 3),
                "macro_f1": round(macro_f1, 3),
                "macro_f_beta_05": round(macro_f_beta_05, 3),
                "macro_f_beta_2": round(macro_f_beta_2, 3),
                "severity_mae": round(severity_mae, 3),
                "valid_review_output_rate": round(valid_output_rate, 3),
                "instance_results": {r.instance_id: round(r.f1, 6) for r in code_review_results},
                "average_prompt_tokens": average_metric([result.metrics.prompt_tokens if result.metrics else None for result in code_review_results]),
                "average_completion_tokens": average_metric([result.metrics.completion_tokens if result.metrics else None for result in code_review_results]),
                "average_total_tokens": average_metric([result.metrics.total_tokens if result.metrics else None for result in code_review_results]),
                "average_ai_credits": average_metric([result.metrics.ai_credits if result.metrics else None for result in code_review_results]),
            }
        )
