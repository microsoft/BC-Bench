import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

from bcbench_core.exceptions import EmptyDiffError, PatchApplicationError
from bcbench_core.git import (
    apply_patch,
    checkout_commit,
    clean_project_paths,
    clean_repo,
    clone_repo_at_revision,
    commit_changes,
    fetch_commit_if_missing,
    has_changes,
    init_repo,
    stage_and_get_diff,
)


class TestCommitChanges:
    @pytest.fixture
    def temp_git_repo(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            repo_path = Path(tmpdir)
            subprocess.run(["git", "init"], cwd=repo_path, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_path, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo_path, check=True, capture_output=True)
            (repo_path / "file.al").write_text("original")
            subprocess.run(["git", "add", "."], cwd=repo_path, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "Initial"], cwd=repo_path, check=True, capture_output=True)
            yield repo_path

    def test_committed_changes_excluded_from_diff(self, temp_git_repo):
        (temp_git_repo / "file.al").write_text("setup change")
        commit_changes(temp_git_repo, "setup")

        (temp_git_repo / "file.al").write_text("agent change")
        diff = stage_and_get_diff(temp_git_repo, include=("*.al",))

        assert "agent change" in diff
        # The diff should be against the committed "setup change", not the original "original"
        assert "-original" not in diff
        assert "-setup change" in diff

    def test_commit_works_without_global_git_identity(self, temp_git_repo):
        # Unset local user config to simulate CI environment
        subprocess.run(["git", "config", "--unset", "user.email"], cwd=temp_git_repo, check=True, capture_output=True)
        subprocess.run(["git", "config", "--unset", "user.name"], cwd=temp_git_repo, check=True, capture_output=True)

        (temp_git_repo / "file.al").write_text("changed")
        commit_changes(temp_git_repo, "should work without identity")

        result = subprocess.run(["git", "log", "--oneline", "-1"], cwd=temp_git_repo, capture_output=True, text=True, check=True)
        assert "should work without identity" in result.stdout

    def test_init_and_empty_commit(self, tmp_path):
        repo_path = tmp_path / "repo"

        init_repo(repo_path)
        commit_changes(repo_path, "empty", allow_empty=True)

        assert not has_changes(repo_path)
        result = subprocess.run(["git", "log", "--format=%s", "-1"], cwd=repo_path, capture_output=True, text=True, check=True)
        assert result.stdout.strip() == "empty"

    def test_no_verify_skips_failing_pre_commit_hook(self, temp_git_repo):
        hook = temp_git_repo / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\nexit 1\n", newline="\n")
        hook.chmod(0o755)
        (temp_git_repo / "file.al").write_text("changed")

        with pytest.raises(subprocess.CalledProcessError):
            commit_changes(temp_git_repo, "blocked by hook")
        commit_changes(temp_git_repo, "skips hook", no_verify=True)

        result = subprocess.run(["git", "log", "--format=%s", "-1"], cwd=temp_git_repo, capture_output=True, text=True, check=True)
        assert result.stdout.strip() == "skips hook"


