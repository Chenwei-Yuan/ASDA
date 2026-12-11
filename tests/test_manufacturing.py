"""制造交付模块测试：真实产物、结构校验、失败阻断与路径约束。"""

from __future__ import annotations

import csv
import io
import json
import os
import shutil
import struct
import subprocess
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

from arrayboard.manufacturing import (
    DirectoryProvider,
    ExportPayload,
    ManufacturingError,
    ManufacturingExporter,
    ManufacturingPolicy,
    ManufacturingRequest,
    ReleaseAuthorization,
    SchematicReviewAdapter,
    blocking_findings,
    StaticProvider,
    failing_provider,
    read_bom,
    read_enet,
    read_excellon,
    read_gerber_archive,
    read_pnp,
    read_protel2,
    stamp_project_identity,
    verify_package,
)

FIXTURES = Path(__file__).resolve().parent / "test_manufacturing_fixtures"
PROJECT = FIXTURES / "project"
FIXED_CLOCK = lambda: datetime(2026, 12, 11, 6, 30, 0, tzinfo=timezone.utc)
MAPPING = {
    "gerber": "gerber.zip",
    "bom": "bom.xlsx",
    "pnp": "pnp.csv",
    "netlist": "netlist.net",
    "enet": "design.enet",
}


def policy(**overrides) -> ManufacturingPolicy:
    values = {
        "design_name": "tactile-4x4-nano",
        "design_version": "0.5.0",
        "board_width_mm": 45.0,
        "board_height_mm": 30.0,
    }
    values.update(overrides)
    return ManufacturingPolicy(**values)


def copy_project(tmp_path: Path, **identity) -> Path:
    target = tmp_path / "project"
    shutil.copytree(PROJECT, target)
    if identity:
        path = target / "project_identity.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload.update(identity)
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return target


def stage(tmp_path: Path) -> Path:
    """把真实夹具复制到可变目录，便于只替换其中一个文件。"""
    for name in set(MAPPING.values()):
        shutil.copyfile(FIXTURES / name, tmp_path / name)
    return tmp_path


def exporter(tmp_path: Path, provider=None, *, project_root: Path | None = None) -> ManufacturingExporter:
    root = project_root or tmp_path
    return ManufacturingExporter(
        policy=policy(),
        output_root=tmp_path / "out",
        allowed_project_roots=[root],
        provider=provider or DirectoryProvider(FIXTURES, MAPPING),
        clock=FIXED_CLOCK,
    )


def codes(result) -> set[str]:
    return {item.code for item in result.diagnostics}


def rebuild_zip(data: bytes, *, drop_drill: bool = False, corrupt_crc: bool = False,
                extra: dict[str, bytes] | None = None) -> bytes:
    source = zipfile.ZipFile(io.BytesIO(data))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as target:
        for info in source.infolist():
            name = info.filename
            if drop_drill and (name.lower().endswith(".drl") or "drill" in name.lower()):
                continue
            target.writestr(info, source.read(info))
        for name, payload in (extra or {}).items():
            target.writestr(name, payload)
    value = bytearray(buffer.getvalue())
    if corrupt_crc:
        local = value.find(b"PK\x03\x04")
        central = value.find(b"PK\x01\x02")
        assert local >= 0 and central >= 0
        struct.pack_into("<I", value, local + 14, 0xDEADBEEF)
        struct.pack_into("<I", value, central + 16, 0xDEADBEEF)
    return bytes(value)


def bom_csv(tmp_path: Path, *, blank_supplier: str | None = None) -> Path:
    table = read_bom((FIXTURES / "bom.xlsx").read_bytes(), "bom.xlsx")
    path = tmp_path / "bom.csv"
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["Project Title：", table.project_title])
        writer.writerow([])
        writer.writerow([
            "No.", "Quantity", "Comment", "Designator", "Footprint", "Value",
            "Manufacturer Part", "Manufacturer", "Supplier Part", "Supplier",
        ])
        for row in table.rows:
            supplier = "" if blank_supplier and blank_supplier in row.refs else row.fields.get("supplier_part", "")
            writer.writerow([
                "", row.quantity, row.fields.get("value", ""), ", ".join(row.refs),
                row.fields.get("footprint", ""), row.fields.get("value", ""),
                row.fields.get("manufacturer_part", ""), row.fields.get("manufacturer", ""),
                supplier, row.fields.get("supplier", ""),
            ])
    return path


