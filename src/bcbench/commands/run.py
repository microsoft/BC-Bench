"""CLI commands for running agents."""

import logging
from typing import Annotated

import typer

from bcbench.agent import ClaudeHarness, CopilotHarness
from bcbench.cli_options import (
    AgentConfigPath,
    BCQualityOption,
    ClaudeCodeModel,
    ContainerCompany,
    ContainerMcpUrl,
    ContainerName,
    ContainerPassword,
    ContainerServerInstance,
    ContainerServerUrl,
    ContainerUsername,
    CopilotModel,
    EvaluationCategoryOption,
    OutputDir,
    RepoPath,
    load_agent_config,
    resolve_agent_runtime,
)
from bcbench.config import get_config
from bcbench.paths import SHARED_CONFIG_FILE
from bcbench.types import AgentConfig, EvaluationContext

logger = logging.getLogger(__name__)
_config = get_config()

run_app = typer.Typer(help="Run agents on single dataset entry")


@run_app.command("copilot")
def run_copilot(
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
    al_mcp: Annotated[bool, typer.Option("--al-mcp", help="Enable AL MCP server")] = False,
    al_lsp: Annotated[bool, typer.Option("--al-lsp", help="Enable AL LSP server")] = False,
    bc_mcp: Annotated[bool, typer.Option("--bc-mcp", help="Enable the Business Central MCP server")] = False,
    bcquality: BCQualityOption = None,
    config_path: AgentConfigPath = SHARED_CONFIG_FILE,
) -> None:
    """
    Run GitHub Copilot CLI on a single entry to generate the category output.

    For full evaluation including building and running tests, use 'bcbench evaluate' instead.

    Example:
        uv run bcbench run copilot microsoft__BCApps-5633 --category bug-fix --repo-path /path/to/BCApps
    """
    runtime = resolve_agent_runtime(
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
    agent_config = load_agent_config(config_path, bcquality=bcquality)
    harness = CopilotHarness(model=model, category=category, agent_config=agent_config, plugin_root=_config.paths.plugin_root, runtime=runtime)
    context = EvaluationContext(entry=entry, repo_path=repo_path, result_dir=output_dir, agent=harness.identity(), category=category, container=runtime.container if runtime else None)
    if (definition := category.definition) is None:
        # Transitional: remove once every category is migrated
        category.pipeline(agent_config).setup_workspace(entry, repo_path)
    else:
        definition.make(agent_config).prepare_workspace(context)
    harness.run(context.agent_request())


@run_app.command("claude")
def run_claude(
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
    al_mcp: Annotated[bool, typer.Option("--al-mcp", help="Enable AL MCP server")] = False,
    al_lsp: Annotated[bool, typer.Option("--al-lsp", help="Enable AL LSP server")] = False,
    bc_mcp: Annotated[bool, typer.Option("--bc-mcp", help="Enable the Business Central MCP server")] = False,
    config_path: AgentConfigPath = SHARED_CONFIG_FILE,
) -> None:
    """
    Run Claude Code on a single entry to generate the category output.

    For full evaluation including building and running tests, use 'bcbench evaluate' instead.

    Example:
        uv run bcbench run claude microsoft__BCApps-5633 --category bug-fix --repo-path /path/to/BCApps
    """
    runtime = resolve_agent_runtime(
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
    agent_config = AgentConfig.from_file(config_path)
    harness = ClaudeHarness(model=model, category=category, agent_config=agent_config, plugin_root=_config.paths.plugin_root, runtime=runtime)
    context = EvaluationContext(entry=entry, repo_path=repo_path, result_dir=output_dir, agent=harness.identity(), category=category, container=runtime.container if runtime else None)
    if (definition := category.definition) is None:
        # Transitional: remove once every category is migrated
        category.pipeline(agent_config).setup_workspace(entry, repo_path)
    else:
        definition.make(agent_config).prepare_workspace(context)
    harness.run(context.agent_request())
