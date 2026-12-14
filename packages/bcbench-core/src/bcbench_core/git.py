"""Git repository operations; requires git, and prefers git 2.49+ with an authenticated GitHub CLI (`gh`) for cloning."""

import logging
import subprocess
import tempfile
from pathlib import Path

from bcbench_core.exceptions import EmptyDiffError, PatchApplicationError
from bcbench_core.filesystem import remove_tree

logger = logging.getLogger(__name__)


def clean_repo(repo_path: Path) -> None:
    """Clean the repository by discarding all changes, including staged files and untracked files."""
    logger.info(f"Cleaning repository: {repo_path}")
    subprocess.run(["git", "reset", "--hard", "HEAD"], cwd=repo_path, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)
    subprocess.run(["git", "clean", "-fd"], cwd=repo_path, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)
    logger.info("Repository cleaned successfully")


def clean_project_paths(repo_path: Path, project_paths: list[str]) -> None:
    """Clean specific project paths by unstaging and discarding all changes in those directories.

    This function first unstages any staged changes in the specified paths, then reverts
    modified files and removes untracked files. This is useful when agents make unintended
    changes to projects they shouldn't touch (e.g., test files in bugfix, app files in testgen).

    Args:
        repo_path: Path to the git repository
        project_paths: List of relative project paths to clean

    Raises:
        subprocess.CalledProcessError: If git operations fail
    """
    if not project_paths:
        logger.error("No project paths provided to clean")
        raise ValueError("No project paths provided to clean")

    logger.info(f"Cleaning project paths: {project_paths}")

    # First, unstage any staged changes in these paths
    for project_path in project_paths:
        subprocess.run(["git", "reset", "HEAD", "--", project_path], cwd=repo_path, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)

    # Then revert modified files in these paths
    subprocess.run(["git", "checkout", "HEAD", "--", *project_paths], cwd=repo_path, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)

    # Finally, remove untracked files in these paths
    for project_path in project_paths:
        subprocess.run(["git", "clean", "-fd", project_path], cwd=repo_path, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)

    logger.info(f"Project paths cleaned successfully: {project_paths}")


def checkout_commit(repo_path: Path, commit: str) -> None:
    logger.info(f"Checking out commit: {commit}")
    subprocess.run(["git", "checkout", commit], cwd=repo_path, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)
    logger.info(f"Commit {commit} checked out")


def _commit_present(repo_path: Path, commit: str) -> bool:
    result = subprocess.run(["git", "cat-file", "-e", f"{commit}^{{commit}}"], cwd=repo_path, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    return result.returncode == 0


def fetch_commit_if_missing(repo_path: Path, commit: str) -> None:
    """Fetch `commit` from origin when it is not already present in `repo_path`.

    Needed in local dev, might lack base commits that were squashed away on merge. No-op in CI, where the testbed is cloned at the exact commit already.
    """
    if _commit_present(repo_path, commit):
        return

    logger.info(f"Commit {commit} not present locally; fetching from origin")
    subprocess.run(["git", "fetch", "origin", commit], cwd=repo_path, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)
    logger.info(f"Commit {commit} fetched")


def init_repo(repo_path: Path) -> None:
    repo_path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=repo_path, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)


def has_changes(repo_path: Path) -> bool:
    result = subprocess.run(["git", "status", "--porcelain"], cwd=repo_path, capture_output=True, encoding="utf-8", text=True, check=True)
    return bool(result.stdout.strip())


def commit_changes(repo_path: Path, message: str, allow_empty: bool = False, no_verify: bool = False) -> None:
    logger.info(f"Committing changes: {message}")
    subprocess.run(["git", "add", "-A"], cwd=repo_path, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)
    commit_args = ["git", "-c", "user.name=bcbench", "-c", "user.email=bcbench@noreply", "commit"]
    if allow_empty:
        commit_args.append("--allow-empty")
    if no_verify:
        commit_args.append("--no-verify")
    commit_args.extend(["-m", message])
    subprocess.run(
        commit_args,
        cwd=repo_path,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        check=True,
    )
    logger.info("Changes committed")


def _untracked_files(repo_path: Path) -> set[str]:
    # Without exclude rules `--others` lists ignored files too; surrogateescape keeps any path's bytes
    listed = subprocess.run(["git", "ls-files", "--others", "-z"], cwd=repo_path, capture_output=True, encoding="utf-8", errors="surrogateescape", check=True).stdout
    return set(filter(None, listed.split("\0")))


