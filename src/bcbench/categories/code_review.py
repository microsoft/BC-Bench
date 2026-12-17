"""code-review: the agent reviews a dataset patch, materialized as local changes, and writes its comments to `review.json`.

No BC container. Generated comments are matched against the entry's expected and ignored comments by the code-review LLM judge.
"""

import logging
from pathlib import Path
from typing import Self, override

from bcbench_core.agent.harness import AgentResult
from bcbench_core.evaluation import Category
from bcbench_core.git import apply_patch, fetch_commit_if_missing
from pydantic import Field, model_validator

from bcbench.categories.definition import CategoryDefinition
from bcbench.dataset.codereview import ArticleId, ReviewComment
from bcbench.dataset.dataset_entry import EntryMetadata, RepoGroundedEntry
from bcbench.evaluate.codereview_judge import judge_expected_and_ignored
from bcbench.evaluate.review_parsing import parse_review_output
from bcbench.operations import setup_repo_prebuild
from bcbench.results.codereview import CodeReviewResult, CodeReviewResultSummary, candidate_comment_pairs
from bcbench.results.leaderboard import CodeReviewLeaderboardAggregate
from bcbench.types import EvaluationCategory, EvaluationContext

logger = logging.getLogger(__name__)

__all__ = ["DEFINITION", "REVIEW_OUTPUT_FILE", "CodeReviewCategory", "CodeReviewEntry", "CodeReviewEntryMetadata"]

REVIEW_OUTPUT_FILE = "review.json"


class CodeReviewEntryMetadata(EntryMetadata):
    """Code-review-specific entry metadata."""

    # BCQuality knowledge articles this entry exercises as `<domain>/<slug>`. Primarily
    # for false-positive-guard entries (expected_comments=[]) that test an article by
    # omission and thus have no per-comment `articles` to carry the association.
    articles: list[ArticleId] = Field(default_factory=list)


class CodeReviewEntry(RepoGroundedEntry):
    """Dataset entry for the code-review category."""

    metadata: CodeReviewEntryMetadata = Field(default_factory=CodeReviewEntryMetadata)

    expected_comments: list[ReviewComment] = Field(default_factory=list)
    # Comments that are acceptable but not required. If the agent raises a matching
    # comment it is neither rewarded (recall) nor penalized (precision) -- it is dropped
    # from scoring. Use for legitimate-but-debatable or out-of-scope findings that should
    # not force recall yet must not count as false positives. Expected comments take
    # precedence, so a generated comment is only ever neutralized after expected matching.
    ignored_comments: list[ReviewComment] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_article_annotations(self) -> Self:
        """Keep per-comment and entry-level article annotations complementary.

        `metadata.articles` carries the article association for findings no expected
        comment covers (e.g. false-positive-guard entries whose `expected_comments` is
        empty). An article already declared on a comment must not be repeated at entry
        level, so the two annotation sources cannot silently drift apart.
        """
        comment_articles = {article for c in self.expected_comments for article in c.articles}
        overlap = comment_articles & set(self.metadata.articles)
        if overlap:
            raise ValueError(
                f"{self.instance_id}: article(s) {sorted(overlap)} declared both per-comment "
                "and in metadata.articles; entry-level metadata.articles is only for articles "
                "no expected comment already carries"
            )
        return self

    @override
    def get_task(self) -> str:
        return self.patch

    @override
    def get_expected_output(self) -> str:
        return "\n".join(str(c) for c in self.expected_comments)

    def declared_articles(self) -> set[ArticleId]:
        """BCQuality articles this entry is annotated against.

        Union of every expected comment's `articles` and the entry-level
        `metadata.articles` (which carries the association for false-positive-guard
        entries whose `expected_comments` is empty).
        """
        articles = {article for c in self.expected_comments for article in c.articles}
        articles.update(self.metadata.articles)
        return articles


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
