from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from arrayboard.manufacturing import (
    DirectoryProvider,
    ManufacturingExporter,
    ManufacturingPolicy,
    ManufacturingRequest,
    ReleaseAuthorization,
    read_enet,
    read_protel2,
)
from arrayboard.manufacturing.models import ManufacturingError, ProjectIdentity
from arrayboard.manufacturing.traceability import collect_traceability, verify_traceability

FIXTURES = Path(__file__).resolve().parent / "test_manufacturing_fixtures"
MAPPING = {
    "gerber": "gerber.zip",
    "bom": "bom.xlsx",
    "pnp": "pnp.csv",
    "netlist": "netlist.net",
    "enet": "design.enet",
}


def copy_project(tmp_path: Path) -> Path:
    target = tmp_path / "project"
    shutil.copytree(FIXTURES / "project", target)
    return target


def test_protel2_accepts_lcsc_export_columns():
    payload = b"""PROTEL NETLIST 2.0\n[\nDESIGNATOR\nR1\n]\n(\nNET_A \nR1-1 0603WAF1002T5E-1 Passive \nU1-8 CD4051BM96-8 Passive \nU1-3 CD4051BM96-COM OUT/IN Passive \n)\n"""
    model = read_protel2(payload)
    assert not model.problems
    assert model.pin_net == {
        ("R1", "1"): "NET_A", ("U1", "8"): "NET_A", ("U1", "3"): "NET_A",
    }
    assert model.refs == frozenset({"R1", "U1"})


def test_pending_human_release_has_no_release_decision(tmp_path):
    project = copy_project(tmp_path)
    exporter = ManufacturingExporter(
        policy=ManufacturingPolicy(
            design_name="tactile-4x4-nano", design_version="0.5.0",
            board_width_mm=45.0, board_height_mm=30.0,
            pending_human_release=True,
        ),
        output_root=tmp_path / "out",
        allowed_project_roots=[tmp_path],
        provider=DirectoryProvider(FIXTURES, MAPPING),
    )
    result = exporter.export(ManufacturingRequest(project_dir=project))
    assert result.status == "packaged", result.diagnostics
    assert result.release_ready and not result.released
    acceptance = json.loads(Path(result.output_dir, "acceptance.json").read_text(encoding="utf-8"))
    assert acceptance["release_status"] == "pending_human_review"
    assert acceptance["package_sha256"] == result.package_sha256
    assert Path(result.output_dir, "PENDING_HUMAN_RELEASE.txt").is_file()
    assert not Path(result.output_dir, "release_decision.json").exists()

    denied = exporter.authorize_release(result, ReleaseAuthorization(
        authorized_by="Yuan", authorized_at="2026-12-11T14:00:00+08:00",
        note="试图用字符串模拟人工放行", scope=result.package_sha256,
    ))
    assert not denied.released
    assert not Path(result.output_dir, "release_decision.json").exists()


def test_traceability_detects_plan_and_pcb_tampering(tmp_path):
    project = copy_project(tmp_path)
    evidence = tmp_path / "run"
    evidence.mkdir()
    shutil.copyfile(FIXTURES / "netlist.net", evidence / "expected.net")
    shutil.copyfile(FIXTURES / "netlist.net", evidence / "netlist.net")
    (evidence / "plan.json").write_text(json.dumps({
        "spec": {"name": "tactile-4x4-nano", "version": "0.5.0"},
    }), encoding="utf-8")
    (evidence / "netlist_diff.json").write_text(json.dumps({
        "ok": True, "expected_nets": 17, "expected_pins": 48, "errors": [],
    }), encoding="utf-8")
    (evidence / "pcb_route_verdict.json").write_text(json.dumps({
        "ok": True,
        "metrics": {"trace_count": 215, "via_count": 20, "ratline_count": 0},
        "connectivity": {"ok": True, "single_island_nets": 17, "shorts": [], "unconnected": [], "floating_copper": []},
    }), encoding="utf-8")
    (evidence / "pcb_route_drc.json").write_text(json.dumps({"ok": True, "total": 0}), encoding="utf-8")
    (evidence / "backend_fingerprint.json").write_text(json.dumps({
        "eda_version": "4.1.126.e878aa07", "bridge_version": "4.1.126.e878aa07",
    }), encoding="utf-8")
    (evidence / "reopen").mkdir()
    (evidence / "reopen" / "pcb_reopen_routing.json").write_text(json.dumps({
        "matches_original": True, "drc": {"total": 0},
    }), encoding="utf-8")

    trace = collect_traceability(
        evidence, project, design_name="tactile-4x4-nano", design_version="0.5.0",
    )
    identity = ProjectIdentity(
        name="tactile-4x4-nano", version="0.5.0", manifest="x.eprj3",
        fingerprint=trace.project_fingerprint, eda_version="4.1.126.e878aa07",
    )
    policy = ManufacturingPolicy(
        design_name="tactile-4x4-nano", design_version="0.5.0",
        traceability=trace, require_traceability=True,
    )
    problems = verify_traceability(
        trace, policy=policy, project_dir=project, identity=identity,
        artifacts={}, protel=read_protel2((FIXTURES / "netlist.net").read_bytes()),
        enet=read_enet((FIXTURES / "design.enet").read_bytes()), allowed_roots=[tmp_path],
    )
    assert not problems, [item.message for item in problems]

    (evidence / "plan.json").write_text("{}", encoding="utf-8")
    problems = verify_traceability(
        trace, policy=policy, project_dir=project, identity=identity,
        artifacts={}, protel=read_protel2((FIXTURES / "netlist.net").read_bytes()),
        enet=read_enet((FIXTURES / "design.enet").read_bytes()), allowed_roots=[tmp_path],
    )
    assert any(item.code == "MFG-TRACE-003" for item in problems)