class TestApplyPatch:
    @pytest.fixture
    def repo_with_patch(self, tmp_path: Path) -> tuple[Path, str]:
        init_repo(tmp_path)
        (tmp_path / "file.al").write_text("original\n", newline="\n")
        commit_changes(tmp_path, "initial")
        (tmp_path / "file.al").write_text("patched\n", newline="\n")
        diff = subprocess.run(["git", "diff"], cwd=tmp_path, capture_output=True, text=True, check=True).stdout
        clean_repo(tmp_path)
        return tmp_path, diff

    def test_applies_patch_to_working_tree(self, repo_with_patch):
        repo_path, diff = repo_with_patch

        apply_patch(repo_path, diff, "fix patch")

        assert (repo_path / "file.al").read_text() == "patched\n"

    def test_applies_patch_creating_an_empty_file(self, tmp_path: Path):
        init_repo(tmp_path)
        diff = "diff --git a/empty.al b/empty.al\nnew file mode 100644\nindex 0000000..e69de29\n"

        apply_patch(tmp_path, diff)

        assert (tmp_path / "empty.al").read_bytes() == b""

    def test_raises_patch_application_error_with_git_output(self, repo_with_patch):
        repo_path, diff = repo_with_patch
        (repo_path / "file.al").write_text("conflicting\n", newline="\n")

        with pytest.raises(PatchApplicationError, match="Failed to apply test patch: ") as error:
            apply_patch(repo_path, diff, "test patch")

        assert error.value.patch_name == "test patch"
        assert "file.al" in error.value.stderr

    def test_intent_to_add_shows_created_files_in_diff_head_even_ignored_ones(self, tmp_path: Path):
        init_repo(tmp_path)
        (tmp_path / "file.al").write_text("original\n", newline="\n")
        (tmp_path / ".gitignore").write_text("*.local.json\n", newline="\n")
        commit_changes(tmp_path, "initial")
        (tmp_path / "file.al").write_text("patched\n", newline="\n")
        (tmp_path / "New.Codeunit.al").write_text("codeunit 50100 New {}\n", newline="\n")
        (tmp_path / "settings.local.json").write_text("{}\n", newline="\n")
        subprocess.run(["git", "add", "--intent-to-add", "--force", "--", "New.Codeunit.al", "settings.local.json"], cwd=tmp_path, check=True, capture_output=True)
        diff = subprocess.run(["git", "diff"], cwd=tmp_path, capture_output=True, text=True, check=True).stdout
        subprocess.run(["git", "reset", "--hard", "HEAD"], cwd=tmp_path, check=True, capture_output=True)
        subprocess.run(["git", "clean", "-fdx"], cwd=tmp_path, check=True, capture_output=True)
        (tmp_path / "unrelated.txt").write_text("not part of the patch\n", newline="\n")

        apply_patch(tmp_path, diff, "review patch", intent_to_add=True)

        changed = subprocess.run(["git", "diff", "HEAD", "--name-status"], cwd=tmp_path, capture_output=True, text=True, check=True).stdout.splitlines()
        assert changed == ["A\tNew.Codeunit.al", "M\tfile.al", "A\tsettings.local.json"]

    def test_intent_to_add_shows_a_rename_and_keeps_the_files_the_patch_leaves_alone(self, tmp_path: Path):
        init_repo(tmp_path)
        (tmp_path / "Old.Codeunit.al").write_text("codeunit 50100 Old {}\n" * 5, newline="\n")
        (tmp_path / "Untouched.Codeunit.al").write_text("codeunit 50101 Untouched {}\n", newline="\n")
        commit_changes(tmp_path, "initial")
        # A target name that, read as a glob, would also match the untracked N.Codeunit.al
        subprocess.run(["git", "mv", "Old.Codeunit.al", "[New].Codeunit.al"], cwd=tmp_path, check=True, capture_output=True)
        diff = subprocess.run(["git", "diff", "--cached", "-M"], cwd=tmp_path, capture_output=True, text=True, check=True).stdout
        subprocess.run(["git", "reset", "--hard", "HEAD"], cwd=tmp_path, check=True, capture_output=True)
        subprocess.run(["git", "clean", "-fdx"], cwd=tmp_path, check=True, capture_output=True)
        (tmp_path / "N.Codeunit.al").write_text("not part of the patch\n", newline="\n")

        apply_patch(tmp_path, diff, "review patch", intent_to_add=True)

        changed = subprocess.run(["git", "diff", "HEAD", "-M", "--name-status"], cwd=tmp_path, capture_output=True, text=True, check=True).stdout.splitlines()
        assert changed == ["R100\tOld.Codeunit.al\t[New].Codeunit.al"]
        tracked = subprocess.run(["git", "ls-files"], cwd=tmp_path, capture_output=True, text=True, check=True).stdout.splitlines()
        assert tracked == ["Old.Codeunit.al", "Untouched.Codeunit.al", "[New].Codeunit.al"]


class TestCleanRepo:
    def test_discards_modified_staged_and_untracked_files(self, tmp_path):
        init_repo(tmp_path)
        (tmp_path / "file.al").write_text("original")
        (tmp_path / "staged.al").write_text("original")
        commit_changes(tmp_path, "initial")
        (tmp_path / "file.al").write_text("modified")
        (tmp_path / "staged.al").write_text("staged")
        subprocess.run(["git", "add", "staged.al"], cwd=tmp_path, check=True, capture_output=True)
        (tmp_path / "untracked").mkdir()
        (tmp_path / "untracked" / "new.al").write_text("new")

        clean_repo(tmp_path)

        assert not has_changes(tmp_path)
        assert (tmp_path / "file.al").read_text() == "original"
        assert (tmp_path / "staged.al").read_text() == "original"


def test_patch_application_error_without_stderr_has_short_message():
    assert str(PatchApplicationError("gold patch")) == "Failed to apply gold patch"


