from dataclasses import replace
from pathlib import Path

import pytest

from arrayboard import pcb
from arrayboard.planner import build_plan
from arrayboard.spec import load_spec


@pytest.fixture
def plan():
    return build_plan(load_spec(Path("specs/04x04_nano.yaml")))


@pytest.fixture
def board_data(plan):
    assigned = {(conn.ref, conn.pin): conn.net for conn in plan.connections}
    return {
        "components": [
            {
                "id": item.ref, "ref": item.ref, "lcsc": item.lcsc, "mpn": item.mpn,
                "footprint": {"name": item.footprint, "uuid": item.part},
                "pads": [{"id": f"{item.ref}.{pin}", "parent": item.ref, "pin": str(pin),
                          "net": assigned.get((item.ref, str(pin)), "")}
                         for pin in range(1, item.pin_count + 1)],
            }
            for item in plan.components
        ],
        "nets": [{"net": net} for net in plan.nets],
    }


def test_actual_pad_net_and_ref_must_match(plan, board_data):
    report = pcb.synchronization(plan, board_data)
    assert report["ok"] and report["pad_count"] == 76 and report["assigned_pads"] == 48
    item = next(item for item in board_data["components"] if item["ref"] == "JH1")
    item["pads"][0]["net"] = "+5V"
    item["pads"][0]["parent"] = "JH2"
    item["pads"][1]["pin"] = "1"
    item["footprint"]["name"] = "incorrect"
    board_data["components"].append(board_data["components"][0])
    board_data["components"].remove(next(item for item in board_data["components"] if item["ref"] == "R1"))
    board_data["nets"].append({"net": "STRAY"})
    report = pcb.synchronization(plan, board_data)
    assert not report["ok"]
    assert len(report["errors"]) > 5
    assert any("STRAY" in error for error in report["errors"])
    assert any("JH1.1" in error for error in report["errors"])


def test_missing_footprint_dimensions_rejected(plan, board_data):
    with pytest.raises(ValueError, match="缺少有效包围盒"):
        pcb.footprint_models(plan, board_data)


def test_board_dimensions_and_layer_reads(plan):
    w = 45 / pcb.MM_PER_MIL
    h = 30 / pcb.MM_PER_MIL
    data = {"outlines": [[0, 0, "L", 0, h, w, h, w, 0, 0, 0]],
            "copper": [{"id": 1}, {"id": 2}]}
    assert pcb.board_checks(plan, data)["ok"]
    data["outlines"][0][-1] = 1
    assert not pcb.board_checks(plan, data)["ok"]
    data["outlines"][0][-1] = 0
    data["outlines"][0][5] = 100
    assert not pcb.board_checks(plan, data)["ok"]
    plan.spec = replace(plan.spec, board=replace(plan.spec.board, layers=4))
    assert not pcb.board_checks(plan, {"outlines": [[0, 0, "L", 0, h, w, h, w, 0, 0, 0]],
                                      "copper": [{"id": 1}, {"id": 2}]})["ok"]


def test_drc_only_allows_detected_unrouted_pads(board_data):
    pad = next(pad for item in board_data["components"] for pad in item["pads"] if pad["net"])
    issue = {"ruleName": "Common", "errorType": "No Connection", "obj1": pad["id"]}
    board_data.update(
        drc={"state": "failed", "failedItems": 0, "totalCount": 1, "violations": [issue]},
        ratlines=[{"net": pad["net"]}],
    )
    assert pcb.drc_checks(board_data)["ok"]
    issue["errorType"] = "Short Circuit"
    assert not pcb.drc_checks(board_data)["ok"]
    issue["errorType"] = "No Connection"
    board_data["drc"]["failedItems"] = 1
    assert not pcb.drc_checks(board_data)["ok"]
    board_data["drc"]["failedItems"] = 0
    board_data["ratlines"].clear()
    assert not pcb.drc_checks(board_data)["ok"]


def test_format_classification_requires_exact_metadata_signatures():
    base = {"severity": "error", "code": "SCHEMA_REQUIRED", "docType": "PCB", "docUuid": "pcb"}
    problems = [{**base, "type": "PREFERENCE", "id": "PREFERENCE", "field": "preferenceConfig"}]
    for name in ("DRC", "PROHIBITEDREGION", "BOARDSHAPE", "PARTITION"):
        problems.append({**base, "type": "PRIMITIVE", "id": f'["PRIMITIVE","{name}",0]', "field": "display"})
    report = {"summary": {"error": 5}, "problems": problems}
    assert len(pcb.editor_format_findings(report, "pcb")) == 5
    assert pcb.editor_format_findings(report, "different-pcb") == []
    problems[-1]["id"] = '["PRIMITIVE","PAD",0]'
    assert pcb.editor_format_findings(report, "pcb") == []
