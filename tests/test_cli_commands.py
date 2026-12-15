"""Integration tests for CLI commands using Typer's CliRunner."""

import json
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
import typer
import yaml
from bcbench_core.agent.metrics import AgentMetrics
from bcbench_core.ci import AzurePipelines
from typer.testing import CliRunner

from bcbench.cli import app
from bcbench.cli_options import RunId, resolve_agent_runtime, resolve_evaluation_runtime
from bcbench.commands import evaluate as evaluate_commands
from bcbench.commands import run as run_commands
from bcbench.dataset import CodeReviewEntry
from bcbench.dataset.dataset_entry import _BugFixTestGenBase
from bcbench.dataset.review_suites import ReviewSuite
from bcbench.results.codereview import CodeReviewResult
from bcbench.types import AgentConfig, EvaluationCategory
from tests.conftest import (
    create_bugfix_result,
    create_dataset_entry,
    create_dataset_file,
    create_test_entry,
)

runner = CliRunner()


@pytest.fixture(autouse=True)
def disable_github_actions(monkeypatch):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)

    # Reset the config singleton to pick up the environment changes
    import bcbench.config

    bcbench.config._config = None


@pytest.fixture
def sample_dataset_file_for_cli(tmp_path):
    entries = [
        create_dataset_entry(
            instance_id="microsoftInternal__NAV-1",
            base_commit="a" * 40,
            project_paths=["App/W1/TestApp/app", "App/W1/TestApp/test"],
            fail_to_pass=[create_test_entry(codeunit_id=12345, function_names={"TestFunction1"})],
        ),
        create_dataset_entry(
            instance_id="microsoftInternal__NAV-2",
            base_commit="b" * 40,
            environment_setup_version="27.0",
            project_paths=["App/W1/AnotherApp/app", "App/W1/AnotherApp/test"],
            fail_to_pass=[create_test_entry(codeunit_id=67890, function_names={"TestFunction2"})],
        ),
        create_dataset_entry(
            instance_id="microsoftInternal__NAV-3",
            base_commit="c" * 40,
            project_paths=["App/W1/ThirdApp/app", "App/W1/ThirdApp/test"],
            fail_to_pass=[create_test_entry(codeunit_id=22222, function_names={"TestFunction3"})],
            pass_to_pass=[create_test_entry(codeunit_id=11111, function_names={"PassingTest"})],
        ),
    ]
    return create_dataset_file(tmp_path, entries)


@pytest.fixture
def sample_results_directory(tmp_path, sample_dataset_file_for_cli):
    run_id = "test_run_123"
    results_dir = tmp_path / run_id
    results_dir.mkdir(parents=True)

    result1 = create_bugfix_result(
        instance_id="microsoftInternal__NAV-1",
        project="W1/TestApp",
        resolved=True,
        metrics=AgentMetrics(execution_time=120.0, prompt_tokens=5000, completion_tokens=1000),
    )
    result1.save(results_dir, f"{result1.instance_id}.jsonl")

    result2 = create_bugfix_result(
        instance_id="microsoftInternal__NAV-2",
        project="W1/AnotherApp",
        resolved=False,
        error_message="Test failed",
        metrics=AgentMetrics(execution_time=80.0, prompt_tokens=3000, completion_tokens=500),
    )
    result2.save(results_dir, f"{result2.instance_id}.jsonl")

    result3 = create_bugfix_result(
        instance_id="microsoftInternal__NAV-3",
        project="W1/ThirdApp",
        resolved=True,
        metrics=AgentMetrics(execution_time=95.0, prompt_tokens=4200, completion_tokens=800),
    )
    result3.save(results_dir, f"{result3.instance_id}.jsonl")

    return tmp_path, run_id, sample_dataset_file_for_cli


@pytest.fixture
def agent_command_category(tmp_path):
    entry = create_dataset_entry()

    class EntryClass:
        @staticmethod
        def load(_dataset_path, entry_id: str):
            assert entry_id == entry.instance_id
            return [entry]

    class Pipeline:
        def setup_workspace(self, _entry, _repo_path):
            pass

        def execute(self, context, harness):
            harness.run(context.agent_request())

    return entry, SimpleNamespace(
        dataset_path=lambda: tmp_path / "dataset.jsonl",
        entry_class=EntryClass,
        definition=None,
        pipeline=lambda _agent_config: Pipeline(),
        requires_container=False,
    )


@pytest.mark.parametrize(
    ("commands", "command_name", "harness_name", "extra_args"),
    [
        (run_commands, "run_copilot", "CopilotHarness", {}),
        (run_commands, "run_claude", "ClaudeHarness", {}),
        (evaluate_commands, "evaluate_copilot", "CopilotHarness", {"run_id": "test-run"}),
        (evaluate_commands, "evaluate_claude_code", "ClaudeHarness", {"run_id": "test-run"}),
    ],
)
def test_agent_commands_preserve_requested_mcp_flags(tmp_path, agent_command_category, commands, command_name, harness_name, extra_args):
    entry, category = agent_command_category

    with (
        patch.object(commands, harness_name) as harness,
    ):
        getattr(commands, command_name)(
            entry_id=entry.instance_id,
            category=category,
            repo_path=tmp_path / "repo",
            output_dir=tmp_path / "results",
            container_name="bcbench",
            company="CRONUS",
            mcp_url="https://bc.example/mcp",
            al_mcp=True,
            bc_mcp=True,
            **extra_args,
        )

    runtime = harness.call_args.kwargs["runtime"]
    assert runtime.al_mcp is True
    assert runtime.bc_mcp is True
    assert runtime.container.name == "bcbench"


@pytest.mark.parametrize(
    ("commands", "command_name", "harness_name", "extra_args"),
    [
        (run_commands, "run_copilot", "CopilotHarness", {}),
        (run_commands, "run_claude", "ClaudeHarness", {}),
        (evaluate_commands, "evaluate_copilot", "CopilotHarness", {"run_id": "test-run"}),
        (evaluate_commands, "evaluate_claude_code", "ClaudeHarness", {"run_id": "test-run"}),
    ],
)
def test_agent_commands_pass_the_given_agent_config(tmp_path, agent_command_category, commands, command_name, harness_name, extra_args):
    entry, category = agent_command_category
    config_path = tmp_path / "agent-config.yaml"
    config_path.write_text("instructions:\n  enabled: true\n", encoding="utf-8")

    with (
        patch.object(commands, harness_name) as harness,
    ):
        getattr(commands, command_name)(
            entry_id=entry.instance_id,
            category=category,
            repo_path=tmp_path / "repo",
            output_dir=tmp_path / "results",
            config_path=config_path,
            **extra_args,
        )

    assert harness.call_args.kwargs["agent_config"] == AgentConfig.model_validate({"instructions": {"enabled": True}})


def _runtime_options(**overrides):
    options: dict[str, Any] = {
        "container_name": "",
        "username": "",
        "container_password": "",
        "server_url": "",
        "server_instance": "",
        "mcp_url": None,
        "company": "",
        "al_mcp": False,
        "al_lsp": False,
        "bc_mcp": False,
    }
    return options | overrides


