import pytest
from pydantic import ValidationError

from bcbench.paths import SHARED_CONFIG_FILE
from bcbench.types import AgentConfig


def test_shipped_config_is_valid():
    AgentConfig.from_file(SHARED_CONFIG_FILE)


def test_absent_sections_are_disabled():
    config = AgentConfig.model_validate({})

    assert not config.instructions.enabled
    assert not config.skills.enabled
    assert not config.agents.enabled
    assert config.agents.name is None
    assert config.mcp.servers == ()


@pytest.mark.parametrize(
    "data",
    [
        pytest.param({"instructions": {"enabeld": True}}, id="misspelled-toggle-key"),
        pytest.param({"instructions": True}, id="toggle-section-not-a-mapping"),
        pytest.param({"skills": {"enabled": "yes"}}, id="toggle-string-not-bool"),
        pytest.param({"agents": {"enabled": 1}}, id="toggle-int-not-bool"),
        pytest.param({"prompt": {"include_project_paths": "true"}}, id="prompt-string-not-bool"),
        pytest.param({"instrucions": {"enabled": True}}, id="misspelled-section"),
        pytest.param({"mcp": {"server": []}}, id="misspelled-mcp-key"),
        pytest.param({"prompt": {"templates": {"bug-fix": "x"}}}, id="prompt-templates-key"),
    ],
)
def test_malformed_config_is_rejected(data):
    with pytest.raises(ValidationError):
        AgentConfig.model_validate(data)


@pytest.mark.parametrize(
    ("server", "expected_type"),
    [
        ({"name": "altool", "type": "http", "url": "http://localhost"}, "stdio"),
        ({"name": "bcmcp", "type": "stdio", "command": "bcmcp"}, "http"),
    ],
)
def test_reserved_mcp_server_requires_its_type(server, expected_type):
    with pytest.raises(ValidationError, match=f"must be of type '{expected_type}'"):
        AgentConfig.model_validate({"mcp": {"servers": [server]}})


def test_with_experiment_enables_named_plugins_and_skill_nudge():
    config = AgentConfig.model_validate(
        {
            "prompt": {"skill-nudge": {"text": "Consider your skills."}},
            "plugins": [{"name": "a", "source": "local", "path": "/a"}, {"name": "b", "source": "local", "path": "/b"}],
        }
    )

    experiment = config.with_experiment(["b"], skill_nudge=True)

    assert [entry.get("enabled", False) for entry in experiment.plugins] == [False, True]
    assert experiment.prompt.skill_nudge.enabled
    assert not config.prompt.skill_nudge.enabled


def test_with_experiment_rejects_unknown_plugin():
    with pytest.raises(ValueError, match="missing"):
        AgentConfig.model_validate({}).with_experiment(["missing"])


def test_with_experiment_rejects_skill_nudge_without_text():
    with pytest.raises(ValueError, match="skill nudge"):
        AgentConfig.model_validate({}).with_experiment(skill_nudge=True)


def test_shipped_config_selects_bcquality_with_skill_nudge():
    experiment = AgentConfig.from_file(SHARED_CONFIG_FILE).with_experiment(["BCQuality"], skill_nudge=True)

    assert [entry["name"] for entry in experiment.plugins if entry.get("enabled")] == ["BCQuality"]
    assert "skill" in experiment.prompt.skill_nudge.text