def pnp_csv(tmp_path: Path, *, drop: str | None = None, x_override: dict[str, str] | None = None) -> Path:
    table = read_pnp((FIXTURES / "pnp.csv").read_bytes(), "pnp.csv")
    path = tmp_path / "pnp.csv"
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t")
        writer.writerow(["Designator", "Footprint", "Mid X", "Mid Y", "Layer", "Rotation", "SMD", "Value"])
        for row in table.rows:
            if drop and row.designator == drop:
                continue
            x = (x_override or {}).get(row.designator, f"{row.x}mm")
            writer.writerow([
                row.designator, row.fields.get("footprint", ""), x, f"{row.y}mm",
                row.layer, row.rotation, row.fields.get("smd", ""), row.fields.get("value", ""),
            ])
    return path


def enet_with_net(tmp_path: Path, mutate: dict[str, str]) -> Path:
    payload = json.loads((FIXTURES / "design.enet").read_text(encoding="utf-8"))
    for component in payload["components"].values():
        for pin, value in component["pinInfoMap"].items():
            key = f"{component['props']['Designator']}-{pin}"
            if key in mutate:
                value["net"] = mutate[key]
    path = tmp_path / "design.enet"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


# ------------------------------------------------------------------ 真实产物
def test_real_artifacts_parse():
    archive = read_gerber_archive((FIXTURES / "gerber.zip").read_bytes())
    assert archive.crc_ok and not archive.problems
    assert len(archive.layers) == 10
    assert len(archive.drills) == 2
    holes = sum(read_excellon(name, data).holes for name, data in archive.drills.items())
    assert holes == 58
    assert all(info.ok for info in archive.gerber_files.values())

    bom = read_bom((FIXTURES / "bom.xlsx").read_bytes(), "bom.xlsx")
    assert len(bom.rows) == 5 and len(bom.refs) == 8
    assert bom.project_title == "tactile-4x4-nano"
    assert all(row.fields["supplier_part"].startswith("C") for row in bom.rows)

    pnp = read_pnp((FIXTURES / "pnp.csv").read_bytes(), "pnp.csv")
    assert len(pnp.rows) == 8 and pnp.units == "mm"
    assert {row.layer for row in pnp.rows} == {"T"}

    protel = read_protel2((FIXTURES / "netlist.net").read_bytes())
    enet = read_enet((FIXTURES / "design.enet").read_bytes())
    assert protel.pins == enet.pins == 48
    assert protel.refs == enet.refs


def test_utf16_pnp_and_xlsx_bom_are_detected():
    raw = (FIXTURES / "pnp.csv").read_bytes()
    assert raw.startswith(b"\xff\xfe")
    assert len(read_pnp(raw).rows) == 8
    assert read_bom((FIXTURES / "bom.xlsx").read_bytes()).rows


# ------------------------------------------------------------------ 正常打包
def test_export_packages_and_verifies(tmp_path):
    result = exporter(tmp_path).export(ManufacturingRequest(project_dir=copy_project(tmp_path)))
    assert result.status == "packaged", result.diagnostics
    assert result.export_ok and result.checks_ok and result.release_ready
    assert not result.released
    assert Path(result.output_dir, "manifest.json").is_file()
    assert Path(result.output_dir, "SHA256SUMS.txt").is_file()
    assert Path(result.package_zip).is_file()
    assert not Path(result.output_dir, "BLOCKED.txt").exists()
    assert len(verify_package(result.output_dir).errors) == 0

    manifest = json.loads(Path(result.manifest).read_text(encoding="utf-8"))
    assert manifest["schema"] == "asda.manufacturing.manifest/1"
    kinds = {item["kind"] for item in manifest["artifacts"]}
    assert {"gerber", "drill", "bom", "pnp", "netlist", "enet"} <= kinds
    assert all(len(item["sha256"]) == 64 for item in manifest["artifacts"])