def _resolve_runtime(**overrides):
    return resolve_agent_runtime(**_runtime_options(**overrides))


@pytest.mark.parametrize("feature", ["al_mcp", "al_lsp", "bc_mcp"])
def test_agent_features_require_container(feature):
    with pytest.raises(typer.BadParameter, match="container is required"):
        _resolve_runtime(**{feature: True})


def test_container_options_without_name_are_rejected():
    with pytest.raises(typer.BadParameter, match="require --container-name"):
        _resolve_runtime(username="admin")


def test_bc_mcp_requires_mcp_url():
    with pytest.raises(typer.BadParameter, match="MCP URL is required") as error:
        _resolve_runtime(container_name="bcbench", company="CRONUS", bc_mcp=True)

    assert error.value.param_hint == "--mcp-url"


def test_required_evaluation_container_is_resolved_at_boundary():
    with pytest.raises(typer.BadParameter, match="bug-fix category requires a container"):
        resolve_evaluation_runtime(category=EvaluationCategory.BUG_FIX, **_runtime_options())


def test_every_container_requires_company():
    with pytest.raises(typer.BadParameter, match="Company must not be empty") as error:
        _resolve_runtime(container_name="bcbench", bc_mcp=True)

    assert error.value.param_hint == "--company"


def test_al_lsp_accepts_resolved_container():
    runtime = _resolve_runtime(container_name=" bcbench ", company=" CRONUS ", al_lsp=True)

    assert runtime.al_lsp is True
    assert runtime.container.name == "bcbench"
    assert runtime.container.company == "CRONUS"


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({"BUILD_BUILDID": "4242"}, "4242"),
        ({"GITHUB_RUN_ID": "1717", "BUILD_BUILDID": "4242"}, "1717"),
    ],
)
def test_run_id_reads_the_ci_run_identifier(monkeypatch, env: dict[str, str], expected: str):
    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    monkeypatch.delenv("BUILD_BUILDID", raising=False)
    command = typer.Typer()

    @command.command()
    def show(run_id: RunId) -> None:
        typer.echo(run_id)

    result = runner.invoke(command, env=env)

    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == expected


@pytest.mark.integration
def test_result_summarize_creates_all_outputs(sample_results_directory, problem_statement_dir):
    base_path, run_id, dataset_path = sample_results_directory
    results_dir = base_path / run_id
    for result_path in results_dir.glob("*.jsonl"):
        payload = json.loads(result_path.read_text())
        payload["agent_version"] = "1.2.3"
        result_path.write_text(json.dumps(payload), encoding="utf-8")

    with (
        patch.object(_BugFixTestGenBase, "problem_statement_dir", property(lambda self: problem_statement_dir)),
        patch.object(EvaluationCategory, "dataset_path", return_value=dataset_path),
        patch("bcbench.agent.copilot.agent.get_copilot_version", side_effect=AssertionError("Must use artifact version")),
        patch("bcbench.agent.claude.agent.get_claude_version", side_effect=AssertionError("Must use artifact version")),
    ):
        result = runner.invoke(
            app,
            [
                "result",
                "summarize",
                "--category",
                "bug-fix",
                "--run-id",
                run_id,
                "--result-dir",
                str(base_path),
            ],
        )

    assert result.exit_code == 0, f"Command failed:\nstdout: {result.stdout}\nstderr: {result.stderr}\nexception: {result.exception}"
    assert (results_dir / "bceval_results.jsonl").exists()
    assert (results_dir / "evaluation_summary.json").exists()

    summary = json.loads((results_dir / "evaluation_summary.json").read_text())
    assert summary["total"] == 3
    assert summary["resolved"] == 2
    assert summary["failed"] == 1
    assert summary["build"] == 3
    assert summary["agent_version"] == "1.2.3"
    exported = (results_dir / "bceval_results.jsonl").read_text().splitlines()
    assert all(json.loads(line)["metadata"]["agent_version"] == "1.2.3" for line in exported)


@pytest.mark.integration
def test_result_summarize_verifies_summary_calculations(sample_results_directory, problem_statement_dir):
    base_path, run_id, dataset_path = sample_results_directory
    results_dir = base_path / run_id

    with (
        patch.object(_BugFixTestGenBase, "problem_statement_dir", property(lambda self: problem_statement_dir)),
        patch.object(EvaluationCategory, "dataset_path", return_value=dataset_path),
    ):
        result = runner.invoke(
            app,
            [
                "result",
                "summarize",
                "--category",
                "bug-fix",
                "--run-id",
                run_id,
                "--result-dir",
                str(base_path),
            ],
        )

    assert result.exit_code == 0

    summary = json.loads((results_dir / "evaluation_summary.json").read_text())

    # Verify averages (120 + 80 + 95) / 3 = 98.33...
    assert "average_duration" in summary
    assert summary["average_duration"] > 98.0
    assert summary["average_duration"] < 99.0

    # Verify token averages
    assert "average_prompt_tokens" in summary
    assert "average_completion_tokens" in summary


@pytest.mark.integration
def test_result_summarize_missing_directory_fails_gracefully(tmp_path):
    result = runner.invoke(
        app,
        [
            "result",
            "summarize",
            "--category",
            "bug-fix",
            "--run-id",
            "nonexistent_run",
            "--result-dir",
            str(tmp_path),
        ],
    )

    # Command should exit with error code 1 when directory doesn't exist
    assert result.exit_code == 1


@pytest.mark.integration
def test_result_summarize_no_matching_files_fails_gracefully(tmp_path):
    run_id = "empty_run"
    results_dir = tmp_path / run_id
    results_dir.mkdir(parents=True)

    # Create a file that doesn't match the expected pattern
    (results_dir / "random_file.txt").write_text("not a result")

    result = runner.invoke(
        app,
        [
            "result",
            "summarize",
            "--category",
            "bug-fix",
            "--run-id",
            run_id,
            "--result-dir",
            str(tmp_path),
        ],
    )

    assert result.exit_code == 1


@pytest.mark.integration
def test_result_summarize_with_custom_pattern(sample_results_directory, problem_statement_dir):
    base_path, run_id, dataset_path = sample_results_directory

    with (
        patch.object(_BugFixTestGenBase, "problem_statement_dir", property(lambda self: problem_statement_dir)),
        patch.object(EvaluationCategory, "dataset_path", return_value=dataset_path),
    ):
        result = runner.invoke(
            app,
            [
                "result",
                "summarize",
                "--category",
                "bug-fix",
                "--run-id",
                run_id,
                "--result-dir",
                str(base_path),
                "--result-pattern",
                "*.jsonl",
            ],
        )

    assert result.exit_code == 0


