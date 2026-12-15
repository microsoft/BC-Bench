"""Adjudicated breakdown of benchmark-unmatched code-review comments, alongside (never instead of) official scores.

The official scorer counts every generated comment that matches no expected or ignored comment as
``incorrect``. An audit shows that bucket mixes real defects missing from the gold set, wrong claims,
duplicates, comments about the synthetic fixture, true-but-non-actionable remarks and comments the judge
failed to pair with a known gold finding. This module attaches labels from a private, evaluator-owned
adjudication ledger to those comments, for analysis only:

- Official scores are never changed. Labels are read beside a saved result and never written into it.
- Labels apply only to the gold version they were made against (``gold_fingerprint``). After a change to
  the gold they show up as ``stale`` instead of carrying over, so nothing is relabeled retrospectively.
- A comment without a label is ``unreviewed``, never assumed to be wrong or right.
- Every label is provisional until a human signs it off. A disputed call without human sign-off counts as
  ``unresolved``. A matcher miss is flagged for judge calibration and never counted as a new defect.
- Turning an ``actionable_extra`` into an expected comment is a separate dataset change that needs human
  sign-off. Ledger labels never feed back into scoring, so one reviewer's extra findings cannot become
  the answer key that rewards the same reviewer.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from enum import StrEnum
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from bcbench.dataset.codereview import ReviewComment
from bcbench.results.codereview import CodeReviewResult

_SHA256 = r"^[0-9a-f]{64}$"


class AdjudicationLabel(StrEnum):
    # A real, in-scope, actionable defect in the change that the gold set does not list.
    ACTIONABLE_EXTRA = "actionable_extra"
    # The same issue as a known gold finding (gold_ref) that the judge did not pair: a calibration signal, not a new defect.
    MATCHER_MISS = "matcher_miss"
    # True, but not worth a change request (nit, speculative, or intended behaviour).
    NON_ACTIONABLE = "non_actionable"
    # Contradicted by the source.
    INCORRECT = "incorrect"
    # Restates an issue another comment in the same review already raises.
    DUPLICATE = "duplicate"
    # About how the synthetic entry is built (placement, omitted objects, placeholders), not the change.
    FIXTURE_ARTIFACT = "fixture_artifact"
    # Reviewed, but the available evidence does not settle it.
    UNRESOLVED = "unresolved"


# Labels that assert something about the code must cite the source that settles them.
_SOURCE_BACKED = frozenset({AdjudicationLabel.ACTIONABLE_EXTRA, AdjudicationLabel.INCORRECT, AdjudicationLabel.FIXTURE_ARTIFACT})


class AdjudicatorKind(StrEnum):
    HUMAN = "human"
    MODEL = "model"


class Adjudicator(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: AdjudicatorKind
    # A person's alias, or a pinned model id.
    id: str = Field(min_length=1)
    # The model's provider; two model checks are independent only when the labs differ.
    lab: str | None = None

    @model_validator(mode="after")
    def _model_needs_lab(self) -> Self:
        if self.kind is AdjudicatorKind.MODEL and not self.lab:
            raise ValueError("a model adjudicator needs its lab")
        return self

    def is_independent_of(self, other: Adjudicator) -> bool:
        if self.id == other.id:
            return False
        if self.kind is AdjudicatorKind.MODEL and other.kind is AdjudicatorKind.MODEL:
            return self.lab != other.lab
        return True


class GoldRef(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["expected", "ignored"]
    index: int = Field(ge=0)


def _sha256(payload: object) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _comment_semantics(comment: ReviewComment) -> dict[str, object]:
    # An explicit field list, so adding unrelated fields to ReviewComment does not make every label stale.
    return {
        "file": comment.file,
        "line_start": comment.line_start,
        "line_end": comment.line_end,
        "body": comment.body.strip(),
        "severity": comment.severity.value if comment.severity is not None else None,
    }


def comment_fingerprint(comment: ReviewComment) -> str:
    """Stable id of a generated comment, so ledgers need not store comment text."""
    return _sha256({key: value for key, value in _comment_semantics(comment).items() if key != "severity"})


def gold_fingerprint(expected_comments: Sequence[ReviewComment], ignored_comments: Sequence[ReviewComment]) -> str:
    """Id of the gold an adjudication was made against: what is required or optional, where, and at what severity."""
    return _sha256({"expected": [_comment_semantics(c) for c in expected_comments], "ignored": [_comment_semantics(c) for c in ignored_comments]})


class CommentAdjudication(BaseModel):
    """One ledger record: how a benchmark-unmatched comment was adjudicated, by whom, and on what evidence."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ledger_version: Literal[2] = 2
    instance_id: str = Field(min_length=1)
    gold_fingerprint: str = Field(pattern=_SHA256)
    comment_fingerprint: str = Field(pattern=_SHA256)
    label: AdjudicationLabel
    adjudicator: Adjudicator
    # Hash of the packet the first adjudicator saw. Set only for a blinded first pass, whose packet held the
    # diff, source and claim but no model, arm, score, label or gold; the hash lets that be audited.
    blind_packet_sha256: str | None = Field(default=None, pattern=_SHA256)
    second_check: Adjudicator | None = None
    # The second check disagreed and no one has settled it yet.
    disputed: bool = False
    # Alias of the person who confirmed the label; without it the label is provisional.
    human_signoff: str | None = None
    # Where the evidence is, e.g. "<commit>:<path>:<line>".
    source_ref: str | None = None
    duplicate_of: str | None = Field(default=None, pattern=_SHA256)
    gold_ref: GoldRef | None = None

    @model_validator(mode="after")
    def _require_evidence(self) -> Self:
        if self.label in _SOURCE_BACKED and not self.source_ref:
            raise ValueError(f"{self.label} requires source_ref")
        if (self.label is AdjudicationLabel.DUPLICATE) != (self.duplicate_of is not None):
            raise ValueError("duplicate_of is required for duplicate and only valid for duplicate")
        if (self.label is AdjudicationLabel.MATCHER_MISS) != (self.gold_ref is not None):
            raise ValueError("gold_ref is required for matcher_miss and only valid for matcher_miss")
        if self.second_check is not None and not self.second_check.is_independent_of(self.adjudicator):
            raise ValueError("second_check must be independent of the adjudicator (a different person, or a model from a different lab)")
        if self.label is AdjudicationLabel.ACTIONABLE_EXTRA:
            if self.blind_packet_sha256 is None:
                raise ValueError("actionable_extra requires a blinded first pass (blind_packet_sha256)")
            if self.second_check is None:
                raise ValueError("actionable_extra requires an independent second_check")
        return self

    @property
    def key(self) -> tuple[str, str]:
        return self.instance_id, self.comment_fingerprint

    @property
    def provisional(self) -> bool:
        return self.human_signoff is None

    @property
    def effective_label(self) -> AdjudicationLabel:
        """The label that counts: a dispute only a human can settle stays unresolved until then."""
        if self.disputed and self.provisional:
            return AdjudicationLabel.UNRESOLVED
        return self.label


