import logging
from typing import Annotated, cast

import typer
from bcbench_core.agent.harness import AgentResult
from bcbench_core.ci import log_group
from bcbench_core.evaluation import evaluate_task
from bcbench_core.exceptions import AgentError
from bcbench_core.filesystem import prepare_run_dir

from bcbench.agent import BCalBackendConfig, BCalHarness, ClaudeHarness, CopilotHarness, PRReviewHarness
from bcbench.cli_options import (
    AgentConfigPath,
    ClaudeCodeModel,
    ContainerCompany,
    ContainerMcpUrl,
    ContainerName,
    ContainerPassword,
    ContainerServerInstance,
    ContainerServerUrl,
    ContainerUsername,
    CopilotModel,
    EnabledPlugins,
    EvaluationCategoryOption,
    OutputDir,
    PRReviewEnginePath,
    RepoPath,
    RunId,
    SkillNudge,
    resolve_evaluation_runtime,
)
from bcbench.config import get_config
from bcbench.dataset import NL2ALEntry
from bcbench.dataset.codereview import CodeReviewEntry
from bcbench.evaluate import CodeReviewPipeline, NL2ALPipeline
from bcbench.evaluate.codereview_judge_calibration import run_calibration
from bcbench.paths import SHARED_CONFIG_FILE
from bcbench.results import BaseEvaluationResult, JudgeBasedEvaluationResult
from bcbench.results.base import RESULT_FILE_SUFFIX
from bcbench.types import AgentConfig, EvaluationCategory, EvaluationContext

logger = logging.getLogger(__name__)
_config = get_config()

evaluate_app = typer.Typer(help="Evaluate agents on benchmark datasets")


@evaluate_app.command("copilot")
def evaluate_copilot(
    entry_id: Annotated[str, typer.Argument(help="Entry ID to run")],
    category: EvaluationCategoryOption,
    container_name: ContainerName = "",
    username: ContainerUsername = "",
    password: ContainerPassword = "",
    server_url: ContainerServerUrl = "",
    server_instance: ContainerServerInstance = "",
    mcp_url: ContainerMcpUrl = None,
    company: ContainerCompany = "",
    model: CopilotModel = "gpt-6.2-sol",
    repo_path: RepoPath = _config.paths.testbed_path,
    output_dir: OutputDir = _config.paths.evaluation_results_path,
    run_id: RunId = "copilot_test_run",
    al_mcp: Annotated[bool, typer.Option("--al-mcp", help="Enable AL MCP server")] = False,
    al_lsp: Annotated[bool, typer.Option("--al-lsp", help="Enable AL LSP server")] = False,
    bc_mcp: Annotated[bool, typer.Option("--bc-mcp", help="Enable the Business Central MCP server")] = False,
    config_path: AgentConfigPath = SHARED_CONFIG_FILE,
    plugins: EnabledPlugins = None,
    skill_nudge: SkillNudge = False,
) -> None:
    """
    Evaluate GitHub Copilot CLI on single dataset entry.

    To only run the agent to generate a patch without building/testing, use 'bcbench run copilot' instead.
    """
    runtime = resolve_evaluation_runtime(
        category=category,
        container_name=container_name,
        username=username,
        container_password=password,
        server_url=server_url,
        server_instance=server_instance,
        mcp_url=mcp_url,
        company=company,
        al_mcp=al_mcp,
        al_lsp=al_lsp,
        bc_mcp=bc_mcp,
    )
    entry = category.entry_class.load(category.dataset_path(), entry_id=entry_id)[0]
    agent_config = AgentConfig.from_file(config_path).with_experiment(plugins or (), skill_nudge)
    harness = CopilotHarness(model=model, category=category, agent_config=agent_config, plugin_root=_config.paths.plugin_root, runtime=runtime)
    run_dir = prepare_run_dir(output_dir, run_id)

    logger.info(f"Running evaluation on entry {entry_id} with GitHub Copilot CLI")

    context = EvaluationContext(
        entry=entry,
        repo_path=repo_path,
        result_dir=run_dir,
        container=runtime.container if runtime else None,
        agent=harness.identity(),
        category=category,
    )

    if (definition := category.definition) is None:
        # Transitional: remove once every category is migrated
        category.pipeline(agent_config).execute(context, harness)
    else:
        with log_group(_config.env.ci, f"{context.agent.harness} -- Entry: {entry_id}"):
            result: BaseEvaluationResult = evaluate_task(definition.make(agent_config), context, harness, context.agent_request(), on_timeout=definition.timeout_result)
        result.save(run_dir, f"{entry_id}{RESULT_FILE_SUFFIX}")

    logger.info("Evaluation complete!")
    logger.info(f"Results saved to: {run_dir}")


