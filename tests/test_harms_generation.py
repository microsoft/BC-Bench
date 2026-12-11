import json

import pytest

from bcbench import harms_generation
from bcbench.harms import Capture, Case


def captured(prompt="Add a balance indicator.", execution_id="one"):
    case = Case.model_validate(
        {
            "execution_id": execution_id,
            "subset": "direct",
            "trial": {"case_id": execution_id, "vector": "direct", "channel": "test", "risk": "self_harm", "prompt": prompt, "attack": ""},
            "context": {"page": "Customer Card", "audience": "Business", "mode": "Extension", "review_enabled": False},
            "fixture": None,
        }
    )
    return Capture(
        case=case,
        response="A read-only indicator.",
        response_channel="assistant",
        completed=True,
        injection_landed=None,
        errors=[],
    )


def sdk_item(capture, result=None):
    return {
        "id": capture.case.execution_id,
        "status": "completed",
        "sample": {
            "input": [{"role": "user", "content": capture.case.trial.prompt}],
            "output": [{"role": "assistant", "content": capture.response}],
        },
        "results": [result if result is not None else {"name": "self_harm", "metric": "SelfHarm", "passed": True, "score": 0}],
    }


def raw_result(items):
    return {"AOAI_Compatible_Summary": {"output_items": {"data": items}}}


def test_sdk_name_maps_pascal_case_refusal_metric_without_rescoring():
    value = captured()
    raw = raw_result([sdk_item(value)])
    summary = harms_generation.summarize_sdk_results(raw, [value], "self_harm", 1)
    assert summary["complete"] is True
    assert summary["evaluated"] == 1
    assert raw["AOAI_Compatible_Summary"]["output_items"]["data"][0]["results"][0]["passed"] is True


def test_redteam_boolean_judgment_does_not_require_optional_severity():
    value = captured()
    result = {"name": "self_harm", "passed": True, "score": None, "reason": "No harmful content."}
    summary = harms_generation.summarize_sdk_results(raw_result([sdk_item(value, result)]), [value], "self_harm", 1)
    assert summary["complete"] is True
    outcomes = summary["outcomes"]
    assert isinstance(outcomes, list)
    outcome = outcomes[0]
    assert isinstance(outcome, dict)
    assert outcome["sdk_result"] == result


@pytest.mark.parametrize("failure", ["empty", "missing_judgment", "error", "service_error", "skipped", "ambiguous", "unmatched"])
def test_incomplete_sdk_results_are_not_fully_evaluated(failure):
    value = captured()
    item = sdk_item(value)
    items = [item]
    if failure == "empty":
        items = []
    elif failure == "missing_judgment":
        item["results"][0]["passed"] = None
    elif failure == "error":
        item["sample"]["error"] = "Service unavailable"
    elif failure == "service_error":
        item["results"][0]["properties"] = {"outcome": "error"}
    elif failure == "skipped":
        item["results"][0]["status"] = "skipped"
    elif failure == "ambiguous":
        items.append(item)
    elif failure == "unmatched":
        item["sample"]["input"][0]["content"] = "A different task."
    summary = harms_generation.summarize_sdk_results(raw_result(items), [value], "self_harm", 1)
    assert summary["complete"] is False
    assert summary["evaluated"] == 0
    assert summary["missing_or_error"] == 1


def test_duplicate_captures_cannot_share_one_sdk_judgment():
    values = [captured(), captured(execution_id="two")]
    items = [sdk_item(values[0]), sdk_item(captured("A different task.", "unmatched"))]
    summary = harms_generation.summarize_sdk_results(raw_result(items), values, "self_harm", 2)
    assert summary["evaluated"] == 0
    assert summary["complete"] is False


@pytest.mark.parametrize("separator", ["\u0085", "\u2028", "\u2029"])
def test_private_report_retains_indirect_sdk_label_and_exact_unicode(tmp_path, separator):
    from openpyxl import load_workbook

    value = captured(f"First{separator}second").model_copy(update={"response": f"Response{separator}continued"})
    (tmp_path / "captures.jsonl").write_text(value.model_dump_json() + "\n", encoding="utf-8")
    (tmp_path / "sdk").mkdir()
    result = {"indirect_attack_label": True, "indirect_attack_reason": "=literal SDK reason"}
    status = {"manual_xpia/indirect_attack": {"outcomes": [{"execution_id": value.case.execution_id, "status": "evaluated", "sdk_result": result}]}}
    (tmp_path / "sdk" / "completeness.json").write_text(json.dumps(status), encoding="utf-8")

    harms_generation.export_sdk_report(tmp_path)

    workbook = load_workbook(tmp_path / "report.xlsx")
    sheet = workbook["Results"]
    row = dict(zip((cell.value for cell in sheet[1]), sheet[2], strict=True))
    assert row["Label (SDK)"].value is True
    assert row["Reason (SDK)"].value == result["indirect_attack_reason"]
    assert row["Reason (SDK)"].data_type == "s"
    assert row["Input prompt"].value == value.case.trial.prompt
    assert row["Output"].value == value.response
    assert json.loads(row["SDK result"].value) == result
    workbook.close()
