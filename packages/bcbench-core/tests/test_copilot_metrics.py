import json
from pathlib import Path

import pytest

from bcbench_core.agent.copilot.metrics import parse_output


def _json_line(data: dict[str, object]) -> str:
    return json.dumps(data)


def test_parse_output_collects_stable_json_metrics_and_final_response():
    output_lines = [
        _json_line({"type": "session.usage_checkpoint", "data": {"totalNanoAiu": 5000000000}}),
        _json_line({"type": "model.call_start", "data": {"turnId": "0"}}),
        _json_line({"type": "assistant.message", "data": {"content": "tool preamble"}}),
        _json_line({"type": "model.call_start", "data": {"turnId": "1"}}),
        _json_line(
            {
                "type": "assistant.message",
                "data": {"content": "done", "phase": "final_answer"},
            }
        ),
        _json_line({"type": "session.usage_checkpoint", "data": {"totalNanoAiu": 10827400000}}),
        _json_line(
            {
                "type": "result",
                "usage": {
                    "totalApiDurationMs": 3555,
                    "sessionDurationMs": 8632,
                },
            }
        ),
    ]

    metrics, response = parse_output(output_lines)

    assert metrics is not None
    assert metrics.execution_time == pytest.approx(8.632)
    assert metrics.llm_duration == pytest.approx(3.555)
    assert metrics.ai_credits == pytest.approx(10.8274)
    assert metrics.turn_count == 2
    assert metrics.prompt_tokens is None
    assert metrics.completion_tokens is None
    assert response == "done"


def test_parse_output_skips_invalid_json(caplog: pytest.LogCaptureFixture):
    metrics, _ = parse_output(
        [
            "not json",
            _json_line(
                {
                    "type": "result",
                    "usage": {"sessionDurationMs": 1000},
                }
            ),
        ]
    )

    assert metrics is not None
    assert metrics.execution_time == 1.0
    assert "Skipping invalid JSON from Copilot CLI output at line 1" in caplog.text


def test_parse_output_uses_last_message_when_no_final_answer():
    _, response = parse_output(
        [
            _json_line({"type": "assistant.message", "data": {"content": "first"}}),
            _json_line({"type": "assistant.message", "data": {"content": "second"}}),
        ]
    )

    assert response == "second"


def test_parse_output_empty():
    assert parse_output([]) == (None, None)


def test_parse_output_without_metrics():
    metrics, response = parse_output([_json_line({"type": "assistant.message", "data": {"content": "done"}})])

    assert metrics is None
    assert response == "done"


def test_parse_output_counts_tool_usage_from_stream():
    output_lines = [
        _json_line({"type": "model.call_start", "data": {"turnId": "0"}}),
        _json_line(
            {
                "type": "tool.execution_start",
                "data": {"toolName": "bc_data_query", "arguments": {}},
            }
        ),
        _json_line(
            {
                "type": "tool.execution_start",
                "data": {"toolName": "bc_data_query", "arguments": {}},
            }
        ),
        _json_line(
            {
                "type": "tool.execution_start",
                "data": {"toolName": "task", "arguments": {}},
            }
        ),
        _json_line(
            {
                "type": "tool.execution_start",
                "data": {"toolName": "view", "arguments": {"path": "x"}},
            }
        ),
    ]

    metrics, _ = parse_output(output_lines)

    assert metrics is not None
    assert metrics.tool_usage == {"bc_data_query": 2, "task": 1, "view": 1}


def test_parse_output_sublabels_lsp_operations():
    output_lines = [
        _json_line({"type": "model.call_start", "data": {"turnId": "0"}}),
        _json_line(
            {
                "type": "tool.execution_start",
                "data": {"toolName": "lsp", "arguments": {"operation": "hover"}},
            }
        ),
        _json_line(
            {
                "type": "tool.execution_start",
                "data": {"toolName": "lsp", "arguments": {"operation": "hover"}},
            }
        ),
        _json_line(
            {
                "type": "tool.execution_start",
                "data": {
                    "toolName": "lsp",
                    "arguments": {"operation": "findReferences"},
                },
            }
        ),
    ]

    metrics, _ = parse_output(output_lines)

    assert metrics is not None
    assert metrics.tool_usage == {"lsp:hover": 2, "lsp:findReferences": 1}


def test_parse_output_tool_usage_none_when_no_tools():
    metrics, _ = parse_output([_json_line({"type": "model.call_start", "data": {"turnId": "0"}})])

    assert metrics is not None
    assert metrics.tool_usage is None


