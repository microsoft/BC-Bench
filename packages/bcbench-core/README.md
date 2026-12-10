# bcbench-core

Reusable, strongly typed building blocks for evaluating coding agents on Business Central (AL) tasks. [BC-Bench](https://github.com/microsoft/BC-Bench) is the first consumer; other repositories can build their own evaluation applications on top of it.

> Pre-release: not yet published. The API is being extracted from BC-Bench incrementally and may change without notice.

## Boundary

`bcbench-core` contains only genuinely reusable contracts and operations. It must not contain:

- Benchmark policy: categories, datasets, prompts, scoring thresholds, or workflows
- Repository-specific configuration, integrations, credentials, or internal material
- Python reads of global configuration or environment variables; callers pass values explicitly
- Imports of the `bcbench` application

The import and environment rules are enforced by ruff (`banned-api` in [`pyproject.toml`](pyproject.toml)); imports of undeclared dependencies are rejected by ty's `missing-direct-dependency` rule.

## Prerequisites

- `git` 2.49+ and an authenticated [GitHub CLI](https://cli.github.com/) (`gh`); without them, public GitHub repositories are still cloned anonymously with plain `git`
- For Copilot invocation: an installed and authenticated [GitHub Copilot CLI](https://github.com/github/copilot-cli).
- For BC container operations: PowerShell 7 with the latest [BcContainerHelper](https://github.com/microsoft/navcontainerhelper) module. The PowerShell modules ship in [`src/bcbench_core/powershell`](src/bcbench_core/powershell).

## CI integration

Applications detect the CI they run in and pass it to bcbench-core as a `bcbench_core.ci.CI`: `GitHubActions` (with its `$GITHUB_OUTPUT` file) or `AzurePipelines`, or `None` outside CI. `bcbench_core.ci` writes step outputs, job matrices and log groups for either CI.

## Logging

Modules log through `logging.getLogger(__name__)` and never configure logging on import. Applications call `bcbench_core.logs.setup_logging` once from their entry point. Applications running in CI pass their `ci`, so warnings and errors become annotations; on Azure Pipelines, logged text such as model output also cannot run as a `##vso[` logging command. All log output, including annotations, goes to stderr, keeping stdout free for command results.

## Development

The package is a [uv workspace](https://docs.astral.sh/uv/concepts/projects/workspaces/) member of the BC-Bench repository. From the repository root:

```bash
uv sync --all-groups
uv run ruff check packages/bcbench-core
uv check --all-packages --preview-features check-command
uv run pytest packages/bcbench-core
uv build --package bcbench-core
```