def test_package_hash_is_deterministic(tmp_path):
    first_project = copy_project(tmp_path / "a")
    second_project = copy_project(tmp_path / "b")
    first = exporter(tmp_path / "a").export(ManufacturingRequest(project_dir=first_project))
    second = exporter(tmp_path / "b").export(ManufacturingRequest(project_dir=second_project))
    assert first.package_sha256 == second.package_sha256


def test_tampered_artifact_is_detected(tmp_path):
    result = exporter(tmp_path).export(ManufacturingRequest(project_dir=copy_project(tmp_path)))
    target = Path(result.artifacts["bom"])
    payload = bytearray(target.read_bytes())
    payload[100] ^= 0xFF
    target.write_bytes(bytes(payload))
    report = verify_package(result.output_dir)
    assert not report.ok
    assert any("SHA-256" in error for error in report.errors)


def test_tampered_zip_is_detected(tmp_path):
    result = exporter(tmp_path).export(ManufacturingRequest(project_dir=copy_project(tmp_path)))
    target = Path(result.package_zip)
    payload = bytearray(target.read_bytes())
    payload[100] ^= 0xFF
    target.write_bytes(bytes(payload))
    report = verify_package(result.output_dir)
    assert not report.ok


# ------------------------------------------------------- 七类失败必须阻断
def test_corrupt_zip_blocks(tmp_path):
    stage(tmp_path)
    path = tmp_path / "gerber.zip"
    path.write_bytes(rebuild_zip((FIXTURES / "gerber.zip").read_bytes(), corrupt_crc=True))
    provider = DirectoryProvider(tmp_path, MAPPING)
    result = exporter(tmp_path, provider).export(ManufacturingRequest(project_dir=copy_project(tmp_path)))
    assert result.status == "blocked" and not result.release_ready
    assert codes(result) & {"MFG-ZIP-002", "MFG-ZIP-005"}
    assert Path(result.output_dir, "BLOCKED.txt").is_file()


def test_truncated_zip_blocks(tmp_path):
    stage(tmp_path)
    path = tmp_path / "gerber.zip"
    path.write_bytes((FIXTURES / "gerber.zip").read_bytes()[:-40])
    provider = DirectoryProvider(tmp_path, MAPPING)
    result = exporter(tmp_path, provider).export(ManufacturingRequest(project_dir=copy_project(tmp_path)))
    assert result.status == "blocked"
    assert "MFG-ZIP-006" in codes(result)


def test_missing_drill_blocks(tmp_path):
    stage(tmp_path)
    path = tmp_path / "gerber.zip"
    path.write_bytes(rebuild_zip((FIXTURES / "gerber.zip").read_bytes(), drop_drill=True))
    provider = DirectoryProvider(tmp_path, MAPPING)
    result = exporter(tmp_path, provider).export(ManufacturingRequest(project_dir=copy_project(tmp_path)))
    assert result.status == "blocked"
    assert "MFG-DRILL-001" in codes(result)


def test_bom_missing_attribute_blocks(tmp_path):
    stage(tmp_path)
    bom_csv(tmp_path, blank_supplier="U1")
    provider = DirectoryProvider(tmp_path, {**MAPPING, "bom": "bom.csv"})
    result = exporter(tmp_path, provider).export(ManufacturingRequest(project_dir=copy_project(tmp_path)))
    assert result.status == "blocked"
    assert "MFG-BOM-003" in codes(result)


def test_pnp_incomplete_blocks(tmp_path):
    stage(tmp_path)
    pnp_csv(tmp_path, drop="U2")
    provider = DirectoryProvider(tmp_path, {**MAPPING, "pnp": "pnp.csv"})
    result = exporter(tmp_path, provider).export(ManufacturingRequest(project_dir=copy_project(tmp_path)))
    assert result.status == "blocked"
    assert "MFG-PNP-003" in codes(result)