def test_parse_output_sublabels_skills():
    metrics, _ = parse_output(
        [
            _json_line({"type": "model.call_start", "data": {"turnId": "0"}}),
            _json_line({"type": "tool.execution_start", "data": {"toolName": "skill", "arguments": {"skill": "al-knowledge"}}}),
        ]
    )

    assert metrics is not None
    assert metrics.tool_usage == {"skill:al-knowledge": 1}


def test_parse_output_counts_plugin_file_access_by_area(tmp_path: Path):
    plugin_dir = tmp_path / "BCQuality"
    windows_root = str(plugin_dir).replace("/", "\\")
    output_lines = [
        _json_line({"type": "model.call_start", "data": {"turnId": "0"}}),
        _json_line({"type": "tool.execution_start", "data": {"toolName": "view", "arguments": {"path": f"{plugin_dir}/skills/entry.md"}}}),
        _json_line({"type": "tool.execution_start", "data": {"toolName": "view", "arguments": {"path": f"{windows_root}\\microsoft\\knowledge\\performance\\a.md"}}}),
        _json_line({"type": "tool.execution_start", "data": {"toolName": "rg", "arguments": {"pattern": "x", "paths": [str(plugin_dir)]}}}),
        _json_line({"type": "tool.execution_start", "data": {"toolName": "powershell", "arguments": {"command": f"& '{plugin_dir}/tools/Build-KnowledgeIndex.ps1' -Path '{plugin_dir}/microsoft'"}}}),
        _json_line({"type": "tool.execution_start", "data": {"toolName": "view", "arguments": {"path": f"{plugin_dir}-other/skills/entry.md"}}}),
    ]

    metrics, _ = parse_output(output_lines, plugin_dirs=(plugin_dir,))

    assert metrics is not None
    assert metrics.tool_usage == {
        "view": 3,
        "rg": 1,
        "powershell": 1,
        "plugin:BCQuality/skills/entry.md": 1,
        "plugin:BCQuality/microsoft/knowledge": 1,
        "plugin:BCQuality": 1,
        "plugin:BCQuality/tools/Build-KnowledgeIndex.ps1": 1,
        "plugin:BCQuality/microsoft": 1,
    }


def test_parse_output_records_observed_model_settings():
    metrics, _ = parse_output(
        [
            _json_line({"type": "session.start", "data": {"selectedModel": "gpt-5.6-luna", "reasoningEffort": "medium"}}),
            _json_line({"type": "model.call_start", "data": {"turnId": "0", "model": "gpt-5.6-luna"}}),
            _json_line({"type": "model.call_start", "data": {"turnId": "1", "model": "gpt-5.6-luna"}}),
            _json_line({"type": "model.call_start", "data": {"turnId": "2", "model": "claude-haiku-4.5"}}),
        ]
    )

    assert metrics is not None
    assert metrics.model_calls == {"gpt-5.6-luna": 2, "claude-haiku-4.5": 1}
    assert metrics.reasoning_effort == "medium"
    assert metrics.turn_count == 3


def test_parse_output_logs_readable_transcript(caplog: pytest.LogCaptureFixture):
    caplog.set_level("INFO")

    parse_output(
        [
            _json_line({"type": "assistant.message", "data": {"content": "Inspecting the implementation."}}),
            _json_line({"type": "tool.execution_start", "data": {"toolCallId": "call-1", "toolName": "rg"}}),
            _json_line({"type": "assistant.message", "data": {"content": "Done.", "phase": "final_answer"}}),
        ],
        log_transcript=True,
    )

    assert "Copilot: Inspecting the implementation." in caplog.messages
    assert "Copilot tool: rg" in caplog.messages
    assert "Copilot: Done." in caplog.messages


def test_parse_output_skips_malformed_events():
    metrics, response = parse_output(
        [
            "",
            "[1, 2]",
            _json_line({"type": "tool.execution_start", "data": {"toolName": ""}}),
            _json_line({"type": "assistant.message", "data": "not an object"}),
            _json_line({"type": "session.usage_checkpoint", "data": "not an object"}),
            _json_line({"type": "result", "usage": "not an object"}),
            _json_line({"type": "model.call_start", "data": {}}),
        ]
    )

    assert metrics is not None
    assert metrics.turn_count == 1
    assert metrics.tool_usage is None
    assert response is None
