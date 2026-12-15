from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from bcbench.categories.code_review import CodeReviewCategory
from bcbench.commands import evaluate as evaluate_commands
from bcbench.commands import run as run_commands
from bcbench.dataset.codereview import CodeReviewEntry
from bcbench.types import EvaluationCategory, HarnessName


@pytest.mark.parametrize("harness_name", ["CopilotHarness", "ClaudeHarness"])
def test_generic_run_commands_accept_code_review(tmp_path: Path, harness_name: str) -> None:
    entry = object()
    command = run_commands.run_copilot if harness_name == "CopilotHarness" else run_commands.run_claude
    with (
        patch.object(CodeReviewEntry, "load", return_value=[entry]),
        patch.object(CodeReviewCategory, "prepare_workspace"),
        patch.object(run_commands, harness_name) as harness,
    ):
        command("synthetic__style-018", EvaluationCategory.CODE_REVIEW, repo_path=tmp_path, output_dir=tmp_path / "out")

    assert harness.call_args.kwargs["category"] is EvaluationCategory.CODE_REVIEW
    assert harness.return_value.run.call_args.args[0].task is entry


@pytest.mark.parametrize(
    ("command", "agent_name"),
    [
        (evaluate_commands.evaluate_copilot, HarnessName.COPILOT),
        (evaluate_commands.evaluate_claude_code, HarnessName.CLAUDE),
    ],
)
def test_generic_evaluate_commands_evaluate_code_review_through_its_category(tmp_path: Path, command, agent_name: HarnessName) -> None:
    contexts = []
    with (
        patch.object(CodeReviewEntry, "load", return_value=[object()]),
        patch.object(evaluate_commands, "evaluate_task", side_effect=lambda category, context, *_args, **_kwargs: contexts.append((category, context)) or MagicMock()),
        patch("bcbench.agent.copilot.agent.get_copilot_version", return_value="1.2.3"),
        patch("bcbench.agent.claude.agent.get_claude_version", return_value="1.2.3"),
    ):
        command(
            "synthetic__style-018",
            EvaluationCategory.CODE_REVIEW,
            repo_path=tmp_path,
            output_dir=tmp_path / "out",
            run_id=agent_name.name.lower(),
        )

    assert len(contexts) == 1
    category, context = contexts[0]
    assert isinstance(category, CodeReviewCategory)
    assert context.agent.harness is agent_name
    assert context.agent.version == "1.2.3"
    assert context.category is EvaluationCategory.CODE_REVIEW