def load_adjudication_ledger(path: Path) -> dict[tuple[str, str], list[CommentAdjudication]]:
    """Load a JSONL ledger keyed by (instance_id, comment_fingerprint).

    Raises:
        ValueError: If one comment has two records for the same gold; ledgers are append-only, so a
            relabel needs new gold, not an edit.
    """
    ledger: dict[tuple[str, str], list[CommentAdjudication]] = {}
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        record = CommentAdjudication.model_validate_json(line)
        records = ledger.setdefault(record.key, [])
        if any(existing.gold_fingerprint == record.gold_fingerprint for existing in records):
            raise ValueError(f"{path}:{line_number}: second adjudication of {record.instance_id} comment {record.comment_fingerprint[:12]} for the same gold")
        records.append(record)
    return ledger


def promotion_candidates(ledger: Mapping[tuple[str, str], Sequence[CommentAdjudication]]) -> list[CommentAdjudication]:
    """Actionable extras a human has signed off and nobody disputes: the only records a gold change may start from."""
    return [record for records in ledger.values() for record in records if record.label is AdjudicationLabel.ACTIONABLE_EXTRA and not record.provisional and not record.disputed]


class UnmatchedBreakdown(BaseModel):
    """Adjudicated view of one result's benchmark-unmatched comments; the official counts are copied, not changed."""

    model_config = ConfigDict(frozen=True)

    instance_id: str
    matched: int
    benchmark_unmatched: int
    labels: dict[AdjudicationLabel, int] = Field(default_factory=dict)
    # Labelled comments not yet signed off by a human.
    provisional: int = 0
    # Labelled against different gold than this result was scored with.
    stale: int = 0
    unreviewed: int = 0

    @property
    def adjudicated(self) -> int:
        return sum(self.labels.values())