@pytest.mark.integration
def test_dataset_list_displays_all_entries(sample_dataset_file_for_cli):
    with patch.object(EvaluationCategory, "dataset_path", return_value=sample_dataset_file_for_cli):
        result = runner.invoke(
            app,
            [
                "dataset",
                "list",
            ],
        )

    assert result.exit_code == 0
    assert "microsoftInternal__NAV-1" in result.stdout
    assert "microsoftInternal__NAV-2" in result.stdout
    assert "microsoftInternal__NAV-3" in result.stdout
    assert "Found 3 entry(ies)" in result.stdout


@pytest.mark.integration
def test_dataset_bc_version_returns_entry_version(sample_dataset_file_for_cli):
    with patch.object(EvaluationCategory, "dataset_path", return_value=sample_dataset_file_for_cli):
        result = runner.invoke(
            app,
            [
                "dataset",
                "version",
                "microsoftInternal__NAV-2",
                "--category",
                "bug-fix",
            ],
        )

    assert result.exit_code == 0, f"Command failed: {result.stdout}\n{result.exception}"
    assert "27.0" in result.stdout
    assert "26.5" not in result.stdout


@pytest.mark.integration
def test_dataset_list_missing_file_fails_gracefully(tmp_path):
    nonexistent_path = tmp_path / "nonexistent.jsonl"

    with patch.object(EvaluationCategory, "dataset_path", return_value=nonexistent_path):
        result = runner.invoke(
            app,
            [
                "dataset",
                "list",
            ],
        )

    assert result.exit_code != 0


@pytest.mark.integration
def test_dataset_list_empty_file_shows_zero_entries(tmp_path):
    empty_dataset = tmp_path / "empty.jsonl"
    empty_dataset.write_text("")

    with patch.object(EvaluationCategory, "dataset_path", return_value=empty_dataset):
        result = runner.invoke(
            app,
            [
                "dataset",
                "list",
            ],
        )

    assert result.exit_code == 0
    assert "Found 0 entry(ies)" in result.stdout


@pytest.mark.integration
def test_dataset_list_single_entry(tmp_path):
    entry = create_dataset_entry(instance_id="microsoftInternal__NAV-100")
    dataset_path = create_dataset_file(tmp_path, [entry])

    with patch.object(EvaluationCategory, "dataset_path", return_value=dataset_path):
        result = runner.invoke(
            app,
            [
                "dataset",
                "list",
            ],
        )

    assert result.exit_code == 0
    assert "microsoftInternal__NAV-100" in result.stdout
    assert "Found 1 entry(ies)" in result.stdout


@pytest.mark.integration
def test_dataset_list_verifies_entry_format(sample_dataset_file_for_cli):
    with patch.object(EvaluationCategory, "dataset_path", return_value=sample_dataset_file_for_cli):
        result = runner.invoke(
            app,
            [
                "dataset",
                "list",
            ],
        )

    assert result.exit_code == 0
    # Should contain instance_id of first entry
    assert "microsoftInternal__NAV-1" in result.stdout


@pytest.fixture
def sample_leaderboard_and_summary(tmp_path):
    leaderboard_dir = tmp_path / "_data"
    leaderboard_dir.mkdir()
    bugfix_leaderboard_path = leaderboard_dir / "bug-fix.json"
    testgen_leaderboard_path = leaderboard_dir / "test-generation.json"
    summary_path = tmp_path / "summary.json"

    # Create bug-fix leaderboard with 2 runs from different agents
    # Generate instance_results for pass^k calculation
    copilot_instance_results = {f"test__inst_{i}": (i < 6) for i in range(10)}  # 6 resolved
    mini_instance_results = {f"test__inst_{i}": (i < 7) for i in range(10)}  # 7 resolved

    bugfix_data = {
        "runs": [
            {
                "total": 10,
                "resolved": 6,
                "failed": 4,
                "build": 9,
                "percentage": 60.0,
                "instance_results": copilot_instance_results,
                "date": "2025-01-10",
                "model": "gpt-4o",
                "category": "bug-fix",
                "agent_name": "copilot",
                "average_duration": 120.5,
                "average_prompt_tokens": 5000.0,
                "average_completion_tokens": 1500.0,
                "average_llm_duration": 80.0,
                "github_run_id": "run_001",
                "experiment": {
                    "mcp_servers": ["server1", "server2"],
                    "custom_instructions": True,
                    "custom_agent": None,
                },
                "benchmark_version": "0.1.0",
            },
            {
                "total": 10,
                "resolved": 7,
                "failed": 3,
                "build": 10,
                "percentage": 70.0,
                "instance_results": mini_instance_results,
                "date": "2025-01-12",
                "model": "gpt-4o",
                "category": "bug-fix",
                "agent_name": "mini",
                "average_duration": 95.0,
                "average_prompt_tokens": 3500.0,
                "average_completion_tokens": 1000.0,
                "average_llm_duration": 65.0,
                "github_run_id": "run_003",
                "experiment": {
                    "mcp_servers": None,
                    "custom_instructions": False,
                    "custom_agent": None,
                },
                "benchmark_version": "0.1.0",
            },
        ],
        "aggregate": [
            {
                "model": "gpt-4o",
                "agent_name": "copilot",
                "category": "bug-fix",
                "experiment": {
                    "mcp_servers": ["server1", "server2"],
                    "custom_instructions": True,
                    "custom_agent": None,
                },
                "total": 10,
                "num_runs": 1,
                "average_duration": 120.5,
                "average": 0.6,
                "ci_low": None,
                "ci_high": None,
                "pass_hat_5": None,
                "benchmark_version": "0.1.0",
            },
            {
                "model": "gpt-4o",
                "agent_name": "mini",
                "category": "bug-fix",
                "experiment": None,
                "total": 10,
                "num_runs": 1,
                "average_duration": 95.0,
                "average": 0.7,
                "ci_low": None,
                "ci_high": None,
                "pass_hat_5": None,
                "benchmark_version": "0.1.0",
            },
        ],
    }

    # Create test-generation leaderboard with 1 entry
    testgen_instance_results = {f"test__inst_{i}": (i < 5) for i in range(10)}  # 5 resolved

    testgen_data = {
        "runs": [
            {
                "total": 10,
                "resolved": 5,
                "failed": 5,
                "build": 8,
                "percentage": 50.0,
                "instance_results": testgen_instance_results,
                "date": "2025-01-11",
                "model": "gpt-4-turbo",
                "category": "test-generation",
                "agent_name": "copilot",
                "average_duration": 110.0,
                "average_prompt_tokens": 4500.0,
                "average_completion_tokens": 1200.0,
                "average_llm_duration": 75.0,
                "github_run_id": "run_002",
                "experiment": {
                    "mcp_servers": None,
                    "custom_instructions": False,
                    "custom_agent": None,
                },
                "benchmark_version": "0.1.0",
            },
        ],
        "aggregate": [
            {
                "model": "gpt-4-turbo",
                "agent_name": "copilot",
                "category": "test-generation",
                "experiment": None,
                "total": 10,
                "num_runs": 1,
                "average_duration": 110.0,
                "average": 0.5,
                "ci_low": None,
                "ci_high": None,
                "pass_hat_5": None,
                "benchmark_version": "0.1.0",
            },
        ],
    }

    with bugfix_leaderboard_path.open("w") as f:
        json.dump(bugfix_data, f, indent=2)

    with testgen_leaderboard_path.open("w") as f:
        json.dump(testgen_data, f, indent=2)

    # Create a new summary to update (updated copilot + gpt-4o + server1, server2)
    new_summary_instance_results = {f"test__inst_{i}": (i < 8) for i in range(10)}  # 8 resolved

    new_summary = {
        "total": 10,
        "resolved": 8,
        "failed": 2,
        "build": 10,
        "percentage": 80.0,
        "instance_results": new_summary_instance_results,
        "date": "2025-01-15",
        "model": "gpt-4o",
        "category": "bug-fix",
        "agent_name": "copilot",
        "average_duration": 130.0,
        "average_prompt_tokens": 5200.0,
        "average_completion_tokens": 1600.0,
        "average_llm_duration": 90.0,
        "github_run_id": "run_004",
        "experiment": {
            "mcp_servers": ["server1", "server2"],
            "custom_instructions": True,
            "custom_agent": None,
        },
        "benchmark_version": "0.1.0",
    }

    with summary_path.open("w") as f:
        json.dump(new_summary, f, indent=2)

    return leaderboard_dir, summary_path