def test_pnp_out_of_board_blocks(tmp_path):
    stage(tmp_path)
    pnp_csv(tmp_path, x_override={"U1": "99mm"})
    provider = DirectoryProvider(tmp_path, {**MAPPING, "pnp": "pnp.csv"})
    result = exporter(tmp_path, provider).export(ManufacturingRequest(project_dir=copy_project(tmp_path)))
    assert result.status == "blocked"
    assert "MFG-PNP-004" in codes(result)


def test_project_version_mismatch_blocks(tmp_path):
    project = copy_project(tmp_path, design_version="0.4.1")
    result = exporter(tmp_path).export(ManufacturingRequest(project_dir=project))
    assert result.status == "blocked"
    assert "MFG-VER-001" in codes(result)


def test_exported_project_name_mismatch_blocks(tmp_path):
    project = copy_project(tmp_path, design_name="tactile-8x8-nano")
    result = exporter(tmp_path).export(ManufacturingRequest(project_dir=project))
    assert result.status == "blocked"
    assert "MFG-VER-002" in codes(result)


def test_netlist_inconsistency_blocks(tmp_path):
    stage(tmp_path)
    enet_with_net(tmp_path, {"U1-3": "WRONG_NET"})
    provider = DirectoryProvider(tmp_path, MAPPING)
    result = exporter(tmp_path, provider).export(ManufacturingRequest(project_dir=copy_project(tmp_path)))
    assert result.status == "blocked"
    assert "MFG-NET-002" in codes(result)


def test_export_failure_blocks(tmp_path):
    result = exporter(tmp_path, failing_provider("EDA 会话断开")).export(
        ManufacturingRequest(project_dir=copy_project(tmp_path))
    )
    assert result.status == "export_failed"
    assert not result.export_ok and not result.release_ready
    assert "MFG-EXPORT-001" in codes(result)
    assert result.package_zip is None
    assert (Path(result.output_dir) / "failure.json").is_file()


def test_missing_required_artifact_blocks(tmp_path):
    stage(tmp_path)
    provider = DirectoryProvider(tmp_path, {key: value for key, value in MAPPING.items() if key != "enet"})
    result = exporter(tmp_path, provider).export(ManufacturingRequest(project_dir=copy_project(tmp_path)))
    assert result.status == "export_failed"
    assert "MFG-EXPORT-002" in codes(result)


