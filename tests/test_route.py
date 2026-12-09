from dataclasses import replace
from pathlib import Path

import pytest

from arrayboard import route
from arrayboard.planner import build_plan
from arrayboard.spec import load_spec


@pytest.fixture
def plan():
    return build_plan(load_spec(Path("specs/04x04_nano.yaml")))


def pad(ref, pin, net, x, y, size=40, layer=1):
    return {"id": f"{ref}.{pin}", "parent": ref, "pin": str(pin), "net": net, "layer": layer,
            "x": x, "y": y, "rotation": 0, "shape": ["ELLIPSE", size, size]}


def board(*pads, lines=(), vias=(), ratlines=()):
    refs = {}
    for item in pads:
        refs.setdefault(item["parent"], []).append(item)
    return {
        "components": [{"id": ref, "ref": ref, "pads": items} for ref, items in refs.items()],
        "lines": list(lines), "vias": list(vias), "ratlines": list(ratlines),
    }


def line(ident, net, x1, y1, x2, y2, width=10, layer=1):
    return {"id": ident, "net": net, "sx": x1, "sy": y1, "ex": x2, "ey": y2,
            "width": width, "layer": layer}


def two_pins(plan, net="ROW_0"):
    (first, second) = plan.nets[net][:2]
    return pad(first[0], first[1], net, 0, 0), pad(second[0], second[1], net, 1000, 0)


def other_pad(plan, net="+5V"):
    ref, pin = plan.nets[net][0]
    return pad(ref, pin, net, 0, 0)


def test_plan_is_data_driven_for_every_array_size(plan):
    routing = route.routing_plan(plan)
    labels = [item["name"] for item in routing["classes"]]
    assert {"PWR", "GND", "ELECTRODE"} <= set(labels)
    assert routing["copperLayers"] == [1, 2]
    priorities = [item["priority"] for item in routing["classes"]]
    assert priorities == sorted(priorities, reverse=True)
    assert route.classify_net("ROW_3") == "ELECTRODE" and route.classify_net("ADC") == "ADC"
    larger = build_plan(load_spec(Path("specs/08x08_nano.yaml")))
    big = route.routing_plan(larger)
    assert [(item["name"], item["priority"]) for item in big["classes"]] == [
        (item["name"], item["priority"]) for item in routing["classes"]]
    assert {net for item in big["classes"] for net in item["nets"]} == set(larger.nets)
    four = replace(plan, spec=replace(plan.spec, board=replace(plan.spec.board, layers=4)))
    assert route.routing_plan(four)["copperLayers"] == [1, 2, 15, 16]


def test_attempt_ladder_rotates_layer_preference_and_stays_bounded(plan):
    attempts = route.route_attempts(plan)
    assert [item["label"] for item in attempts] == [
        "ultra-fast/HV", "ultra-fast/VH", "ultra-fast/relaxed", "completion/classic"]
    first, second, third, last = attempts
    assert [layer["dir"] for layer in first["props"]["engineConfig"]["layers"]] == ["H", "V"]
    assert [layer["dir"] for layer in second["props"]["engineConfig"]["layers"]] == ["V", "H"]
    assert first["props"]["existingPrimitiveMode"] == "remove"
    assert third["props"]["engineConfig"]["rounds"] > first["props"]["engineConfig"]["rounds"]
    assert last["engine"] == "classic" and last["props"]["layers"] == [1, 2]


def test_connectivity_needs_real_copper_between_pads(plan):
    pads = two_pins(plan)
    alone = route.connectivity(plan, board(*pads), [1, 2])
    assert alone["nets"]["ROW_0"]["connected"] is False
    assert alone["nets"]["ROW_0"]["islands"] == 2

    routed = route.connectivity(plan, board(*pads, lines=[line("L1", "ROW_0", 0, 0, 1000, 0)]), [1, 2])
    assert routed["nets"]["ROW_0"] == {"pads": 2, "expected": 2, "islands": 1,
                                      "connected": True, "isolated": [], "missing": []}
    assert routed["single_island_nets"] == 1


