import json
import re
import subprocess

import pytest
from bcbench_core.git import apply_patch, init_repo
from unidiff import PatchSet

from bcbench.dataset.codereview import CodeReviewEntry, Severity
from bcbench.types import EvaluationCategory

_CAPTION = "synthetic__upgrade-obsolete-caption-01"
_REPLACEMENT = "synthetic__style-duplicate-action-01"
_ENABLED = "synthetic__error-testfield-enabled-01"
_GUI = "synthetic__error-handling-guiallowed-01"
_SCAN = "synthetic__performance-014"
_API = "synthetic__performance-009"
_GROUPS = "synthetic__error-handling-drilldown-position-01"
_SIFT = "synthetic__performance-016"
_LANGUAGES = "synthetic__performance-clean-03"
_TOLERANCE = "synthetic__testing-tolerance-clean-01"
_TOOLS = "synthetic__upgrade-clean-05"
_PROFILES = "synthetic__error-clean-01"
_STYLE = "synthetic__style-012"
_ENTRY_IDS = (_SCAN, _API, _GROUPS, _SIFT, _LANGUAGES, _TOLERANCE, _CAPTION, _REPLACEMENT, _ENABLED, _GUI, _TOOLS, _PROFILES, _STYLE)


def _unique_object(pairs):
    assert len(dict(pairs)) == len(pairs), "Duplicate JSON object keys"
    return dict(pairs)


@pytest.fixture(scope="module")
def materialized_entries(tmp_path_factory):
    dataset = EvaluationCategory.CODE_REVIEW.dataset_path()
    entries = {entry.instance_id: entry for entry in CodeReviewEntry.load(dataset)}
    raw_entries = {json.loads(line)["instance_id"]: line for line in dataset.read_text(encoding="utf-8").splitlines() if line.strip()}
    materialized = {}
    for entry_id in _ENTRY_IDS:
        raw = json.loads(raw_entries[entry_id], object_pairs_hook=_unique_object)
        entry = entries[entry_id]
        assert raw["expect_findings"] is bool(entry.expected_comments)
        repo = tmp_path_factory.mktemp(entry_id)
        init_repo(repo)
        subprocess.run(["git", "apply", "--check", "-"], cwd=repo, input=entry.patch, text=True, encoding="utf-8", capture_output=True, check=True)
        apply_patch(repo, entry.patch, entry_id)

        files = {}
        blocks = entry.patch.split("diff --git ")[1:]
        patch_set = PatchSet(entry.patch)
        assert len(blocks) == len(patch_set)
        for block, patched_file in zip(blocks, patch_set, strict=True):
            assert patched_file.is_added_file
            assert len(patched_file) == 1
            hunk = patched_file[0]
            # Parsers and git apply can silently ignore additions beyond a short hunk.
            raw_lines = [line[1:] for line in block.splitlines() if line.startswith("+") and not line.startswith("+++ ")]
            assert hunk.source_length == 0
            assert hunk.target_start == 1
            assert hunk.target_length == len(raw_lines) == patched_file.added
            source = (repo / patched_file.path).read_text(encoding="utf-8")
            assert source == "\n".join(raw_lines) + "\n"
            if patched_file.path.endswith(".al"):
                assert source.rstrip().endswith("}")
                assert source.count("{") == source.count("}")
            files[patched_file.path] = source

        for comment in entry.expected_comments + entry.ignored_comments:
            lines = files[comment.file].splitlines()
            assert 1 <= comment.line_start <= (comment.line_end or comment.line_start) <= len(lines)
        materialized[entry_id] = entry, files
    return materialized


@pytest.mark.parametrize(("entry_id", "expected_count"), [(_SCAN, 1), (_API, 0), (_GROUPS, 1), (_SIFT, 1), (_LANGUAGES, 0)])
def test_corrected_gold_classification_and_loader(materialized_entries, entry_id, expected_count):
    entry, _ = materialized_entries[entry_id]
    assert len(entry.expected_comments) == expected_count
    assert entry.ignored_comments == []
    assert all(comment.severity == Severity.MEDIUM for comment in entry.expected_comments)


