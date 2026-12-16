import json
import subprocess
from inspect import Parameter, signature
from itertools import product
from pathlib import Path
from unittest.mock import patch

import pytest
from bcbench_core.agent.harness import AgentResult
from bcbench_core.exceptions import AgentError

from bcbench.config import get_config
from bcbench.dataset import CodeReviewEntry
from bcbench.dataset.codereview import ReviewComment, Severity
from bcbench.evaluate.codereview import CodeReviewPipeline
from bcbench.evaluate.codereview_judge import LLMJudgeError, _parse_judge_decisions, judge_review, judge_verdicts
from bcbench.evaluate.review_parsing import parse_review_output
from bcbench.results.base import BaseEvaluationResult
from bcbench.results.codereview import (
    CandidateOutcome,
    CodeReviewMatchTrace,
    CodeReviewResult,
    CodeReviewResultSummary,
    GeneratedCommentMatch,
    GeneratedOutcome,
    GoldKind,
    JudgeDecision,
    JudgedReview,
    _score_counts,
    assign_comment_matches,
    assign_judged_candidates,
    candidate_comment_pairs,
    candidate_review_pairs,
)
from bcbench.types import AgentConfig, EvaluationCategory
from tests.conftest import create_codereview_entry, create_codereview_result, create_evaluation_context

_config = get_config()


class TestSeverity:
    def test_canonical_values_parse_directly(self):
        assert Severity.from_input("Critical") is Severity.CRITICAL
        assert Severity.from_input(" high ") is Severity.HIGH

    def test_aliases_map_to_canonical_severities(self):
        assert Severity.from_input("error") is Severity.HIGH
        assert Severity.from_input("warning") is Severity.MEDIUM
        assert Severity.from_input("suggestion") is Severity.LOW
        assert Severity.from_input("info") is Severity.LOW
        # BCQuality do.md severities emitted by the production engine.
        assert Severity.from_input("blocker") is Severity.CRITICAL
        assert Severity.from_input("major") is Severity.HIGH
        assert Severity.from_input("minor") is Severity.LOW

    def test_unknown_severity_raises(self):
        with pytest.raises(ValueError, match="Unknown severity"):
            Severity.from_input("bogus")

    def test_levels_are_strictly_ordered(self):
        assert Severity.CRITICAL.level > Severity.HIGH.level > Severity.MEDIUM.level > Severity.LOW.level

    def test_review_comment_normalizes_severity_on_construction(self):
        comment = ReviewComment.model_validate({"file": "src/app.al", "line_start": 1, "body": "x", "severity": "warning"})
        assert comment.severity is Severity.MEDIUM

    def test_parser_keeps_comment_with_unknown_severity_as_unspecified(self):
        output = json.dumps(
            [
                {"file": "a.al", "line_start": 1, "body": "valid", "severity": "high"},
                {"file": "a.al", "line_start": 2, "body": "bad severity", "severity": "bogus"},
                {"file": "a.al", "line_start": 3, "body": "missing severity"},
            ]
        )
        comments = parse_review_output(output)
        assert comments is not None
        assert [(c.body, c.severity) for c in comments] == [
            ("valid", Severity.HIGH),
            ("bad severity", None),
            ("missing severity", None),
        ]

    def test_unspecified_severity_renders_as_label(self):
        comment = ReviewComment(file="a.al", line_start=1, body="x")
        assert comment.severity is None
        assert comment.severity_label == "unspecified"
        assert str(comment) == "[unspecified] a.al:1: x"


class TestCandidateCommentPairs:
    def test_all_same_file_pairs_preserve_identity_and_order(self):
        comment = ReviewComment(file="src/app.al", line_start=1, body="same")
        expected = [comment.model_copy() for _ in range(2)]
        generated = [comment.model_copy() for _ in range(3)]

        pairs = candidate_comment_pairs(expected, generated)

        assert [(id(gold), id(candidate)) for gold, candidate in pairs] == [(id(gold), id(candidate)) for gold in expected for candidate in generated]
        assert len(pairs) == 6

    def test_normalized_files_are_the_only_candidate_filter(self):
        expected = [ReviewComment(file="src/app.al", line_start=1, domain="style", severity=Severity.LOW, body="expected")]
        generated = [
            ReviewComment(file="src/app.al", line_start=10000, domain="security", severity=Severity.HIGH, body="far away").model_copy(update={"file": ".\\src\\app.al"}),
            ReviewComment(file="elsewhere/app.al", line_start=1, body="expected"),
        ]

        assert candidate_comment_pairs(expected, generated) == [(expected[0], generated[0])]
        assert candidate_comment_pairs(expected, []) == []
        assert candidate_comment_pairs([], generated) == []

    def test_candidate_growth_is_complete_per_file_without_top_k(self):
        expected = [ReviewComment(file="a.al", line_start=i + 1, body="gold") for i in range(4)]
        ignored = [ReviewComment(file="a.al", line_start=i + 1, body="optional") for i in range(3)]
        generated = [ReviewComment(file="a.al", line_start=i + 1, body="generated") for i in range(40)]
        expected.append(ReviewComment(file="b.al", line_start=1, body="another file"))
        generated.extend(ReviewComment(file="b.al", line_start=i + 1, body="another file") for i in range(2))

        pairs = candidate_comment_pairs(expected, generated) + candidate_comment_pairs(ignored, generated)

        assert len(pairs) == (4 + 3) * 40 + 1 * 2
        assert all(gold.file == candidate.file for gold, candidate in pairs)


class TestAssignCommentMatches:
    def test_distance_only_breaks_ties_between_confirmed_pairs(self):
        expected = ReviewComment(file="a.al", line_start=10, line_end=20, body="expected")
        near = ReviewComment(file="a.al", line_start=15, body="same issue nearby")
        far = ReviewComment(file="a.al", line_start=900, body="same issue far away")

        assert assign_comment_matches([(expected, far), (expected, near)], []) == ([(expected, near)], [])
        assert assign_comment_matches([(expected, far)], []) == ([(expected, far)], [])

    def test_cardinality_beats_total_distance_on_sparse_graph(self):
        expected = [ReviewComment(file="a.al", line_start=line, body="gold") for line in (1, 1001, 2001)]
        generated = [comment.model_copy() for comment in expected]
        eligible = [(expected[e], generated[g]) for e, g in [(0, 0), (0, 1), (1, 1), (1, 2), (2, 0)]]

        matched, ignored = assign_comment_matches(eligible, [])

        assert matched == [(expected[0], generated[1]), (expected[1], generated[2]), (expected[2], generated[0])]
        assert ignored == []

    @pytest.mark.parametrize("alternative_line", [1, 10000])
    def test_expected_assignment_preserves_ignored_eligibility_before_distance(self, alternative_line):
        expected = ReviewComment(file="a.al", line_start=1, body="expected")
        ignored = ReviewComment(file="a.al", line_start=1, body="ignored")
        generated = [ReviewComment(file="a.al", line_start=line, body="generated") for line in (1, alternative_line)]

        matched, neutral = assign_comment_matches([(expected, g) for g in generated], [(ignored, generated[0])])

        assert len(matched) == len(neutral) == 1
        assert matched[0][1] is generated[1]
        assert neutral[0][1] is generated[0]

    def test_equal_value_gold_and_generated_remain_distinct_across_buckets(self):
        comment = ReviewComment(file="a.al", line_start=1, body="identical")
        expected = [comment.model_copy() for _ in range(2)]
        ignored = [comment.model_copy()]
        generated = [comment.model_copy() for _ in range(3)]

        matched, neutral = assign_comment_matches(candidate_comment_pairs(expected, generated), candidate_comment_pairs(ignored, generated))

        assert len(matched) == 2
        assert len(neutral) == 1
        assert {id(gold) for gold, _ in matched} == {id(gold) for gold in expected}
        assert neutral[0][0] is ignored[0]
        assert {id(g) for _, g in matched + neutral} == {id(g) for g in generated}

    def test_repeated_pair_or_gold_identity_is_not_reused(self):
        gold = ReviewComment(file="a.al", line_start=1, body="same gold instance")
        generated = [gold.model_copy(), gold.model_copy()]

        matched, neutral = assign_comment_matches([(gold, generated[0])] * 2, [(gold, generated[1])])

        assert matched == [(gold, generated[0])]
        assert neutral == []

    def test_assignment_agrees_with_exhaustive_lexicographic_optimum(self):
        gold = [
            ReviewComment(file="a.al", line_start=1, body="expected 0"),
            ReviewComment(file="a.al", line_start=1, line_end=4, body="expected 1"),
            ReviewComment(file="a.al", line_start=100, body="ignored"),
        ]
        generated = [ReviewComment(file="a.al", line_start=line, body="generated") for line in (1, 3, 1000)]
        possible_edges = list(product(range(3), repeat=2))
        possible_assignments = [
            [(e, g) for e, g in enumerate(assignment) if g is not None]
            for assignment in product([None, 0, 1, 2], repeat=3)
            if len([g for g in assignment if g is not None]) == len({g for g in assignment if g is not None})
        ]

        def objective(assignment):
            distances = [max(gold[e].line_start - generated[g].line_start, 0, generated[g].line_start - (gold[e].line_end or gold[e].line_start)) for e, g in assignment]
            return sum(e < 2 for e, _ in assignment), sum(e == 2 for e, _ in assignment), -sum(distances)

        # All 512 graphs on two expected, one ignored, and three generated vertices.
        for mask in range(1 << len(possible_edges)):
            edges = {edge for bit, edge in enumerate(possible_edges) if mask & (1 << bit)}
            expected_pairs = [(gold[e], generated[g]) for e, g in possible_edges if e < 2 and (e, g) in edges]
            ignored_pairs = [(gold[e], generated[g]) for e, g in possible_edges if e == 2 and (e, g) in edges]

            matched, neutral = assign_comment_matches(expected_pairs, ignored_pairs)

            gold_indices = {id(comment): i for i, comment in enumerate(gold)}
            generated_indices = {id(comment): i for i, comment in enumerate(generated)}
            actual = [(gold_indices[id(e)], generated_indices[id(g)]) for e, g in matched + neutral]
            assert len({e for e, _ in actual}) == len({g for _, g in actual}) == len(actual)
            assert set(actual) <= edges
            assert all(gold_indices[id(e)] < 2 for e, _ in matched)
            assert all(gold_indices[id(e)] == 2 for e, _ in neutral)
            assert objective(actual) == max(objective(assignment) for assignment in possible_assignments if set(assignment) <= edges), f"edge mask {mask}"


