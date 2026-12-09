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
        ("16x16_nano.yaml", 19, 5),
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
    connector = "C2905417" if spec.array.connector == "header-1x8-female" else "C492407"
    assert qty[connector] == spec.connector_count
    assert qty["C21379"] == spec.mux_count
    assert qty["C2932676"] == 2
    assert qty["C30926"] == spec.mux_count
    assert qty["C25804"] == 1 + 2 * ((spec.row_muxes > 1) + (spec.col_muxes > 1))


def test_8x8_uses_female_array_socket():
    spec = load_spec(SPECS / "08x08_nano.yaml")
    plan = build_plan(spec)
    connectors = [item for item in plan.components if item.role == "array_connector"]
    assert connectors and all(item.lcsc == "C2905417" for item in connectors)
    assert all(item.footprint == "HDR-TH_8P-P2.54-V-F" for item in connectors)
    assert all(item.mpn == "KH-2.54FH-1X8P-H8.5" for item in connectors)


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


def test_group_inhibits_are_independent_and_default_off():
    plan4 = build_plan(load_spec(SPECS / "04x04_nano.yaml"))
    assert ("U1", "6") in plan4.nets["GND"]
    assert ("U2", "6") in plan4.nets["GND"]
    assert ("JH1", "13") not in plan4.nets["GND"]
    assert ("JH1", "14") in plan4.nets["GND"]

    plan = build_plan(load_spec(SPECS / "16x16_nano.yaml"))
    for axis, host_pins, refs, pullups, com in (
        ("ROW", ["3", "5"], ["U1", "U2"], ["R2", "R3"], "ADC"),
        ("COL", ["2", "4"], ["U3", "U4"], ["R4", "R5"], "+5V"),
    ):
        for bank, (host_pin, ref, resistor) in enumerate(zip(host_pins, refs, pullups)):
            assert set(plan.nets[f"{axis}_EN{bank}"]) == {(ref, "6"), ("JH2", host_pin), (resistor, "2")}
            assert (resistor, "1") in plan.nets["+5V"]
            assert (ref, "3") in plan.nets[com]
        # Enumerate all 16 requested electrodes. Apply a high inhibit on the
        # other chip and decode the three physical address levels from the table.
        for electrode in (item for item in plan.pinmap if item["axis"] == axis):
            levels = {f"{axis}_EN{bank}": electrode["deselected_inh"] for bank in range(2)}
            levels[electrode["enable_net"]] = electrode["selected_inh"]
            channel = electrode["addr_a"] + 2 * electrode["addr_b"] + 4 * electrode["addr_c"]
            active = [bank * 8 + channel for bank in range(2) if levels[f"{axis}_EN{bank}"] == 0]
            assert active == [electrode["index"]]
            assert electrode["mux"] == refs[electrode["index"] // 8]


def test_asymmetric_sizes_and_alternate_adc(tmp_path):
    spec = tmp_path / "asymmetric.yaml"
    spec.write_text((SPECS / "16x16_nano.yaml").read_text(encoding="utf-8")
                    .replace("rows: 16", "rows: 5").replace("adc_pin: A0", "adc_pin: A7"),
                    encoding="utf-8")
    plan = build_plan(load_spec(spec))
    assert plan.meta["row_muxes"] == 1
    assert plan.meta["col_muxes"] == 2
    assert {"COL_EN0", "COL_EN1"} <= plan.nets.keys()
    assert {"ROW_EN0", "ROW_EN1"}.isdisjoint(plan.nets)
    assert ("JH1", "11") in plan.nets["ADC"]
    assert ("J1", "6") in plan.nets["COL_0"]


@pytest.mark.parametrize("old,new,field", [
    ("rows: 16", "rows: 32", "array.rows"),
    ("supply_v: 5", "supply_v: 3.3", "host.supply_v"),
    ("rows: 16", "rows: 16\n  mux: cd4067", "mux"),
    ("board: nano", "board: esp32", "host.board"),
])
def test_rejects_unsupported_configuration(tmp_path, old, new, field):
    spec = tmp_path / "bad.yaml"
    spec.write_text((SPECS / "16x16_nano.yaml").read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
    with pytest.raises(SpecError, match=field):
        load_spec(spec)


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