@pytest.mark.integration
def test_result_update_replaces_existing_entry(sample_leaderboard_and_summary):
    leaderboard_dir, summary_path = sample_leaderboard_and_summary
    bugfix_leaderboard_path = leaderboard_dir / "bug-fix.json"

    result = runner.invoke(
        app,
        [
            "result",
            "update",
            str(summary_path),
            "--leaderboard-dir",
            str(leaderboard_dir),
            "--n",
            "1",
        ],
    )

    assert result.exit_code == 0, f"Command failed:\nstdout: {result.stdout}\nstderr: {result.stderr}\nexception: {result.exception}"

    # Verify bug-fix leaderboard still has 2 aggregates (not 3)
    with bugfix_leaderboard_path.open() as f:
        updated_leaderboard = json.load(f)

    assert len(updated_leaderboard["aggregate"]) == 2, "Should still have 2 aggregates (replaced, not added)"

    # Find the updated entry and verify it matches
    updated_agg = None
    for agg in updated_leaderboard["aggregate"]:
        exp = agg.get("experiment") or {}
        if agg["agent_name"] == "copilot" and agg["model"] == "gpt-4o" and exp.get("mcp_servers") == ["server1", "server2"] and exp.get("custom_instructions") is True:
            updated_agg = agg
            break

    assert updated_agg is not None, "Should find the updated copilot + gpt-4o + server1, server2 aggregate"
    # Find the corresponding run
    latest_run = next(r for r in updated_leaderboard["runs"] if r["github_run_id"] == "run_004")
    assert latest_run["resolved"] == 8, "Should have updated resolved count"
    assert latest_run["build"] == 10, "Should have updated build count"
    assert latest_run["average_prompt_tokens"] == 5200.0, "Should have updated average_prompt_tokens"


@pytest.mark.integration
def test_result_update_adds_new_entry(sample_leaderboard_and_summary):
    leaderboard_dir, _ = sample_leaderboard_and_summary
    summary_path = leaderboard_dir.parent / "new_agent_summary.json"

    # Create a new summary for a different agent
    new_agent_instance_results = {f"test__inst_{i}": (i < 9) for i in range(10)}  # 9 resolved

    new_summary = {
        "total": 10,
        "resolved": 9,
        "failed": 1,
        "build": 10,
        "percentage": 90.0,
        "instance_results": new_agent_instance_results,
        "date": "2025-01-16",
        "model": "gpt-4o",
        "category": "test-generation",
        "agent_name": "new-agent",
        "average_duration": 100.0,
        "average_prompt_tokens": 4800.0,
        "average_completion_tokens": 1400.0,
        "average_llm_duration": 70.0,
        "github_run_id": "run_005",
        "experiment": {
            "mcp_servers": None,
            "custom_instructions": False,
            "custom_agent": None,
        },
        "benchmark_version": "0.1.0",
    }

    with summary_path.open("w") as f:
        json.dump(new_summary, f, indent=2)

    result = runner.invoke(
        app,
        [
            "result",
            "update",
            str(summary_path),
            "--leaderboard-dir",
            str(leaderboard_dir),
            "--n",
            "1",
        ],
    )

    assert result.exit_code == 0

    # Verify leaderboard now has 2 aggregates in test-generation
    with (leaderboard_dir / "test-generation.json").open() as f:
        updated_leaderboard = json.load(f)

    assert len(updated_leaderboard["aggregate"]) == 2, "Should now have 2 aggregates (added new in test-generation)"

    # Find the new entry
    new_agg = None
    for agg in updated_leaderboard["aggregate"]:
        if agg["agent_name"] == "new-agent" and agg["model"] == "gpt-4o":
            new_agg = agg
            break

    assert new_agg is not None, "Should find the new aggregate for new-agent"
    new_run = next(r for r in updated_leaderboard["runs"] if r["agent_name"] == "new-agent")
    assert new_run["resolved"] == 9, "Should have correct resolved count"


@pytest.mark.integration
def test_result_update_distinguishes_by_mcp_servers(sample_leaderboard_and_summary):
    leaderboard_dir, _ = sample_leaderboard_and_summary
    summary_path = leaderboard_dir.parent / "copilot_different_mcp_summary.json"

    # Create a new summary for copilot + gpt-4o but WITHOUT mcp_servers (different from existing)
    diff_mcp_instance_results = {f"test__inst_{i}": (i < 7) for i in range(10)}  # 7 resolved

    new_summary = {
        "total": 10,
        "resolved": 7,
        "failed": 3,
        "build": 9,
        "percentage": 70.0,
        "instance_results": diff_mcp_instance_results,
        "date": "2025-01-17",
        "model": "gpt-4o",
        "category": "bug-fix",
        "agent_name": "copilot",
        "average_duration": 115.0,
        "average_prompt_tokens": 4900.0,
        "average_completion_tokens": 1350.0,
        "average_llm_duration": 78.0,
        "github_run_id": "run_006",
        "experiment": {
            "mcp_servers": None,  # Different from existing ["server1", "server2"]
            "custom_instructions": False,  # Different from existing True
            "custom_agent": None,
        },
        "benchmark_version": "0.1.0",
    }

    with summary_path.open("w") as f:
        json.dump(new_summary, f, indent=2)

    result = runner.invoke(
        app,
        [
            "result",
            "update",
            str(summary_path),
            "--leaderboard-dir",
            str(leaderboard_dir),
            "--n",
            "1",
        ],
    )

    assert result.exit_code == 0

    # Verify bug-fix leaderboard now has 3 aggregates (not replaced because mcp_servers differ)
    bugfix_leaderboard_path = leaderboard_dir / "bug-fix.json"
    with bugfix_leaderboard_path.open() as f:
        updated_leaderboard = json.load(f)

    assert len(updated_leaderboard["aggregate"]) == 3, "Should have 3 aggregates in bug-fix (added new because mcp_servers differ)"

    # Verify both copilot + gpt-4o aggregates exist
    copilot_gpt4o_aggs = [a for a in updated_leaderboard["aggregate"] if a["agent_name"] == "copilot" and a["model"] == "gpt-4o"]

    assert len(copilot_gpt4o_aggs) == 2, "Should have 2 different copilot + gpt-4o aggregates"

    # Find each by experiment.mcp_servers
    with_servers = next((a for a in copilot_gpt4o_aggs if (a.get("experiment") or {}).get("mcp_servers") == ["server1", "server2"]), None)
    without_servers = next((a for a in copilot_gpt4o_aggs if (a.get("experiment") or {}).get("mcp_servers") is None), None)

    assert with_servers is not None
    assert without_servers is not None
    assert with_servers["average"] == 0.6, "Original aggregate should be unchanged"
    assert without_servers["average"] == 0.7, "New aggregate should have new values"