# ------------------------------------------------------------- 路径越界
def test_project_outside_allowed_root_is_rejected(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    project = copy_project(outside)
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    engine = ManufacturingExporter(
        policy=policy(), output_root=tmp_path / "out", allowed_project_roots=[allowed],
        provider=DirectoryProvider(FIXTURES, MAPPING),
    )
    result = engine.export(ManufacturingRequest(project_dir=project))
    assert result.status == "rejected"
    assert "MFG-PATH-001" in codes(result)
    assert not (tmp_path / "out").exists()


def test_output_root_override_is_rejected(tmp_path):
    engine = exporter(tmp_path)
    result = engine.export(
        ManufacturingRequest(project_dir=copy_project(tmp_path), output_root=tmp_path / "elsewhere")
    )
    assert result.status == "rejected"
    assert "MFG-PATH-002" in codes(result)


def test_artifact_filename_traversal_blocks(tmp_path):
    payloads = [
        ExportPayload("gerber", "gerber.zip", (FIXTURES / "gerber.zip").read_bytes()),
        ExportPayload("bom", "../bom.xlsx", (FIXTURES / "bom.xlsx").read_bytes()),
        ExportPayload("pnp", "pnp.csv", (FIXTURES / "pnp.csv").read_bytes()),
        ExportPayload("netlist", "netlist.net", (FIXTURES / "netlist.net").read_bytes()),
        ExportPayload("enet", "design.enet", (FIXTURES / "design.enet").read_bytes()),
    ]
    result = exporter(tmp_path, StaticProvider(payloads)).export(
        ManufacturingRequest(project_dir=copy_project(tmp_path))
    )
    assert result.status == "export_failed"
    assert "MFG-PATH-003" in codes(result)


def test_zip_entry_traversal_blocks(tmp_path):
    stage(tmp_path)
    path = tmp_path / "gerber.zip"
    path.write_bytes(rebuild_zip(
        (FIXTURES / "gerber.zip").read_bytes(), extra={"../evil.txt": b"x"},
    ))
    provider = DirectoryProvider(tmp_path, MAPPING)
    result = exporter(tmp_path, provider).export(ManufacturingRequest(project_dir=copy_project(tmp_path)))
    assert result.status == "blocked"
    assert "MFG-PATH-003" in codes(result)


def test_policy_rejects_path_like_design_name():
    with pytest.raises(ManufacturingError):
        ManufacturingPolicy(design_name="../evil", design_version="0.5.0")
    with pytest.raises(ManufacturingError):
        ManufacturingPolicy(design_name="board", design_version="0.5.0", board_width_mm=0)


# ------------------------------------------------------------- 人工放行
def test_release_requires_independent_human(tmp_path):
    result = exporter(tmp_path).export(ManufacturingRequest(project_dir=copy_project(tmp_path)))
    engine = exporter(tmp_path)
    denied = engine.authorize_release(result, ReleaseAuthorization(
        authorized_by="agent", authorized_at="2026-12-11T14:00:00+08:00",
        note="模型自签", scope=result.package_sha256,
    ))
    assert not denied.released
    assert not (Path(result.output_dir) / "release_decision.json").exists()

    wrong_scope = engine.authorize_release(result, ReleaseAuthorization(
        authorized_by="Yuan", authorized_at="2026-12-11T14:00:00+08:00",
        note="人工核对", scope="0" * 64,
    ))
    assert not wrong_scope.released

    ok = engine.authorize_release(result, ReleaseAuthorization(
        authorized_by="Yuan", authorized_at="2026-12-11T14:00:00+08:00",
        note="人工核对 Gerber/BOM/PnP 后放行", scope=result.package_sha256,
    ))
    assert ok.released and result.released
    decision = json.loads((Path(result.output_dir) / "release_decision.json").read_text(encoding="utf-8"))
    assert decision["authorized_by"] == "Yuan"
    assert decision["package_sha256"] == result.package_sha256


def test_blocked_package_cannot_be_released(tmp_path):
    project = copy_project(tmp_path, design_version="0.4.1")
    result = exporter(tmp_path).export(ManufacturingRequest(project_dir=project))
    decision = exporter(tmp_path).authorize_release(result, ReleaseAuthorization(
        authorized_by="Yuan", authorized_at="2026-12-11T14:00:00+08:00",
        note="试图放行未通过验收的包", scope=result.package_sha256 or "0" * 64,
    ))
    assert not decision.released


# --------------------------------------------------------- 工程版本声明
def test_stamp_project_identity(tmp_path):
    project = copy_project(tmp_path)
    (project / "project_identity.json").unlink()
    stamp_project_identity(project, design_name="tactile-4x4-nano", design_version="0.5.0", spec_name="04x04")
    payload = json.loads((project / "project_identity.json").read_text(encoding="utf-8"))
    assert payload["design_name"] == "tactile-4x4-nano"
    assert payload["design_version"] == "0.5.0"
    assert len(payload["manifest_sha256"]) == 64


# --------------------------------------------------------- 导出 JS 契约
JS_EXPORT = Path(__file__).resolve().parents[1] / "src/arrayboard/js/mfg_export_all.js"
JS_HARNESS = r"""
const fs = require("fs");
const source = fs.readFileSync(process.argv[2], "utf8");
const calls = [];
function makeFile(name, text) {
  return { name, size: text.length, arrayBuffer: async () => Buffer.from(text, "binary") };
}
const btoa = (value) => Buffer.from(value, "binary").toString("base64");
const ESYS_Unit = { MILLIMETER: "mm", INCH: "in" };
const ESYS_NetlistType = { JLCEDA_PRO: "JLCEDA", PROTEL2: "Protel2" };
const eda = { pcb_ManufactureData: {
  getGerberFile: async (...args) => { calls.push(["gerber", args]); return makeFile("g.zip", "GERBER"); },
  getBomFile: async (...args) => { calls.push(["bom", args]); return makeFile("b.csv", "BOM"); },
  getPickAndPlaceFile: async (...args) => { calls.push(["pnp", args]); return makeFile("p.csv", "PNP"); },
  getNetlistFile: async (...args) => { calls.push(["net", args]); return makeFile("n.txt", "NET"); },
}};
const request = { fileBase: "ASDA_TEST" };
const run = new Function("request", "eda", "ESYS_Unit", "ESYS_NetlistType", "btoa",
  "return (async () => {" + source + "})();");
run(request, eda, ESYS_Unit, ESYS_NetlistType, btoa)
  .then((result) => console.log(JSON.stringify({ result, calls })))
  .catch((error) => { console.error(error); process.exit(1); });
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node 不可用")
def test_export_js_contract(tmp_path):
    harness = tmp_path / "harness.js"
    harness.write_text(JS_HARNESS, encoding="utf-8")
    proc = subprocess.run(
        ["node", str(harness), str(JS_EXPORT)], capture_output=True, text=True, timeout=30, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    result = payload["result"]
    assert result["ok"] is True and result["errors"] == []
    for key in ("gerber", "bom", "pnp", "enet", "netlist"):
        assert result[key]["b64"] and result[key]["size"] > 0
    calls = {name: args for name, args in payload["calls"]}
    gerber = calls["gerber"]
    assert gerber[2] == "mm"
    assert gerber[3] == {"integerNumber": 4, "decimalNumber": 5}
    assert gerber[4]["metallicDrillingInformation"] is True
    assert gerber[4]["nonMetallicDrillingInformation"] is True
    assert calls["pnp"][2] == "mm"
    assert calls["net"][1] in {"JLCEDA", "Protel2"}


# ------------------------------------------------------------- 原理图审查
# 官方 skill 是私有外部依赖，不把本地路径写进公开仓库；用环境变量显式指定。
REVIEW_SKILL = Path(os.environ.get("ASDA_SCHEMATIC_REVIEW_SKILL") or "__unset_review_skill__")


def _review_netlist(tmp_path: Path) -> Path:
    payload = {
        "version": "2.0.0",
        "components": {
            "g1": {
                "props": {"Designator": "R1", "Footprint": "R0603", "Supplier Part": "C25804"},
                "pinInfoMap": {"1": {"net": "A"}, "2": {"net": "B"}},
            }
        },
    }
    path = tmp_path / "review.enet"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_review_adapter_reports_blocked_without_skill(tmp_path):
    adapter = SchematicReviewAdapter(
        tmp_path / "missing-skill", allowed_input_roots=[tmp_path], output_root=tmp_path / "out",
    )
    assert not adapter.available()[0]
    result = adapter.review(_review_netlist(tmp_path))
    assert result.status == "blocked"


def test_review_adapter_blocks_outside_input(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    netlist = _review_netlist(outside)
    inside = tmp_path / "inside"
    inside.mkdir()
    adapter = SchematicReviewAdapter(
        REVIEW_SKILL, allowed_input_roots=[inside], output_root=tmp_path / "out",
    )
    if not adapter.available()[0]:
        pytest.skip("node 或 schematic-review 不可用")
    result = adapter.review(netlist)
    assert result.status == "blocked"
    assert "受控输入" in result.blockers[0]


@pytest.mark.skipif(not REVIEW_SKILL.is_dir(), reason="本地未安装 schematic-review")
def test_review_adapter_offline_quick(tmp_path):
    netlist = _review_netlist(tmp_path)
    adapter = SchematicReviewAdapter(
        REVIEW_SKILL, allowed_input_roots=[tmp_path], output_root=tmp_path / "out",
    )
    ready, detail = adapter.available()
    if not ready:
        pytest.skip(detail)
    result = adapter.review(netlist)
    assert result.status in {"ok", "partial"}, (result.status, result.blockers, result.stderr)
    assert result.report_json and Path(result.report_json).is_file()
    assert result.counts.get("total") == len(result.findings)
    assert set(result.counts) >= {"P0", "P1", "P2", "P3"}
    assert all(finding.rule_id for finding in result.findings)
    assert isinstance(blocking_findings(result), tuple)
