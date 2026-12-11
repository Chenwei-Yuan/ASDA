"""M1/M2 离线单元测试：不启动 EDA，不依赖网络。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from arrayboard.cli import _resolve_backend_name
from arrayboard.eprj3 import Eprj3Backend
from arrayboard.execution import BackendFingerprint
from arrayboard.planner import build_plan
from arrayboard.spec import load_spec

ROOT = Path(__file__).resolve().parents[1]


def _plan(name: str):
    return build_plan(load_spec(ROOT / "specs" / name))


def _geometry(plan):
    nets = {(conn.ref, conn.pin): conn.net for conn in plan.connections}
    return {
        "units": {"pcb": "mil", "schematic": "sheet units"},
        "parts": [
            {
                "ref": comp.ref,
                "pins": [
                    {"at": [-20, -index * 10], "rotation": 180,
                     "net": nets.get((comp.ref, str(index + 1)), "")}
                    for index in range(comp.pin_count)
                ],
            }
            for comp in plan.components
        ],
    }


def test_default_backend_resolution():
    assert _resolve_backend_name(SimpleNamespace(backend=None, pcb=False, reopen=False)) == "mock"
    assert _resolve_backend_name(SimpleNamespace(backend=None, pcb=True, reopen=False)) == "native_cli"
    assert _resolve_backend_name(SimpleNamespace(backend="eprj3", pcb=True, reopen=False)) == "eprj3"


def test_fingerprint_serializes():
    fp = BackendFingerprint(
        backend="eprj3", asda_version="0.3.0", asda_commit="abc",
        toolchain={"node": "v22"}, eda_version="4.1.126",
        timeouts={"build": 900}, capabilities={"gerber": True},
        source={"license": "MIT"},
    )
    data = json.loads(json.dumps(fp.to_dict()))
    assert data["backend"] == "eprj3"
    assert data["timeouts"]["build"] == 900
    assert data["source"]["license"] == "MIT"


def test_eprj3_design_mapping_4x4():
    plan = _plan("04x04_nano.yaml")
    design = Eprj3Backend.__new__(Eprj3Backend)._design(plan, _geometry(plan))

    assert len(design["parts"]) == 8
    assert design["board"]["width"] > 1700
    assert design["pcb"]["mode"] == "placed-only"
    assert len(design["sch"]["wires"]) == len(plan.connections)

    parts = {part["id"]: part for part in design["parts"]}
    assert parts["U1"]["ic"] == "CD4051BM96"
    assert parts["U1"]["lcsc"] == "C21379"
    assert parts["R1"]["value"] == "10k"
    assert parts["C1"]["value"] == "100nF"
    assert parts["J1"]["pins"]["1"] == "ROW_0"
    # 未连接引脚不写入 pins，由 eprj3 autoNC 处理。
    assert "5" not in parts["U1"]["pins"]


def test_eprj3_design_mapping_8x8():
    plan = _plan("08x08_nano.yaml")
    design = Eprj3Backend.__new__(Eprj3Backend)._design(plan, _geometry(plan))
    assert len(design["parts"]) == 9
    assert "J2" in design["pcb"]["place"]
    assert design["sch"]["place"]["J2"] != design["sch"]["place"]["J1"]


def test_netlist_verification_exact():
    plan = _plan("04x04_nano.yaml")
    parts = []
    for comp in plan.components:
        parts.append({
            "ref": comp.ref,
            "device": comp.mpn,
            "pins": {str(i): "" for i in range(1, comp.pin_count + 1)},
        })
    by_ref = {part["ref"]: part for part in parts}
    for conn in plan.connections:
        by_ref[conn.ref]["pins"][conn.pin] = conn.net
    data = {
        "parts": parts,
        "nets": {name: [f"{ref}.{pin}" for ref, pin in endpoints]
                 for name, endpoints in plan.nets.items()},
    }
    assert Eprj3Backend._netlist_errors(plan, data) == []

    data["parts"][0]["pins"]["1"] = "WRONG"
    errors = Eprj3Backend._netlist_errors(plan, data)
    assert errors
    assert "WRONG" in errors[0]