@pytest.mark.integration
def test_result_update_ensures_newline_at_end_of_file(sample_leaderboard_and_summary):
    leaderboard_dir, summary_path = sample_leaderboard_and_summary

    result = runner.invoke(
        app,
        [
            "result",
            "update",
            str(summary_path),
            "--leaderboard-dir",
            str(leaderboard_dir),
        ],
    )

    assert result.exit_code == 0

    # Verify file ends with newline
    with (leaderboard_dir / "bug-fix.json").open("rb") as f:
        content = f.read()
        assert content.endswith(b"\n"), "Leaderboard file should end with a newline character"


@pytest.mark.integration
def test_result_update_does_not_add_multiple_newlines_when_run_twice(sample_leaderboard_and_summary):
    leaderboard_dir, summary_path = sample_leaderboard_and_summary

    # Run update command first time
    result = runner.invoke(
        app,
        [
            "result",
            "update",
            str(summary_path),
            "--leaderboard-dir",
            str(leaderboard_dir),
        ],
    )
    assert result.exit_code == 0

    # Read file after first update
    with (leaderboard_dir / "bug-fix.json").open("rb") as f:
        content_after_first = f.read()

    # Count trailing newlines after first update
    trailing_newlines_first = len(content_after_first) - len(content_after_first.rstrip(b"\n"))
    assert trailing_newlines_first == 1, "File should have exactly 1 trailing newline after first update"

    # Run update command second time with same summary
    result = runner.invoke(
        app,
        [
            "result",
            "update",
            str(summary_path),
            "--leaderboard-dir",
            str(leaderboard_dir),
        ],
    )
    assert result.exit_code == 0

    # Read file after second update
    with (leaderboard_dir / "bug-fix.json").open("rb") as f:
        content_after_second = f.read()

    # Count trailing newlines after second update
    trailing_newlines_second = len(content_after_second) - len(content_after_second.rstrip(b"\n"))
    assert trailing_newlines_second == 1, "File should still have exactly 1 trailing newline after second update, not 2"


@pytest.mark.integration
def test_result_update_stores_multiple_results_with_default_n(sample_leaderboard_and_summary):
    leaderboard_dir, summary_path = sample_leaderboard_and_summary
    bugfix_leaderboard_path = leaderboard_dir / "bug-fix.json"

    # Default n=5 - should add as new entry (even though combination exists)
    # because n>1 means we keep multiple results
    multi_results_instance = {f"test__inst_{i}": (i < 8) for i in range(10)}  # 8 resolved

    new_summary = {
        "total": 10,
        "resolved": 8,
        "failed": 2,
        "build": 10,
        "percentage": 80.0,
        "instance_results": multi_results_instance,
        "date": "2025-01-15",
        "model": "gpt-4o",
        "category": "bug-fix",
        "agent_name": "copilot",
        "average_duration": 130.0,
        "average_prompt_tokens": 5200.0,
        "average_completion_tokens": 1600.0,
        "average_llm_duration": 90.0,
        "github_run_id": "run_new_1",
        "experiment": {
            "mcp_servers": ["server1", "server2"],
            "custom_instructions": True,
            "custom_agent": None,
        },
        "benchmark_version": "0.1.0",
    }

    with summary_path.open("w") as f:
        json.dump(new_summary, f, indent=2)

    result = runner.invoke(
        app,
        ["result", "update", str(summary_path), "--leaderboard-dir", str(leaderboard_dir)],
    )

    assert result.exit_code == 0

    with bugfix_leaderboard_path.open() as f:
        updated_leaderboard = json.load(f)

    # Should still have 2 aggregates (the new result is added to an existing combination's runs)
    assert len(updated_leaderboard["aggregate"]) == 2

    # Verify we have 2 runs for copilot + gpt-4o + server1,server2 (original + new)
    copilot_runs = [r for r in updated_leaderboard["runs"] if r["agent_name"] == "copilot" and r["model"] == "gpt-4o" and (r.get("experiment") or {}).get("mcp_servers") == ["server1", "server2"]]
    assert len(copilot_runs) == 2  # Original + new run


