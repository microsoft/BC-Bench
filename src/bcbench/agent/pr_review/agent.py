"""Run the BC-ALAgents review engine as a BC-Bench agent.

The code-review category runs the production orchestrator in local mode against the
entry's changes. Local mode executes the complete generation, parsing, filtering, and
artifact pipeline but returns before posting, so BC-Bench measures the real production
engine + BCQuality rather than a divergent re-implementation. The BC-Bench ``--model``
threads straight through to the Copilot process the engine spawns (``COPILOT_MODEL``).

The engine writes normalized findings to ``al-code-review-findings.json``; we map them
to ``review.json`` in the repo root so the existing code-review scorer runs unchanged.
"""

import json
import logging
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, override

import yaml
from bcbench_core.agent.experiment import ExperimentConfiguration
from bcbench_core.agent.harness import AgentHarness, AgentIdentity, AgentRequest, AgentResult
from bcbench_core.exceptions import AgentError, AgentTimeoutError
from bcbench_core.git import commit_changes, has_changes, init_repo

from bcbench.agent.pr_review.metrics import build_pr_review_metrics
from bcbench.agent.pr_review.review_output import engine_report_to_review_comments, load_engine_report
from bcbench.dataset.codereview import CodeReviewEntry
from bcbench.paths import SHARED_CONFIG_FILE
from bcbench.types import HarnessName, PRReviewMetrics

logger = logging.getLogger(__name__)

_FINDINGS_OUTPUT_FILE = "al-code-review-findings.json"
_REVIEW_OUTPUT_FILE = "review.json"
_PREPARE_BCQUALITY_SCRIPT = Path(__file__).parent / "scripts" / "Prepare-BCQualityRoot.ps1"
# Changing it changes evaluation results: follow the versioning policy in CONTRIBUTING.md.
BC_ALAGENTS_COMMIT = "ecf8e31759d6ddd6d78e3a0b7836b40134368009"


def _load_pr_review_settings() -> dict[str, Any]:
    return yaml.safe_load(SHARED_CONFIG_FILE.read_text(encoding="utf-8"))["pr_review"]


def _resolve_pr_review_root(engine_path: Path | None) -> Path:
    if engine_path is None:
        raise AgentError("Engine root not configured. Pass --engine-path or set BC_PR_REVIEW_ROOT.")
    root = engine_path.expanduser().resolve()
    engine = root / "agents" / "ALReviewAgent" / "scripts" / "Invoke-CopilotPRReview.ps1"
    if not engine.exists():
        raise AgentError(f"Engine orchestrator not found at {engine}. Check --engine-path points at a BC-ALAgents checkout.")
    return root


def get_pr_review_version(engine_path: Path | None) -> str:
    root = _resolve_pr_review_root(engine_path)
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--show-toplevel", "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=True,
        )
        git_root, commit = result.stdout.strip().splitlines()
        if Path(git_root).resolve() != root or re.fullmatch(r"[0-9a-f]{40}", commit) is None:
            raise AgentError(f"PR Review engine path must be the root of a Git checkout: {root}")
        if has_changes(root):
            raise AgentError("PR Review evaluations require a clean engine checkout. Commit changes first, or use 'bcbench run pr-review' for a smoke test.")
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise AgentError(f"Could not determine PR Review engine version at {root}: {exc}") from exc
    return commit


def _resolve_pwsh() -> str:
    pwsh = shutil.which("pwsh")
    if pwsh is None or pwsh == "":
        raise AgentError("PowerShell (pwsh) not found in PATH. The BC-ALAgents engine requires PowerShell 7+.")
    return pwsh


def _environment_without_bcquality_overrides() -> dict[str, str]:
    return {name: value for name, value in os.environ.items() if not name.startswith("BCQUALITY_")}


def _commit_patch_as_head(repo_path: Path) -> None:
    """Commit the applied working-tree patch so the engine can diff base..HEAD.

    The code-review pipeline applies the entry patch as uncommitted changes (and
    marks new files intent-to-add). The engine's local mode diffs a committed
    ``BASE_REF...HEAD`` range, so materialize the changes as a head commit on top
    of the base commit (which is the current HEAD).
    """
    if not has_changes(repo_path):
        raise AgentError("No changes to review: the entry patch produced an empty working tree diff.")
    commit_changes(repo_path, "bcbench review head", no_verify=True)


def _init_trusted_workspace(path: Path) -> Path:
    init_repo(path)
    commit_changes(path, "trusted", allow_empty=True)
    return path


def _prepare_bcquality_root(
    engine_root: Path,
    pwsh: str,
    dest: Path,
) -> Path:
    args = [pwsh, "-NoProfile", "-File", str(_PREPARE_BCQUALITY_SCRIPT), "-EngineRoot", str(engine_root), "-Root", str(dest)]
    result = subprocess.run(
        args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_environment_without_bcquality_overrides(),
        check=False,
    )
    if result.returncode != 0:
        logger.error(f"BCQuality preparation failed:\n{result.stdout}\n{result.stderr}")
        raise AgentError(f"Failed to prepare BCQuality root (exit {result.returncode}).")
    root: Path | None = None
    for line in result.stdout.splitlines():
        if line.startswith("root="):
            root = Path(line[len("root=") :].strip())
    if root is None or not root.exists():
        raise AgentError("BCQuality preparation did not report a valid root.")
    return root


