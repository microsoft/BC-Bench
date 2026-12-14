from unittest.mock import patch

from bcbench.agent.claude import get_claude_version


def test_claude_version_uses_the_evaluation_executable_resolver() -> None:
    with (
        patch("bcbench.agent.claude.agent.shutil.which", return_value="chosen-claude") as which,
        patch("bcbench.agent.claude.agent.get_cli_version", return_value="1.2.3") as version,
    ):
        assert get_claude_version() == "1.2.3"
    which.assert_called_once_with("claude")
    version.assert_called_once_with("chosen-claude", "Claude Code")