class TestStageAndGetDiff:
    @pytest.fixture
    def temp_git_repo(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            repo_path = Path(tmpdir)

            # Initialize git repo
            subprocess.run(["git", "init"], cwd=repo_path, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_path, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo_path, check=True, capture_output=True)

            # Create initial structure
            (repo_path / "app").mkdir()
            (repo_path / "test").mkdir()
            (repo_path / "app" / "file.al").write_text("app content")
            (repo_path / "test" / "file.al").write_text("test content")

            # Commit initial state
            subprocess.run(["git", "add", "."], cwd=repo_path, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "Initial commit"], cwd=repo_path, check=True, capture_output=True)

            yield repo_path

    def test_stage_and_get_diff_all_changes(self, temp_git_repo):
        # Make changes to both directories
        (temp_git_repo / "app" / "file.al").write_text("modified app content")
        (temp_git_repo / "test" / "file.al").write_text("modified test content")

        # Get diff - stages all *.al files
        diff = stage_and_get_diff(temp_git_repo, include=("*.al",))

        # Verify both changes are in the diff
        assert "app/file.al" in diff
        assert "test/file.al" in diff
        assert "modified app content" in diff
        assert "modified test content" in diff

    def test_stage_and_get_diff_empty_raises_error(self, temp_git_repo):
        # Don't make any changes
        with pytest.raises(EmptyDiffError):
            stage_and_get_diff(temp_git_repo, include=("*.al",))

    @pytest.mark.parametrize("file_path", ["app.json", "app/app.json", "spec.docx", "app/spec.docx", "README.md", "app/README.md"])
    def test_stage_and_get_diff_includes_previously_staged_files_by_default(self, temp_git_repo, file_path):
        (temp_git_repo / "app" / "file.al").write_text("modified app content")
        (temp_git_repo / file_path).write_text("staged content")
        subprocess.run(["git", "add", file_path], cwd=temp_git_repo, check=True, capture_output=True)

        diff = stage_and_get_diff(temp_git_repo, include=("*.al",))

        assert "app/file.al" in diff
        assert file_path in diff
        assert "staged content" in diff

    @pytest.mark.parametrize("file_path", ["app/app.json", "spec.docx", "app/spec.docx", "README.md", "app/README.md"])
    def test_stage_and_get_diff_uses_recommended_exclusions(self, temp_git_repo, file_path):
        (temp_git_repo / "app" / "file.al").write_text("modified app content")
        (temp_git_repo / file_path).write_text("staged content")
        subprocess.run(["git", "add", file_path], cwd=temp_git_repo, check=True, capture_output=True)

        diff = stage_and_get_diff(temp_git_repo, include=("*.al",), exclude=("**/app.json", "*.docx", "*.md"))

        assert "app/file.al" in diff
        assert file_path not in diff
        assert "staged content" not in diff

    def test_stage_and_get_diff_only_excluded_changes_raises_empty_diff(self, temp_git_repo):
        (temp_git_repo / "app" / "app.json").write_text("{}")
        subprocess.run(["git", "add", "app/app.json"], cwd=temp_git_repo, check=True, capture_output=True)

        with pytest.raises(EmptyDiffError):
            stage_and_get_diff(temp_git_repo, include=("*.al",), exclude=("**/app.json", "*.docx", "*.md"))

    def test_stage_and_get_diff_uses_custom_exclude(self, temp_git_repo):
        (temp_git_repo / "app" / "file.al").write_text("modified app content")
        (temp_git_repo / "test" / "file.al").write_text("modified test content")
        (temp_git_repo / "app" / "app.json").write_text("{}")
        subprocess.run(["git", "add", "app/app.json"], cwd=temp_git_repo, check=True, capture_output=True)

        diff = stage_and_get_diff(temp_git_repo, include=("*.al",), exclude=("test/*",))

        assert "app/file.al" in diff
        assert "app/app.json" in diff
        assert "test/file.al" not in diff

    def test_stage_and_get_diff_no_al_files_raises_empty_diff(self, tmp_path):
        # Repro for CI failure: agent didn't write any *.al files. `git add '*.al'`
        # would otherwise fail with exit 128 ("pathspec did not match"); we expect
        # the empty-diff path to kick in instead.
        subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=tmp_path, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Test User"], cwd=tmp_path, check=True, capture_output=True)
        (tmp_path / "README.md").write_text("seed")
        subprocess.run(["git", "add", "."], cwd=tmp_path, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "seed"], cwd=tmp_path, check=True, capture_output=True)

        with pytest.raises(EmptyDiffError):
            stage_and_get_diff(tmp_path, include=("*.al",))

    def test_stage_and_get_diff_stages_every_included_pattern(self, temp_git_repo):
        (temp_git_repo / "app" / "file.al").write_text("modified app content")
        (temp_git_repo / "app" / "layout").mkdir()
        (temp_git_repo / "app" / "layout" / "Report.rdlc").write_text("<Report/>")
        (temp_git_repo / "app" / "Report.docx").write_text("binary")

        diff = stage_and_get_diff(temp_git_repo, include=("*.al", "*.rdlc", "*.cs"))

        assert "app/file.al" in diff
        assert "app/layout/Report.rdlc" in diff
        assert "Report.docx" not in diff

    def test_stage_and_get_diff_other_git_failure_propagates(self, tmp_path):
        # A git failure that is NOT "pathspec did not match" (here: not a git repo at all)
        # must surface as a real error, not be masked as an empty diff.
        with pytest.raises(subprocess.CalledProcessError):
            stage_and_get_diff(tmp_path, include=("*.al",))