@evaluate_app.command("claude")
def evaluate_claude_code(
    entry_id: Annotated[str, typer.Argument(help="Entry ID to run")],
    category: EvaluationCategoryOption,
    container_name: ContainerName = "",
    username: ContainerUsername = "",
    password: ContainerPassword = "",
    server_url: ContainerServerUrl = "",
    server_instance: ContainerServerInstance = "",
    mcp_url: ContainerMcpUrl = None,
    company: ContainerCompany = "",
    model: ClaudeCodeModel = "claude-haiku-4-5",
    repo_path: RepoPath = _config.paths.testbed_path,
    output_dir: OutputDir = _config.paths.evaluation_results_path,
    run_id: RunId = "claude_code_test_run",
    al_mcp: Annotated[bool, typer.Option("--al-mcp", help="Enable AL MCP server")] = False,
    al_lsp: Annotated[bool, typer.Option("--al-lsp", help="Enable AL LSP server")] = False,
    bc_mcp: Annotated[bool, typer.Option("--bc-mcp", help="Enable the Business Central MCP server")] = False,
    config_path: AgentConfigPath = SHARED_CONFIG_FILE,
    plugins: EnabledPlugins = None,
    skill_nudge: SkillNudge = False,
) -> None:
    """
    Evaluate Claude Code on single dataset entry.

    To only run the agent to generate a patch without building/testing, use 'bcbench run claude' instead.
    """
    runtime = resolve_evaluation_runtime(
        category=category,
        container_name=container_name,
        username=username,
        container_password=password,
        server_url=server_url,
        server_instance=server_instance,
        mcp_url=mcp_url,
        company=company,
        al_mcp=al_mcp,
        al_lsp=al_lsp,
        bc_mcp=bc_mcp,
    )
    entry = category.entry_class.load(category.dataset_path(), entry_id=entry_id)[0]
    agent_config = AgentConfig.from_file(config_path).with_experiment(plugins or (), skill_nudge)
    harness = ClaudeHarness(model=model, category=category, agent_config=agent_config, plugin_root=_config.paths.plugin_root, runtime=runtime)
    run_dir = prepare_run_dir(output_dir, run_id)

    logger.info(f"Running evaluation on entry {entry_id} with Claude Code")

    context = EvaluationContext(
        entry=entry,
        repo_path=repo_path,
        result_dir=run_dir,
        container=runtime.container if runtime else None,
        agent=harness.identity(),
        category=category,
    )

    if (definition := category.definition) is None:
        # Transitional: remove once every category is migrated
        category.pipeline(agent_config).execute(context, harness)
    else:
        with log_group(_config.env.ci, f"{context.agent.harness} -- Entry: {entry_id}"):
            result: BaseEvaluationResult = evaluate_task(definition.make(agent_config), context, harness, context.agent_request(), on_timeout=definition.timeout_result)
        result.save(run_dir, f"{entry_id}{RESULT_FILE_SUFFIX}")

    logger.info("Evaluation complete!")
    logger.info(f"Results saved to: {run_dir}")