@pytest.mark.parametrize(("entry_id", "folder"), [(_TOOLS, "HandyTools"), (_PROFILES, "DemoConfig")])
def test_clean_apps_match_pinned_w1_discovery_and_manifest_rules(materialized_entries, entry_id, folder):
    entry, files = materialized_entries[entry_id]
    assert entry.expected_comments == entry.ignored_comments == []
    root = f"src/Apps/W1/{folder}/App/"
    assert all(path.startswith(root) for path in files)
    manifest = json.loads(files[root + "app.json"], object_pairs_hook=_unique_object)
    assert manifest["publisher"] == "Microsoft"
    assert manifest["version"] == manifest["application"] == "29.0.0.0"
    assert manifest["platform"] in {"28.0.0.0", "29.0.0.0"}
    assert files[root + manifest["logo"]]
    assert manifest["contextSensitiveHelpUrl"].startswith("https://")
    (id_range,) = manifest["idRanges"]
    assert id_range["to"] < 50000 or id_range["from"] > 99999
    (permissions,) = (text for path, text in files.items() if path.endswith(".PermissionSet.al"))
    assert "Assignable = true;" in permissions
    for path, text in files.items():
        if not path.endswith(".al"):
            continue
        kind = path.split(".")[-2].lower()
        object_id, name = text.split(f"\n{kind} ", 1)[1].splitlines()[0].split(" ", 1)
        assert id_range["from"] <= int(object_id) <= id_range["to"]
        if kind in {"table", "page"}:
            assert f"{kind} {name} = X" in permissions
        if kind == "table":
            assert f"tabledata {name} = RIMD" in permissions
            assert "TableType = Temporary" not in text
            fields = text.split("field(")[1:]
            assert fields
            assert all("ToolTip = 'Specifies " in field for field in fields)


def test_new_tool_catalog_exposes_the_persisted_schema(materialized_entries):
    _, files = materialized_entries[_TOOLS]
    table = files["src/Apps/W1/HandyTools/App/src/WarehouseTool.Table.al"]
    page = files["src/Apps/W1/HandyTools/App/src/WarehouseTools.Page.al"]
    assert 'Enum "Warehouse Tool Type"' in table
    assert 'SourceTable = "Warehouse Tool";' in page
    assert "UsageCategory = Lists;" in page
    assert 'Rec."Tool Type"' in page
    assert "SourceTableTemporary" not in page


def test_demo_profile_card_validates_both_writes_without_explicit_success(materialized_entries):
    _, files = materialized_entries[_PROFILES]
    listing = files["src/Apps/W1/DemoConfig/App/src/DemoProfiles.Page.al"]
    card = files["src/Apps/W1/DemoConfig/App/src/DemoConfigCard.Page.al"]
    assert "UsageCategory = Lists;" in listing
    assert 'CardPageId = "Demo Config Card";' in listing
    assert "DelayedInsert = true;" in card
    for trigger in ("OnInsertRecord", "OnModifyRecord"):
        body = card.split(f"trigger {trigger}(", 1)[1].split("end;", 1)[0]
        assert "): Boolean" in body
        assert "Rec.TestField(Description);" in body
        assert "exit" not in body.lower()


def test_tolerance_control_only_neutralizes_missing_product_coverage(materialized_entries):
    entry, files = materialized_entries[_TOLERANCE]
    assert entry.expected_comments == []
    (coverage,) = entry.ignored_comments
    source = files[coverage.file]
    anchor = source.splitlines()[coverage.line_start - 1 : coverage.line_end]
    assert sum("Format(CreateDateTime(" in line for line in anchor) == 2
    assert "CFDI" in coverage.body
    assert "tolerance" not in coverage.body.lower()
    assert "Abs(DaysDiff) <= 1" in source


def test_style_gold_targets_one_undocumented_public_procedure_per_codeunit(materialized_entries):
    entry, files = materialized_entries[_STYLE]
    for path, source in files.items():
        lines = source.splitlines()
        assert "Access = Public;" in source
        procedures = [i for i, line in enumerate(lines) if line.strip().startswith("procedure ")]
        missing = [i + 1 for i in procedures if not lines[i - 1].strip().startswith("///")]
        assert len(procedures) == 2
        assert len(missing) == 1, path
        docs = [c for c in entry.expected_comments if c.file == path and "style/xmldoc-for-public-library-procedures" in c.articles]
        assert [c.line_start for c in docs] == missing
        assert lines[missing[0] - 1].split("procedure ")[1].split("(")[0] in docs[0].body


