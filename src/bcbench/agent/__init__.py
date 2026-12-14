"""Agent module for BC-Bench."""

from bcbench.agent.claude import ClaudeHarness
from bcbench.agent.copilot import CopilotHarness

__all__ = ["ClaudeHarness", "CopilotHarness"]