def breakdown_unmatched(
    result: CodeReviewResult,
    unmatched_indices: Sequence[int],
    ledger: Mapping[tuple[str, str], Sequence[CommentAdjudication]],
) -> UnmatchedBreakdown:
    """Label one result's benchmark-unmatched comments from the ledger.

    Args:
        unmatched_indices: Indices into ``result.generated_comments`` that the official scorer left
            unmatched; there must be exactly ``result.incorrect_comment_count`` of them.

    Raises:
        ValueError: If the indices disagree with the official incorrect count, repeat or fall outside the
            review, or a matcher miss references a gold comment the result does not have.
    """
    if len(set(unmatched_indices)) != len(unmatched_indices) or len(unmatched_indices) != result.incorrect_comment_count:
        raise ValueError(f"{result.instance_id}: expected {result.incorrect_comment_count} distinct unmatched indices, got {list(unmatched_indices)}")
    if any(not 0 <= index < len(result.generated_comments) for index in unmatched_indices):
        raise ValueError(f"{result.instance_id}: unmatched index outside the {len(result.generated_comments)} generated comments")

    gold = gold_fingerprint(result.expected_comments, result.ignored_comments)
    gold_counts = {"expected": len(result.expected_comments), "ignored": len(result.ignored_comments)}
    labels: Counter[AdjudicationLabel] = Counter()
    provisional = stale = unreviewed = 0
    for index in unmatched_indices:
        records = ledger.get((result.instance_id, comment_fingerprint(result.generated_comments[index])), [])
        current = next((record for record in records if record.gold_fingerprint == gold), None)
        if current is None:
            stale += bool(records)
            unreviewed += not records
            continue
        if current.gold_ref is not None and current.gold_ref.index >= gold_counts[current.gold_ref.kind]:
            raise ValueError(f"{result.instance_id}: matcher_miss references {current.gold_ref.kind} comment {current.gold_ref.index}, which the gold does not have")
        labels[current.effective_label] += 1
        provisional += current.provisional
    return UnmatchedBreakdown(
        instance_id=result.instance_id,
        matched=result.matched_comment_count,
        benchmark_unmatched=result.incorrect_comment_count,
        labels=dict(labels),
        provisional=provisional,
        stale=stale,
        unreviewed=unreviewed,
    )


def total_breakdown(breakdowns: Iterable[UnmatchedBreakdown]) -> UnmatchedBreakdown:
    items = list(breakdowns)
    labels: Counter[AdjudicationLabel] = Counter()
    for item in items:
        labels.update(item.labels)
    return UnmatchedBreakdown(
        instance_id="(total)",
        matched=sum(item.matched for item in items),
        benchmark_unmatched=sum(item.benchmark_unmatched for item in items),
        labels=dict(labels),
        provisional=sum(item.provisional for item in items),
        stale=sum(item.stale for item in items),
        unreviewed=sum(item.unreviewed for item in items),
    )
