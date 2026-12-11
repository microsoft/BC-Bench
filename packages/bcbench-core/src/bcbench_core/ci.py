"""CI integration for GitHub Actions and Azure Pipelines: step outputs, job matrices and log groups.

bcbench-core never reads the environment: applications detect their CI and pass it in.
"""

import json
import logging
import re
import sys
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

__all__ = ["CI", "AzurePipelines", "GitHubActions", "escape_azure_pipelines", "job_matrix", "log_group", "write_step_outputs"]

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GitHubActions:
    # $GITHUB_OUTPUT: the file the current step writes its outputs to, if GitHub provides one
    output_file: Path | None


@dataclass(frozen=True)
class AzurePipelines:
    pass


type CI = GitHubActions | AzurePipelines

_AZURE_PIPELINES_ESCAPES: dict[int, str] = str.maketrans({"%": "%AZP25", "\r": "%0D", "\n": "%0A"})


def escape_azure_pipelines(text: str) -> str:
    """Escape text for the value of an Azure Pipelines logging command (##vso[...]value)."""
    return text.translate(_AZURE_PIPELINES_ESCAPES)


def _emit(line: str) -> None:
    sys.stdout.write(f"{line}\n")
    sys.stdout.flush()


def write_step_outputs(ci: CI | None, outputs: Mapping[str, str]) -> None:
    """Expose outputs of the current step to later steps and jobs; without a place to write them, log that they are skipped.

    GitHub Actions: ``steps.<id>.outputs.<name>``. Azure Pipelines: ``dependencies.<job>.outputs['<step name>.<name>']``.

    Raises:
        ValueError: If a value spans several lines.
    """
    if multiline := [name for name, value in outputs.items() if "\n" in value or "\r" in value]:
        raise ValueError(f"Step outputs must be single-line: {', '.join(multiline)}")

    match ci:
        case GitHubActions(output_file=Path() as output_file):
            with output_file.open("a", encoding="utf-8") as file:
                file.writelines(f"{name}={value}\n" for name, value in outputs.items())
        case GitHubActions():
            logger.warning("GitHub Actions provided no $GITHUB_OUTPUT; skipping step outputs: %s", ", ".join(outputs))
        case AzurePipelines():
            for name, value in outputs.items():
                _emit(f"##vso[task.setvariable variable={name};isOutput=true]{escape_azure_pipelines(value)}")
        case None:
            logger.warning("Not running in CI; skipping step outputs: %s", ", ".join(outputs))


def job_matrix(ci: CI | None, values: Sequence[str], variable: str) -> str:
    """A job matrix running one job per value, as JSON for the CI's matrix expression.

    GitHub Actions takes the list of values (``matrix: <key>: ${{ fromJson(...) }}``), as does anything outside CI.
    Azure Pipelines takes one named configuration per job, setting `variable`; the names, which name the jobs, keep only
    ASCII letters, digits and underscores.
    """
    match ci:
        case AzurePipelines():
            return json.dumps({f"j{n:03d}_{re.sub(r'\W', '_', value, flags=re.ASCII)}"[:100]: {variable: value} for n, value in enumerate(values, 1)})
        case GitHubActions() | None:
            return json.dumps(list(values))


@contextmanager
def log_group(ci: CI | None, title: str) -> Generator[None]:
    """Fold the output written inside the block under `title`; outside CI, do nothing."""
    match ci:
        case GitHubActions():
            start, end = f"::group::{title}", "::endgroup::"
        case AzurePipelines():
            start, end = f"##[group]{title}", "##[endgroup]"
        case None:
            yield
            return

    _emit(start)
    try:
        yield
    finally:
        _emit(end)