class TestCodeReviewEntry:
    def test_get_task_returns_patch(self):
        entry = create_codereview_entry(patch="diff --git a/test.al b/test.al\n+new line")
        assert entry.get_task() == "diff --git a/test.al b/test.al\n+new line"

    def test_get_expected_output_formats_comments(self):
        comments = [
            ReviewComment(file="src/app.al", line_start=10, body="Fix this", severity=Severity.MEDIUM),
            ReviewComment(file="src/app.al", line_start=20, body="Consider that", severity=Severity.LOW),
        ]
        entry = create_codereview_entry(expected_comments=comments)
        output = entry.get_expected_output()
        assert "[medium] src/app.al:10: Fix this" in output
        assert "[low] src/app.al:20: Consider that" in output

    def test_entry_does_not_require_test_fields(self):
        entry = create_codereview_entry()
        assert not hasattr(entry, "fail_to_pass")
        assert not hasattr(entry, "test_patch")

    def test_load_from_jsonl(self, tmp_path):
        entry = create_codereview_entry()
        dataset_path = tmp_path / "codereview.jsonl"
        entry.save_to_file(dataset_path)

        loaded = CodeReviewEntry.load(dataset_path)
        assert len(loaded) == 1
        assert loaded[0].instance_id == entry.instance_id
        assert len(loaded[0].expected_comments) == len(entry.expected_comments)

    def test_empty_expected_comments_is_valid(self):
        entry = create_codereview_entry(expected_comments=[])
        assert entry.expected_comments == []
        assert entry.get_expected_output() == ""

    def test_ignored_comments_default_empty_and_round_trip(self):
        default_entry = create_codereview_entry(expected_comments=[])
        assert default_entry.ignored_comments == []

        entry = create_codereview_entry(
            expected_comments=[],
            ignored_comments=[ReviewComment(file="src/app.al", line_start=5, body="acceptable", severity=Severity.LOW)],
        )
        assert len(entry.ignored_comments) == 1
        reloaded = CodeReviewEntry.model_validate_json(entry.model_dump_json())
        assert len(reloaded.ignored_comments) == 1
        assert reloaded.ignored_comments[0].body == "acceptable"


class TestCodeReviewResult:
    def test_create_requires_explicit_matches_for_both_buckets(self):
        parameters = signature(CodeReviewResult.create).parameters
        assert parameters["matched_pairs"].default is Parameter.empty
        assert parameters["ignored_matched_pairs"].default is Parameter.empty

    def test_create_does_not_infer_same_location_matches(self, tmp_path):
        expected = ReviewComment(file="a.al", line_start=1, body="expected issue")
        ignored = ReviewComment(file="a.al", line_start=1, body="optional issue")
        generated = ReviewComment(file="a.al", line_start=1, body="different issue")
        entry = create_codereview_entry(expected_comments=[expected], ignored_comments=[ignored])
        context = create_evaluation_context(tmp_path, entry=entry, category=EvaluationCategory.CODE_REVIEW)

        result = CodeReviewResult.create(
            context,
            AgentResult(),
            output=generated.model_dump_json(),
            expected_comments=entry.expected_comments,
            generated_comments=[generated],
            matched_pairs=[],
            ignored_comments=entry.ignored_comments,
            ignored_matched_pairs=[],
        )

        assert result.matched_comment_count == result.ignored_matched_comment_count == 0
        assert result.missed_comment_count == result.incorrect_comment_count == 1

    def test_create_result(self):
        result = create_codereview_result()
        assert result.category == EvaluationCategory.CODE_REVIEW
        assert len(result.generated_comments) == 1

    def test_round_trip_serialization(self, tmp_path):
        output = json.dumps([{"file": "test.al", "line_start": 5, "body": "Good catch"}])
        original = create_codereview_result(
            instance_id="test__rt-1",
            output=output,
        )

        original.save(tmp_path, "test.jsonl")

        with (tmp_path / "test.jsonl").open() as f:
            data = json.loads(f.readline())

        loaded = BaseEvaluationResult.from_json(data)
        assert isinstance(loaded, CodeReviewResult)
        assert loaded.category == EvaluationCategory.CODE_REVIEW
        assert len(loaded.generated_comments) == 1

    def test_category_loads_from_string(self):
        payload = {
            "instance_id": "test__instance",
            "project": "app",
            "model": "gpt-4o",
            "judge_model": "gpt-5.3-codex",
            "agent_name": "copilot-cli",
            "category": "code-review",
            "output": "",
        }

        result = BaseEvaluationResult.from_json(payload)
        assert result.category == EvaluationCategory.CODE_REVIEW
        assert isinstance(result, CodeReviewResult)

    def test_parses_skill_style_output_schema(self):
        output = json.dumps(
            {
                "findings": [
                    {
                        "filePath": "src/app.al",
                        "lineNumber": 12,
                        "severity": "High",
                        "issue": "Potential SQL injection risk",
                        "recommendation": "Use parameterized queries",
                        "suggestedCode": "DoSafeThing();",
                    }
                ]
            }
        )

        result = create_codereview_result(output=output)

        assert result.valid_review_output is True
        assert len(result.generated_comments) == 1
        assert result.generated_comments[0].file == "src/app.al"
        assert result.generated_comments[0].line_start == 12
        assert result.generated_comments[0].body == "Potential SQL injection risk"

    def test_parses_single_finding_object_output(self):
        output = json.dumps(
            {
                "filePath": "src/app.al",
                "lineNumber": 42,
                "severity": "Medium",
                "issue": "Potential issue in single-object response",
                "recommendation": "Fix it",
                "suggestedCode": "",
            }
        )

        result = create_codereview_result(output=output)

        assert result.valid_review_output is True
        assert len(result.generated_comments) == 1
        assert result.generated_comments[0].file == "src/app.al"
        assert result.generated_comments[0].line_start == 42

    def test_metrics_use_explicit_matches(self):
        expected_comments = [
            ReviewComment(file="src/app.al", line_start=10, body="Fix null check", severity=Severity.MEDIUM),
            ReviewComment(file="src/app.al", line_start=40, body="Validate input", severity=Severity.HIGH),
        ]
        generated_output = json.dumps(
            [
                {
                    "file": "src/app.al",
                    "line_start": 12,
                    "body": "Potential null reference",
                    "severity": "warning",
                },
                {
                    "file": "src/other.al",
                    "line_start": 99,
                    "body": "Unrelated finding",
                    "severity": "low",
                },
            ]
        )

        result = create_codereview_result(output=generated_output, expected_comments=expected_comments, matched_indices=((0, 0),))

        assert result.matched_comment_count == 1
        assert result.missed_comment_count == 1
        assert result.incorrect_comment_count == 1
        assert result.precision == 0.5
        assert result.recall == 0.5
        assert result.f1 == 0.5
        assert result.severity_mae == 0.0

    def test_ignored_comment_is_neutral(self):
        # A generated comment that matches an entry's ignored comment is dropped from scoring:
        # it earns no recall and costs no precision.
        expected_comments = [
            ReviewComment(file="src/app.al", line_start=10, body="Fix null check", severity=Severity.MEDIUM),
        ]
        ignored_comments = [
            ReviewComment(file="src/app.al", line_start=40, body="Debatable style nit", severity=Severity.LOW),
        ]
        generated_output = json.dumps(
            [
                {"file": "src/app.al", "line_start": 11, "body": "Potential null reference", "severity": "warning"},
                {"file": "src/app.al", "line_start": 41, "body": "Style nit here", "severity": "low"},
            ]
        )

        result = create_codereview_result(
            output=generated_output,
            expected_comments=expected_comments,
            ignored_comments=ignored_comments,
            matched_indices=((0, 0),),
            ignored_matched_indices=((0, 1),),
        )

        assert result.matched_comment_count == 1
        assert result.ignored_matched_comment_count == 1
        assert result.incorrect_comment_count == 0
        assert result.missed_comment_count == 0
        assert result.precision == 1.0
        assert result.recall == 1.0

    def test_ignored_comment_does_not_grant_recall(self):
        # A confirmed ignored match must not be credited as finding an expected issue.
        expected_comments = [
            ReviewComment(file="src/real.al", line_start=10, body="Real bug to find", severity=Severity.HIGH),
        ]
        ignored_comments = [
            ReviewComment(file="src/other.al", line_start=40, body="Acceptable extra note", severity=Severity.LOW),
        ]
        generated_output = json.dumps([{"file": "src/other.al", "line_start": 41, "body": "Acceptable extra note", "severity": "low"}])

        result = create_codereview_result(
            output=generated_output,
            expected_comments=expected_comments,
            ignored_comments=ignored_comments,
            ignored_matched_indices=((0, 0),),
        )

        assert result.matched_comment_count == 0
        assert result.ignored_matched_comment_count == 1
        assert result.incorrect_comment_count == 0
        assert result.missed_comment_count == 1
        # The only generated comment was neutralized, so there is nothing scorable to be wrong about.
        assert result.precision == 1.0
        assert result.recall == 0.0

    def test_expected_assignment_is_not_neutralized_again(self):
        expected_comments = [
            ReviewComment(file="src/app.al", line_start=10, body="Must find this", severity=Severity.HIGH),
        ]
        ignored_comments = [
            ReviewComment(file="src/app.al", line_start=10, body="Also acceptable here", severity=Severity.LOW),
        ]
        generated_output = json.dumps([{"file": "src/app.al", "line_start": 10, "body": "Found the issue", "severity": "high"}])

        result = create_codereview_result(
            output=generated_output,
            expected_comments=expected_comments,
            ignored_comments=ignored_comments,
            matched_indices=((0, 0),),
        )

        assert result.matched_comment_count == 1
        assert result.ignored_matched_comment_count == 0
        assert result.precision == 1.0
        assert result.recall == 1.0

    def test_ignored_empty_preserves_baseline_scoring(self):
        # No ignored comments -> identical behavior to before the feature.
        expected_comments = [
            ReviewComment(file="src/app.al", line_start=10, body="Fix null check", severity=Severity.MEDIUM),
        ]
        generated_output = json.dumps(
            [
                {"file": "src/app.al", "line_start": 12, "body": "Potential null reference", "severity": "warning"},
                {"file": "src/other.al", "line_start": 99, "body": "Unrelated finding", "severity": "low"},
            ]
        )

        result = create_codereview_result(output=generated_output, expected_comments=expected_comments, matched_indices=((0, 0),))

        assert result.ignored_matched_comment_count == 0
        assert result.matched_comment_count == 1
        assert result.incorrect_comment_count == 1
        assert result.precision == 0.5

    def test_severity_mae_skips_pairs_with_unspecified_severity(self):
        expected_comments = [
            ReviewComment(file="src/app.al", line_start=10, body="A", severity=Severity.HIGH),
            ReviewComment(file="src/app.al", line_start=40, body="B", severity=Severity.LOW),
        ]
        generated_output = json.dumps(
            [
                {"file": "src/app.al", "line_start": 11, "body": "near A", "severity": "bogus"},
                {"file": "src/app.al", "line_start": 41, "body": "near B", "severity": "medium"},
            ]
        )

        result = create_codereview_result(output=generated_output, expected_comments=expected_comments, matched_indices=((0, 0), (1, 1)))

        assert result.matched_comment_count == 2
        assert result.generated_comments[0].severity is None
        # Only the (LOW, MEDIUM) pair is scorable; the unspecified-severity pair is skipped.
        assert result.severity_mae == 1.0

        result = create_codereview_result(
            output=json.dumps(
                [
                    {"file": "src/app.al", "line_start": 1, "body": "a", "severity": "warning"},
                    {"file": "src/app.al", "line_start": 2, "body": "b", "severity": "suggestion"},
                    {"file": "src/app.al", "line_start": 3, "body": "c", "severity": "error"},
                ]
            )
        )

        severities = [comment.severity for comment in result.generated_comments]
        assert severities == ["medium", "low", "high"]

    def test_display_row_splits_comment_counts(self):
        expected_comments = [
            ReviewComment(file="src/app.al", line_start=10, body="Fix null check", severity=Severity.MEDIUM),
            ReviewComment(file="src/app.al", line_start=40, body="Validate input", severity=Severity.HIGH),
        ]
        generated_output = json.dumps(
            [
                {
                    "file": "src/app.al",
                    "line_start": 12,
                    "body": "Potential null reference",
                    "severity": "warning",
                },
                {
                    "file": "src/other.al",
                    "line_start": 99,
                    "body": "Unrelated finding",
                    "severity": "low",
                },
            ]
        )

        result = create_codereview_result(output=generated_output, expected_comments=expected_comments, matched_indices=((0, 0),))

        assert result.display_row == {
            "Generated": "2",
            "Matched": "1",
            "Expected": "2",
            "Precision": "0.50",
            "Recall": "0.50",
            "F1": "0.50",
        }

    def test_result_leaves_generated_comment_domain_unset_when_absent(self):
        result = create_codereview_result(
            output='[{"file": "src/app.al", "line_start": 5, "body": "Issue", "severity": "medium"}]',
            expected_comments=[],
            domain="performance",
        )

        assert len(result.generated_comments) == 1
        assert result.generated_comments[0].domain is None

    def test_result_keeps_generated_comments_with_mismatched_domain(self):
        result = create_codereview_result(
            output='[{"file": "src/app.al", "line_start": 5, "domain": "security", "body": "Issue", "severity": "medium"}]',
            expected_comments=[],
            domain="performance",
        )

        assert len(result.generated_comments) == 1
        assert result.generated_comments[0].domain == "security"

    def test_result_preserves_explicit_generated_comment_domain_when_matching(self):
        result = create_codereview_result(
            output='[{"file": "src/app.al", "line_start": 5, "domain": "performance", "body": "Issue", "severity": "medium"}]',
            expected_comments=[],
            domain="performance",
        )

        assert len(result.generated_comments) == 1
        assert result.generated_comments[0].domain == "performance"