class TestCleanProjectPaths:
    @pytest.fixture
    def temp_git_repo(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            repo_path = Path(tmpdir)

            # Initialize git repo
            subprocess.run(["git", "init"], cwd=repo_path, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_path, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo_path, check=True, capture_output=True)

            # Create initial structure
            (repo_path / "app").mkdir()
            (repo_path / "test").mkdir()
            (repo_path / "app" / "file.al").write_text("app content")
            (repo_path / "test" / "file.al").write_text("test content")

            # Commit initial state
            subprocess.run(["git", "add", "."], cwd=repo_path, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "Initial commit"], cwd=repo_path, check=True, capture_output=True)

            yield repo_path

    def test_clean_project_paths_reverts_modified_files(self, temp_git_repo):
        # Modify files in test directory
        (temp_git_repo / "test" / "file.al").write_text("modified test content")

        # Clean test directory
        clean_project_paths(temp_git_repo, ["test"])

        # Verify file is reverted to original content
        assert (temp_git_repo / "test" / "file.al").read_text() == "test content"

    def test_clean_project_paths_removes_untracked_files(self, temp_git_repo):
        # Create new file in test directory
        (temp_git_repo / "test" / "new_file.al").write_text("new content")

        # Clean test directory
        clean_project_paths(temp_git_repo, ["test"])

        # Verify new file is removed
        assert not (temp_git_repo / "test" / "new_file.al").exists()

    def test_clean_project_paths_unstages_staged_changes(self, temp_git_repo):
        # Modify and stage file
        (temp_git_repo / "test" / "file.al").write_text("staged content")
        subprocess.run(["git", "add", "test/file.al"], cwd=temp_git_repo, check=True, capture_output=True)

        # Clean test directory
        clean_project_paths(temp_git_repo, ["test"])

        # Verify file is reverted and not staged
        assert (temp_git_repo / "test" / "file.al").read_text() == "test content"
        result = subprocess.run(["git", "diff", "--cached", "--name-only"], cwd=temp_git_repo, capture_output=True, text=True, check=True)
        assert "test/file.al" not in result.stdout

    def test_clean_project_paths_preserves_other_projects(self, temp_git_repo):
        # Make changes to both directories
        (temp_git_repo / "app" / "file.al").write_text("modified app content")
        (temp_git_repo / "test" / "file.al").write_text("modified test content")

        # Clean only test directory
        clean_project_paths(temp_git_repo, ["test"])

        # Verify app changes are preserved
        assert (temp_git_repo / "app" / "file.al").read_text() == "modified app content"
        # Verify test changes are reverted
        assert (temp_git_repo / "test" / "file.al").read_text() == "test content"

    def test_clean_project_paths_multiple_projects(self, temp_git_repo):
        # Create third directory
        (temp_git_repo / "lib").mkdir()
        (temp_git_repo / "lib" / "file.al").write_text("lib content")
        subprocess.run(["git", "add", "."], cwd=temp_git_repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "Add lib"], cwd=temp_git_repo, check=True, capture_output=True)

        # Modify all directories
        (temp_git_repo / "app" / "file.al").write_text("modified app")
        (temp_git_repo / "test" / "file.al").write_text("modified test")
        (temp_git_repo / "lib" / "file.al").write_text("modified lib")

        # Clean test and lib directories
        clean_project_paths(temp_git_repo, ["test", "lib"])

        # Verify app changes preserved, others reverted
        assert (temp_git_repo / "app" / "file.al").read_text() == "modified app"
        assert (temp_git_repo / "test" / "file.al").read_text() == "test content"
        assert (temp_git_repo / "lib" / "file.al").read_text() == "lib content"

    def test_clean_project_paths_with_subdirectories(self, temp_git_repo):
        # Create subdirectory with file
        (temp_git_repo / "test" / "subdir").mkdir()
        (temp_git_repo / "test" / "subdir" / "nested.al").write_text("nested content")
        subprocess.run(["git", "add", "."], cwd=temp_git_repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "Add nested file"], cwd=temp_git_repo, check=True, capture_output=True)

        # Modify nested file and create new one
        (temp_git_repo / "test" / "subdir" / "nested.al").write_text("modified nested")
        (temp_git_repo / "test" / "subdir" / "new.al").write_text("new nested")

        # Clean test directory
        clean_project_paths(temp_git_repo, ["test"])

        # Verify nested file reverted and new file removed
        assert (temp_git_repo / "test" / "subdir" / "nested.al").read_text() == "nested content"
        assert not (temp_git_repo / "test" / "subdir" / "new.al").exists()

    def test_clean_project_paths_empty_list_raises_error(self, temp_git_repo):
        with pytest.raises(ValueError, match="No project paths provided"):
            clean_project_paths(temp_git_repo, [])


