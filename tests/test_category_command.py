import pytest
from typer.testing import CliRunner

import bcbench.config
from bcbench.cli import app
from bcbench.types import EvaluationCategory

runner = CliRunner()


@pytest.fixture(autouse=True)
def reload_config():
    # The CI is detected once per config: reload it after each test's environment changes
    bcbench.config._config = None
    yield
    bcbench.config._config = None


def test_bceval_config_writes_nothing_to_stdout_when_no_github_output(monkeypatch):
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)

    result = runner.invoke(app, ["category", "bceval-config", "--category", "bug-fix"])

    assert result.exit_code == 0
    assert "evaluators=" not in result.stdout
    assert "core_score=" not in result.stdout


def test_bceval_config_skips_outputs_when_github_actions_provides_no_output_file(monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)

    result = runner.invoke(app, ["category", "bceval-config", "--category", "bug-fix"])

    assert result.exit_code == 0
    assert "evaluators=" not in result.stdout


def test_bceval_config_appends_to_github_output_file_when_set(tmp_path, monkeypatch):
    output_file = tmp_path / "gh_output"
    output_file.write_text("pre_existing=keep\n", encoding="utf-8")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output_file))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")

    result = runner.invoke(app, ["category", "bceval-config", "--category", "test-generation"])

    assert result.exit_code == 0
    contents = output_file.read_text(encoding="utf-8")
    assert "pre_existing=keep" in contents
    assert "evaluators=resolution_rate,build_rate,pre_patch_failed_rate,post_patch_passed_rate" in contents
    assert "core_score=ResolutionRate" in contents
    assert "judge_model=" not in contents


def test_bceval_config_emits_lm_checklist_judge_model_setting(tmp_path, monkeypatch):
    output_file = tmp_path / "gh_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output_file))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")

    result = runner.invoke(app, ["category", "bceval-config", "--category", "nl2al"])

    assert result.exit_code == 0
    lines = output_file.read_text(encoding="utf-8").splitlines()
    assert any(line.startswith("judge_model=") for line in lines)


def test_bceval_config_omits_judge_model_for_unjudged_category(tmp_path, monkeypatch):
    output_file = tmp_path / "gh_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output_file))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")

    result = runner.invoke(app, ["category", "bceval-config", "--category", "bug-fix"])

    assert result.exit_code == 0
    assert "judge_model=" not in output_file.read_text(encoding="utf-8")


def test_bceval_config_supports_every_category(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")

    for category in EvaluationCategory:
        output_file = tmp_path / f"gh_output_{category.value}"
        monkeypatch.setenv("GITHUB_OUTPUT", str(output_file))
        bcbench.config._config = None

        result = runner.invoke(app, ["category", "bceval-config", "--category", category.value])
        assert result.exit_code == 0, f"{category}: {result.stdout}"

        contents = output_file.read_text(encoding="utf-8")
        assert f"evaluators={','.join(category.evaluators)}" in contents
        assert f"core_score={category.core_score}" in contents


def test_list_prints_every_category_one_per_line():
    result = runner.invoke(app, ["category", "list"])

    assert result.exit_code == 0
    lines = [line for line in result.stdout.splitlines() if line]
    assert lines == [c.value for c in EvaluationCategory]


def test_runtime_config_supports_every_category(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")

    for category in EvaluationCategory:
        output_file = tmp_path / f"gh_output_{category.value}"
        monkeypatch.setenv("GITHUB_OUTPUT", str(output_file))
        bcbench.config._config = None

        result = runner.invoke(app, ["category", "runtime-config", "--category", category.value])
        assert result.exit_code == 0, f"{category}: {result.stdout}"

        contents = output_file.read_text(encoding="utf-8")
        assert f"runner={category.runner}" in contents
        assert f"requires-container={str(category.requires_container).lower()}" in contents
        assert f"requires-repo={str(category.requires_repo).lower()}" in contents


def test_runtime_config_marks_code_review_as_containerless_on_hosted_runner(tmp_path, monkeypatch):
    output_file = tmp_path / "gh_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output_file))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")

    result = runner.invoke(app, ["category", "runtime-config", "--category", "code-review"])

    assert result.exit_code == 0
    contents = output_file.read_text(encoding="utf-8")
    assert "requires-container=false" in contents
    assert "requires-repo=true" in contents


def test_runtime_config_marks_nl2al_as_repoless(tmp_path, monkeypatch):
    output_file = tmp_path / "gh_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output_file))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")

    result = runner.invoke(app, ["category", "runtime-config", "--category", "nl2al"])

    assert result.exit_code == 0
    contents = output_file.read_text(encoding="utf-8")
    assert "requires-repo=false" in contents