@pytest.mark.integration
def test_result_update_replaces_oldest_when_exceeding_n(sample_leaderboard_and_summary):
    leaderboard_dir, _ = sample_leaderboard_and_summary
    bugfix_leaderboard_path = leaderboard_dir / "bug-fix.json"

    # First, add 4 more results to have 5 total for copilot + gpt-4o + servers combination (default n=5)
    oldest_instance_results = {f"test__inst_{i}": (i < 7) for i in range(10)}  # 7 resolved

    base_summary = {
        "total": 10,
        "resolved": 7,
        "failed": 3,
        "build": 9,
        "percentage": 70.0,
        "instance_results": oldest_instance_results,
        "model": "gpt-4o",
        "category": "bug-fix",
        "agent_name": "copilot",
        "average_duration": 120.0,
        "average_prompt_tokens": 5000.0,
        "average_completion_tokens": 1500.0,
        "average_llm_duration": 85.0,
        "experiment": {
            "mcp_servers": ["server1", "server2"],
            "custom_instructions": True,
            "custom_agent": None,
        },
        "benchmark_version": "0.1.0",
    }

    summary_path = leaderboard_dir.parent / "test_summary.json"

    # Add results to fill up to n=5 (original is from 2025-01-10)
    for _, (day, run_id) in enumerate([("2025-01-16", "run_second"), ("2025-01-17", "run_third"), ("2025-01-18", "run_fourth"), ("2025-01-19", "run_fifth")]):
        summary = {**base_summary, "date": day, "github_run_id": run_id}
        with summary_path.open("w") as f:
            json.dump(summary, f, indent=2)
        runner.invoke(app, ["result", "update", str(summary_path), "--leaderboard-dir", str(leaderboard_dir)])

    # Now we should have 5 runs for this combination
    with bugfix_leaderboard_path.open() as f:
        leaderboard = json.load(f)

    copilot_runs = [r for r in leaderboard["runs"] if r["agent_name"] == "copilot" and r["model"] == "gpt-4o" and (r.get("experiment") or {}).get("mcp_servers") == ["server1", "server2"]]
    assert len(copilot_runs) == 5

    # Now add a 6th result - should replace oldest (2025-01-10)
    newest_instance_results = {f"test__inst_{i}": (i < 9) for i in range(10)}  # 9 resolved
    summary_new = {
        **base_summary,
        "date": "2025-01-20",
        "github_run_id": "run_sixth",
        "resolved": 9,
        "failed": 1,
        "build": 10,
        "percentage": 90.0,
        "instance_results": newest_instance_results,
    }
    with summary_path.open("w") as f:
        json.dump(summary_new, f, indent=2)

    result = runner.invoke(app, ["result", "update", str(summary_path), "--leaderboard-dir", str(leaderboard_dir)])
    assert result.exit_code == 0

    with bugfix_leaderboard_path.open() as f:
        final_leaderboard = json.load(f)

    # Should still have 5 runs for this combination
    final_copilot_runs = [r for r in final_leaderboard["runs"] if r["agent_name"] == "copilot" and r["model"] == "gpt-4o" and (r.get("experiment") or {}).get("mcp_servers") == ["server1", "server2"]]
    assert len(final_copilot_runs) == 5

    # The oldest (2025-01-10) should be gone, replaced by 2025-01-20
    dates = sorted(r["date"] for r in final_copilot_runs)
    assert dates == ["2025-01-16", "2025-01-17", "2025-01-18", "2025-01-19", "2025-01-20"]

    # Verify the newest entry has the correct resolved count
    newest = next(r for r in final_copilot_runs if r["date"] == "2025-01-20")
    assert newest["resolved"] == 9
    assert newest["github_run_id"] == "run_sixth"


@pytest.mark.integration
def test_result_refresh_recalculates_aggregates(sample_leaderboard_and_summary):
    leaderboard_dir, _ = sample_leaderboard_and_summary
    bugfix_leaderboard_path = leaderboard_dir / "bug-fix.json"

    # Corrupt the aggregates to verify refresh recalculates them
    with bugfix_leaderboard_path.open() as f:
        leaderboard = json.load(f)

    for agg in leaderboard["aggregate"]:
        agg["average"] = 999.0  # Invalid value

    with bugfix_leaderboard_path.open("w") as f:
        json.dump(leaderboard, f, indent=2)

    # Run refresh command
    result = runner.invoke(app, ["result", "refresh", "--leaderboard-dir", str(leaderboard_dir)])
    assert result.exit_code == 0

    # Verify aggregates were recalculated correctly
    with bugfix_leaderboard_path.open() as f:
        refreshed = json.load(f)

    # Should have 2 aggregates (copilot with servers, mini without)
    assert len(refreshed["aggregate"]) == 2

    # All average values should be recalculated (not 999)
    for agg in refreshed["aggregate"]:
        assert agg["average"] != 999.0
        assert agg["average"] > 0


@pytest.mark.integration
def test_result_refresh_handles_empty_leaderboard(tmp_path):
    # Create an empty leaderboard file
    empty_leaderboard = tmp_path / "bug-fix.json"
    empty_leaderboard.write_text("[]")

    result = runner.invoke(app, ["result", "refresh", "--leaderboard-dir", str(tmp_path)])
    assert result.exit_code == 0
    assert "No runs found" in result.output


@pytest.mark.integration
def test_result_refresh_handles_legacy_runs_without_instance_results(tmp_path):
    """Test that refresh handles runs without instance_results."""
    leaderboard_path = tmp_path / "bug-fix.json"

    legacy_data = {
        "runs": [
            {
                "total": 10,
                "date": "2025-01-10",
                "model": "gpt-4o",
                "category": "bug-fix",
                "agent_name": "legacy-agent",
                "average_duration": 100.0,
                "average_prompt_tokens": 4000.0,
                "average_completion_tokens": 1200.0,
                "average_llm_duration": 70.0,
                "github_run_id": "run_legacy",
                "experiment": None,
                "benchmark_version": "0.1.0",
                "resolved": 6,
                "failed": 4,
                "build": 9,
                "percentage": 60.0,
            },
        ],
        "aggregate": [
            {
                "model": "gpt-4o",
                "agent_name": "legacy-agent",
                "category": "bug-fix",
                "experiment": None,
                "total": 10,
                "num_runs": 1,
                "average_duration": 100.0,
                "average": 0.0,  # Incorrectly set to 0
                "ci_low": None,
                "ci_high": None,
                "benchmark_version": "0.1.0",
            },
        ],
    }

    with leaderboard_path.open("w") as f:
        json.dump(legacy_data, f, indent=2)

    result = runner.invoke(app, ["result", "refresh", "--leaderboard-dir", str(tmp_path)])
    assert result.exit_code == 0

    with leaderboard_path.open() as f:
        refreshed = json.load(f)

    # Should fall back to pass rate (resolved/total) from run
    assert refreshed["aggregate"][0]["average"] == 0.6


@pytest.mark.integration
def test_result_refresh_separates_runs_by_benchmark_version(tmp_path):
    """Test that runs with different benchmark versions produce separate aggregates."""
    leaderboard_path = tmp_path / "bug-fix.json"

    # Create runs with same agent/model but different benchmark versions
    data = {
        "runs": [
            {
                "total": 10,
                "resolved": 6,
                "failed": 4,
                "build": 10,
                "percentage": 60.0,
                "instance_results": {f"test__inst_{i}": (i < 6) for i in range(10)},
                "date": "2025-01-10",
                "model": "gpt-4o",
                "category": "bug-fix",
                "agent_name": "copilot",
                "average_duration": 100.0,
                "average_prompt_tokens": 4000.0,
                "average_completion_tokens": 1200.0,
                "average_llm_duration": 70.0,
                "github_run_id": "run_v1",
                "experiment": None,
                "benchmark_version": "0.1.0",
            },
            {
                "total": 10,
                "resolved": 8,
                "failed": 2,
                "build": 10,
                "percentage": 80.0,
                "instance_results": {f"test__inst_{i}": (i < 8) for i in range(10)},
                "date": "2025-01-15",
                "model": "gpt-4o",
                "category": "bug-fix",
                "agent_name": "copilot",
                "average_duration": 95.0,
                "average_prompt_tokens": 4200.0,
                "average_completion_tokens": 1300.0,
                "average_llm_duration": 65.0,
                "github_run_id": "run_v2",
                "experiment": None,
                "benchmark_version": "0.2.0",
            },
        ],
        "aggregate": [],
    }

    with leaderboard_path.open("w") as f:
        json.dump(data, f, indent=2)

    result = runner.invoke(app, ["result", "refresh", "--leaderboard-dir", str(tmp_path)])
    assert result.exit_code == 0

    with leaderboard_path.open() as f:
        refreshed = json.load(f)

    # Should have 2 separate aggregates (one per version)
    assert len(refreshed["aggregate"]) == 2

    versions = {agg["benchmark_version"] for agg in refreshed["aggregate"]}
    assert versions == {"0.1.0", "0.2.0"}

    # Verify correct averages per version
    v1_agg = next(a for a in refreshed["aggregate"] if a["benchmark_version"] == "0.1.0")
    v2_agg = next(a for a in refreshed["aggregate"] if a["benchmark_version"] == "0.2.0")
    assert v1_agg["average"] == 0.6
    assert v2_agg["average"] == 0.8