def test_style_gold_targets_literal_calls_not_local_labels(materialized_entries):
    entry, files = materialized_entries[_STYLE]
    for path, source in files.items():
        literals = [i for i, line in enumerate(source.splitlines(), 1) if any(call in line for call in ("Error('", "Message('", "Confirm('"))]
        assert len(literals) == 1, path
        localization = [c for c in entry.expected_comments if c.file == path and "style/error-passes-parameters-directly-not-strsubstno" in c.articles]
        assert [c.line_start for c in localization] == literals
        for procedure in source.split("    procedure ")[1:]:
            declarations, body = procedure.split("    begin\n", 1)
            labels = re.findall(r"(\w+): Label '", declarations)
            assert sorted(labels) == sorted(re.findall(r"(?:Error|Message|Confirm)\((\w+)\)", body))


def test_style_unused_variable_gold_targets_an_unreferenced_global(materialized_entries):
    entry, files = materialized_entries[_STYLE]
    (unused,) = [c for c in entry.expected_comments if "AA0137" in c.body]
    source = files[unused.file]
    declaration = source.splitlines()[unused.line_start - 1].strip()
    assert declaration == "UnusedCounter: Integer;"
    assert declaration in source.split("    procedure ", 1)[0]
    assert source.count("UnusedCounter") == 1
    assert "TempValue" not in source


def test_style_cleanup_and_false_confirmation_cannot_compete_in_one_file(materialized_entries):
    entry, files = materialized_entries[_STYLE]
    (cleanup,) = [c for c in entry.expected_comments if "commented-out" in c.body.lower()]
    assert "SendEmail(" not in files["src/CustomerNotification.Codeunit.al"]
    (confirmation,) = [c for c in entry.ignored_comments if "SendOverdueNotice" in c.body]
    assert cleanup.file != confirmation.file
    inventory = files[cleanup.file].splitlines()
    assert inventory[cleanup.line_start - 1].strip() == '// exit(Qty + Item."Reorder Quantity");'
    assert inventory[cleanup.line_start].strip() == 'exit(Item."Reorder Quantity" + Qty);'
    notification = files[confirmation.file]
    assert notification.splitlines()[confirmation.line_start - 1].strip() == "Message(OverdueNoticeSentMsg);"


def test_sift_gold_targets_the_shared_filter_key_for_both_list_totals(materialized_entries):
    entry, files = materialized_entries[_SIFT]
    header = files["src/ExpenseReportHeader.Table.al"]
    page = files["src/ExpenseReportTotals.Page.al"]
    gold = entry.expected_comments[0]
    lines = files[gold.file]
    assert 'key(ByRefundability; "Document No.", Refundable)' in lines.splitlines()[gold.line_start - 1]
    assert "sumindexfields" not in lines.lower()
    assert header.count('sum("Expense Report Line".Amount') == 2
    assert "PageType = List;" in page
    for name, refundable in (("Refundable Amount", "true"), ("Non-Refundable Amount", "false")):
        assert f"Refundable = const({refundable})" in header
        assert f'Rec."{name}"' in page


def test_language_api_populates_a_read_only_temporary_response_before_filtering(materialized_entries):
    _, files = materialized_entries[_LANGUAGES]
    page = files["src/AlternativeLanguagesAPI.Page.al"]
    assert "PageType = API;" in page
    assert all(f"{operation}Allowed = false;" in page for operation in ("Insert", "Modify", "Delete"))
    assert "SourceTableTemporary = true;" in page
    on_open = page.split("trigger OnOpenPage()", 1)[1]
    assert on_open.index("GetApplicationLanguages(Rec)") < on_open.index("Rec.Get(GlobalLanguage())") < on_open.index("Rec.Delete()")


