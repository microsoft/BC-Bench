"""code-review: the agent reviews a dataset patch, materialized as local changes, and writes its comments to `review.json`.

No BC container. Generated comments are matched against the entry's expected and ignored comments by the code-review LLM judge.
"""

import logging
from pathlib import Path
from typing import override

from bcbench_core.agent.harness import AgentResult
from bcbench_core.evaluation import Category
from bcbench_core.git import apply_patch, fetch_commit_if_missing

from bcbench.categories.definition import CategoryDefinition
from bcbench.dataset.codereview import CodeReviewEntry, ReviewComment
from bcbench.evaluate.codereview_judge import judge_expected_and_ignored
from bcbench.evaluate.review_parsing import parse_review_output
from bcbench.operations import setup_repo_prebuild
from bcbench.results.codereview import CodeReviewResult, CodeReviewResultSummary, candidate_comment_pairs
from bcbench.results.leaderboard import CodeReviewLeaderboardAggregate
from bcbench.types import EvaluationCategory, EvaluationContext

logger = logging.getLogger(__name__)

__all__ = ["DEFINITION", "REVIEW_OUTPUT_FILE", "CodeReviewCategory"]

REVIEW_OUTPUT_FILE = "review.json"


class CodeReviewCategory(Category[EvaluationContext[CodeReviewEntry], CodeReviewResult]):
    @override
    def prepare_workspace(self, context: EvaluationContext[CodeReviewEntry]) -> None:
        entry, repo_path = context.entry, context.repo_path
        # Code-review base commits are pre-squash PR commits, so they might be missing from local dev setups.
        fetch_commit_if_missing(repo_path, entry.base_commit)
        setup_repo_prebuild(entry, repo_path)
        # Dataset patches are new-file diffs: intent-to-add keeps the files they create, ignored ones included, in `git diff HEAD`.
        apply_patch(repo_path, entry.patch, f"{entry.instance_id} review patch", intent_to_add=True)

    @override
    def prepare(self, context: EvaluationContext[CodeReviewEntry]) -> None:
        self.prepare_workspace(context)

    @override
    def grade(self, context: EvaluationContext[CodeReviewEntry], result: AgentResult) -> CodeReviewResult:
        review_output_file: Path = context.repo_path / REVIEW_OUTPUT_FILE

        if not review_output_file.exists():
            logger.error(f"No review generated for {context.entry.instance_id}")
            raise RuntimeError(f"No review generated for {context.entry.instance_id}")
        output: str = review_output_file.read_text(encoding="utf-8")

        generated_comments: list[ReviewComment] | None = parse_review_output(output)

        review: CodeReviewResult
        if generated_comments is None:
            logger.warning(f"Invalid review output for {context.entry.instance_id}")
            review = CodeReviewResult.create_invalid(context, result, output, context.entry.expected_comments)
        else:
            expected_candidates = candidate_comment_pairs(context.entry.expected_comments, generated_comments)
            ignored_candidates = candidate_comment_pairs(context.entry.ignored_comments, generated_comments)
            validated_matches, ignored_matches = judge_expected_and_ignored(
                expected_candidates,
                ignored_candidates,
                work_dir=context.repo_path,
            )
            review = CodeReviewResult.create(
                context,
                result,
                output=output,
                expected_comments=context.entry.expected_comments,
                generated_comments=generated_comments,
                matched_pairs=validated_matches,
                ignored_comments=context.entry.ignored_comments,
                ignored_matched_pairs=ignored_matches,
            )
        logger.info(f"Parsed {len(review.generated_comments)} comments from {REVIEW_OUTPUT_FILE}")
        logger.info(
            f"Code review metrics: matched={review.matched_comment_count}, "
            f"incorrect={review.incorrect_comment_count}, missed={review.missed_comment_count}, "
            f"ignored={review.ignored_matched_comment_count}, "
            f"precision={review.precision:.3f}, recall={review.recall:.3f}, f1={review.f1:.3f}"
        )
        return review


DEFINITION: CategoryDefinition[CodeReviewEntry] = CategoryDefinition(
    category=EvaluationCategory.CODE_REVIEW,
    dataset_file="codereview.jsonl",
    entry_type=CodeReviewEntry,
    result_type=CodeReviewResult,
    summary_type=CodeReviewResultSummary,
    aggregate_type=CodeReviewLeaderboardAggregate,
    evaluators=("precision_score", "recall_score", "f1_score", "valid_review_output"),
    core_score="F1Score",
    judge="code-review",
    requires_container=False,
    pass_bc_credentials=True,
    make=lambda _agent_config: CodeReviewCategory(),
)