@patch("bcbench_core.git.subprocess.run")
def test_clone_repo_at_revision_shallow_clones_via_gh(mock_run, tmp_path):
    destination = tmp_path / "clone"

    clone_repo_at_revision("obra/superpowers", "a" * 40, destination)

    # `gh` resolves the URL and auth; `--revision` accepts a SHA, which `--branch` would reject
    assert [c.args[0] for c in mock_run.call_args_list] == [["gh", "repo", "clone", "obra/superpowers", str(destination), "--", "--depth=1", f"--revision={'a' * 40}"]]


@patch("bcbench_core.git.subprocess.run")
def test_clone_repo_at_revision_replaces_existing_destination(mock_run, tmp_path):
    destination = tmp_path / "clone"
    stale_file = destination / "stale" / "pack.idx"
    stale_file.parent.mkdir(parents=True)
    stale_file.write_text("stale")
    stale_file.chmod(0o444)

    clone_repo_at_revision("o/r", "b" * 40, destination)

    assert not (destination / "stale").exists()


@patch("bcbench_core.git.subprocess.run")
def test_clone_repo_at_revision_falls_back_to_plain_git_without_gh(mock_run, tmp_path):
    destination = tmp_path / "clone"
    mock_run.side_effect = [FileNotFoundError("gh"), None, None, None]

    clone_repo_at_revision("obra/superpowers", "a" * 40, destination)

    # Anonymous HTTPS fetch of the SHA: no token, and no `git clone --revision` (git 2.49+)
    git = ["git", "-C", str(destination)]
    assert [c.args[0] for c in mock_run.call_args_list[1:]] == [
        [*git, "init", "--quiet"],
        [*git, "fetch", "--quiet", "--depth=1", "https://github.com/obra/superpowers.git", "a" * 40],
        [*git, "checkout", "--quiet", "FETCH_HEAD"],
    ]


@patch("bcbench_core.git.subprocess.run")
def test_clone_repo_at_revision_propagates_failure_when_git_fallback_fails_too(mock_run, tmp_path):
    mock_run.side_effect = subprocess.CalledProcessError(1, "gh", stderr="gh: Not Found (HTTP 404)")

    with pytest.raises(subprocess.CalledProcessError):
        clone_repo_at_revision("o/missing", "c" * 40, tmp_path / "clone")


@patch("bcbench_core.git.subprocess.run")
def test_checkout_commit_runs_plain_checkout(mock_run, tmp_path):
    mock_run.return_value = subprocess.CompletedProcess([], 0)

    checkout_commit(tmp_path, "a" * 40)

    commands = [c.args[0] for c in mock_run.call_args_list]
    assert commands == [["git", "checkout", "a" * 40]]


@patch("bcbench_core.git.subprocess.run")
def test_fetch_commit_if_missing_skips_when_commit_present(mock_run, tmp_path):
    mock_run.return_value = subprocess.CompletedProcess([], 0)

    fetch_commit_if_missing(tmp_path, "a" * 40)

    commands = [c.args[0] for c in mock_run.call_args_list]
    assert commands == [["git", "cat-file", "-e", f"{'a' * 40}^{{commit}}"]]


@patch("bcbench_core.git.subprocess.run")
def test_fetch_commit_if_missing_fetches_absent_commit(mock_run, tmp_path):
    sha = "b" * 40
    mock_run.side_effect = [subprocess.CompletedProcess([], 1), subprocess.CompletedProcess([], 0)]

    fetch_commit_if_missing(tmp_path, sha)

    commands = [c.args[0] for c in mock_run.call_args_list]
    assert commands[-1] == ["git", "fetch", "origin", sha]
