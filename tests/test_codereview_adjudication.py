import json
import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from bcbench.analysis.codereview_adjudication import (
    AdjudicationLabel,
    Adjudicator,
    AdjudicatorKind,
    CommentAdjudication,
    GoldRef,
    breakdown_unmatched,
    comment_fingerprint,
    gold_fingerprint,
    load_adjudication_ledger,
    promotion_candidates,
    total_breakdown,
)
from bcbench.dataset.codereview import ReviewComment, Severity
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
FIRST = Adjudicator(kind=AdjudicatorKind.MODEL, id="model-a", lab="lab-a")
SECOND = Adjudicator(kind=AdjudicatorKind.MODEL, id="model-b", lab="lab-b")
PACKET = "3" * 64


def _result():
    return create_codereview_result(output=json.dumps([c.model_dump(mode="json") for c in GENERATED]), expected_comments=EXPECTED, matched_indices=((0, 0),))


def _record(comment: ReviewComment, label: AdjudicationLabel, *, gold: str | None = None, **overrides) -> CommentAdjudication:
    fields = {
        "instance_id": _result().instance_id,
        "gold_fingerprint": gold or gold_fingerprint(EXPECTED, []),
        "comment_fingerprint": comment_fingerprint(comment),
        "label": label,
        "adjudicator": FIRST,
        "blind_packet_sha256": PACKET,
        "second_check": SECOND,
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
        ledger = _ledger(_record(GENERATED[1], AdjudicationLabel.ACTIONABLE_EXTRA, human_signoff="reviewer"), _record(GENERATED[2], AdjudicationLabel.INCORRECT))

        breakdown = breakdown_unmatched(result, [1, 2, 3], ledger)

        assert (breakdown.matched, breakdown.benchmark_unmatched) == (1, 3)
        assert breakdown.labels == {AdjudicationLabel.ACTIONABLE_EXTRA: 1, AdjudicationLabel.INCORRECT: 1}
        assert (breakdown.adjudicated, breakdown.provisional, breakdown.stale, breakdown.unreviewed) == (2, 1, 0, 1)
        assert result.category_metrics == scores_before

    def test_disputed_call_counts_as_unresolved_until_a_human_settles_it(self):
        disputed = _record(GENERATED[2], AdjudicationLabel.INCORRECT, disputed=True)
        settled = disputed.model_copy(update={"human_signoff": "reviewer"})

        assert breakdown_unmatched(_result(), [1, 2, 3], _ledger(disputed)).labels == {AdjudicationLabel.UNRESOLVED: 1}
        assert breakdown_unmatched(_result(), [1, 2, 3], _ledger(settled)).labels == {AdjudicationLabel.INCORRECT: 1}

    def test_matcher_miss_is_its_own_label_and_must_reference_existing_gold(self):
        miss = _record(GENERATED[1], AdjudicationLabel.MATCHER_MISS, source_ref=None, gold_ref=GoldRef(kind="expected", index=0))
        dangling = miss.model_copy(update={"gold_ref": GoldRef(kind="ignored", index=0)})

        assert breakdown_unmatched(_result(), [1, 2, 3], _ledger(miss)).labels == {AdjudicationLabel.MATCHER_MISS: 1}
        with pytest.raises(ValueError, match="gold does not have"):
            breakdown_unmatched(_result(), [1, 2, 3], _ledger(dangling))

    def test_label_made_against_other_gold_is_stale_not_reused(self):
        ledger = _ledger(_record(GENERATED[1], AdjudicationLabel.ACTIONABLE_EXTRA, gold="0" * 64))

        breakdown = breakdown_unmatched(_result(), [1, 2, 3], ledger)

        assert breakdown.labels == {}
        assert (breakdown.stale, breakdown.unreviewed) == (1, 2)

    @pytest.mark.parametrize("indices", [[1, 2], [1, 2, 3, 3], [1, 2, 9]])
    def test_rejects_indices_that_disagree_with_the_official_unmatched_count(self, indices):
        with pytest.raises(ValueError, match="unmatched"):
            breakdown_unmatched(_result(), indices, {})

    def test_total_sums_breakdowns(self):
        ledger = _ledger(_record(GENERATED[1], AdjudicationLabel.ACTIONABLE_EXTRA))
        one = breakdown_unmatched(_result(), [1, 2, 3], ledger)

        total = total_breakdown([one, one])

        assert (total.matched, total.benchmark_unmatched, total.provisional, total.unreviewed) == (2, 6, 2, 4)
        assert total.labels == {AdjudicationLabel.ACTIONABLE_EXTRA: 2}


class TestGoldFingerprint:
    def test_changes_when_a_comment_becomes_optional_or_its_meaning_changes(self):
        base = gold_fingerprint(EXPECTED, [])

        assert gold_fingerprint([], EXPECTED) != base
        assert gold_fingerprint([EXPECTED[0].model_copy(update={"severity": Severity.HIGH})], []) != base
        assert gold_fingerprint([EXPECTED[0].model_copy(update={"body": "another defect"})], []) != base

    def test_ignores_annotations_that_do_not_change_what_is_required(self):
        annotated = EXPECTED[0].model_copy(update={"domain": "performance", "articles": ["performance/example-article"]})

        assert gold_fingerprint([annotated], []) == gold_fingerprint(EXPECTED, [])


class TestAdjudicationEvidence:
    @pytest.mark.parametrize("label", [AdjudicationLabel.ACTIONABLE_EXTRA, AdjudicationLabel.INCORRECT, AdjudicationLabel.FIXTURE_ARTIFACT])
    def test_source_backed_labels_need_a_source_ref(self, label):
        with pytest.raises(ValidationError, match="source_ref"):
            _record(GENERATED[1], label, source_ref=None)

    @pytest.mark.parametrize(
        ("overrides", "error"),
        [
            ({"blind_packet_sha256": None}, "blinded first pass"),
            ({"second_check": None}, "second_check"),
        ],
    )
    def test_actionable_extra_needs_blinded_and_second_checks(self, overrides, error):
        with pytest.raises(ValidationError, match=error):
            _record(GENERATED[1], AdjudicationLabel.ACTIONABLE_EXTRA, **overrides)

    @pytest.mark.parametrize(
        "second",
        [
            FIRST,
            Adjudicator(kind=AdjudicatorKind.MODEL, id="model-c", lab="lab-a"),
        ],
    )
    def test_second_check_must_be_independent(self, second):
        with pytest.raises(ValidationError, match="independent"):
            _record(GENERATED[2], AdjudicationLabel.INCORRECT, second_check=second)

    def test_human_or_other_lab_counts_as_independent(self):
        human = Adjudicator(kind=AdjudicatorKind.HUMAN, id="reviewer")

        assert _record(GENERATED[2], AdjudicationLabel.INCORRECT, second_check=human).second_check == human
        assert _record(GENERATED[2], AdjudicationLabel.INCORRECT, adjudicator=human, second_check=FIRST).adjudicator == human

    def test_model_adjudicator_needs_its_lab(self):
        with pytest.raises(ValidationError, match="lab"):
            Adjudicator(kind=AdjudicatorKind.MODEL, id="model-a")

    def test_duplicate_and_matcher_miss_need_their_reference_and_nothing_else_may_carry_it(self):
        with pytest.raises(ValidationError, match="duplicate_of"):
            _record(GENERATED[2], AdjudicationLabel.DUPLICATE, source_ref=None)
        with pytest.raises(ValidationError, match="duplicate_of"):
            _record(GENERATED[2], AdjudicationLabel.INCORRECT, duplicate_of=comment_fingerprint(GENERATED[1]))
        with pytest.raises(ValidationError, match="gold_ref"):
            _record(GENERATED[1], AdjudicationLabel.MATCHER_MISS, source_ref=None)
        with pytest.raises(ValidationError, match="gold_ref"):
            _record(GENERATED[1], AdjudicationLabel.INCORRECT, gold_ref=GoldRef(kind="expected", index=0))

    def test_unresolved_needs_no_source_or_second_check(self):
        record = _record(GENERATED[3], AdjudicationLabel.UNRESOLVED, blind_packet_sha256=None, second_check=None, source_ref=None)

        assert (record.label, record.provisional) == (AdjudicationLabel.UNRESOLVED, True)

    def test_only_signed_off_undisputed_actionable_extras_are_promotion_candidates(self):
        signed = _record(GENERATED[1], AdjudicationLabel.ACTIONABLE_EXTRA, human_signoff="reviewer")
        unsigned = _record(GENERATED[2], AdjudicationLabel.ACTIONABLE_EXTRA)
        disputed = _record(GENERATED[3], AdjudicationLabel.ACTIONABLE_EXTRA, human_signoff="reviewer", disputed=True)

        assert promotion_candidates(_ledger(signed, unsigned, disputed)) == [signed]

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

    def test_documented_synthetic_ledger_record_is_valid(self, tmp_path):
        docs = (Path(__file__).parents[1] / "docs" / "code-review.md").read_text(encoding="utf-8")
        blocks = re.findall(r"```json\n(.*?)\n```", docs, flags=re.DOTALL)
        ledger = tmp_path / "ledger.jsonl"
        ledger.write_text("\n".join(block for block in blocks if '"ledger_version"' in block) + "\n", encoding="utf-8")

        records = [record for records in load_adjudication_ledger(ledger).values() for record in records]

        assert [(record.label, record.provisional) for record in records] == [(AdjudicationLabel.ACTIONABLE_EXTRA, True)]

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