@pytest.mark.integration
def test_result_update_groups_by_benchmark_version(tmp_path):
    """Test that result update respects benchmark_version in combination key."""
    leaderboard_dir = tmp_path / "leaderboard"
    leaderboard_dir.mkdir()
    leaderboard_path = leaderboard_dir / "bug-fix.json"

    # Initial data with v0.1.0
    initial_data = {
        "runs": [
            {
                "total": 10,
                "resolved": 5,
                "failed": 5,
                "build": 10,
                "percentage": 50.0,
                "instance_results": {f"test__inst_{i}": (i < 5) for i in range(10)},
                "date": "2025-01-10",
                "model": "gpt-4o",
                "category": "bug-fix",
                "agent_name": "copilot",
                "average_duration": 100.0,
                "average_prompt_tokens": 4000.0,
                "average_completion_tokens": 1200.0,
                "average_llm_duration": 70.0,
                "github_run_id": "run_v1",
                "experiment": None,
                "benchmark_version": "0.1.0",
            },
        ],
        "aggregate": [
            {
                "model": "gpt-4o",
                "agent_name": "copilot",
                "category": "bug-fix",
                "experiment": None,
                "total": 10,
                "num_runs": 1,
                "average_duration": 100.0,
                "average": 0.5,
                "ci_low": None,
                "ci_high": None,
                "pass_hat_5": None,
                "benchmark_version": "0.1.0",
            },
        ],
    }

    with leaderboard_path.open("w") as f:
        json.dump(initial_data, f, indent=2)

    # Add a new run with v0.2.0 (same agent/model, different version)
    summary_path = tmp_path / "new_summary.json"
    new_summary = {
        "total": 10,
        "resolved": 7,
        "failed": 3,
        "build": 10,
        "percentage": 70.0,
        "instance_results": {f"test__inst_{i}": (i < 7) for i in range(10)},
        "date": "2025-01-15",
        "model": "gpt-4o",
        "category": "bug-fix",
        "agent_name": "copilot",
        "average_duration": 95.0,
        "average_prompt_tokens": 4200.0,
        "average_completion_tokens": 1300.0,
        "average_llm_duration": 65.0,
        "github_run_id": "run_v2",
        "experiment": None,
        "benchmark_version": "0.2.0",
    }

    with summary_path.open("w") as f:
        json.dump(new_summary, f, indent=2)

    result = runner.invoke(
        app,
        ["result", "update", str(summary_path), "--leaderboard-dir", str(leaderboard_dir), "--n", "5"],
    )
    assert result.exit_code == 0

    with leaderboard_path.open() as f:
        updated = json.load(f)

    # Should have 2 runs and 2 aggregates (not merged)
    assert len(updated["runs"]) == 2
    assert len(updated["aggregate"]) == 2

    # Verify both versions exist separately
    run_versions = {r["benchmark_version"] for r in updated["runs"]}
    agg_versions = {a["benchmark_version"] for a in updated["aggregate"]}
    assert run_versions == {"0.1.0", "0.2.0"}
    assert agg_versions == {"0.1.0", "0.2.0"}


@pytest.fixture
def azure_pipelines(monkeypatch):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("TF_BUILD", "True")


@pytest.mark.usefixtures("azure_pipelines")
def test_cli_sets_up_logging_for_azure_pipelines():
    with patch("bcbench.cli.setup_logging") as setup_logging:
        result = runner.invoke(app, ["category", "list"])

    assert result.exit_code == 0
    assert setup_logging.call_args.kwargs["ci"] == AzurePipelines()


@pytest.mark.usefixtures("azure_pipelines")
def test_dataset_list_writes_azure_pipelines_job_matrix():
    result = runner.invoke(app, ["dataset", "list", "--category", "bug-fix", "--test-run", "--step-output", "entries"])

    assert result.exit_code == 0
    command = "##vso[task.setvariable variable=entries;isOutput=true]"
    matrix = json.loads(next(line for line in result.stdout.splitlines() if line.startswith(command)).removeprefix(command))
    dataset_ids = {entry.instance_id for entry in EvaluationCategory.BUG_FIX.entry_class.load(EvaluationCategory.BUG_FIX.dataset_path())}
    assert len(matrix) == 4
    assert {configuration["EntryId"] for configuration in matrix.values()} <= dataset_ids


@pytest.mark.usefixtures("azure_pipelines")
def test_review_pipeline_choices_select_exact_cases_without_sending_suite_to_agent():
    pipeline = Path(__file__).parents[1] / ".azuredevops" / "copilot-evaluation.yml"
    params = yaml.safe_load(pipeline.read_text(encoding="utf-8"))["parameters"]
    choices = next(p for p in params if p["name"] == "entries")
    assert choices["default"] == "test"
    assert not {"test_run", "review_suite"} & {p["name"] for p in params}
    path = EvaluationCategory.CODE_REVIEW.dataset_path()
    entries = {entry.instance_id: entry for entry in CodeReviewEntry.load(path)}
    suites = json.loads(path.with_name("codereview-suites.json").read_text(encoding="utf-8"))
    articles = {f"{name}:{article}" for name, suite in suites.items() if name.startswith("functional-") for key in suite["instance_ids"] for article in entries[key].declared_articles()}
    assert set(choices["values"]) == {"test", "full", *suites, *articles}

    command = "##vso[task.setvariable variable=entries;isOutput=true]"
    for name in choices["values"]:
        args = ["dataset", "list", "--category", "code-review", "--step-output", "entries"]
        expected = list(entries)
        if name == "test":
            args.append("--test-run")
        elif name != "full":
            args.extend(["--review-suite", name])
            base, _, article = name.partition(":")
            expected = [key for key in suites[base]["instance_ids"] if not article or article in entries[key].declared_articles()]
            if not article:
                assert {bool(entries[key].expected_comments) for key in expected} == {True, False}
        result = runner.invoke(app, args)
        assert result.exit_code == 0, result.output
        matrix = json.loads(next(line for line in result.stdout.splitlines() if line.startswith(command)).removeprefix(command))
        if name == "test":
            assert len(matrix) == 4
            assert {item["EntryId"] for item in matrix.values()} <= entries.keys()
        else:
            assert list(matrix.values()) == [{"EntryId": key} for key in expected]