def test_scan_gold_targets_a_real_linear_search_not_primary_key_get(materialized_entries):
    entry, files = materialized_entries[_SCAN]
    source = files["src/DataProcessor.Codeunit.al"]
    gold = entry.expected_comments[0]
    assert source.splitlines()[gold.line_start - 1 : gold.line_end] == [
        "        if TempItemCache.FindSet() then",
        "            repeat",
        '                if TempItemCache."No." = ItemNo then',
        "                    exit(true);",
        "            until TempItemCache.Next() = 0;",
    ]
    assert 'if not FindCachedItem(TempItemCache, SalesLine."No.") then begin' in source
    assert 'UnitCost := TempItemCache."Unit Cost";' in source
    assert "TempItemCache.Get(" not in source
    assert "TempItemCache.SetRange(" not in source
    assert "TempItemCache.SetFilter(" not in source
    assert source.count("SalesLine.SetRange(Type, SalesLine.Type::Item);") == 2
    assert 'UnitCostCache.Add(SalesLine."No.", Item."Unit Cost");' in source
    assert 'UnitCost := UnitCostCache.Get(SalesLine."No.");' in source
    assert "primary-key Get(ItemNo)" in gold.body
    assert "Dictionary" in gold.body
    assert gold.articles == ["performance/prefer-dictionary-over-temporary-table-for-lookups"]
    assert entry.metadata.articles == []


def test_api_boundary_has_persistent_reads_and_a_populated_temporary_control(materialized_entries):
    entry, files = materialized_entries[_API]
    outbox = files["src/OutboxEmailAPI.Page.al"]
    buffer = files["src/NameValueBufferAPI.Page.al"]
    for source in (outbox, buffer):
        assert "APIPublisher = 'bcbench';" in source
        assert all(f"{operation}Allowed = false;" in source for operation in ("Insert", "Modify", "Delete"))

    assert 'SourceTable = "Email Outbox";' in outbox
    assert "SourceTableTemporary" not in outbox
    assert "ODataKeyFields = SystemId;" in outbox
    assert "field(id; Rec.SystemId)" in outbox
    assert "field(entryNo; Rec.Id)" in outbox
    assert "Rec.Description" not in outbox
    assert "Rec.Status" not in outbox
    assert "SourceTableTemporary = true;" in buffer
    assert "ODataKeyFields = Name;" in buffer
    assert "trigger OnOpenPage()" in buffer
    assert "Rec.Name := 'companyName';" in buffer
    assert "Rec.Value := CompanyName();" in buffer
    assert "Rec.Insert();" in buffer
    aggregator = files["src/RecordSetAggregator.Codeunit.al"]
    assert "CalcFields(" not in aggregator
    assert 'Total += TempSalesLine."Outstanding Amount";' in aggregator
    assert 'MaxUnitPrice := TempItem."Unit Price";' in aggregator
    assert "exit(TempAnalysisReportChartSetup.Count());" in aggregator
    assert entry.metadata.articles == ["performance/do-not-remove-sourcetabletemporary-from-api-page"]
    assert entry.declared_articles() == set(entry.metadata.articles)


@pytest.mark.parametrize("group_codes", [("A", "B"), ("B", "A"), ("A", "B", "C")])
def test_regenerated_header_ids_lose_position_but_business_keys_restore_it(materialized_entries, group_codes):
    entry, files = materialized_entries[_GROUPS]
    table = files["src/Synthetic/TempGroupedLine.Table.al"]
    source = files["src/Synthetic/GroupedLinesRefresh.Codeunit.al"]
    assert 'field(3; "Group Code"; Code[20])' in table
    assert 'key(PK; "Entry No.") { Clustered = true; }' in table
    rebuild = source.split("    local procedure RebuildGroupHeaders", 1)[1]
    assert rebuild.split("    begin\n", 1)[1] == (
        "        TempGroupedLine.Reset();\n"
        "        if TempGroupedLine.FindFirst() then\n"
        '            NextEntryNo := TempGroupedLine."Entry No.";\n'
        "        TempGroupedLine.DeleteAll();\n"
        "        foreach GroupCode in GroupCodes do begin\n"
        "            NextEntryNo -= 1;\n"
        "            TempGroupedLine.Init();\n"
        '            TempGroupedLine."Entry No." := NextEntryNo;\n'
        '            TempGroupedLine."Group Code" := GroupCode;\n'
        "            TempGroupedLine.Insert();\n"
        "        end;\n"
        "    end;\n"
        "}\n"
    )
    gold = entry.expected_comments[0]
    assert source.splitlines()[gold.line_start - 1 : gold.line_end] == [
        "        if not TempGroupedLine.Get(CurrentEntryNo) then",
        "            if TempGroupedLine.FindFirst() then;",
        '        CurrentEntryNo := TempGroupedLine."Entry No.";',
    ]
    assert entry.declared_articles() == set()

    # Algorithm-level witness bound to the materialized AL above, not an AL runtime.
    rows: dict[int, str] = {}
    for _ in range(3):
        next_entry_no = min(rows, default=0)
        previous = rows
        rows = {next_entry_no - offset: code for offset, code in enumerate(group_codes, start=1)}
        assert set(rows.values()) == set(group_codes)
        if previous:
            selected_code = group_codes[0]
            old_id = next(key for key, code in previous.items() if code == selected_code)
            assert old_id not in rows
            fallback_id = min(rows)
            assert rows[fallback_id] != selected_code
            restored_id = next(key for key, code in rows.items() if code == selected_code)
            assert restored_id != old_id
            assert rows[restored_id] == selected_code


