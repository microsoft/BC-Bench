import json

import pytest
from pydantic import ValidationError

from bcbench.analysis.codereview_adjudication import (
    AdjudicationLabel,
    CommentAdjudication,
    breakdown_unmatched,
    comment_fingerprint,
    gold_fingerprint,
    load_adjudication_ledger,
    total_breakdown,
)
from bcbench.dataset.codereview import ReviewComment
from bcbench.evaluate.codereview_judge_calibration import _load_calibration_cases
from bcbench.results.codereview import assign_comment_matches
from tests.conftest import create_codereview_result

EXPECTED = [ReviewComment(file="a.al", line_start=10, body="expected defect")]
GENERATED = [
    ReviewComment(file="a.al", line_start=10, body="expected defect, found"),
    ReviewComment(file="a.al", line_start=30, body="a real defect the gold set lacks"),
    ReviewComment(file="a.al", line_start=40, body="a claim the source contradicts"),
    ReviewComment(file="a.al", line_start=50, body="never adjudicated"),
]


def _result():
    return create_codereview_result(output=json.dumps([c.model_dump(mode="json") for c in GENERATED]), expected_comments=EXPECTED, matched_indices=((0, 0),))


def _record(comment: ReviewComment, label: AdjudicationLabel, *, gold: str | None = None, **overrides) -> CommentAdjudication:
    fields = {
        "instance_id": _result().instance_id,
        "gold_fingerprint": gold or gold_fingerprint(EXPECTED, []),
        "comment_fingerprint": comment_fingerprint(comment),
        "label": label,
        "blinded": True,
        "adjudicator": "reviewer-a",
        "second_check": "reviewer-b",
        "source_ref": "abc123:src/a.al:30",
    }
    return CommentAdjudication.model_validate(fields | overrides)


def _ledger(*records: CommentAdjudication) -> dict[tuple[str, str], list[CommentAdjudication]]:
    ledger: dict[tuple[str, str], list[CommentAdjudication]] = {}
    for record in records:
        ledger.setdefault(record.key, []).append(record)
    return ledger


class TestBreakdown:
    def test_labels_unmatched_comments_without_changing_official_scores(self):
        result = _result()
        scores_before = result.category_metrics
        ledger = _ledger(_record(GENERATED[1], AdjudicationLabel.ACTIONABLE_EXTRA), _record(GENERATED[2], AdjudicationLabel.INCORRECT))

        breakdown = breakdown_unmatched(result, [1, 2, 3], ledger)

        assert (breakdown.matched, breakdown.benchmark_unmatched) == (1, 3)
        assert breakdown.labels == {AdjudicationLabel.ACTIONABLE_EXTRA: 1, AdjudicationLabel.INCORRECT: 1}
        assert (breakdown.adjudicated, breakdown.stale, breakdown.unreviewed) == (2, 0, 1)
        assert result.category_metrics == scores_before

    def test_label_made_against_other_gold_is_stale_not_reused(self):
        ledger = _ledger(_record(GENERATED[1], AdjudicationLabel.ACTIONABLE_EXTRA, gold="0" * 64))

        breakdown = breakdown_unmatched(_result(), [1, 2, 3], ledger)

        assert breakdown.labels == {}
        assert (breakdown.stale, breakdown.unreviewed) == (1, 2)

    def test_gold_fingerprint_changes_when_a_comment_becomes_optional(self):
        assert gold_fingerprint(EXPECTED, []) != gold_fingerprint([], EXPECTED)

    @pytest.mark.parametrize("indices", [[1, 2], [1, 2, 3, 3], [1, 2, 9]])
    def test_rejects_indices_that_disagree_with_the_official_unmatched_count(self, indices):
        with pytest.raises(ValueError, match="unmatched"):
            breakdown_unmatched(_result(), indices, {})

    def test_total_sums_breakdowns(self):
        ledger = _ledger(_record(GENERATED[1], AdjudicationLabel.ACTIONABLE_EXTRA))
        one = breakdown_unmatched(_result(), [1, 2, 3], ledger)

        total = total_breakdown([one, one])

        assert (total.matched, total.benchmark_unmatched, total.unreviewed) == (2, 6, 4)
        assert total.labels == {AdjudicationLabel.ACTIONABLE_EXTRA: 2}


