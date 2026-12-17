"""Judge all same-file candidates before assigning one-to-one code review matches."""

import json
import os
import re
from pathlib import Path

from bcbench_core.agent.copilot import CopilotOptions, invoke_copilot
from bcbench_core.exceptions import AgentError

from bcbench.config import get_config
from bcbench.dataset.codereview import ReviewComment
from bcbench.exceptions import LLMJudgeError
from bcbench.results.codereview import JudgedReview, assign_judged_candidates, candidate_review_pairs

_config = get_config()


_JUDGE_PROMPT_TEMPLATE = """
You are a code review evaluation judge. Your task is to determine whether pairs of code review comments identify the SAME underlying issue.

For each pair below, decide if the "Expected" and "Candidate" comments point to the same bug, concern, or code issue. Accept semantic matches — different wording is fine if it's the same problem.

{pairs_text}

Save your verdict to a JSON file at {result_path} using your file-writing tool. The file must contain ONLY a JSON array in this format:
[{{"pair": 1, "match": true, "reasoning": "brief explanation"}}, ...]

Include exactly one entry for every pair. Do not write any other files or prose.
"""


def _format_pair(index: int, expected: ReviewComment, generated: ReviewComment) -> str:
    return (
        f"Pair {index}:\n"
        f"  Expected: [{expected.severity_label}] {expected.file}:{expected.line_start}: {expected.body}\n"
        f"  Candidate: [{generated.severity_label}] {generated.file}:{generated.line_start}: {generated.body}"
    )


def _build_judge_prompt(pairs: list[tuple[ReviewComment, ReviewComment]], result_path: str) -> str:
    pairs_text = "\n\n".join(_format_pair(i + 1, exp, gen) for i, (exp, gen) in enumerate(pairs))
    return _JUDGE_PROMPT_TEMPLATE.format(pairs_text=pairs_text, result_path=result_path)


def _extract_json_array(text: str) -> str:
    decoder = json.JSONDecoder()
    result: str | None = None
    end = 0
    for token in re.finditer(r'[\[{}\]"]', text):
        if token.start() < end:
            continue
        # Decode whole values; never retry inside a malformed outer value.
        value, end = decoder.raw_decode(text, token.start())
        if not isinstance(value, list):
            raise LLMJudgeError(f"Judge result must be a JSON list, got {type(value).__name__}")
        # Compare all content, including types, but allow JSON formatting differences.
        candidate = json.dumps(value, sort_keys=True)
        if result is not None and candidate != result:
            raise LLMJudgeError("Judge output contains conflicting JSON arrays")
        result = candidate
    return result if result is not None else text.strip()


def _parse_judge_decisions(result_path: Path, num_pairs: int, stdout: str = "") -> list[bool | None]:
    raw_text = result_path.read_text(encoding="utf-8") if result_path.exists() else stdout
    if not raw_text.strip():
        raise LLMJudgeError(f"Judge produced no result file at {result_path} and no parseable output")

    try:
        raw = json.loads(_extract_json_array(raw_text))
    except (json.JSONDecodeError, OSError) as exc:
        raise LLMJudgeError(f"Judge result is unreadable or not valid JSON: {result_path}") from exc

    if not isinstance(raw, list):
        raise LLMJudgeError(f"Judge result must be a JSON list, got {type(raw).__name__}")

    results_by_pair: dict[int, bool] = {}
    for item in raw:
        if isinstance(item, dict) and "pair" in item and "match" in item:
            results_by_pair[item["pair"]] = bool(item["match"])

    # None marks a pair the judge returned no verdict for; scoring treats it as not confirmed.
    return [results_by_pair.get(i + 1) for i in range(num_pairs)]


def _decode_stream(stream: str | bytes | None) -> str:
    if stream is None:
        return ""
    if isinstance(stream, bytes):
        return stream.decode("utf-8", errors="replace")
    return stream


def _format_subprocess_output(exc: Exception, limit: int = 2000) -> str:
    parts: list[str] = []
    for label in ("stdout", "stderr"):
        text = _decode_stream(getattr(exc, label, None)).strip()
        if text:
            parts.append(f"\n--- {label} ---\n{text[-limit:]}")
    return "".join(parts)


def judge_review(
    expected_comments: list[ReviewComment],
    ignored_comments: list[ReviewComment],
    generated_comments: list[ReviewComment],
    work_dir: Path,
    model: str = _config.judge.code_review_model,
) -> JudgedReview:
    """Judge all expected and ignored candidates in one pass, then assign confirmed edges one-to-one.

    Maximize expected matches first, ignored matches second, and minimize line distance last.
    The fixed judge model is independent of the experiment model.

    Raises:
        LLMJudgeError: If the judge cannot run or produce a usable verdict.
    """
    pairs = candidate_review_pairs(expected_comments, ignored_comments, generated_comments)
    decisions = judge_decisions(pairs, work_dir, model=model)
    return assign_judged_candidates(expected_comments, ignored_comments, generated_comments, decisions)


def judge_verdicts(
    pairs: list[tuple[ReviewComment, ReviewComment]],
    work_dir: Path,
    model: str = _config.judge.code_review_model,
) -> list[bool]:
    """Run the semantic judge over comment pairs; a missing verdict counts as no match.

    Raises:
        LLMJudgeError: If the judge cannot run or produce a usable verdict.
    """
    return [decision is True for decision in judge_decisions(pairs, work_dir, model=model)]


def judge_decisions(
    pairs: list[tuple[ReviewComment, ReviewComment]],
    work_dir: Path,
    model: str = _config.judge.code_review_model,
) -> list[bool | None]:
    """Run the semantic judge over comment pairs and return one decision per pair, None where it gave no verdict.

    Raises:
        LLMJudgeError: If the judge cannot run or produce a usable verdict.
    """
    if not pairs:
        return []

    result_path = work_dir / _config.judge.result_file
    prompt = " ".join(_build_judge_prompt(pairs, _config.judge.result_file).split())

    try:
        _, final_response = invoke_copilot(
            prompt=prompt,
            model=model,
            work_dir=work_dir,
            timeout=60 * 60,
            env=os.environ,
            options=CopilotOptions(allow_all_tools=True),
        )
    except AgentError as exc:
        raise LLMJudgeError(f"Judge subprocess failed: {exc}{_format_subprocess_output(exc)}") from exc

    return _parse_judge_decisions(result_path, len(pairs), stdout=final_response)