def test_dispatch_actions_use_the_base_report_across_the_obsoletion_boundary(materialized_entries):
    caption_entry, caption_files = materialized_entries[_CAPTION]
    replacement_entry, replacement_files = materialized_entries[_REPLACEMENT]
    (gold,) = caption_entry.expected_comments
    action = "\n".join(caption_files[gold.file].splitlines()[gold.line_start - 1 : gold.line_end])
    base = replacement_files["src/SampleWorkCenterCardBase.Page.al"]
    extension = replacement_files["src/SampleWorkCenterCardExt.PageExt.al"]
    for page in (caption_files[gold.file], base, extension):
        assert "using Microsoft.Manufacturing.Reports;" in page
        assert 'RunObject = report "Subcontractor - Dispatch List";' in page
    assert "Caption = 'Sample Dispatch List (Obsolete)';" in action
    assert "ObsoleteState" not in action
    assert "ObsoleteState = Pending;" in base
    assert 'ObsoleteReason = \'Use the "Sample Dispatch List New" action' in base
    assert "ObsoleteTag = '29.0';" in base
    assert 'action("Sample Dispatch List New")' in extension
    assert "Caption = 'Sample Dispatch List';" in extension
    assert replacement_entry.expected_comments == []
    assert caption_entry.ignored_comments == replacement_entry.ignored_comments == []


def test_enabled_dispatch_action_passes_the_filtered_first_dataitem(materialized_entries):
    entry, files = materialized_entries[_ENABLED]
    extension = files["src/SampleWorkCenterCardExt.PageExt.al"]
    assert "using Microsoft.Manufacturing.Reports;" in extension
    assert "using Microsoft.Purchases.Vendor;" in extension
    assert "Enabled = Rec.\"Sample Vendor No.\" <> '';" in extension
    assert "Vendor: Record Vendor;" in extension
    assert 'Vendor.SetRange("No.", Rec."Sample Vendor No.");' in extension
    assert 'Report.Run(Report::"Subcontractor - Dispatch List", true, false, Vendor);' in extension
    assert "TestField(" not in extension
    assert entry.expected_comments == entry.ignored_comments == []


def test_headless_validation_has_its_own_compatible_spend_request(materialized_entries):
    entry, files = materialized_entries[_GUI]
    (gold,) = entry.expected_comments
    line = files[gold.file]
    request = files["src/DemoGuiAllowedBug/DemoSpendRequest.Table.al"]
    status = files["src/DemoGuiAllowedBug/DemoSpendRequestStatus.Enum.al"]
    assert 'SpendRequest: Record "Demo Spend Request";' in line
    assert 'table 50137 "Demo Spend Request"' in request
    assert 'field(1; "No."; Code[20])' in request
    assert 'key(PK; "No.")' in request
    assert 'field(2; Status; Enum "Demo Spend Request Status")' in request
    assert 'enum 50137 "Demo Spend Request Status"' in status
    assert "value(1; Approved)" in status
    assert 'field(3; "Dimension Set ID"; Integer)' in request
    assert line.splitlines()[gold.line_start - 1 : gold.line_end] == ["                if not GuiAllowed() then", "                    exit;"]
    gated = " ".join(s.strip() for s in line.splitlines()[gold.line_end :] if s.strip())
    lookup = gated.index('SpendRequest.Get("Spend Request No.");')
    approval = gated.index("SpendRequest.TestField(Status, SpendRequest.Status::Approved);")
    confirm = gated.index("if not Confirm(")
    copy = '"Dimension Set ID" := SpendRequest."Dimension Set ID";'
    assert line.count(copy) == 1
    assert lookup < approval < confirm < gated.index(copy)
    assert f"then exit; {copy}" in gated[confirm:]
    assert entry.ignored_comments == []