class TestCodeReviewSummary:
    def test_summary_aggregates_precision_recall_and_f1(self):
        expected_comments = [
            ReviewComment(file="src/app.al", line_start=10, body="Fix null check", severity=Severity.MEDIUM),
            ReviewComment(file="src/app.al", line_start=30, body="Fix auth check", severity=Severity.HIGH),
        ]

        result_1 = create_codereview_result(
            instance_id="test__a-1",
            output=json.dumps(
                [
                    {"file": "src/app.al", "line_start": 10, "body": "Issue A", "severity": "warning"},
                    {"file": "src/other.al", "line_start": 80, "body": "Issue B", "severity": "low"},
                ]
            ),
            expected_comments=expected_comments,
            matched_indices=((0, 0),),
        )
        result_2 = create_codereview_result(
            instance_id="test__a-2",
            output="[]",
            expected_comments=expected_comments,
        )

        summary = CodeReviewResultSummary.from_results([result_1, result_2], run_id="run-1")

        assert summary.generated_comment_count == 2
        assert summary.expected_comment_count == 4
        assert summary.matched_comment_count == 1
        assert summary.incorrect_comment_count == 1
        assert summary.missed_comment_count == 3
        assert summary.precision == 0.5
        assert summary.recall == 0.25
        assert summary.f1 == 0.333

    def test_summary_excludes_ignored_from_micro_precision(self):
        # Two tasks each match their expected comment; the second also emits one ignored comment.
        # Micro precision must exclude the ignored comment (2 matched / 2 scored = 1.0, not 2/3).
        expected = [ReviewComment(file="src/app.al", line_start=10, body="expected", severity=Severity.MEDIUM)]
        matched = create_codereview_result(
            instance_id="test__ign-1",
            output=json.dumps([{"file": "src/app.al", "line_start": 10, "body": "found", "severity": "medium"}]),
            expected_comments=expected,
            matched_indices=((0, 0),),
        )
        with_ignored = create_codereview_result(
            instance_id="test__ign-2",
            output=json.dumps(
                [
                    {"file": "src/app.al", "line_start": 10, "body": "found", "severity": "medium"},
                    {"file": "src/app.al", "line_start": 40, "body": "neutral note", "severity": "low"},
                ]
            ),
            expected_comments=expected,
            ignored_comments=[ReviewComment(file="src/app.al", line_start=40, body="neutral note", severity=Severity.LOW)],
            matched_indices=((0, 0),),
            ignored_matched_indices=((0, 1),),
        )

        summary = CodeReviewResultSummary.from_results([matched, with_ignored], run_id="run-ignored")

        assert summary.generated_comment_count == 3
        assert summary.ignored_matched_comment_count == 1
        assert summary.matched_comment_count == 2
        assert summary.incorrect_comment_count == 0
        assert summary.precision == 1.0

    def test_positive_task_with_only_ignored_is_silent_for_macro_precision(self):
        # A positive task whose sole output is neutralized as ignored must be treated like a silent
        # positive task: excluded from macro precision (not rewarded 1.0), still penalized on recall.
        clean = create_codereview_result(
            instance_id="test__ign-3",
            output=json.dumps([{"file": "src/app.al", "line_start": 10, "body": "found", "severity": "medium"}]),
            expected_comments=[ReviewComment(file="src/app.al", line_start=10, body="expected", severity=Severity.MEDIUM)],
            matched_indices=((0, 0),),
        )
        only_ignored = create_codereview_result(
            instance_id="test__ign-4",
            output=json.dumps([{"file": "src/other.al", "line_start": 40, "body": "neutral note", "severity": "low"}]),
            expected_comments=[ReviewComment(file="src/real.al", line_start=10, body="missed bug", severity=Severity.HIGH)],
            ignored_comments=[ReviewComment(file="src/other.al", line_start=40, body="neutral note", severity=Severity.LOW)],
            ignored_matched_indices=((0, 0),),
        )

        summary = CodeReviewResultSummary.from_results([clean, only_ignored], run_id="run-only-ignored")

        # Macro precision averages only the clean task (1.0); the only-ignored task is silent, not 1.0.
        assert summary.macro_precision == 1.0
        # Recall still averages over both positive tasks: (1.0 + 0.0) / 2.
        assert summary.macro_recall == 0.5

    def test_macro_precision_excludes_silent_tasks(self):
        expected_comments = [ReviewComment(file="src/app.al", line_start=10, body="Fix null check", severity=Severity.MEDIUM)]

        commenting = create_codereview_result(
            instance_id="test__macro-1",
            output=json.dumps([{"file": "src/app.al", "line_start": 10, "body": "Issue A", "severity": "warning"}]),
            expected_comments=expected_comments,
            matched_indices=((0, 0),),
        )
        silent = create_codereview_result(
            instance_id="test__macro-2",
            output="[]",
            expected_comments=expected_comments,
        )

        summary = CodeReviewResultSummary.from_results([commenting, silent], run_id="run-1")

        # Only the task where the agent actually commented (precision 1.0) feeds macro precision;
        # the silent task's convention precision of 1.0 must not be averaged in.
        assert summary.macro_precision == 1.0
        # Recall still spans both tasks: 1.0 for the hit, 0.0 for the silent miss.
        assert summary.macro_recall == 0.5

    def test_macro_precision_zero_when_all_tasks_silent(self):
        expected_comments = [ReviewComment(file="src/app.al", line_start=10, body="Fix null check", severity=Severity.MEDIUM)]
        silent = create_codereview_result(instance_id="test__silent-1", output="[]", expected_comments=expected_comments)

        summary = CodeReviewResultSummary.from_results([silent], run_id="run-1")

        assert summary.macro_precision == 0.0

    def test_negative_task_silent_gets_full_score(self):
        # A negative task (no expected findings) where the agent correctly stays silent scores perfectly.
        silent_negative = create_codereview_result(instance_id="test__negative-1", output="[]", expected_comments=[])

        assert silent_negative.precision == 1.0
        assert silent_negative.recall == 1.0
        assert silent_negative.f1 == 1.0

        summary = CodeReviewResultSummary.from_results([silent_negative], run_id="run-1")

        # Correct silence on a negative task is rewarded, not excluded, so macro precision is full.
        assert summary.macro_precision == 1.0
        assert summary.macro_f1 == 1.0

    def test_negative_task_false_positive_penalized(self):
        # Any comment on a negative task is a false positive and drives precision to zero.
        noisy_negative = create_codereview_result(
            instance_id="test__negative-2",
            output=json.dumps([{"file": "src/app.al", "line_start": 10, "body": "Imagined issue", "severity": "warning"}]),
            expected_comments=[],
        )

        assert noisy_negative.precision == 0.0
        assert noisy_negative.f1 == 0.0

        summary = CodeReviewResultSummary.from_results([noisy_negative], run_id="run-1")

        assert summary.macro_precision == 0.0
        assert summary.macro_f1 == 0.0

    def test_macro_precision_full_when_all_negatives_silent(self):
        # A batch of purely negative tasks with no false positives should report perfect macro precision,
        # not the degenerate 0.0 that silent-positive exclusion would produce.
        negatives = [create_codereview_result(instance_id=f"test__negative-batch-{i}", output="[]", expected_comments=[]) for i in range(3)]

        summary = CodeReviewResultSummary.from_results(negatives, run_id="run-1")

        assert summary.macro_precision == 1.0

    def test_macro_recall_excludes_negative_tasks(self):
        # Recall averages only over positive tasks; silent negatives must not dilute or inflate it.
        expected_comments = [ReviewComment(file="src/app.al", line_start=10, body="Fix null check", severity=Severity.MEDIUM)]
        positive_miss = create_codereview_result(instance_id="test__mix-pos-1", output="[]", expected_comments=expected_comments)
        negatives = [create_codereview_result(instance_id=f"test__mix-neg-{i}", output="[]", expected_comments=[]) for i in range(3)]

        summary = CodeReviewResultSummary.from_results([positive_miss, *negatives], run_id="run-1")

        # Only the single positive task (a miss, recall 0.0) counts — the three negatives are ignored.
        assert summary.macro_recall == 0.0

    def test_render_github_metrics_markdown_has_grouped_sections(self):
        expected_comments = [
            ReviewComment(file="src/app.al", line_start=10, body="Fix null check", severity=Severity.MEDIUM),
        ]
        result = create_codereview_result(
            instance_id="test__render-1",
            output=json.dumps([{"file": "src/app.al", "line_start": 10, "body": "Issue A", "severity": "warning"}]),
            expected_comments=expected_comments,
            matched_indices=((0, 0),),
        )

        summary = CodeReviewResultSummary.from_results([result], run_id="run-1")
        markdown = summary.render_github_metrics_markdown()

        # Section headers replace the old flat bullet list.
        assert "## Comment counts" in markdown
        assert "## Micro metrics (volume-weighted across all comments)" in markdown
        assert "## Macro metrics (averaged per task)" in markdown
        assert "## Quality" in markdown
        assert "## Result Summary" not in markdown

        # Percent units applied to rate-style metrics.
        assert "100.0%" in markdown

        # Beta renders as the Greek symbol, not the LaTeX escape sequence.
        assert "β" in markdown
        assert "\\beta" not in markdown

        # Collapsible explanations are present.
        assert "<details>" in markdown
        assert "How to read these metrics" in markdown
        assert "LLM judge" in markdown
        assert "F_β = (1 + β²)" in markdown

    def test_render_console_metrics_uses_grouped_rich_tables(self):
        from io import StringIO

        from rich.console import Console

        expected_comments = [
            ReviewComment(file="src/app.al", line_start=10, body="Fix null check", severity=Severity.MEDIUM),
        ]
        result = create_codereview_result(
            instance_id="test__render-1",
            output=json.dumps([{"file": "src/app.al", "line_start": 10, "body": "Issue A", "severity": "warning"}]),
            expected_comments=expected_comments,
            matched_indices=((0, 0),),
        )

        summary = CodeReviewResultSummary.from_results([result], run_id="run-1")
        buffer = StringIO()
        # Force a wide terminal so Rich does not truncate column headers in the captured output.
        console = Console(file=buffer, force_terminal=False, width=200)
        console.print(summary.render_console_metrics())
        output = buffer.getvalue()

        # Grouped section titles appear instead of the old flat key/value bullets.
        assert "Comment counts" in output
        assert "Micro metrics" in output
        assert "Macro metrics" in output
        assert "Quality" in output

        # Percent units on rate-style metrics; Greek beta, not LaTeX.
        assert "100.0%" in output
        assert "β" in output
        assert "\\beta" not in output

        # Explanations panel rendered.
        assert "How to read these metrics" in output
        assert "LLM judge" in output