def _minimal_trace_evidence(tmp_path: Path) -> tuple[Path, Path]:
    project = copy_project(tmp_path)
    evidence = tmp_path / "run"
    evidence.mkdir()
    shutil.copyfile(FIXTURES / "netlist.net", evidence / "expected.net")
    shutil.copyfile(FIXTURES / "netlist.net", evidence / "netlist.net")
    (evidence / "plan.json").write_text(json.dumps({
        "spec": {"name": "tactile-4x4-nano", "version": "0.5.0"},
    }), encoding="utf-8")
    (evidence / "netlist_diff.json").write_text(json.dumps({
        "ok": True, "expected_nets": 17, "expected_pins": 48, "errors": [],
    }), encoding="utf-8")
    (evidence / "pcb_route_verdict.json").write_text(json.dumps({
        "ok": True,
        "metrics": {"trace_count": 215, "via_count": 20, "ratline_count": 0},
        "connectivity": {"ok": True, "single_island_nets": 17, "shorts": [], "unconnected": [], "floating_copper": []},
    }), encoding="utf-8")
    (evidence / "pcb_route_drc.json").write_text(json.dumps({"ok": True, "total": 0}), encoding="utf-8")
    (evidence / "backend_fingerprint.json").write_text(json.dumps({
        "eda_version": "4.1.126.e878aa07", "bridge_version": "4.1.126.e878aa07",
    }), encoding="utf-8")
    (evidence / "reopen").mkdir()
    (evidence / "reopen" / "pcb_reopen_routing.json").write_text(json.dumps({
        "matches_original": True, "drc": {"total": 0},
    }), encoding="utf-8")
    return evidence, project


@pytest.mark.parametrize("mutation", ["drc_total", "ratline", "reopen_drc", "connectivity", "malformed_json"])
def test_traceability_fails_closed_on_missing_evidence(tmp_path, mutation):
    evidence, project = _minimal_trace_evidence(tmp_path)
    if mutation == "drc_total":
        (evidence / "pcb_route_drc.json").write_text(json.dumps({"ok": True}), encoding="utf-8")
    elif mutation == "ratline":
        payload = json.loads((evidence / "pcb_route_verdict.json").read_text(encoding="utf-8"))
        payload["metrics"].pop("ratline_count")
        (evidence / "pcb_route_verdict.json").write_text(json.dumps(payload), encoding="utf-8")
    elif mutation == "malformed_json":
        (evidence / "pcb_route_drc.json").write_text("{", encoding="utf-8")
    elif mutation == "reopen_drc":
        payload = json.loads((evidence / "reopen/pcb_reopen_routing.json").read_text(encoding="utf-8"))
        payload.pop("drc")
        (evidence / "reopen/pcb_reopen_routing.json").write_text(json.dumps(payload), encoding="utf-8")
    else:
        payload = json.loads((evidence / "pcb_route_verdict.json").read_text(encoding="utf-8"))
        payload["connectivity"].pop("shorts")
        (evidence / "pcb_route_verdict.json").write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ManufacturingError):
        collect_traceability(evidence, project, design_name="tactile-4x4-nano", design_version="0.5.0")
