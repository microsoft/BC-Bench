import json
import logging
import re
from collections import Counter
from collections.abc import Iterator, Sequence
from pathlib import Path

from bcbench_core.agent.metrics import AgentMetrics

logger = logging.getLogger(__name__)

# Verified against the CLI's own "AI Credits" footer: 9613375000 nano-AIU renders as "AI Credits 9.61".
NANO_AIU_PER_AI_CREDIT = 1_000_000_000


def _as_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):  # bool is an int subclass
        return None
    return float(value)


def _milliseconds_to_seconds(value: object) -> float | None:
    milliseconds = _as_float(value)
    return None if milliseconds is None else milliseconds / 1000.0


# Tools whose label is refined by one of their arguments, e.g. `lsp:hover` or `skill:al-code-review`
_SUBLABEL_ARGUMENTS = {"lsp": "operation", "skill": "skill"}

# Characters that end a path embedded in a shell command or pattern
_PATH_END = re.compile(r"[\s'\"`;,|()<>*?{}\[\]]")


def _tool_label(data: dict[str, object]) -> str | None:
    tool_name = data.get("toolName")
    if not isinstance(tool_name, str) or not tool_name:
        return None
    if (argument := _SUBLABEL_ARGUMENTS.get(tool_name)) is not None:
        arguments = data.get("arguments")
        if isinstance(arguments, dict) and isinstance(arguments.get(argument), str):
            return f"{tool_name}:{arguments[argument]}"
    return tool_name


def _normalize_path(path: str) -> str:
    return path.replace("\\", "/")


def _strings(value: object) -> Iterator[str]:
    match value:
        case str():
            yield value
        case dict():
            for item in value.values():
                yield from _strings(item)
        case list():
            for item in value:
                yield from _strings(item)


def _plugin_access_labels(arguments: object, plugin_dirs: Sequence[Path]) -> set[str]:
    """Label a tool call that touches a loaded plugin's files as `plugin:<plugin>/<area>`.

    The area is the first two path segments under the plugin root (e.g. `microsoft/knowledge`),
    which tells a plugin's skill instructions apart from the content they consult.
    """
    roots = [(plugin_dir.name, re.compile(re.escape(_normalize_path(str(plugin_dir)).rstrip("/")) + r"(?=/|$|" + _PATH_END.pattern + ")", re.IGNORECASE)) for plugin_dir in plugin_dirs]
    labels: set[str] = set()
    for text in map(_normalize_path, _strings(arguments)):
        for name, root in roots:
            for match in root.finditer(text):
                relative = _PATH_END.split(text[match.end() :].lstrip("/"), maxsplit=1)[0]
                area = "/".join(segment for segment in relative.split("/")[:2] if segment)
                labels.add(f"plugin:{name}/{area}" if area else f"plugin:{name}")
    return labels


def parse_output(output_lines: Sequence[str], log_transcript: bool = False, plugin_dirs: Sequence[Path] = ()) -> tuple[AgentMetrics | None, str | None]:
    """Parse metrics and the agent's final response from `copilot --output-format=json` (JSONL) stdout.

    Relevant events (CLI 1.0.114):
        session.start: `data.reasoningEffort` is the session's reasoning effort.
        model.call_start: one per request sent to the model, so counting them yields the turn count; `data.model` is the model that served it.
        tool.execution_start: one per tool invocation, including sub-agent and MCP tool calls.
        session.usage_checkpoint: `data.totalNanoAiu` is cumulative for the session, so the last one wins.
        result: terminal event whose `usage` sits at the event root rather than under `data`.

    Args:
        output_lines: The CLI's JSONL stdout.
        log_transcript: Log the assistant's messages and tool calls while parsing.
        plugin_dirs: Loaded plugin folders; tool calls touching their files are counted as `plugin:<name>/<area>` tool usage.

    Returns:
        The parsed metrics (None when the stream carried none) and the agent's final response.
    """
    execution_time: float | None = None
    llm_duration: float | None = None
    ai_credits: float | None = None
    turn_count = 0
    model_calls: Counter[str] = Counter()
    reasoning_effort: str | None = None
    tool_usage: Counter[str] = Counter()
    response: str | None = None
    final_response: str | None = None

    for line_number, line in enumerate(output_lines, start=1):
        if not line.strip():
            continue

        try:
            event = json.loads(line)
        except json.JSONDecodeError as error:
            logger.warning(f"Skipping invalid JSON from Copilot CLI output at line {line_number}: {error}")
            continue

        if not isinstance(event, dict):
            logger.warning(f"Skipping non-object JSON from Copilot CLI output at line {line_number}")
            continue

        match event.get("type"):
            case "session.start":
                data = event.get("data")
                if isinstance(data, dict) and isinstance(effort := data.get("reasoningEffort"), str):
                    reasoning_effort = effort
            case "model.call_start":
                turn_count += 1
                data = event.get("data")
                if isinstance(data, dict) and isinstance(model := data.get("model"), str) and model:
                    model_calls[model] += 1
            case "tool.execution_start":
                data = event.get("data")
                if isinstance(data, dict) and (label := _tool_label(data)):
                    tool_usage[label] += 1
                    tool_usage.update(_plugin_access_labels(data.get("arguments"), plugin_dirs))
                    if log_transcript:
                        logger.info("Copilot tool: %s", label)
            case "assistant.message":
                data = event.get("data")
                if not isinstance(data, dict):
                    continue

                content = data.get("content")
                if isinstance(content, str) and content:
                    response = content
                    if log_transcript and content.strip():
                        logger.info("Copilot: %s", content.strip())
                    if data.get("phase") == "final_answer":
                        final_response = content
            case "session.usage_checkpoint":
                data = event.get("data")
                if not isinstance(data, dict):
                    continue

                total_nano_aiu = _as_float(data.get("totalNanoAiu"))
                if total_nano_aiu is not None:
                    ai_credits = total_nano_aiu / NANO_AIU_PER_AI_CREDIT
            case "result":
                usage = event.get("usage")
                if not isinstance(usage, dict):
                    continue

                execution_time = _milliseconds_to_seconds(usage.get("sessionDurationMs"))
                llm_duration = _milliseconds_to_seconds(usage.get("totalApiDurationMs"))

    metrics = None
    if execution_time is not None or llm_duration is not None or ai_credits is not None or turn_count:
        metrics = AgentMetrics(
            execution_time=execution_time,
            llm_duration=llm_duration,
            ai_credits=ai_credits,
            turn_count=turn_count or None,
            tool_usage=dict(tool_usage) or None,
            model_calls=dict(model_calls) or None,
            reasoning_effort=reasoning_effort,
        )
    else:
        logger.warning("No metrics found in Copilot JSON output")

    return metrics, final_response or response