class TestCodeReviewLeaderboardAggregate:
    def _make_summary(self, expected_comments, output: str, run_id: str) -> CodeReviewResultSummary:
        result = create_codereview_result(
            instance_id="test__a-1",
            output=output,
            expected_comments=expected_comments,
            matched_indices=((0, 0),),
        )
        return CodeReviewResultSummary.from_results([result], run_id=run_id)

    def test_aggregate_uses_f1_as_average_and_has_no_pass_hat_5(self):
        from bcbench.results.leaderboard import CodeReviewLeaderboardAggregate, LeaderboardAggregate

        expected_comments = [
            ReviewComment(file="src/app.al", line_start=10, body="Fix null check", severity=Severity.MEDIUM),
        ]
        output = json.dumps([{"file": "src/app.al", "line_start": 10, "body": "Issue A", "severity": "warning"}])

        run = self._make_summary(expected_comments, output, run_id="run-1")

        agg = LeaderboardAggregate.from_runs([run])

        assert isinstance(agg, CodeReviewLeaderboardAggregate)
        assert agg.category == EvaluationCategory.CODE_REVIEW
        assert agg.num_runs == 1
        assert agg.f1 == run.f1
        assert not hasattr(agg, "pass_hat_5")

    def test_macro_f1_ci_is_bootstrapped_over_tasks_for_single_run(self):
        from bcbench.results.leaderboard import CodeReviewLeaderboardAggregate, LeaderboardAggregate

        expected = [ReviewComment(file="src/app.al", line_start=10, body="Fix null check", severity=Severity.MEDIUM)]
        hit = json.dumps([{"file": "src/app.al", "line_start": 10, "body": "Issue A", "severity": "warning"}])

        results = [
            create_codereview_result(instance_id="test__t-1", output=hit, expected_comments=expected, matched_indices=((0, 0),)),
            create_codereview_result(instance_id="test__t-2", output="[]", expected_comments=expected),
            create_codereview_result(instance_id="test__t-3", output=hit, expected_comments=expected, matched_indices=((0, 0),)),
            create_codereview_result(instance_id="test__t-4", output="[]", expected_comments=expected),
        ]
        run = CodeReviewResultSummary.from_results(results, run_id="run-1")

        # Per-task F1 is retained (keyed by instance_id) so the CI can be bootstrapped over tasks.
        assert run.instance_results == {
            "test__t-1": 1.0,
            "test__t-2": 0.0,
            "test__t-3": 1.0,
            "test__t-4": 0.0,
        }

        agg = LeaderboardAggregate.from_runs([run])

        # A single run with varying per-task F1 still yields a real (task-level) CI.
        assert isinstance(agg, CodeReviewLeaderboardAggregate)
        assert agg.macro_f1_ci_low is not None
        assert agg.macro_f1_ci_high is not None
        assert agg.macro_f1_ci_low <= agg.macro_f1 <= agg.macro_f1_ci_high

    def test_aggregate_serialization_excludes_pass_hat_5(self):
        from bcbench.results.leaderboard import Leaderboard, LeaderboardAggregate

        expected_comments = [
            ReviewComment(file="src/app.al", line_start=10, body="Fix null check", severity=Severity.MEDIUM),
        ]
        output = json.dumps([{"file": "src/app.al", "line_start": 10, "body": "Issue A", "severity": "warning"}])

        run = self._make_summary(expected_comments, output, run_id="run-1")
        agg = LeaderboardAggregate.from_runs([run])

        leaderboard = Leaderboard(runs=[run], aggregate=[agg])
        data = leaderboard.to_dict()

        assert "pass_hat_5" not in data["aggregate"][0]
        assert data["aggregate"][0]["f1"] == run.f1

    def test_round_trip_preserves_codereview_subclasses(self):
        from bcbench.results.codereview import CodeReviewResultSummary as CRSummary
        from bcbench.results.leaderboard import CodeReviewLeaderboardAggregate, Leaderboard, LeaderboardAggregate

        expected_comments = [
            ReviewComment(file="src/app.al", line_start=10, body="Fix null check", severity=Severity.MEDIUM),
        ]
        output = json.dumps([{"file": "src/app.al", "line_start": 10, "body": "Issue A", "severity": "warning"}])

        run = self._make_summary(expected_comments, output, run_id="run-1")
        agg = LeaderboardAggregate.from_runs([run])
        leaderboard = Leaderboard(runs=[run], aggregate=[agg])

        restored = Leaderboard.model_validate(leaderboard.to_dict())

        assert isinstance(restored.runs[0], CRSummary)
        assert isinstance(restored.aggregate[0], CodeReviewLeaderboardAggregate)


