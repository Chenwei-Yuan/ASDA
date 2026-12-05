from pathlib import Path

import pytest

from arrayboard.planner import build_plan
from arrayboard.spec import SpecError, load_spec

ROOT = Path(__file__).resolve().parents[1]
SPECS = ROOT / "specs"


@pytest.mark.parametrize(
    "filename,components,bom_lines",
    [
        ("04x04_nano.yaml", 8, 5),
        ("08x08_nano.yaml", 9, 5),
        ("16x16_nano.yaml", 15, 5),
    ],
)
def test_plan_counts(filename, components, bom_lines):
    spec = load_spec(SPECS / filename)
    plan = build_plan(spec)
    assert plan.meta["component_count"] == components
    assert plan.meta["bom_lines"] == bom_lines
    assert len(plan.components) == components
    assert len(plan.bom) == bom_lines


@pytest.mark.parametrize("filename", ["04x04_nano.yaml", "08x08_nano.yaml", "16x16_nano.yaml"])
def test_each_electrode_net_has_two_pins(filename):
    spec = load_spec(SPECS / filename)
    plan = build_plan(spec)
    for r in range(spec.rows):
        assert len(plan.nets[f"ROW_{r}"]) == 2
    for c in range(spec.cols):
        assert len(plan.nets[f"COL_{c}"]) == 2


@pytest.mark.parametrize("filename", ["04x04_nano.yaml", "08x08_nano.yaml", "16x16_nano.yaml"])
def test_pinmap_covers_all_electrodes(filename):
    spec = load_spec(SPECS / filename)
    plan = build_plan(spec)
    assert len(plan.pinmap) == spec.electrode_count
    assert {row["net"] for row in plan.pinmap} == {
        f"ROW_{i}" for i in range(spec.rows)
    } | {f"COL_{i}" for i in range(spec.cols)}
    for row in plan.pinmap:
        assert 0 <= row["channel"] <= 7
        assert row["mux_pin"] in {str(v) for v in range(1, 17)}
        assert 1 <= int(row["connector_pin"]) <= 8
        assert row["addr_a"] in (0, 1)
        assert row["addr_b"] in (0, 1)
        assert row["addr_c"] in (0, 1)


@pytest.mark.parametrize("filename", ["04x04_nano.yaml", "08x08_nano.yaml", "16x16_nano.yaml"])
def test_bom_quantities(filename):
    spec = load_spec(SPECS / filename)
    plan = build_plan(spec)
    qty = {item["lcsc"]: item["quantity"] for item in plan.bom}
    assert qty["C21379"] == spec.mux_count
    assert qty["C492407"] == spec.connector_count
    assert qty["C53200703"] == 2
    assert qty["C14663"] == spec.mux_count
    assert qty["C25804"] == 1


@pytest.mark.parametrize("filename", ["04x04_nano.yaml", "08x08_nano.yaml", "16x16_nano.yaml"])
def test_no_pin_in_two_nets(filename):
    spec = load_spec(SPECS / filename)
    plan = build_plan(spec)
    seen: dict[tuple[str, str], str] = {}
    for net, pins in plan.nets.items():
        for ref, pin in pins:
            key = (ref, pin)
            assert key not in seen or seen[key] == net, f"{key} 出现在 {seen.get(key)} 和 {net}"
            seen[key] = net


def test_group_enable_only_for_16x16():
    plan4 = build_plan(load_spec(SPECS / "04x04_nano.yaml"))
    plan16 = build_plan(load_spec(SPECS / "16x16_nano.yaml"))
    assert "ROW_EN1" not in plan4.nets
    assert "COL_EN1" not in plan4.nets
    assert "ROW_EN1" in plan16.nets
    assert "COL_EN1" in plan16.nets
    # D8/D9 只在 16×16 时接入
    assert ("JH2", "5") not in {(r, p) for r, p in plan4.nets.get("ROW_EN1", [])}
    assert ("JH2", "5") in plan16.nets["ROW_EN1"]
    assert ("JH2", "4") in plan16.nets["COL_EN1"]


def test_invalid_spec_rejected(tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text(
        """
name: Bad_Name
title: bad
array: {rows: 32, cols: 32, pitch_mm: 20, connector: header-1x8}
host: {board: nano, supply_v: 5, adc_pin: A0}
board: {width_mm: 50, height_mm: 35, layers: 2}
""",
        encoding="utf-8",
    )
    with pytest.raises(SpecError):
        load_spec(bad)
