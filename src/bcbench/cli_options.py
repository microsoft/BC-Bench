"""Reusable CLI option definitions for typer commands."""

from pathlib import Path
from typing import Annotated, Literal

import typer
from bcbench_core.container import ContainerConfig

from bcbench.dataset.review_suites import ReviewSuite
from bcbench.types import AgentConfig, AgentRuntimeConfig, EvaluationCategory, PluginConfig

# Type aliases for cleaner command signatures
# Note: Defaults are provided in function signatures, not here
RepoPath = Annotated[Path, typer.Option(help="Path to repository")]

OutputDir = Annotated[Path, typer.Option(help="Directory to save evaluation results", file_okay=False, dir_okay=True)]

AgentConfigPath = Annotated[Path, typer.Option("--config", help="Agent config file (prompts, instructions, skills, plugins, MCP)", exists=True, dir_okay=False, readable=True)]

RunId = Annotated[str, typer.Option(envvar=["GITHUB_RUN_ID", "BUILD_BUILDID"], help="Unique identifier for this evaluation run")]

ContainerName = Annotated[str, typer.Option(envvar="BC_CONTAINER_NAME", help="BC container name")]

ContainerUsername = Annotated[str, typer.Option(envvar="BC_SERVER_USERNAME", help="Username for BC container")]

ContainerPassword = Annotated[str, typer.Option(envvar="BC_SERVER_PASSWORD", help="Password for BC container")]

ContainerServerUrl = Annotated[str, typer.Option(envvar="BC_SERVER_URL", help="BC server URL")]

ContainerServerInstance = Annotated[str, typer.Option(envvar="BC_SERVER_INSTANCE", help="BC server instance")]

ContainerMcpUrl = Annotated[str | None, typer.Option(envvar="BC_MCP_URL", help="BC MCP upstream URL")]

ContainerCompany = Annotated[str, typer.Option(envvar="BC_COMPANY", help="BC company name")]

EvaluationCategoryOption = Annotated[EvaluationCategory, typer.Option(help="Category of evaluation to perform")]

ReviewSuiteOption = Annotated[str | None, typer.Option(help="Versioned code-review suite, e.g. canary-v1 or functional-v1:domain/article")]


def resolve_review_suite(category: EvaluationCategory, name: str | None) -> ReviewSuite | None:
    if name is None:
        return None
    if category != EvaluationCategory.CODE_REVIEW:
        raise typer.BadParameter("Requires --category code-review", param_hint="--review-suite")
    try:
        return ReviewSuite.resolve(name, category.dataset_path())
    except (OSError, ValueError) as error:
        raise typer.BadParameter(str(error), param_hint="--review-suite") from error


BCQUALITY_PLUGIN_NAME = "BCQuality"
BCQUALITY_PINNED = "pinned"

BCQualityOption = Annotated[
    str | None,
    typer.Option("--bcquality", metavar="pinned|SHA", help="Load the BCQuality plugin: 'pinned' for the agent config's revision, or a commit SHA"),
]


def load_agent_config(config_path: Path, bcquality: str | None) -> AgentConfig:
    agent_config = AgentConfig.from_file(config_path)
    if bcquality is None:
        return agent_config
    try:
        return with_bcquality(agent_config, None if bcquality == BCQUALITY_PINNED else bcquality)
    except ValueError as error:
        raise typer.BadParameter(str(error), param_hint="--bcquality") from error


def with_bcquality(agent_config: AgentConfig, revision: str | None) -> AgentConfig:
    """Enable the BCQuality `plugins:` entry, at `revision` instead of its pinned one when given.

    Raises:
        ValueError: If there is no BCQuality entry, or `revision` is not a commit SHA.
    """
    if not any(entry.get("name") == BCQUALITY_PLUGIN_NAME for entry in agent_config.plugins):
        raise ValueError(f"The agent config has no '{BCQUALITY_PLUGIN_NAME}' entry in `plugins:`")

    def enable(entry: dict[str, object]) -> dict[str, object]:
        if entry.get("name") != BCQUALITY_PLUGIN_NAME:
            return entry
        enabled: dict[str, object] = {**entry, "enabled": True, "revision": revision or entry.get("revision")}
        PluginConfig.model_validate(enabled)
        return enabled

    return agent_config.model_copy(update={"plugins": tuple(map(enable, agent_config.plugins))})


def resolve_agent_runtime(
    *,
    container_name: str,
    username: str,
    container_password: str,
    server_url: str,
    server_instance: str,
    mcp_url: str | None,
    company: str,
    al_mcp: bool,
    al_lsp: bool,
    bc_mcp: bool,
) -> AgentRuntimeConfig | None:
    """
    Resolve optional container and tooling options into validated runtime configuration.

    Mostly used for local development and testing. For CI runs, use `resolve_evaluation_runtime` instead, which enforces category-specific container requirements.
    """
    container_name = container_name.strip()
    mcp_url = mcp_url.strip() or None if mcp_url is not None else None
    container_values = (username, container_password, server_url, server_instance, mcp_url, company)
    if not container_name and any(container_values):
        raise typer.BadParameter("Container options require --container-name", param_hint="--container-name")
    if not container_name:
        if al_mcp or al_lsp or bc_mcp:
            raise typer.BadParameter("A container is required when AL MCP, AL LSP, or BC MCP is enabled", param_hint="--container-name")
        return None

    try:
        container = ContainerConfig(container_name, username, container_password, company, server_url, server_instance, mcp_url)
        return AgentRuntimeConfig(container=container, al_mcp=al_mcp, al_lsp=al_lsp, bc_mcp=bc_mcp)
    except ValueError as error:
        param_hint = "--company" if not company.strip() else "--mcp-url"
        raise typer.BadParameter(str(error), param_hint=param_hint) from error


def resolve_evaluation_runtime(
    *,
    category: EvaluationCategory,
    container_name: str,
    username: str,
    container_password: str,
    server_url: str,
    server_instance: str,
    mcp_url: str | None,
    company: str,
    al_mcp: bool,
    al_lsp: bool,
    bc_mcp: bool,
) -> AgentRuntimeConfig | None:
    """Resolve runtime configuration and enforce the category's container requirement."""
    runtime = resolve_agent_runtime(
        container_name=container_name,
        username=username,
        container_password=container_password,
        server_url=server_url,
        server_instance=server_instance,
        mcp_url=mcp_url,
        company=company,
        al_mcp=al_mcp,
        al_lsp=al_lsp,
        bc_mcp=bc_mcp,
    )
    if category.requires_container and runtime is None:
        raise typer.BadParameter(f"The {category.value} category requires a container", param_hint="--container-name")
    return runtime


CopilotModelName = Literal[
    "gpt-6.2-sol",
    "claude-opus-5.5",
    "claude-sonnet-5.5",
    "mai-code-2",
]

CopilotModel = Annotated[CopilotModelName, typer.Option(help="Copilot model to use")]

ClaudeCodeModel = Annotated[
    Literal[
        "claude-sonnet-5",
        "claude-opus-5",
        "claude-haiku-4-5",
    ],
    typer.Option(help="Claude Code model to use"),
]