def _write_review_json(output_dir: Path, repo_path: Path) -> int:
    findings_output = output_dir / _FINDINGS_OUTPUT_FILE
    if not findings_output.exists():
        raise AgentError(f"Engine did not produce {_FINDINGS_OUTPUT_FILE} in {output_dir}.")
    report = load_engine_report(findings_output.read_text(encoding="utf-8"))
    if report is None:
        raise AgentError(f"Engine {_FINDINGS_OUTPUT_FILE} was empty or invalid; refusing to score it as a clean review.")
    outcome = report.get("outcome")
    if outcome == "failed":
        reason = report.get("outcomeReason") or "unknown reason"
        raise AgentError(f"Engine review failed: {reason}")
    if outcome == "not-applicable":
        raise AgentError("Engine review was not applicable. BC-Bench code-review entries must contain AL changes.")
    if outcome not in {"completed", "partial", "no-knowledge"}:
        raise AgentError(f"Engine {_FINDINGS_OUTPUT_FILE} has unsupported outcome {outcome!r}.")
    if not isinstance(report.get("findings"), list):
        raise AgentError(f"Engine report in {_FINDINGS_OUTPUT_FILE} has no findings list (got {type(report.get('findings')).__name__}); refusing to score it as a clean review.")
    comments = engine_report_to_review_comments(report)
    (repo_path / _REVIEW_OUTPUT_FILE).write_text(json.dumps(comments, indent=2), encoding="utf-8")
    return len(comments)


@dataclass(frozen=True)
class PRReviewHarness(AgentHarness[CodeReviewEntry, HarnessName]):
    """The production BC-ALAgents review engine, run in local mode on code-review entries.

    Separate from CopilotHarness by design: this spawns the PROD BC-ALAgents PowerShell
    orchestrator (Copilot is spawned inside the engine, not here), so it owns none of the
    copilot-harness prompt/MCP/LSP wiring and takes engine-specific inputs instead.
    """

    model: str
    engine_path: Path | None = None
    min_severity: str | None = None
    timeout: int = 60 * 60

    @override
    def identity(self) -> AgentIdentity[HarnessName]:
        version: str = get_pr_review_version(self.engine_path)
        if version != BC_ALAGENTS_COMMIT:
            raise AgentError(
                f"PR Review evaluations require BC-ALAgents at the pinned commit {BC_ALAGENTS_COMMIT}, but the engine checkout is at {version}. "
                "Check out the pinned commit, or use 'bcbench run pr-review' for a smoke test."
            )
        return AgentIdentity[HarnessName](harness=HarnessName.PR_REVIEW, version=version, model=self.model)

    @override
    def run(self, request: AgentRequest[CodeReviewEntry], /) -> AgentResult:
        """Run the engine's complete local review pipeline and write review.json."""
        entry, repo_path, output_dir = request.task, request.work_dir, request.output_dir
        timeout = self.timeout if request.timeout is None else request.timeout
        model, engine_path, min_severity = self.model, self.engine_path, self.min_severity
        repo_path = repo_path.resolve()
        output_dir = output_dir.resolve()
        settings = _load_pr_review_settings()
        engine_root = _resolve_pr_review_root(engine_path)
        pwsh = _resolve_pwsh()
        severity = min_severity or settings["min_severity"]
        output_dir.mkdir(parents=True, exist_ok=True)
        logger.info(f"Running BC-ALAgents review engine on: {entry.instance_id}")

        _commit_patch_as_head(repo_path)
        trusted_workspace = _init_trusted_workspace(output_dir / "trusted")
        bcquality_root = _prepare_bcquality_root(engine_root, pwsh, output_dir / "bcquality")

        engine = engine_root / "agents" / "ALReviewAgent" / "scripts" / "Invoke-CopilotPRReview.ps1"
        env = {
            **_environment_without_bcquality_overrides(),
            "REVIEW_SOURCE": "local",
            "REVIEW_PHASE": "all",
            "BASE_REF": entry.base_commit,
            "REVIEW_TARGET_WORKSPACE": str(repo_path),
            "REVIEW_WORKSPACE": str(trusted_workspace),
            "REVIEW_OUTPUT_DIR": str(output_dir),
            "BCQUALITY_ROOT": str(bcquality_root),
            "GITHUB_REPOSITORY": entry.repo,
            "COPILOT_MODEL": model,
            "AGENT_MINIMUM_SEVERITY": severity,
        }

        config = ExperimentConfiguration()

        start = time.monotonic()
        try:
            result = subprocess.run(
                [pwsh, "-NoProfile", "-File", str(engine)],
                cwd=str(repo_path),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=timeout,
                check=True,
            )
            logger.debug(f"Engine stdout:\n{result.stdout}")
            if result.stderr:
                logger.debug(f"Engine stderr:\n{result.stderr}")
            count = _write_review_json(output_dir, repo_path)
            logger.info(f"Engine review complete for {entry.instance_id}: wrote {count} comment(s) to {_REVIEW_OUTPUT_FILE}")
        except subprocess.TimeoutExpired:
            logger.exception(f"Engine review timed out after {timeout} seconds")
            metrics = PRReviewMetrics(execution_time=timeout)
            raise AgentTimeoutError("Engine review timed out", metrics=metrics, config=config) from None
        except subprocess.CalledProcessError as e:
            logger.exception(f"Engine review failed (exit {e.returncode}):\n{e.stdout}\n{e.stderr}")
            raise AgentError(f"Engine review execution failed: {e}") from None
        except Exception:
            logger.exception("Unexpected error running engine review")
            raise
        else:
            return AgentResult(metrics=build_pr_review_metrics(output_dir, time.monotonic() - start), experiment=config)