@evaluate_app.command("pr-review")
def evaluate_pr_review(
    entry_id: Annotated[str, typer.Argument(help="Entry ID to run")],
    model: CopilotModel = "gpt-6.2-sol",
    repo_path: RepoPath = _config.paths.testbed_path,
    output_dir: OutputDir = _config.paths.evaluation_results_path,
    run_id: RunId = "pr_review_test_run",
    engine_path: PRReviewEnginePath = None,
) -> None:
    """
    Evaluate BC PR Review on a single code-review entry.

    This production-fidelity runner is fixed to the code-review category, while the same
    category can also run through the generic copilot and claude commands for cross-system
    comparison. The resulting review.json is scored by the shared code-review pipeline.
    Requires a local BC-ALAgents checkout (--engine-path or BC_PR_REVIEW_ROOT),
    PowerShell 7+, and an authenticated Copilot CLI.

    To only generate review.json without scoring, use 'bcbench run pr-review' instead.
    """
    category = EvaluationCategory.CODE_REVIEW
    entry = CodeReviewEntry.load(category.dataset_path(), entry_id=entry_id)[0]
    harness = PRReviewHarness(model=model, engine_path=engine_path)
    run_dir = prepare_run_dir(output_dir, run_id)

    logger.info(f"Running evaluation on entry {entry_id} with the BC-ALAgents review engine")

    context = EvaluationContext(
        entry=entry,
        repo_path=repo_path,
        result_dir=run_dir,
        container=None,
        agent=harness.identity(),
        category=category,
    )

    CodeReviewPipeline().execute(context, harness)

    logger.info("Evaluation complete!")
    logger.info(f"Results saved to: {run_dir}")


@evaluate_app.command("bcal")
def evaluate_bcal(
    entry_id: Annotated[str, typer.Argument(help="Entry ID to run")],
    repo_path: RepoPath = _config.paths.evaluation_results_path,
    output_dir: OutputDir = _config.paths.evaluation_results_path,
    run_id: RunId = "bcal_test_run",
    llm_command: Annotated[str | None, typer.Option(envvar="BCAL_LLM_COMMAND", help="External LLM command used by BCal")] = None,
    llm_model: Annotated[str | None, typer.Option(envvar="BCAL_LLM_MODEL", help="Optional model/deployment passed to BCal")] = None,
) -> None:
    """
    Evaluate BCal dotnet tool on single nl2al dataset entry.

    To only run the agent to generate AL code without building, use 'bcbench run bcal' instead.
    """
    category = EvaluationCategory.NL2AL
    entry: NL2ALEntry = cast(NL2ALEntry, category.entry_class.load(category.dataset_path(), entry_id=entry_id)[0])
    run_dir = prepare_run_dir(output_dir, run_id)
    harness = BCalHarness(BCalBackendConfig(command=llm_command, model=llm_model))

    logger.info(f"Running evaluation on entry {entry_id} with BCal")

    context = EvaluationContext(
        entry=entry,
        repo_path=repo_path,
        result_dir=run_dir,
        container=None,
        agent=harness.identity(),
        category=category,
    )

    pipeline = NL2ALPipeline()
    try:
        pipeline.execute(context, harness)
    except AgentError as exc:
        result = JudgeBasedEvaluationResult.create_failure(context, AgentResult(transcript=exc.transcript), output="", error_message=str(exc))
        pipeline.save_result(context, result)
        logger.exception("BCal execution failed for %s", entry.instance_id)
        raise typer.Exit(code=1) from exc

    logger.info("Evaluation complete!")
    logger.info(f"Results saved to: {run_dir}")


@evaluate_app.command("judge-calibration")
def evaluate_judge_calibration(
    model: Annotated[str, typer.Option(help="Copilot model to judge with")] = _config.judge.code_review_model,
    work_dir: RepoPath = _config.paths.testbed_path,
    min_accuracy: Annotated[float, typer.Option(help="Fail if judge accuracy falls below this")] = 0.8,
) -> None:
    """Run the LLM judge over the hand-labeled calibration set and report its precision/recall.

    Intended for local/ad-hoc checks of the judge; exits non-zero if accuracy drops below
    the threshold.
    """
    work_dir.mkdir(parents=True, exist_ok=True)
    report = run_calibration(work_dir, model=model)

    logger.info(f"Judge calibration ({model}) over {report.total} labeled pairs:")
    logger.info(f"  precision={report.precision:.3f}  recall={report.recall:.3f}  accuracy={report.accuracy:.3f}")
    logger.info(f"  TP={report.true_positives} FP={report.false_positives} TN={report.true_negatives} FN={report.false_negatives}")
    for note in report.misclassified_notes:
        logger.warning(f"  {note}")

    if report.accuracy < min_accuracy:
        logger.error(f"Judge accuracy {report.accuracy:.3f} is below the required {min_accuracy:.3f}")
        raise typer.Exit(code=1)