class TestCodeReviewPipeline:
    def test_pipeline_instantiates(self):
        pipeline = EvaluationCategory.CODE_REVIEW.pipeline(AgentConfig())
        assert pipeline is not None

    def test_entry_class_is_codereview(self):
        assert EvaluationCategory.CODE_REVIEW.entry_class == CodeReviewEntry

    def test_context_does_not_require_container(self, tmp_path):
        entry = create_codereview_entry()
        context = create_evaluation_context(tmp_path, entry=entry, category=EvaluationCategory.CODE_REVIEW)
        # Container is passed but pipeline doesn't use it — this is fine
        assert context.category == EvaluationCategory.CODE_REVIEW

    def test_setup_workspace_applies_entry_patch(self, tmp_path):
        entry = create_codereview_entry(patch="diff --git a/a.al b/a.al\n+new line\n")
        pipeline = CodeReviewPipeline()

        with (
            patch("bcbench.evaluate.codereview.fetch_commit_if_missing"),
            patch("bcbench.evaluate.codereview.setup_repo_prebuild") as mock_setup,
            patch("bcbench.evaluate.codereview.apply_patch") as mock_apply,
        ):
            pipeline.setup_workspace(entry, Path(tmp_path))

        mock_setup.assert_called_once()
        mock_apply.assert_called_once()

    def test_setup_workspace_marks_new_files_as_intent_to_add(self, tmp_path):
        entry = create_codereview_entry(
            patch=(
                "diff --git a/src/NewObject.Codeunit.al b/src/NewObject.Codeunit.al\n"
                "new file mode 100644\n"
                "--- /dev/null\n"
                "+++ b/src/NewObject.Codeunit.al\n"
                "@@ -0,0 +1,3 @@\n"
                "+codeunit 50100 NewObject\n"
                "+{\n"
                "+}\n"
            )
        )
        pipeline = CodeReviewPipeline()
        subprocess.run(["git", "init"], cwd=tmp_path, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "--allow-empty", "-m", "init"],
            cwd=tmp_path,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
        )

        with (
            patch("bcbench.evaluate.codereview.fetch_commit_if_missing"),
            patch("bcbench.evaluate.codereview.setup_repo_prebuild") as mock_setup,
        ):
            pipeline.setup_workspace(entry, Path(tmp_path))

        mock_setup.assert_called_once()
        new_file = Path(tmp_path) / "src" / "NewObject.Codeunit.al"
        assert new_file.exists()
        assert "codeunit 50100 NewObject" in new_file.read_text(encoding="utf-8")
        diff = subprocess.run(
            ["git", "diff", "HEAD"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        assert "src/NewObject.Codeunit.al" in diff

    def test_evaluate_raises_when_no_review_generated(self, tmp_path):
        entry = create_codereview_entry()
        context = create_evaluation_context(tmp_path, entry=entry, category=EvaluationCategory.CODE_REVIEW)
        pipeline = CodeReviewPipeline()

        with pytest.raises(RuntimeError, match="No review generated"):
            pipeline.evaluate(context, AgentResult())

    @pytest.mark.parametrize(
        ("expected_line", "line_end", "wrong_line", "correct_line", "issue", "unrelated"),
        [
            pytest.param(23, None, 23, 23, "missing ToolTip", "missing Caption", id="style-018-same-line"),
            pytest.param(17, 19, 14, 28, "silent migration skip", "permissions", id="silent-skip-nearer-distractor"),
        ],
    )
    @pytest.mark.parametrize("reverse_generated", [False, True])
    def test_judges_competing_issues_before_assignment(self, tmp_path, expected_line, line_end, wrong_line, correct_line, issue, unrelated, reverse_generated):
        expected = ReviewComment(file="src/app.al", line_start=expected_line, line_end=line_end, body=issue, severity=Severity.MEDIUM)
        generated = [
            ReviewComment(file="src/app.al", line_start=wrong_line, body=unrelated, severity=Severity.HIGH),
            ReviewComment(file="src/app.al", line_start=correct_line, body=issue, severity=Severity.MEDIUM),
        ]
        if reverse_generated:
            generated.reverse()
        entry = create_codereview_entry(expected_comments=[expected])
        context = create_evaluation_context(tmp_path, entry=entry, category=EvaluationCategory.CODE_REVIEW)
        context.repo_path.mkdir()
        (context.repo_path / "review.json").write_text(json.dumps([c.model_dump(mode="json") for c in generated]), encoding="utf-8")
        pipeline = CodeReviewPipeline()

        with patch("bcbench.evaluate.codereview_judge.judge_decisions", side_effect=lambda pairs, *_args, **_kwargs: [e.body == g.body for e, g in pairs]) as judge:
            pipeline.evaluate(context, AgentResult())

        result = BaseEvaluationResult.from_json(json.loads(next(context.result_dir.glob("*.jsonl")).read_text(encoding="utf-8")))
        assert isinstance(result, CodeReviewResult)
        assert (result.matched_comment_count, result.missed_comment_count, result.incorrect_comment_count) == (1, 0, 1)
        assert result.recall == 1.0
        assert result.precision == 0.5
        assert result.severity_mae == 0.0
        judge.assert_called_once()
        assert len(judge.call_args.args[0]) == 2
        assert judge.call_args.kwargs["model"] == _config.judge.code_review_model

    def test_crossed_semantic_pairs_multiple_files_and_ignored(self, tmp_path):
        expected = [
            ReviewComment(file="a.al", line_start=1, body="first"),
            ReviewComment(file="a.al", line_start=20, body="second"),
            ReviewComment(file="b.al", line_start=1, body="third"),
            ReviewComment(file="unseen.al", line_start=1, body="first"),
        ]
        ignored = [ReviewComment(file="a.al", line_start=1, body="optional")]
        generated = [
            ReviewComment(file="a.al", line_start=1, body="second"),
            ReviewComment(file="a.al", line_start=20, body="first"),
            ReviewComment(file="b.al", line_start=1, body="third"),
            ReviewComment(file="a.al", line_start=500, body="optional"),
        ]
        entry = create_codereview_entry(expected_comments=expected, ignored_comments=ignored)
        context = create_evaluation_context(tmp_path, entry=entry, category=EvaluationCategory.CODE_REVIEW)
        context.repo_path.mkdir()
        (context.repo_path / "review.json").write_text(json.dumps([c.model_dump(mode="json") for c in generated]), encoding="utf-8")
        pipeline = CodeReviewPipeline()

        with (
            patch("bcbench.evaluate.codereview_judge.judge_decisions", side_effect=lambda pairs, *_args, **_kwargs: [e.body == g.body for e, g in pairs]) as judge,
            patch.object(pipeline, "save_result") as save,
        ):
            pipeline.evaluate(context, AgentResult())

        judge.assert_called_once()
        pairs = judge.call_args.args[0]
        assert len(pairs) == 10
        assert all(e.file == g.file for e, g in pairs)
        result = save.call_args.args[1]
        assert (result.matched_comment_count, result.ignored_matched_comment_count, result.missed_comment_count, result.incorrect_comment_count) == (3, 1, 1, 0)
        assert result.precision == 1.0
        assert result.recall == 0.75

    @pytest.mark.parametrize(
        ("expected_count", "ignored_count", "generated_count", "counts", "precision", "recall"),
        [
            (0, 0, 0, (0, 0, 0, 0), 1.0, 1.0),
            (1, 1, 0, (0, 0, 1, 0), 1.0, 0.0),
            (0, 0, 1, (0, 0, 0, 1), 0.0, 1.0),
            (0, 1, 1, (0, 1, 0, 0), 1.0, 1.0),
        ],
    )
    def test_empty_buckets(self, tmp_path, expected_count, ignored_count, generated_count, counts, precision, recall):
        comment = ReviewComment(file="a.al", line_start=1, body="finding")
        entry = create_codereview_entry(expected_comments=[comment.model_copy() for _ in range(expected_count)], ignored_comments=[comment.model_copy() for _ in range(ignored_count)])
        context = create_evaluation_context(tmp_path, entry=entry, category=EvaluationCategory.CODE_REVIEW)
        context.repo_path.mkdir()
        (context.repo_path / "review.json").write_text(json.dumps([comment.model_dump(mode="json")] * generated_count), encoding="utf-8")
        pipeline = CodeReviewPipeline()

        with (
            patch("bcbench.evaluate.codereview_judge.invoke_copilot", return_value=(None, '[{"pair":1,"match":true}]')) as invoke,
            patch.object(pipeline, "save_result") as save,
        ):
            pipeline.evaluate(context, AgentResult())

        assert invoke.call_count == int(bool((expected_count + ignored_count) * generated_count))
        result = save.call_args.args[1]
        assert (result.matched_comment_count, result.ignored_matched_comment_count, result.missed_comment_count, result.incorrect_comment_count) == counts
        assert result.precision == precision
        assert result.recall == recall

    @pytest.mark.parametrize("judge_output", ["not json", '[{"pair":1,"match":false},{"pair":2,"match":false}]'])
    def test_judge_rejection_or_failure_never_falls_back_to_structural_matches(self, tmp_path, judge_output):
        entry = create_codereview_entry()
        context = create_evaluation_context(tmp_path, entry=entry, category=EvaluationCategory.CODE_REVIEW)
        context.repo_path.mkdir()
        (context.repo_path / "review.json").write_text(json.dumps([entry.expected_comments[0].model_dump(mode="json")]), encoding="utf-8")
        pipeline = CodeReviewPipeline()

        with (
            patch("bcbench.evaluate.codereview_judge.invoke_copilot", return_value=(None, judge_output)) as invoke,
            patch.object(pipeline, "save_result") as save,
        ):
            if judge_output == "not json":
                with pytest.raises(LLMJudgeError):
                    pipeline.evaluate(context, AgentResult())
                save.assert_not_called()
            else:
                pipeline.evaluate(context, AgentResult())
                result = save.call_args.args[1]
                assert (result.matched_comment_count, result.missed_comment_count, result.incorrect_comment_count) == (0, 2, 1)
        invoke.assert_called_once()

    def test_judge_subprocess_failure_propagates_without_saving_score(self, tmp_path):
        entry = create_codereview_entry()
        context = create_evaluation_context(tmp_path, entry=entry, category=EvaluationCategory.CODE_REVIEW)
        context.repo_path.mkdir()
        (context.repo_path / "review.json").write_text(json.dumps([entry.expected_comments[0].model_dump(mode="json")]), encoding="utf-8")
        pipeline = CodeReviewPipeline()

        with (
            patch("bcbench.evaluate.codereview_judge.invoke_copilot", side_effect=AgentError("Judge unavailable")) as invoke,
            patch.object(pipeline, "save_result") as save,
            pytest.raises(LLMJudgeError, match="Judge unavailable"),
        ):
            pipeline.evaluate(context, AgentResult())

        invoke.assert_called_once()
        save.assert_not_called()


class TestJudge:
    @staticmethod
    def _pair(line: int) -> tuple[ReviewComment, ReviewComment]:
        expected = ReviewComment(file="src/app.al", line_start=line, body="expected", severity=Severity.MEDIUM)
        generated = ReviewComment(file="src/app.al", line_start=line, body="generated", severity=Severity.MEDIUM)
        return expected, generated

    def test_parse_raises_when_result_file_missing(self, tmp_path):
        with pytest.raises(LLMJudgeError, match="no result file"):
            _parse_judge_decisions(tmp_path / _config.judge.result_file, num_pairs=1)

    def test_parse_raises_on_invalid_json(self, tmp_path):
        result_path = tmp_path / _config.judge.result_file
        result_path.write_text("not json", encoding="utf-8")

        with pytest.raises(LLMJudgeError, match="not valid JSON"):
            _parse_judge_decisions(result_path, num_pairs=1)

    def test_parse_raises_when_not_a_list(self, tmp_path):
        result_path = tmp_path / _config.judge.result_file
        result_path.write_text('{"pair": 1, "match": true}', encoding="utf-8")

        with pytest.raises(LLMJudgeError, match="must be a JSON list"):
            _parse_judge_decisions(result_path, num_pairs=1)

    def test_parse_missing_pair_is_distinct_from_rejected(self, tmp_path):
        result_path = tmp_path / _config.judge.result_file
        result_path.write_text('[{"pair": 1, "match": true}, {"pair": 3, "match": false}]', encoding="utf-8")

        assert _parse_judge_decisions(result_path, num_pairs=3) == [True, None, False]

    def test_judge_verdicts_scores_missing_pair_as_not_confirmed(self, tmp_path):
        with patch("bcbench.evaluate.codereview_judge.invoke_copilot", return_value=(None, '[{"pair": 1, "match": true}]')):
            assert judge_verdicts([self._pair(10), self._pair(20)], work_dir=tmp_path) == [True, False]

    def test_parse_falls_back_to_stdout_when_file_missing(self, tmp_path):
        result_path = tmp_path / _config.judge.result_file

        assert _parse_judge_decisions(result_path, num_pairs=1, stdout='```json\n[{"pair": 1, "match": true}]\n```') == [True]

    @pytest.mark.parametrize("source", ["file", "stdout"])
    def test_parse_patch_with_identical_repeated_array(self, tmp_path, source):
        verdict = '[{"pair":1,"match":true,"reasoning":"Both identify the unchecked TryFunction result."}]'
        output = f"*** Begin Patch\n*** Add File: judge_results.json\n+{verdict}\n*** End Patch\n{verdict}"
        result_path = tmp_path / _config.judge.result_file
        if source == "file":
            result_path.write_text(output, encoding="utf-8")

        assert _parse_judge_decisions(result_path, num_pairs=1, stdout=output) == [True]

    @pytest.mark.parametrize(
        "wrapper",
        [
            "{verdict}",
            "```json\n{verdict}\n```",
            "```JSON\n{verdict}\n```",
            "```\n{verdict}\n```",
            "The verdict follows:\n{verdict}\nDone.",
            "```json\n{verdict}\n```\n{verdict}",
        ],
    )
    @pytest.mark.parametrize("source", ["file", "stdout"])
    def test_parse_complete_arrays_with_quoted_brackets_and_nesting(self, tmp_path, source, wrapper):
        verdict = json.dumps(
            [
                {"pair": 1, "match": True, "reasoning": r'Brackets ][, escaped "quotes", \paths\, and [{"match": false}] inside prose.'},
                {"pair": 2, "match": False, "reasoning": "Different issues", "details": {"examples": [[], {"pair": 1, "match": False}]}},
            ]
        )
        output = wrapper.format(verdict=verdict)
        result_path = tmp_path / _config.judge.result_file
        if source == "file":
            result_path.write_text(output, encoding="utf-8")

        assert _parse_judge_decisions(result_path, num_pairs=2, stdout=output) == [True, False]

    def test_parse_accepts_identical_arrays_with_different_json_formatting(self, tmp_path):
        output = '[{"pair":1,"match":true,"reasoning":"same"}]\n[\n  {"reasoning":"s\\u0061me", "match":true, "pair":1}\n]'

        assert _parse_judge_decisions(tmp_path / _config.judge.result_file, num_pairs=1, stdout=output) == [True]

    @pytest.mark.parametrize(
        "other",
        [
            '[{"pair":1,"match":false,"reasoning":"same"}]',
            '[{"pair":1,"match":true,"reasoning":"different"}]',
            '[{"pair":1,"match":1,"reasoning":"same"}]',
            "[]",
        ],
    )
    @pytest.mark.parametrize("wrapper", ["{first}\n{other}", "```json\n{first}\n```\n{other}", "{other}\n```json\n{first}\n```"])
    @pytest.mark.parametrize("source", ["file", "stdout"])
    def test_parse_rejects_conflicting_arrays(self, tmp_path, source, wrapper, other):
        output = wrapper.format(first='[{"pair":1,"match":true,"reasoning":"same"}]', other=other)
        result_path = tmp_path / _config.judge.result_file
        if source == "file":
            result_path.write_text(output, encoding="utf-8")

        with pytest.raises(LLMJudgeError, match="conflicting JSON arrays"):
            _parse_judge_decisions(result_path, num_pairs=1, stdout=output)

    @pytest.mark.parametrize(
        "output",
        [
            "",
            " \n ",
            "No verdict was produced.",
            '[{"pair":1,"match":true}',
            '{"verdicts":[{"pair":1,"match":true}]',
            '"verdicts":[{"pair":1,"match":true}]',
            '"verdicts" [{"pair":1,"match":true}]',
            '[{"pair":1,"match":true,"details":[{"pair":2,"match":true}]',
            '[[{"pair":1,"match":true}]',
            '[broken [{"pair":1,"match":true}]]',
            '[{"pair":1,"match":true}] ]',
            '[{"pair":1,"match":true}]\n[{"pair":1,"match":false}',
            '```json\n[{"pair":1,"match":true}]\n```\n[{"pair":1,"match":false}',
            '"unterminated [{\\"pair\\":1,\\"match\\":true}]',
        ],
    )
    @pytest.mark.parametrize("source", ["file", "stdout"])
    def test_parse_rejects_empty_or_malformed_outer_json(self, tmp_path, source, output):
        result_path = tmp_path / _config.judge.result_file
        if source == "file":
            result_path.write_text(output, encoding="utf-8")

        with pytest.raises(LLMJudgeError):
            _parse_judge_decisions(result_path, num_pairs=2, stdout=output)

    @pytest.mark.parametrize(
        "output",
        [
            '{"verdicts":[{"pair":1,"match":true}]}',
            '"[{\\"pair\\":1,\\"match\\":true}]"',
        ],
    )
    def test_parse_does_not_extract_array_from_non_list_json(self, tmp_path, output):
        with pytest.raises(LLMJudgeError, match="must be a JSON list"):
            _parse_judge_decisions(tmp_path / _config.judge.result_file, num_pairs=1, stdout=output)

    def test_parse_prefers_result_file_over_conflicting_stdout(self, tmp_path):
        result_path = tmp_path / _config.judge.result_file
        result_path.write_text('[{"pair":1,"match":false}]', encoding="utf-8")

        assert _parse_judge_decisions(result_path, num_pairs=1, stdout='[{"pair":1,"match":true}]') == [False]

    @pytest.mark.parametrize("output", ["", "not json", '{"verdicts":[{"pair":1,"match":true}]'])
    def test_parse_does_not_fall_back_from_invalid_result_file(self, tmp_path, output):
        result_path = tmp_path / _config.judge.result_file
        result_path.write_text(output, encoding="utf-8")

        with pytest.raises(LLMJudgeError):
            _parse_judge_decisions(result_path, num_pairs=1, stdout='[{"pair":1,"match":true}]')

    def test_empty_pairs_skips_judge(self):
        assert judge_verdicts([], work_dir=Path()) == []

    def test_judge_core_execution_enables_file_writing_tools_without_custom_instructions(self, tmp_path, monkeypatch):
        monkeypatch.setenv("BCBENCH_JUDGE_ENV_SENTINEL", "inherited")
        output = json.dumps({"type": "assistant.message", "data": {"content": '[{"pair":1,"match":true}]'}})
        with (
            patch("bcbench_core.agent.copilot.agent._find_copilot", return_value="copilot"),
            patch(
                "bcbench_core.agent.copilot.agent.subprocess.run",
                return_value=subprocess.CompletedProcess([], 0, stdout=output, stderr=""),
            ) as run,
        ):
            assert judge_verdicts([self._pair(10)], work_dir=tmp_path) == [True]

        assert "--allow-all-tools" in run.call_args.args[0]
        assert "--available-tools=none" not in run.call_args.args[0]
        assert "--no-custom-instructions" in run.call_args.args[0]
        assert run.call_args.kwargs["env"]["BCBENCH_JUDGE_ENV_SENTINEL"] == "inherited"

    def test_raises_when_copilot_not_found(self, tmp_path):
        with patch("bcbench.evaluate.codereview_judge.invoke_copilot", side_effect=AgentError("Copilot CLI not found")), pytest.raises(LLMJudgeError, match="Copilot CLI not found"):
            judge_verdicts([self._pair(10)], work_dir=tmp_path)

    def test_raises_when_subprocess_fails(self, tmp_path):
        with (
            patch(
                "bcbench_core.agent.copilot.agent._find_copilot",
                return_value="copilot",
            ),
            patch(
                "bcbench_core.agent.copilot.agent.subprocess.run",
                side_effect=subprocess.CalledProcessError(1, "copilot"),
            ),
            pytest.raises(LLMJudgeError, match="Judge subprocess failed"),
        ):
            judge_verdicts([self._pair(10)], work_dir=tmp_path)

    def test_subprocess_failure_surfaces_copilot_output(self, tmp_path):
        error = subprocess.CalledProcessError(1, "copilot", output="partial stdout", stderr="model gpt-5.3-codex is not available")
        with (
            patch("bcbench_core.agent.copilot.agent._find_copilot", return_value="copilot"),
            patch("bcbench_core.agent.copilot.agent.subprocess.run", side_effect=error),
            pytest.raises(LLMJudgeError, match="model gpt-5\\.3-codex is not available"),
        ):
            judge_verdicts([self._pair(10)], work_dir=tmp_path)

    def test_returns_verdicts_from_result_file(self, tmp_path):
        pairs = [self._pair(10), self._pair(20)]

        def fake_invoke(**_kwargs):
            (tmp_path / _config.judge.result_file).write_text('[{"pair": 1, "match": true}, {"pair": 2, "match": false}]', encoding="utf-8")
            return None, ""

        with patch("bcbench.evaluate.codereview_judge.invoke_copilot", side_effect=fake_invoke):
            result = judge_verdicts(pairs, work_dir=tmp_path)

        assert result == [True, False]

    def test_reads_verdicts_from_stdout_when_file_not_written(self, tmp_path):
        pairs = [self._pair(10), self._pair(20)]

        with patch(
            "bcbench.evaluate.codereview_judge.invoke_copilot",
            return_value=(None, '[{"pair": 1, "match": false}, {"pair": 2, "match": true}]'),
        ):
            result = judge_verdicts(pairs, work_dir=tmp_path)

        assert result == [False, True]

    def test_invalid_response_propagates_without_retry(self, tmp_path):
        with (
            patch("bcbench.evaluate.codereview_judge.invoke_copilot", return_value=(None, '{"verdicts":[{"pair":1,"match":true}]')) as mock_invoke,
            pytest.raises(LLMJudgeError),
        ):
            judge_verdicts([self._pair(10)], work_dir=tmp_path)

        mock_invoke.assert_called_once()


class TestJudgeReview:
    @staticmethod
    def _comments(line: int, body: str) -> tuple[ReviewComment, ReviewComment]:
        gold = ReviewComment(file="src/app.al", line_start=line, body=body, severity=Severity.MEDIUM)
        generated = ReviewComment(file="src/app.al", line_start=line, body=f"gen {body}", severity=Severity.MEDIUM)
        return gold, generated

    def test_single_pass_splits_expected_and_ignored(self, tmp_path):
        (exp_a, gen_a), (exp_b, gen_b) = self._comments(10, "exp-a"), self._comments(20, "exp-b")
        ign_a, ign_b = self._comments(30, "ign-a")[0], self._comments(40, "ign-b")[0]
        expected, ignored, generated = [exp_a, exp_b], [ign_a, ign_b], [gen_a, gen_b]
        pairs = candidate_review_pairs(expected, ignored, generated)
        verdicts = [pair in [(exp_a, gen_a), (ign_b, gen_b)] for pair in pairs]

        with patch("bcbench.evaluate.codereview_judge.judge_decisions", return_value=verdicts) as judge:
            judged = judge_review(expected, ignored, generated, work_dir=tmp_path)

        # A single judge pass over the concatenation - no second call, so no stale-verdict risk.
        judge.assert_called_once_with(pairs, tmp_path, model=_config.judge.code_review_model)
        assert judged.matched_pairs == [(exp_a, gen_a)]
        assert judged.ignored_matched_pairs == [(ign_b, gen_b)]

    def test_empty_buckets_return_empty(self, tmp_path):
        with patch("bcbench.evaluate.codereview_judge.judge_decisions", return_value=[]):
            judged = judge_review([], [], [], work_dir=tmp_path)

        assert judged == JudgedReview([], [], CodeReviewMatchTrace())

    def test_only_ignored_bucket(self, tmp_path):
        ignored, generated = self._comments(30, "ign-a")

        with patch("bcbench.evaluate.codereview_judge.judge_decisions", return_value=[True]):
            judged = judge_review([], [ignored], [generated], work_dir=tmp_path)

        assert judged.matched_pairs == []
        assert judged.ignored_matched_pairs == [(ignored, generated)]

    def test_expected_takes_precedence_when_both_confirmed(self, tmp_path):
        # The SAME generated comment is paired to both an expected and an ignored comment. Even when the
        # judge confirms both, expected wins: credited as a match and NOT also neutralized as ignored.
        generated = ReviewComment(file="src/app.al", line_start=10, body="the finding", severity=Severity.HIGH)
        expected = ReviewComment(file="src/app.al", line_start=10, body="real issue", severity=Severity.HIGH)
        ignored = ReviewComment(file="src/app.al", line_start=10, body="also acceptable", severity=Severity.LOW)

        with patch("bcbench.evaluate.codereview_judge.judge_decisions", return_value=[True, True]):
            judged = judge_review([expected], [ignored], [generated], work_dir=tmp_path)

        assert judged.matched_pairs == [(expected, generated)]
        assert judged.ignored_matched_pairs == []
        assert [c.outcome for c in judged.trace.candidates] == [CandidateOutcome.ASSIGNED, CandidateOutcome.CONFIRMED_UNASSIGNED]

    def test_rejected_expected_can_still_be_neutralized_as_ignored(self, tmp_path):
        # Ignored is matched against all generated comments, not just the leftovers, so a finding whose
        # expected pairing the judge REJECTS is neutralized rather than counted as a false positive.
        generated = ReviewComment(file="src/app.al", line_start=10, body="the finding", severity=Severity.LOW)
        expected = ReviewComment(file="src/app.al", line_start=10, body="different real issue", severity=Severity.HIGH)
        ignored = ReviewComment(file="src/app.al", line_start=10, body="acceptable note", severity=Severity.LOW)

        with patch("bcbench.evaluate.codereview_judge.judge_decisions", return_value=[False, True]):
            judged = judge_review([expected], [ignored], [generated], work_dir=tmp_path)

        assert judged.matched_pairs == []
        assert judged.ignored_matched_pairs == [(ignored, generated)]
        assert judged.trace.generated == [GeneratedCommentMatch(outcome=GeneratedOutcome.MATCHED_IGNORED, gold_index=0)]

    def test_confirmed_edges_are_assigned_jointly_without_reusing_comments(self, tmp_path):
        expected, generated = self._comments(10, "expected")
        ignored, alternative = self._comments(100, "ignored")

        with patch("bcbench.evaluate.codereview_judge.judge_decisions", return_value=[True, True, True, False]):
            judged = judge_review([expected], [ignored], [generated, alternative], work_dir=tmp_path)

        assert judged.matched_pairs == [(expected, alternative)]
        assert judged.ignored_matched_pairs == [(ignored, generated)]
        assert [(c.gold_kind, c.gold_index, c.generated_index, c.decision, c.line_distance, c.outcome) for c in judged.trace.candidates] == [
            (GoldKind.EXPECTED, 0, 0, JudgeDecision.MATCH, 0, CandidateOutcome.CONFIRMED_UNASSIGNED),
            (GoldKind.EXPECTED, 0, 1, JudgeDecision.MATCH, 90, CandidateOutcome.ASSIGNED),
            (GoldKind.IGNORED, 0, 0, JudgeDecision.MATCH, 90, CandidateOutcome.ASSIGNED),
            (GoldKind.IGNORED, 0, 1, JudgeDecision.NO_MATCH, 0, CandidateOutcome.REJECTED),
        ]
        assert judged.trace.generated == [
            GeneratedCommentMatch(outcome=GeneratedOutcome.MATCHED_IGNORED, gold_index=0),
            GeneratedCommentMatch(outcome=GeneratedOutcome.MATCHED_EXPECTED, gold_index=0),
        ]

    def test_value_equal_comments_keep_independent_pair_verdicts(self, tmp_path):
        comment = ReviewComment(file="a.al", line_start=1, body="same")
        expected = [comment.model_copy(), comment.model_copy()]
        generated = [comment.model_copy(), comment.model_copy()]

        with patch("bcbench.evaluate.codereview_judge.judge_decisions", return_value=[False, True, True, False]):
            judged = judge_review(expected, [], generated, work_dir=tmp_path)

        assert len(judged.matched_pairs) == 2
        assert judged.matched_pairs[0][0] is expected[0]
        assert judged.matched_pairs[0][1] is generated[1]
        assert judged.matched_pairs[1][0] is expected[1]
        assert judged.matched_pairs[1][1] is generated[0]
        assert judged.ignored_matched_pairs == []
        assert judged.trace.generated == [
            GeneratedCommentMatch(outcome=GeneratedOutcome.MATCHED_EXPECTED, gold_index=1),
            GeneratedCommentMatch(outcome=GeneratedOutcome.MATCHED_EXPECTED, gold_index=0),
        ]

    @pytest.mark.parametrize("verdicts", [[True], [True, False, True]])
    def test_verdict_count_mismatch_cannot_silently_change_candidate_mapping(self, tmp_path, verdicts):
        (first, gen_first), second = self._comments(10, "first"), self._comments(20, "second")[0]

        with (
            patch("bcbench.evaluate.codereview_judge.judge_decisions", return_value=verdicts),
            pytest.raises(ValueError, match="judge verdicts"),
        ):
            judge_review([first, second], [], [gen_first], work_dir=tmp_path)


class TestMatchTrace:
    def test_missing_verdict_is_recorded_but_scored_like_rejection(self):
        expected = [ReviewComment(file="a.al", line_start=1, body="issue")]
        generated = [ReviewComment(file="a.al", line_start=1, body="finding")]

        missing = assign_judged_candidates(expected, [], generated, [None])
        rejected = assign_judged_candidates(expected, [], generated, [False])

        assert (missing.matched_pairs, missing.ignored_matched_pairs) == (rejected.matched_pairs, rejected.ignored_matched_pairs) == ([], [])
        assert missing.trace.candidates[0].decision is JudgeDecision.MISSING
        assert missing.trace.candidates[0].outcome is CandidateOutcome.MISSING_VERDICT
        assert missing.trace.generated == [GeneratedCommentMatch(outcome=GeneratedOutcome.MISSING_VERDICT)]
        assert missing.trace.missing_verdict_count == 1
        assert rejected.trace.generated == [GeneratedCommentMatch(outcome=GeneratedOutcome.REJECTED)]
        assert rejected.trace.missing_verdict_count == 0

    def test_unmatched_comment_without_same_file_candidate(self):
        expected = [ReviewComment(file="a.al", line_start=1, body="issue")]
        generated = [ReviewComment(file="a.al", line_start=1, body="issue"), ReviewComment(file="b.al", line_start=1, body="elsewhere")]

        judged = assign_judged_candidates(expected, [], generated, [True])

        assert [c.generated_index for c in judged.trace.candidates] == [0]
        assert judged.trace.generated[1] == GeneratedCommentMatch(outcome=GeneratedOutcome.NO_CANDIDATE)

    def test_duplicate_findings_compete_for_one_gold_comment(self):
        expected = [ReviewComment(file="a.al", line_start=10, body="issue")]
        generated = [ReviewComment(file="a.al", line_start=30, body="issue again"), ReviewComment(file="a.al", line_start=11, body="issue")]

        judged = assign_judged_candidates(expected, [], generated, [True, True])

        assert judged.matched_pairs == [(expected[0], generated[1])]
        assert [c.outcome for c in judged.trace.candidates] == [CandidateOutcome.CONFIRMED_UNASSIGNED, CandidateOutcome.ASSIGNED]
        assert judged.trace.generated == [
            GeneratedCommentMatch(outcome=GeneratedOutcome.CONFIRMED_UNASSIGNED),
            GeneratedCommentMatch(outcome=GeneratedOutcome.MATCHED_EXPECTED, gold_index=0),
        ]

    @pytest.mark.parametrize("earlier", [False, None])
    @pytest.mark.parametrize("repeated", ["expected", "generated"])
    def test_repeated_comment_object_keeps_trace_consistent_with_scores(self, earlier, repeated):
        gold = ReviewComment(file="a.al", line_start=1, body="issue")
        generated = ReviewComment(file="a.al", line_start=1, body="finding")
        expected, review = ([gold, gold], [generated]) if repeated == "expected" else ([gold], [generated, generated])

        judged = assign_judged_candidates(expected, [], review, [earlier, True])

        assert judged.matched_pairs == [(gold, generated)]
        assert [c.outcome for c in judged.trace.candidates] == [CandidateOutcome.REJECTED if earlier is False else CandidateOutcome.MISSING_VERDICT, CandidateOutcome.ASSIGNED]
        matched = [m for m in judged.trace.generated if m.outcome is GeneratedOutcome.MATCHED_EXPECTED]
        assert len(matched) == len(judged.matched_pairs)
        assert matched[0].gold_index == (1 if repeated == "expected" else 0)

    def test_repeated_comment_object_confirmed_twice_is_assigned_once(self):
        gold = ReviewComment(file="a.al", line_start=1, body="issue")
        generated = ReviewComment(file="a.al", line_start=1, body="finding")

        judged = assign_judged_candidates([gold, gold], [], [generated], [True, True])

        assert [c.outcome for c in judged.trace.candidates] == [CandidateOutcome.ASSIGNED, CandidateOutcome.CONFIRMED_UNASSIGNED]
        assert judged.trace.generated == [GeneratedCommentMatch(outcome=GeneratedOutcome.MATCHED_EXPECTED, gold_index=0)]

    def test_trace_holds_no_comment_text(self):
        expected = [ReviewComment(file="a.al", line_start=1, body="gold-only wording")]
        generated = [ReviewComment(file="a.al", line_start=2, body="agent wording")]

        trace_json = assign_judged_candidates(expected, [], generated, [True]).trace.model_dump_json()

        assert "gold-only wording" not in trace_json
        assert "agent wording" not in trace_json
        assert "a.al" not in trace_json


class TestReplay:
    @staticmethod
    def _evaluate(tmp_path, verdicts: dict[tuple[str, str], bool | None]) -> tuple[CodeReviewResult, Path]:
        expected = [ReviewComment(file="a.al", line_start=1, body="first", severity=Severity.HIGH), ReviewComment(file="a.al", line_start=20, body="second")]
        ignored = [ReviewComment(file="a.al", line_start=1, body="optional")]
        generated = [
            ReviewComment(file="a.al", line_start=2, body="first", severity=Severity.MEDIUM),
            ReviewComment(file="a.al", line_start=20, body="second"),
            ReviewComment(file="a.al", line_start=40, body="optional"),
            ReviewComment(file="b.al", line_start=1, body="elsewhere"),
        ]
        entry = create_codereview_entry(expected_comments=expected, ignored_comments=ignored)
        context = create_evaluation_context(tmp_path, entry=entry, category=EvaluationCategory.CODE_REVIEW)
        context.repo_path.mkdir()
        (context.repo_path / "review.json").write_text(json.dumps([c.model_dump(mode="json") for c in generated]), encoding="utf-8")

        with patch("bcbench.evaluate.codereview_judge.judge_decisions", side_effect=lambda pairs, *_args, **_kwargs: [verdicts.get((e.body, g.body), False) for e, g in pairs]):
            CodeReviewPipeline().evaluate(context, AgentResult())

        result = BaseEvaluationResult.from_json(json.loads(next(context.result_dir.glob("*.jsonl")).read_text(encoding="utf-8")))
        assert isinstance(result, CodeReviewResult)
        return result, context.repo_path

    def test_saved_result_replays_identically_without_judge(self, tmp_path):
        result, repo_path = self._evaluate(tmp_path, {("first", "first"): True, ("second", "second"): None, ("optional", "optional"): True})

        assert result.match_trace is not None
        assert result.match_trace.missing_verdict_count == 1
        assert [m.outcome for m in result.match_trace.generated] == [
            GeneratedOutcome.MATCHED_EXPECTED,
            GeneratedOutcome.MISSING_VERDICT,
            GeneratedOutcome.MATCHED_IGNORED,
            GeneratedOutcome.NO_CANDIDATE,
        ]
        assert (result.matched_comment_count, result.ignored_matched_comment_count, result.missed_comment_count, result.incorrect_comment_count) == (1, 1, 1, 2)
        with patch("bcbench.evaluate.codereview_judge.invoke_copilot", side_effect=AssertionError("replay must not call the judge")):
            assert result.replay() == result
        # The trace is recorded only in the saved result, never in the reviewer's workspace.
        assert [p.name for p in repo_path.iterdir()] == ["review.json"]

    def test_replay_rejects_trace_that_does_not_fit_comments(self, tmp_path):
        result, _ = self._evaluate(tmp_path, {("first", "first"): True})

        with pytest.raises(ValueError, match="judge verdicts"):
            result.model_copy(update={"generated_comments": result.generated_comments[:1]}).replay()

    def test_legacy_result_without_trace_loads_and_cannot_replay(self, tmp_path):
        result, _ = self._evaluate(tmp_path, {("first", "first"): True})
        legacy_payload = result.model_dump(mode="json")
        del legacy_payload["match_trace"]

        legacy = BaseEvaluationResult.from_json(legacy_payload)

        assert isinstance(legacy, CodeReviewResult)
        assert legacy.match_trace is None
        assert legacy.category_metrics == result.category_metrics
        with pytest.raises(ValueError, match="no match trace"):
            legacy.replay()

    @staticmethod
    def _live(expected: list[ReviewComment], generated: list[ReviewComment], verdicts: list[bool | None]) -> CodeReviewResult:
        judged = assign_judged_candidates(expected, [], generated, verdicts)
        result = create_codereview_result(output=json.dumps([c.model_dump(mode="json") for c in generated]), expected_comments=list(expected))
        scored = CodeReviewResult._scored_fields(expected, generated, judged.matched_pairs, judged.ignored_matched_pairs)
        return result.model_copy(update={"expected_comments": expected, "generated_comments": generated, "match_trace": judged.trace, **scored})

    @pytest.mark.parametrize("shared", ["expected", "generated"])
    def test_repeated_object_replays_like_live_scoring_after_save_and_load(self, shared):
        gold, other_gold = ReviewComment(file="a.al", line_start=1, body="issue"), ReviewComment(file="a.al", line_start=5, body="other issue")
        first, second = ReviewComment(file="a.al", line_start=1, body="finding"), ReviewComment(file="a.al", line_start=2, body="finding again")
        expected, generated = ([gold, gold], [first, second]) if shared == "expected" else ([gold, other_gold], [first, first])
        live = self._live(expected, generated, [True] * 4)

        loaded = BaseEvaluationResult.from_json(json.loads(live.model_dump_json()))

        assert isinstance(loaded, CodeReviewResult)
        assert live.matched_comment_count == 1
        assert loaded.expected_comments[0] is not loaded.expected_comments[1]
        assert loaded.replay() == loaded
        assert loaded.replay().matched_comment_count == 1

    def test_value_equal_distinct_comments_record_no_aliases(self):
        gold = ReviewComment(file="a.al", line_start=1, body="issue")
        generated = [ReviewComment(file="a.al", line_start=1, body="finding"), ReviewComment(file="a.al", line_start=2, body="finding again")]
        live = self._live([gold, gold.model_copy()], generated, [True] * 4)

        loaded = BaseEvaluationResult.from_json(json.loads(live.model_dump_json()))

        assert isinstance(loaded, CodeReviewResult)
        assert live.match_trace is not None
        assert live.match_trace.aliases == []
        assert (live.matched_comment_count, loaded.replay()) == (2, loaded)

    def test_alias_that_does_not_fit_the_comments_is_rejected(self):
        gold = ReviewComment(file="a.al", line_start=1, body="issue")
        live = self._live([gold, gold], [ReviewComment(file="a.al", line_start=1, body="finding")], [True, True])
        edited = live.model_copy(update={"expected_comments": [gold, gold.model_copy(update={"body": "a different issue"})]})

        with pytest.raises(ValueError, match="alias"):
            edited.replay()

    def test_trace_saved_without_aliases_still_loads(self, tmp_path):
        result, _ = self._evaluate(tmp_path, {("first", "first"): True})
        payload = result.model_dump(mode="json")
        del payload["match_trace"]["aliases"]

        loaded = BaseEvaluationResult.from_json(payload)

        assert isinstance(loaded, CodeReviewResult)
        assert result.match_trace is not None
        assert result.match_trace.aliases == []
        assert loaded == result
        assert loaded.replay() == loaded


class TestScoreCounts:
    def test_basic_precision_recall(self):
        scores = _score_counts(matched_count=1, generated_count=2, expected_count=2, ignored_count=0)
        assert (scores.matched, scores.incorrect, scores.missed, scores.ignored) == (1, 1, 1, 0)
        assert scores.precision == 0.5
        assert scores.recall == 0.5

    def test_ignored_shrinks_scored_denominator(self):
        # One of two findings is neutralized as ignored, so the scored generated set is 1; the single
        # match then earns perfect precision instead of 0.5.
        scores = _score_counts(matched_count=1, generated_count=2, expected_count=1, ignored_count=1)
        assert scores.ignored == 1
        assert scores.incorrect == 0
        assert scores.precision == 1.0
        assert scores.recall == 1.0

    def test_all_output_ignored_is_correct_silence(self):
        # A positive task whose only finding is neutralized: scored generated is 0, so precision is a
        # vacuous 1.0 (silence is not punished), recall stays 0, and the expected issue is missed.
        scores = _score_counts(matched_count=0, generated_count=1, expected_count=1, ignored_count=1)
        assert scores.incorrect == 0
        assert scores.missed == 1
        assert scores.precision == 1.0
        assert scores.recall == 0.0

    def test_empty_everything_is_perfect(self):
        scores = _score_counts(matched_count=0, generated_count=0, expected_count=0, ignored_count=0)
        assert (scores.incorrect, scores.missed) == (0, 0)
        assert scores.precision == 1.0
        assert scores.recall == 1.0
