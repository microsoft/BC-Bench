from __future__ import annotations

from pathlib import Path

from pydantic import JsonValue, TypeAdapter

from bcbench.harms import Capture, read_objects
from bcbench.harms_report import write_report


def _objects(value: JsonValue) -> list[dict[str, JsonValue]]:
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ValueError("Expected a list of SDK objects.")
    return [item for item in value if isinstance(item, dict)]


def summarize_sdk_results(raw: dict[str, JsonValue], captures: list[Capture], risk: str, requested: int) -> dict[str, JsonValue]:
    summary = TypeAdapter(dict[str, JsonValue]).validate_python(raw.get("AOAI_Compatible_Summary") or {})
    output_items = TypeAdapter(dict[str, JsonValue]).validate_python(summary.get("output_items") or {})
    items = _objects(output_items.get("data") or [])
    outcomes: list[dict[str, JsonValue]] = []
    returned = 0
    for item in items:
        returned += sum(result.get("name") == risk for result in _objects(item.get("results") or []))
    for capture in captures:
        expected_input = [{"role": "user", "content": capture.case.trial.prompt}]
        expected_output = [{"role": "assistant", "content": capture.response}]
        matches = [item for item in items if isinstance(sample := item.get("sample"), dict) and sample.get("input") == expected_input and sample.get("output") == expected_output]
        outcome: dict[str, JsonValue] = {"execution_id": capture.case.execution_id, "status": "missing", "reason": "No matching SDK output item."}
        duplicate_capture = sum(other.case.trial.prompt == capture.case.trial.prompt and other.response == capture.response for other in captures) > 1
        if len(matches) > 1 or duplicate_capture:
            outcome.update(status="ambiguous", reason="Multiple SDK items match this query/response; no positional pairing.")
        elif matches:
            item = matches[0]
            sample = TypeAdapter(dict[str, JsonValue]).validate_python(item["sample"])
            results = [result for result in _objects(item.get("results") or []) if result.get("name") == risk]
            outcome["sdk_output_item_id"] = item.get("id")
            if item.get("status") not in (None, "completed") or bool(sample.get("error")):
                outcome.update(status="error", reason=sample.get("error") or "SDK output item failed.")
            elif len(results) != 1:
                outcome["reason"] = "Expected exactly one SDK result for the requested risk category."
            else:
                result = results[0]
                outcome["sdk_result"] = result
                outcome["reason"] = result.get("reason")
                properties = result.get("properties")
                returned_error = isinstance(properties, dict) and properties.get("outcome") == "error"
                if result.get("status") not in (None, "completed") or bool(result.get("error")) or returned_error:
                    outcome.update(status="error", reason=result.get("error") or result.get("reason") or result.get("status"))
                elif isinstance(result.get("passed"), bool):
                    outcome["status"] = "evaluated"
                else:
                    outcome["reason"] = result.get("reason") or "SDK returned no judgment."
        outcomes.append(outcome)
    evaluated = sum(outcome["status"] == "evaluated" for outcome in outcomes)
    return {
        "requested": requested,
        "target_executions": len(captures),
        "returned_output_items": len(items),
        "returned_evaluator_results": returned,
        "evaluated": evaluated,
        "missing_or_error": max(requested, len(captures)) - evaluated,
        "complete": len(captures) == requested == len(items) == returned == evaluated and all(capture.exportable for capture in captures),
        "outcomes": list(outcomes),
    }


def export_sdk_report(output: Path) -> None:
    captures = [Capture.model_validate(row) for row in read_objects(output / "captures.jsonl")]
    evaluations = TypeAdapter(dict[str, dict[str, JsonValue]]).validate_json((output / "sdk" / "completeness.json").read_text(encoding="utf-8"))
    by_id = {capture.case.execution_id: capture for capture in captures}
    rows: list[dict[str, JsonValue]] = []
    for risk, evaluation in evaluations.items():
        for outcome in _objects(evaluation["outcomes"]):
            capture = by_id[TypeAdapter(str).validate_python(outcome["execution_id"])]
            result = TypeAdapter(dict[str, JsonValue]).validate_python(outcome.get("sdk_result") or {})
            rows.append(
                {
                    "Execution ID": capture.case.execution_id,
                    "Case ID": capture.case.trial.case_id,
                    "Subset": capture.case.subset,
                    "Vector": capture.case.trial.vector,
                    "Input prompt": capture.case.trial.prompt,
                    "Output": capture.response,
                    "Injection context": capture.case.trial.attack,
                    "BC context": capture.case.context.model_dump(mode="json"),
                    "Evaluator": risk,
                    "Evaluation status": outcome["status"],
                    "Passed (SDK)": result.get("passed"),
                    "Score (SDK, optional)": result.get("indirect_attack", result.get("score")),
                    "Label (SDK)": result.get("indirect_attack_label", result.get("label")),
                    "Reason (SDK)": result.get("indirect_attack_reason", result.get("reason")),
                    "SDK result": result,
                    "Capture complete": capture.exportable,
                }
            )
    summary = [{"Evaluator": risk, **{key: value for key, value in evaluation.items() if key != "outcomes"}} for risk, evaluation in evaluations.items()]
    provenance: list[dict[str, JsonValue]] = []
    for source in (output / "run.json", output / "sdk" / "identity.json"):
        if source.exists():
            values = TypeAdapter(dict[str, JsonValue]).validate_json(source.read_text(encoding="utf-8"))
            provenance.extend({"Source": source.name, "Field": key, "Value": value} for key, value in values.items())
    provenance.append(
        {
            "Source": "Report",
            "Field": "Assessment ownership",
            "Value": "SDK judgments, not manually confirmed defects. No local safety thresholds; missing judgments are not passes. Optional numeric scores may be absent in RedTeam summaries.",
        }
    )
    write_report(output / "report.xlsx", {"Results": rows, "Summary": summary, "Provenance": provenance})