@pytest.mark.usefixtures("azure_pipelines")
@pytest.mark.parametrize(
    ("name", "extra"),
    [
        ("", []),
        ("unknown", []),
        ("functional-v1:", []),
        ("functional-v1:upgrade/unknown", []),
        ("canary-v1:upgrade/enum-values-additive-at-end", []),
        ("canary-v1", ["--test-run"]),
        ("canary-v1", ["--modified-only"]),
    ],
)
def test_invalid_review_suite_emits_no_matrix(name, extra):
    result = runner.invoke(app, ["dataset", "list", "--category", "code-review", "--step-output", "entries", "--review-suite", name, *extra])
    assert result.exit_code == 2
    assert "##vso[task.setvariable" not in result.stdout


def test_review_suite_requires_code_review():
    result = runner.invoke(app, ["dataset", "list", "--review-suite", "quality-v1"])
    assert result.exit_code == 2
    assert "code-review" in result.output


@pytest.mark.parametrize("ids", [[], ["synthetic__missing-01"], ["synthetic__upgrade-007"] * 2])
def test_invalid_review_manifest_rejected(tmp_path, ids):
    path = tmp_path / "codereview.jsonl"
    path.write_bytes(EvaluationCategory.CODE_REVIEW.dataset_path().read_bytes())
    (tmp_path / "codereview-suites.json").write_text(json.dumps({"canary-v1": {"instance_ids": ids, "content_sha256": "0" * 64}}))
    with patch.object(EvaluationCategory, "dataset_path", return_value=path):
        result = runner.invoke(app, ["dataset", "list", "--category", "code-review", "--review-suite", "canary-v1"])
    assert result.exit_code == 2


@pytest.mark.usefixtures("azure_pipelines")
def test_review_suite_pins_entire_parent_before_article_filter_not_source_order(tmp_path):
    source = EvaluationCategory.CODE_REVIEW.dataset_path()
    name = "functional-v1:upgrade/enum-values-additive-at-end"
    suite = ReviewSuite.resolve(name, source)
    path = tmp_path / source.name
    manifest = "codereview-suites.json"
    (tmp_path / manifest).write_bytes(source.with_name(manifest).read_bytes())
    entries = {entry["instance_id"]: entry for entry in map(json.loads, source.read_text(encoding="utf-8").splitlines())}
    parent = ReviewSuite.resolve("functional-v1", source)
    rows = [json.dumps(entries[key], sort_keys=True) for key in reversed(parent.instance_ids)]
    path.write_text("\n".join(rows), encoding="utf-8")
    assert ReviewSuite.resolve(suite.name, path) == suite
    assert suite.instance_ids == ("synthetic__upgrade-007",)
    assert suite.content_sha256 != parent.content_sha256
    assert suite.task_set_id == sha256(json.dumps(sorted(suite.instance_ids)).encode()).hexdigest()
    assert suite.recall_defined
    assert not suite.article_effect_eligible

    path.write_text("\n".join([*rows, rows[0]]), encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate instance ID"):
        ReviewSuite.resolve(suite.name, path)

    assert parent.instance_ids[-1] not in suite.instance_ids
    rows[0] = json.dumps({**entries[parent.instance_ids[-1]], "patch": "different patch"})
    path.write_text("\n".join(rows), encoding="utf-8")
    with patch.object(EvaluationCategory, "dataset_path", return_value=path):
        result = runner.invoke(app, ["dataset", "list", "--category", "code-review", "--review-suite", name, "--step-output", "entries"])
    assert result.exit_code == 2
    assert "Content changed" in result.output
    assert "##vso[task.setvariable" not in result.stdout


@pytest.mark.parametrize("article", ["upgrade/enum-values-additive-at-end", "upgrade/unreleased-schema-change-needs-no-upgrade-path"])
def test_review_suite_cannot_certify_one_sided_article(tmp_path, article):
    source = EvaluationCategory.CODE_REVIEW.dataset_path()
    path = tmp_path / source.name
    path.write_bytes(source.read_bytes())
    manifest = source.with_name("codereview-suites.json")
    definitions = json.loads(manifest.read_text(encoding="utf-8"))
    definitions["functional-v1"]["verified_articles"] = [article]
    (tmp_path / manifest.name).write_text(json.dumps(definitions))
    with pytest.raises(ValueError, match="both a positive and a clean control"):
        ReviewSuite.resolve(f"functional-v1:{article}", path)


def test_clean_review_suite_is_diagnostic_not_perfect_recall(tmp_path):
    name = "functional-v1:upgrade/unreleased-schema-change-needs-no-upgrade-path"
    key = "synthetic__upgrade-clean-05"
    case = CodeReviewResult(instance_id=key, category=EvaluationCategory.CODE_REVIEW, project="test", model="model", agent_name="agent", judge_model="judge", valid_review_output=True)
    case.save(tmp_path / "run", f"{key}.jsonl")
    result = runner.invoke(app, ["result", "summarize", "--category", "code-review", "--run-id", "run", "--result-dir", str(tmp_path), "--review-suite", name])
    assert result.exit_code == 0, result.output
    assert "recall is undefined" in result.stdout
    payload = json.loads((tmp_path / "run" / "review_suite_summary.json").read_text(encoding="utf-8"))
    assert payload["review_suite"]["scope"] == "suite"
    assert payload["review_suite"]["name"] == name
    assert not payload["review_suite"]["recall_defined"]
    assert not payload["review_suite"]["article_effect_eligible"]
    assert payload["summary"]["incorrect_comment_count"] == 0
    assert payload["summary"]["recall"] is payload["summary"]["macro_recall"] is payload["summary"]["f1"] is None


def test_review_suite_summary_requires_exact_membership_and_cannot_update_leaderboard(tmp_path):
    suite = ReviewSuite.resolve("canary-v1", EvaluationCategory.CODE_REVIEW.dataset_path())
    folder = tmp_path / "run"
    args = ["result", "summarize", "--category", "code-review", "--run-id", "run", "--result-dir", str(tmp_path), "--review-suite", suite.name]
    output = folder / "review_suite_summary.json"

    def save(key):
        result = CodeReviewResult(instance_id=key, category=EvaluationCategory.CODE_REVIEW, project="test", model="model", agent_name="agent", judge_model="judge")
        result.save(folder, f"{key}.jsonl")

    for key in reversed(suite.instance_ids[1:]):
        save(key)
    assert runner.invoke(app, args).exit_code == 2
    assert not output.exists()
    assert not (folder / "bceval_results.jsonl").exists()

    save(suite.instance_ids[0])
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["review_suite"] == suite.model_dump(mode="json")
    assert payload["summary"]["total"] == len(suite.instance_ids)
    assert not (folder / "evaluation_summary.json").exists()
    update = runner.invoke(app, ["result", "update", str(output), "--leaderboard-dir", str(tmp_path)])
    assert update.exit_code == 2
    assert not (tmp_path / "code-review.json").exists()

    save(suite.instance_ids[0])
    assert runner.invoke(app, args).exit_code == 2