def apply_patch(repo_path: Path, patch_content: str, patch_name: str = "patch", *, intent_to_add: bool = False) -> None:
    """Apply `patch_content` to the working tree without translating its line endings.

    Args:
        intent_to_add: Mark the files the patch creates, ignored ones and rename targets included, as intent-to-add so `git diff HEAD` shows them.
    """
    logger.info(f"Applying {patch_name}")

    with tempfile.NamedTemporaryFile(mode="w", suffix=".patch", delete=False, encoding="utf-8", newline="") as f:
        f.write(patch_content)
        patch_file = f.name

    try:
        untracked = _untracked_files(repo_path) if intent_to_add else set()
        subprocess.run(
            ["git", "apply", "--whitespace=nowarn", "--ignore-whitespace", patch_file],
            cwd=repo_path,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            text=True,
            check=True,
        )
        # Not `git apply --intent-to-add`: before git 2.51 it drops every other entry from the index
        if intent_to_add and (created := sorted(_untracked_files(repo_path) - untracked)):
            subprocess.run(
                ["git", "--literal-pathspecs", "add", "--intent-to-add", "--force", "--pathspec-from-file=-", "--pathspec-file-nul"],
                cwd=repo_path,
                input="\0".join(created),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                encoding="utf-8",
                errors="surrogateescape",
                check=True,
            )

        logger.info(f"{patch_name.capitalize()} applied successfully")
    except subprocess.CalledProcessError as e:
        logger.exception(f"{patch_name.capitalize()} application failed: {e.stderr}")
        raise PatchApplicationError(patch_name, e.stderr) from e
    finally:
        Path(patch_file).unlink(missing_ok=True)


def stage_and_get_diff(repo_path: Path, include: tuple[str, ...], exclude: tuple[str, ...] = ()) -> str:
    """Stage changes to files matching `include` and return the staged diff against HEAD.

    Args:
        repo_path: Path to the git repository.
        include: Git pathspec patterns of the files to stage, e.g. `("*.al",)`; `*` also matches across directories.
        exclude: Git pathspec patterns left out of the diff, including files staged earlier (e.g. by the agent).
            Defaults to no exclusions. For AL-only evaluation, you'll likely want to pass `("**/app.json", "*.docx", "*.md")`

    Returns:
        The git diff patch.

    Raises:
        EmptyDiffError: If the generated diff is empty (agent made no changes).
    """
    logger.info(f"Staging changes to {include} and getting git diff")

    # Stage each pattern separately: git fails the whole add if any pathspec matches nothing.
    # A missing-pathspec error (exit 128) only means the agent produced no such files; the empty diff below covers it.
    # Any other failure is a real git error and propagates to fail the job.
    for pattern in include:
        try:
            subprocess.run(["git", "add", "--", pattern], cwd=repo_path, capture_output=True, encoding="utf-8", text=True, check=True)
        except subprocess.CalledProcessError as e:
            if not (e.stderr and "did not match" in e.stderr):
                raise
            logger.info(f"No files match {pattern}")

    # Get diff of staged changes against HEAD
    result = subprocess.run(
        ["git", "diff", "--cached", "--", ".", *(f":!{pattern}" for pattern in exclude)],
        cwd=repo_path,
        capture_output=True,
        encoding="utf-8",
        text=True,
        check=True,
    )
    patch: str = result.stdout
    logger.info("Git diff retrieved successfully")
    logger.debug(f"Generated diff:\n{patch}")

    if not patch:
        logger.error("Generated diff is empty - agent made no changes")
        raise EmptyDiffError

    return patch


def clone_repo_at_revision(repo: str, revision: str, destination: Path) -> None:
    """Shallow-clone the GitHub repository `repo` at a specific `revision` into `destination`.

    Uses `gh repo clone` (with `git clone --revision`, git 2.49+), so the GitHub CLI resolves the URL and handles authentication.
    When `gh` is missing or fails (e.g. unauthenticated, or an older git), falls back to fetching over HTTPS with plain git,
    which needs no token for public repositories.

    Args:
        repo: A GitHub `owner/repo` slug.
        revision: A commit SHA.
        destination: Target directory, replaced if it already exists.
    """
    logger.info(f"Cloning {repo} @ {revision} into {destination}")
    try:
        _clone_with_gh(repo, revision, destination)
    except (FileNotFoundError, subprocess.CalledProcessError) as e:
        logger.warning(f"gh repo clone of {repo} failed ({getattr(e, 'stderr', None) or e}); falling back to plain git")
        _fetch_with_git(repo, revision, destination)

    logger.info(f"Cloned {repo} @ {revision}")


def _clone_with_gh(repo: str, revision: str, destination: Path) -> None:
    if destination.exists():
        remove_tree(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["gh", "repo", "clone", repo, str(destination), "--", "--depth=1", f"--revision={revision}"],
        capture_output=True,
        encoding="utf-8",
        text=True,
        check=True,
    )


def _fetch_with_git(repo: str, revision: str, destination: Path) -> None:
    if destination.exists():
        remove_tree(destination)
    destination.mkdir(parents=True)
    steps: list[list[str]] = [
        ["init", "--quiet"],
        ["fetch", "--quiet", "--depth=1", f"https://github.com/{repo}.git", revision],
        ["checkout", "--quiet", "FETCH_HEAD"],
    ]
    try:
        for step in steps:
            subprocess.run(["git", "-C", str(destination), *step], capture_output=True, encoding="utf-8", text=True, check=True)
    except subprocess.CalledProcessError as e:
        logger.exception(f"Cloning {repo} @ {revision} failed: {e.stderr}")
        raise