def test_connectivity_flags_touching_copper_of_two_nets(plan):
    pads = two_pins(plan)
    intruder = other_pad(plan)
    intruder["x"], intruder["y"] = 500, 0
    data = board(*pads, intruder, lines=[line("L1", "ROW_0", 0, 0, 1000, 0)])
    report = route.connectivity(plan, data, [1, 2])
    assert not report["ok"]
    assert report["shorts"] and report["shorts"][0]["net"] in {"ROW_0", "+5V"}

    clear = board(*pads, intruder, lines=[line("L1", "ROW_0", 0, 0, 1000, 0)])
    clear["components"][-1]["pads"][0]["y"] = 800
    assert route.connectivity(plan, clear, [1, 2])["shorts"] == []


def test_pad_without_copper_is_missing_not_connected(plan):
    pads = two_pins(plan)
    data = board(*pads, lines=[line("L1", "ROW_0", 0, 0, 500, 0)])
    report = route.connectivity(plan, data, [1, 2])
    assert report["nets"]["ROW_0"]["islands"] == 2
    assert report["nets"]["ROW_0"]["isolated"][0]["id"] == "pad:" + pads[1]["id"]


def test_floating_copper_cannot_pass_as_connection(plan):
    pads = two_pins(plan)
    data = board(*pads, lines=[line("L1", "ROW_0", 0, 0, 400, 0), line("L2", "ROW_0", 5000, 5000, 6000, 5000)])
    report = route.connectivity(plan, data, [1, 2])
    assert [item["id"] for item in report["floating_copper"]] == ["line:L2"]
    assert not report["ok"]


def test_via_joins_layers_only_when_it_touches(plan):
    first, second = two_pins(plan)
    second["x"], second["y"] = 0, 1000
    second["layer"] = 12
    vias = [{"id": "V1", "net": "ROW_0", "x": 0, "y": 600, "diameter": 24, "hole": 12}]
    data = board(first, second, lines=[line("L1", "ROW_0", 0, 0, 0, 600, layer=1),
                                       line("L2", "ROW_0", 0, 600, 0, 1000, layer=2)], vias=vias)
    report = route.connectivity(plan, data, [1, 2])
    assert report["contacts"] > 0 and report["shorts"] == []
    assert report["nets"]["ROW_0"]["islands"] == 1

    data["vias"].clear()
    assert route.connectivity(plan, data, [1, 2])["nets"]["ROW_0"]["islands"] == 2


def test_drc_verdict_only_excuses_open_pins_that_still_have_ratlines(plan):
    pads = two_pins(plan)
    data = board(*pads, ratlines=[{"net": "ROW_0", "startId": pads[0]["id"], "endId": pads[1]["id"]}])
    data["drc"] = {"state": "failed", "failedItems": 0, "totalCount": 1,
                   "violations": [{"ruleName": "Common", "errorType": "No Connection", "obj1": pads[0]["id"]}]}
    verdict = route.drc_verdict(data)
    assert verdict["ok"] and verdict["expected_unrouted"] == 1 and verdict["complete"]

    data["ratlines"].clear()
    assert not route.drc_verdict(data)["ok"]
    data["ratlines"] = [{"net": "ROW_0"}]
    data["drc"]["violations"][0]["errorType"] = "Short Circuit"
    assert not route.drc_verdict(data)["ok"]


def test_metrics_and_verdict_report_why_routing_failed(plan):
    pads = two_pins(plan)
    data = board(*pads, lines=[line("L1", "", 2000, 0, 2500, 0)],
                 ratlines=[{"net": "ROW_0", "startId": pads[0]["id"], "endId": pads[1]["id"]}])
    data["drc"] = {"state": "passed", "failedItems": 0, "totalCount": 0, "violations": []}
    stats = route.metrics(data)
    assert stats["unassigned_copper"] == ["L1"] and stats["ratline_count"] == 1
    verdict = route.evaluate(plan, data, [1, 2], [{"label": "ultra-fast/HV", "remaining_ratlines": 1}])
    assert not verdict["ok"]
    assert any("剩余飞线" in reason for reason in verdict["reasons"])
    assert any("无网络归属" in reason for reason in verdict["reasons"])
    kinds = {item["kind"] for item in verdict["diagnosis"]}
    assert any("router incomplete" in kind for kind in kinds)