class TestAdjudicationEvidence:
    @pytest.mark.parametrize("label", [AdjudicationLabel.ACTIONABLE_EXTRA, AdjudicationLabel.INCORRECT, AdjudicationLabel.FIXTURE_ARTIFACT])
    def test_source_backed_labels_need_a_source_ref(self, label):
        with pytest.raises(ValidationError, match="source_ref"):
            _record(GENERATED[1], label, source_ref=None)

    @pytest.mark.parametrize(
        ("overrides", "error"),
        [
            ({"blinded": False}, "blinded"),
            ({"second_check": None}, "second_check"),
            ({"second_check": "reviewer-a"}, "second_check"),
        ],
    )
    def test_actionable_extra_needs_blinded_and_independent_checks(self, overrides, error):
        with pytest.raises(ValidationError, match=error):
            _record(GENERATED[1], AdjudicationLabel.ACTIONABLE_EXTRA, **overrides)

    def test_duplicate_must_name_the_comment_it_repeats(self):
        with pytest.raises(ValidationError, match="duplicate_of"):
            _record(GENERATED[2], AdjudicationLabel.DUPLICATE, source_ref=None)
        with pytest.raises(ValidationError, match="duplicate_of"):
            _record(GENERATED[2], AdjudicationLabel.INCORRECT, duplicate_of=comment_fingerprint(GENERATED[1]))

    def test_unresolved_needs_no_source(self):
        assert _record(GENERATED[3], AdjudicationLabel.UNRESOLVED, blinded=False, second_check=None, source_ref=None).label is AdjudicationLabel.UNRESOLVED

    def test_ledger_is_append_only_per_gold(self, tmp_path):
        first = _record(GENERATED[1], AdjudicationLabel.ACTIONABLE_EXTRA)
        relabel = _record(GENERATED[1], AdjudicationLabel.INCORRECT)
        newer_gold = _record(GENERATED[1], AdjudicationLabel.INCORRECT, gold="1" * 64)
        path = tmp_path / "ledger.jsonl"

        path.write_text(f"{first.model_dump_json()}\n{newer_gold.model_dump_json()}\n", encoding="utf-8")
        assert load_adjudication_ledger(path)[first.key] == [first, newer_gold]

        path.write_text(f"{first.model_dump_json()}\n{relabel.model_dump_json()}\n", encoding="utf-8")
        with pytest.raises(ValueError, match="same gold"):
            load_adjudication_ledger(path)

    def test_fingerprint_ignores_surrounding_whitespace_but_not_location(self):
        comment = ReviewComment(file="src/a.al", line_start=1, body="x")

        assert comment_fingerprint(ReviewComment(file="src/a.al", line_start=1, body=" x \n")) == comment_fingerprint(comment)
        assert comment_fingerprint(ReviewComment(file="src/a.al", line_start=2, body="x")) != comment_fingerprint(comment)


class TestScoringRegressions:
    def test_duplicate_findings_earn_one_match_and_the_rest_stay_unmatched(self):
        gold = ReviewComment(file="a.al", line_start=10, body="issue")
        first, again = ReviewComment(file="a.al", line_start=11, body="issue"), ReviewComment(file="a.al", line_start=30, body="issue, restated")

        matched, ignored = assign_comment_matches([(gold, first), (gold, again)], [])

        assert matched == [(gold, first)]
        assert ignored == []

    def test_required_match_wins_over_optional_for_the_same_comment(self):
        required, optional = ReviewComment(file="a.al", line_start=10, body="required"), ReviewComment(file="a.al", line_start=10, body="optional")
        generated = ReviewComment(file="a.al", line_start=10, body="finding")

        matched, ignored = assign_comment_matches([(required, generated)], [(optional, generated)])

        assert matched == [(required, generated)]
        assert ignored == []

    def test_calibration_covers_bundled_mentions_and_secondary_assertions(self):
        bundled = [case.should_match for case in _load_calibration_cases() if case.note.startswith("bundled:")]

        assert True in bundled
        assert False in bundled
