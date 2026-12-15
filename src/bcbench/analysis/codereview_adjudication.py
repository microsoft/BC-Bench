"""Adjudicated breakdown of benchmark-unmatched code-review comments, alongside (never instead of) official scores.

The official scorer counts every generated comment that matches no expected or ignored comment as
``incorrect``. An audit shows that bucket mixes real defects missing from the gold set, wrong claims,
duplicates, comments about the synthetic fixture and true-but-non-actionable remarks. This module
attaches source-verified labels from an adjudication ledger to those comments for analysis only:

- Official scores are never changed. Labels are read beside a saved result and never written into it.
- Labels apply only to the gold version they were made against (``gold_fingerprint``). After any gold
  change they show up as ``stale`` instead of carrying over, so nothing is relabeled retrospectively.
- A comment without a label is reported as ``unreviewed``, never assumed to be wrong or right.
- Promoting an ``actionable_extra`` comment to an expected comment is a separate, human-approved dataset
  change. Ledger labels never feed back into scoring, so one reviewer's extra findings cannot become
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


class AdjudicationLabel(StrEnum):
    # A real, in-scope, actionable defect in the change that the gold set does not list.
    ACTIONABLE_EXTRA = "actionable_extra"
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


def _sha256(payload: object) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def comment_fingerprint(comment: ReviewComment) -> str:
    """Stable id of a generated comment, so ledgers need not store comment text."""
    return _sha256({"file": comment.file, "line_start": comment.line_start, "line_end": comment.line_end, "body": comment.body.strip()})


def gold_fingerprint(expected_comments: Sequence[ReviewComment], ignored_comments: Sequence[ReviewComment]) -> str:
    """Id of the gold an adjudication was made against; any change to expected or ignored comments changes it."""
    return _sha256({"expected": [c.model_dump(mode="json") for c in expected_comments], "ignored": [c.model_dump(mode="json") for c in ignored_comments]})


class CommentAdjudication(BaseModel):
    """One ledger record: how a benchmark-unmatched comment was adjudicated, and on what evidence."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ledger_version: Literal[1] = 1
    instance_id: str = Field(min_length=1)
    gold_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    comment_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    label: AdjudicationLabel
    # The first adjudicator saw only the diff, source and claim: no model, arm, score, label or gold.
    blinded: bool
    adjudicator: str = Field(min_length=1)
    # An independent second check, required for labels that would count as extra signal.
    second_check: str | None = None
    # Where the evidence is, e.g. "<commit>:<path>:<line>"; required for source-backed labels.
    source_ref: str | None = None
    duplicate_of: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def _require_evidence(self) -> Self:
        if self.label in _SOURCE_BACKED and not self.source_ref:
            raise ValueError(f"{self.label} requires source_ref")
        if self.label is AdjudicationLabel.DUPLICATE and self.duplicate_of is None:
            raise ValueError("duplicate requires duplicate_of")
        if self.label is not AdjudicationLabel.DUPLICATE and self.duplicate_of is not None:
            raise ValueError("duplicate_of is only valid for duplicate")
        if self.label is AdjudicationLabel.ACTIONABLE_EXTRA:
            if not self.blinded:
                raise ValueError("actionable_extra requires a blinded adjudication")
            if not self.second_check or self.second_check == self.adjudicator:
                raise ValueError("actionable_extra requires an independent second_check")
        return self

    @property
    def key(self) -> tuple[str, str]:
        return self.instance_id, self.comment_fingerprint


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


class UnmatchedBreakdown(BaseModel):
    """Adjudicated view of one result's benchmark-unmatched comments; the official counts are copied, not changed."""

    model_config = ConfigDict(frozen=True)

    instance_id: str
    matched: int
    benchmark_unmatched: int
    labels: dict[AdjudicationLabel, int] = Field(default_factory=dict)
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
        ValueError: If the indices disagree with the official incorrect count, repeat, or fall outside the review.
    """
    if len(set(unmatched_indices)) != len(unmatched_indices) or len(unmatched_indices) != result.incorrect_comment_count:
        raise ValueError(f"{result.instance_id}: expected {result.incorrect_comment_count} distinct unmatched indices, got {list(unmatched_indices)}")
    if any(not 0 <= index < len(result.generated_comments) for index in unmatched_indices):
        raise ValueError(f"{result.instance_id}: unmatched index outside the {len(result.generated_comments)} generated comments")

    gold = gold_fingerprint(result.expected_comments, result.ignored_comments)
    labels: Counter[AdjudicationLabel] = Counter()
    stale = unreviewed = 0
    for index in unmatched_indices:
        records = ledger.get((result.instance_id, comment_fingerprint(result.generated_comments[index])), [])
        current = [record for record in records if record.gold_fingerprint == gold]
        if current:
            labels[current[0].label] += 1
        elif records:
            stale += 1
        else:
            unreviewed += 1
    return UnmatchedBreakdown(
        instance_id=result.instance_id,
        matched=result.matched_comment_count,
        benchmark_unmatched=result.incorrect_comment_count,
        labels=dict(labels),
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
        stale=sum(item.stale for item in items),
        unreviewed=sum(item.unreviewed for item in items),
    )
