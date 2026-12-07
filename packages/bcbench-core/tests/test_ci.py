import json
import re

import pytest

from bcbench_core.ci import AzurePipelines, GitHubActions, job_matrix, log_group, write_step_outputs


def test_github_actions_step_outputs_append_to_the_output_file(tmp_path):
    output_file = tmp_path / "output"
    output_file.write_text("earlier=kept\n", encoding="utf-8")

    write_step_outputs(GitHubActions(output_file=output_file), {"entries": '["a"]', "count": "1"})

    assert output_file.read_text(encoding="utf-8") == 'earlier=kept\nentries=["a"]\ncount=1\n'


def test_azure_pipelines_step_outputs_are_escaped_output_variables(capsys):
    write_step_outputs(AzurePipelines(), {"rate": "100%"})

    assert capsys.readouterr().out == "##vso[task.setvariable variable=rate;isOutput=true]100%AZP25\n"


def test_step_outputs_reject_multiline_values(tmp_path):
    with pytest.raises(ValueError, match="single-line: notes"):
        write_step_outputs(GitHubActions(output_file=tmp_path / "output"), {"notes": "a\nb"})


def test_azure_pipelines_job_matrix_names_every_job_validly_and_uniquely():
    values = ["owner__repo-1", "owner__repo_1", "café-1", "x" * 200]

    matrix = json.loads(job_matrix(AzurePipelines(), values, "EntryId"))

    assert [configuration["EntryId"] for configuration in matrix.values()] == values
    assert all(re.fullmatch(r"[A-Za-z0-9_]{1,100}", name) for name in matrix)


def test_github_actions_job_matrix_is_the_list_of_values(tmp_path):
    assert json.loads(job_matrix(GitHubActions(output_file=tmp_path / "output"), ["a", "b"], "EntryId")) == ["a", "b"]


def test_azure_pipelines_log_group_closes_when_the_block_fails(capsys):
    with pytest.raises(RuntimeError), log_group(AzurePipelines(), "entry"):
        raise RuntimeError

    assert capsys.readouterr().out == "##[group]entry\n##[endgroup]\n"


def test_log_group_outside_ci_prints_nothing(capsys):
    with log_group(None, "entry"):
        pass

    assert capsys.readouterr().out == ""
