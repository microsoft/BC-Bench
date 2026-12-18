import logging
from pathlib import Path
from typing import override

from bcbench_core.agent.harness import AgentResult
from bcbench_core.git import apply_patch, fetch_commit_if_missing

from bcbench.dataset.codereview import CodeReviewEntry, ReviewComment
from bcbench.evaluate.base import EvaluationPipeline
from bcbench.evaluate.codereview_judge import judge_review
from bcbench.evaluate.review_parsing import parse_review_output
from bcbench.operations import setup_repo_prebuild
from bcbench.results.codereview import CodeReviewResult, JudgedReview
from bcbench.types import EvaluationContext

logger = logging.getLogger(__name__)

REVIEW_OUTPUT_FILE = "review.json"

__all__ = ["CodeReviewPipeline"]


class CodeReviewPipeline(EvaluationPipeline[CodeReviewEntry]):
    """Pipeline for code-review evaluation category.

    Code review does not require a BC container. We materialize the dataset patch
    as local git changes so the agent can review the branch diff directly.
    """

    @override
    def setup_workspace(self, entry: CodeReviewEntry, repo_path: Path) -> None:
        """Setup workspace for code review by applying the entry patch as local changes."""
        # Code-review base commits are pre-squash PR commits, so they might be missing from local dev setups.
        fetch_commit_if_missing(repo_path, entry.base_commit)
        setup_repo_prebuild(entry, repo_path)
        # Dataset patches are new-file diffs: intent-to-add keeps the files they create, ignored ones included, in `git diff HEAD`.
        apply_patch(repo_path, entry.patch, f"{entry.instance_id} review patch", intent_to_add=True)

    @override
    def setup(self, context: EvaluationContext[CodeReviewEntry]) -> None:
        self.setup_workspace(context.entry, context.repo_path)

    @override
    def evaluate(self, context: EvaluationContext[CodeReviewEntry], agent_result: AgentResult) -> None:
        review_output_file: Path = context.repo_path / REVIEW_OUTPUT_FILE

        if not review_output_file.exists():
            logger.error(f"No review generated for {context.entry.instance_id}")
            raise RuntimeError(f"No review generated for {context.entry.instance_id}")
        output: str = review_output_file.read_text(encoding="utf-8")

        generated_comments: list[ReviewComment] | None = parse_review_output(output)

        if generated_comments is None:
            logger.warning(f"Invalid review output for {context.entry.instance_id}")
            result = CodeReviewResult.create_invalid(context, agent_result, output, context.entry.expected_comments)
        else:
            judged: JudgedReview = judge_review(
                context.entry.expected_comments,
                context.entry.ignored_comments,
                generated_comments,
                work_dir=context.repo_path,
            )
            if missing_verdicts := judged.judge_verdicts.count(None):
                logger.warning(f"Judge returned no verdict for {missing_verdicts} candidate pair(s) of {context.entry.instance_id}; scored as not matched")
            result = CodeReviewResult.create(
                context,
                agent_result,
                output=output,
                expected_comments=context.entry.expected_comments,
                generated_comments=generated_comments,
                matched_pairs=judged.matched_pairs,
                ignored_comments=context.entry.ignored_comments,
                ignored_matched_pairs=judged.ignored_matched_pairs,
                judge_verdicts=judged.judge_verdicts,
            )
        logger.info(f"Parsed {len(result.generated_comments)} comments from {REVIEW_OUTPUT_FILE}")
        logger.info(
            f"Code review metrics: matched={result.matched_comment_count}, "
            f"incorrect={result.incorrect_comment_count}, missed={result.missed_comment_count}, "
            f"ignored={result.ignored_matched_comment_count}, "
            f"precision={result.precision:.3f}, recall={result.recall:.3f}, f1={result.f1:.3f}"
        )

        self.save_result(context, result)
