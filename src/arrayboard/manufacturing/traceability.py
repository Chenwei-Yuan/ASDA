"""把制造包绑定到本次运行的真实设计证据。

本模块只读运行目录，不执行 EDA、不信任文件名本身。所有判断都基于
DesignPlan、原理图/PCB 源文件、逐引脚网表、DRC/连通性和独立重开结果的
SHA-256；制造验收会重新读取并复算这些哈希。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .formats import FormatError, read_protel2, compare_netlists
from .models import (
    Diagnostic,
    ManufacturingError,
    ManufacturingPolicy,
    ProjectIdentity,
    TraceabilityEvidence,
)

_FINGERPRINT_SUFFIXES = {".eprj3", ".esch2", ".epcb2", ".epan2"}
_EVIDENCE_FILES = (
    "plan.json",
    "expected.net",
    "netlist.net",
    "netlist_diff.json",
    "pcb_route_verdict.json",
    "pcb_route_drc.json",
    "backend_fingerprint.json",
)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_bytes(path: Path, label: str) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise ManufacturingError(f"缺少{label}：{path}：{exc}") from exc


def _required_int(mapping: Mapping[str, Any], keys: Sequence[str], label: str) -> int:
    for key in keys:
        if key in mapping:
            value = mapping[key]
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ManufacturingError(f"{label}的 {key} 必须是非负整数：{value!r}")
            return value
    raise ManufacturingError(f"{label}缺少可判定的整数计数：{list(keys)}")


def _read_json(path: Path, label: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ManufacturingError(f"{label}不可读：{path}：{exc}") from exc
    if not isinstance(value, dict):
        raise ManufacturingError(f"{label}必须是 JSON 对象：{path}")
    return value


def _fingerprint(root: Path, suffixes: set[str]) -> str:
    files = sorted(
        (path for path in root.rglob("*") if path.is_file() and path.suffix.lower() in suffixes),
        key=lambda path: path.relative_to(root).as_posix(),
    )
    digest = hashlib.sha256()
    for path in files:
        relative = path.relative_to(root).as_posix()
        digest.update(relative.encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _find_reopen(evidence_dir: Path) -> Path:
    matches = sorted(evidence_dir.rglob("pcb_reopen_routing.json"))
    if len(matches) != 1:
        raise ManufacturingError(f"运行目录必须恰好包含一份 pcb_reopen_routing.json，实际 {len(matches)} 份")
    return matches[0]


def collect_traceability(
    evidence_dir: str | Path,
    project_dir: str | Path,
    *,
    design_name: str,
    design_version: str,
) -> TraceabilityEvidence:
    """从一次运行目录构造可复算的制造溯源证据。"""
    evidence = Path(evidence_dir).resolve()
    project = Path(project_dir).resolve()
    if not evidence.is_dir():
        raise ManufacturingError(f"运行证据目录不存在：{evidence}")
    if not project.is_dir():
        raise ManufacturingError(f"工程目录不存在：{project}")
    raw: dict[str, bytes] = {}
    for name in _EVIDENCE_FILES:
        raw[name] = _read_bytes(evidence / name, name)
    reopen_path = _find_reopen(evidence)
    raw["pcb_reopen_routing.json"] = _read_bytes(reopen_path, "独立重开证据")

    plan = _read_json(evidence / "plan.json", "DesignPlan")
    spec = plan.get("spec") if isinstance(plan.get("spec"), dict) else {}
    plan_name = str(spec.get("name") or plan.get("name") or "")
    plan_version = str(spec.get("version") or design_version)
    netlist_diff = _read_json(evidence / "netlist_diff.json", "逐引脚网表校验")
    route = _read_json(evidence / "pcb_route_verdict.json", "PCB 布线裁决")
    route_drc = _read_json(evidence / "pcb_route_drc.json", "PCB DRC")
    reopen = _read_json(reopen_path, "独立重开路由")
    backend = _read_json(evidence / "backend_fingerprint.json", "后端指纹")

    # 缺失的计数不能被解释成 0：先要求字段存在且为合法非负整数。
    pins = _required_int(netlist_diff, ("expected_pins",), "逐引脚网表校验")
    nets = _required_int(netlist_diff, ("expected_nets",), "逐引脚网表校验")
    drc_total = _required_int(route_drc, ("total", "violations"), "PCB DRC")
    reopen_drc = reopen.get("drc")
    if not isinstance(reopen_drc, dict):
        raise ManufacturingError("独立重开证据缺少 drc 对象")
    reopen_drc_total = _required_int(reopen_drc, ("total", "violations"), "独立重开 DRC")
    metrics_raw = route.get("metrics")
    if not isinstance(metrics_raw, dict):
        raise ManufacturingError("PCB 布线裁决缺少 metrics 对象")
    for key in ("trace_count", "via_count", "ratline_count"):
        _required_int(metrics_raw, (key,), "PCB 布线指标")
    connectivity = route.get("connectivity")
    if not isinstance(connectivity, dict) or not isinstance(connectivity.get("ok"), bool):
        raise ManufacturingError("PCB 布线裁决缺少可判定的 connectivity.ok")
    for key in ("shorts", "unconnected", "floating_copper"):
        if not isinstance(connectivity.get(key), list):
            raise ManufacturingError(f"PCB 连通性缺少 {key} 列表")
    eda_version = backend.get("eda_version") or backend.get("edaVersion")
    if not isinstance(eda_version, str) or not eda_version.strip():
        raise ManufacturingError("后端指纹缺少 EDA 版本")

    plan_sha = _sha256(raw["plan.json"])
    trace = TraceabilityEvidence(
        evidence_dir=str(evidence),
        plan_sha256=plan_sha,
        expected_netlist_sha256=_sha256(raw["expected.net"]),
        schematic_netlist_sha256=_sha256(raw["netlist.net"]),
        netlist_diff_sha256=_sha256(raw["netlist_diff.json"]),
        route_verdict_sha256=_sha256(raw["pcb_route_verdict.json"]),
        route_drc_sha256=_sha256(raw["pcb_route_drc.json"]),
        reopen_sha256=_sha256(raw["pcb_reopen_routing.json"]),
        backend_fingerprint_sha256=_sha256(raw["backend_fingerprint.json"]),
        project_fingerprint=_fingerprint(project, _FINGERPRINT_SUFFIXES),
        pcb_fingerprint=_fingerprint(project, {".epcb2"}),
        plan_name=plan_name,
        plan_version=plan_version,
        plan_id=plan_sha[:12],
        pins=pins,
        nets=nets,
        pin_checks_ok=bool(netlist_diff.get("ok")) and not netlist_diff.get("errors"),
        route_ok=bool(route.get("ok")),
        connectivity_ok=bool((route.get("connectivity") or {}).get("ok")),
        drc_total=drc_total,
        reopen_matches_original=bool(reopen.get("matches_original")),
        reopen_drc_total=reopen_drc_total,
        backend={str(key): value for key, value in backend.items()},
        pcb_metrics={
            "trace_count": (route.get("metrics") or {}).get("trace_count"),
            "via_count": (route.get("metrics") or {}).get("via_count"),
            "ratline_count": (route.get("metrics") or {}).get("ratline_count"),
            "single_island_nets": (route.get("connectivity") or {}).get("single_island_nets"),
            "shorts": (route.get("connectivity") or {}).get("shorts"),
            "unconnected": (route.get("connectivity") or {}).get("unconnected"),
            "floating_copper": (route.get("connectivity") or {}).get("floating_copper"),
        },
    )
    if not plan_name:
        raise ManufacturingError("DesignPlan 缺少 spec.name")
    return trace


def verify_traceability(
    trace: TraceabilityEvidence,
    *,
    policy: ManufacturingPolicy,
    project_dir: str | Path,
    identity: ProjectIdentity,
    artifacts: Mapping[str, bytes],
    protel,
    enet,
    allowed_roots: Sequence[str | Path],
) -> tuple[Diagnostic, ...]:
    """复核溯源证据；任何不一致都返回 error，阻断释放。"""
    problems: list[Diagnostic] = []

    def error(code: str, message: str, detail: Mapping[str, Any] | None = None) -> None:
        problems.append(Diagnostic(code, message, detail=detail or {}))

    evidence = Path(trace.evidence_dir).resolve()
    project = Path(project_dir).resolve()
    if not evidence.is_dir():
        error("MFG-TRACE-001", "溯源证据目录不存在", {"evidence_dir": str(evidence)})
        return tuple(problems)
    if not any(_inside(evidence, Path(root).resolve()) for root in allowed_roots):
        error("MFG-TRACE-001", "溯源证据目录越出受控工程根", {"evidence_dir": str(evidence)})

    # 1) 本次运行的证据文件必须逐字节匹配构建时记录。
    for name in _EVIDENCE_FILES:
        path = evidence / name
        if not path.is_file():
            error("MFG-TRACE-002", f"缺少本次运行证据：{name}", {"file": name})
    reopen_path = next(iter(sorted(evidence.rglob("pcb_reopen_routing.json"))), None)
    if reopen_path is None:
        error("MFG-TRACE-002", "缺少独立重开证据 pcb_reopen_routing.json")
    else:
        expected_reopen = _sha256(reopen_path.read_bytes())
        if expected_reopen != trace.reopen_sha256:
            error("MFG-TRACE-008", "独立重开证据哈希与构建记录不一致",
                  {"expected": trace.reopen_sha256, "actual": expected_reopen})

    hash_pairs = (
        ("plan.json", trace.plan_sha256, "MFG-TRACE-003"),
        ("expected.net", trace.expected_netlist_sha256, "MFG-TRACE-003"),
        ("netlist.net", trace.schematic_netlist_sha256, "MFG-TRACE-003"),
        ("netlist_diff.json", trace.netlist_diff_sha256, "MFG-TRACE-004"),
        ("pcb_route_verdict.json", trace.route_verdict_sha256, "MFG-TRACE-007"),
        ("pcb_route_drc.json", trace.route_drc_sha256, "MFG-TRACE-007"),
        ("backend_fingerprint.json", trace.backend_fingerprint_sha256, "MFG-TRACE-006"),
    )
    for name, expected, code in hash_pairs:
        path = evidence / name
        if path.is_file() and _sha256(path.read_bytes()) != expected:
            error(code, f"{name} 与构建记录的哈希不一致", {"file": name})

    # 2) 工程身份、计划、PCB 源文件必须对得上。
    if trace.project_fingerprint != identity.fingerprint:
        error("MFG-TRACE-005", "工程源码指纹与本次 DesignPlan 运行不一致",
              {"expected": trace.project_fingerprint, "actual": identity.fingerprint})
    actual_pcb = _fingerprint(project, {".epcb2"})
    if trace.pcb_fingerprint != actual_pcb:
        error("MFG-TRACE-005", "PCB 源文件指纹与本次运行不一致",
              {"expected": trace.pcb_fingerprint, "actual": actual_pcb})
    if trace.plan_name != policy.design_name:
        error("MFG-TRACE-009", "DesignPlan 名称与制造策略不一致",
              {"plan": trace.plan_name, "policy": policy.design_name})
    if identity.version != policy.design_version:
        error("MFG-TRACE-009", "工程版本声明与制造策略不一致",
              {"project": identity.version, "policy": policy.design_version})
    if trace.plan_version and trace.plan_version != policy.design_version:
        error("MFG-TRACE-009", "DesignPlan 版本与制造策略不一致",
              {"plan": trace.plan_version, "policy": policy.design_version})
    backend_eda = str(trace.backend.get("eda_version") or trace.backend.get("edaVersion") or "")
    if identity.eda_version and backend_eda and backend_eda != identity.eda_version:
        error("MFG-TRACE-006", "后端 EDA 版本与工程指纹不一致",
              {"backend": backend_eda, "project": identity.eda_version})

    # 3) 逐引脚：设计期望、原理图导出、PCB 导出、.enet 必须互相一致。
    expected_path = evidence / "expected.net"
    schematic_path = evidence / "netlist.net"
    try:
        expected = read_protel2(expected_path.read_bytes())
        schematic = read_protel2(schematic_path.read_bytes())
    except (OSError, FormatError) as exc:
        error("MFG-TRACE-010", f"设计/原理图网表无法解析：{exc}")
        expected = schematic = None
    if expected is not None:
        if expected.pins != trace.pins or len(expected.nets) != trace.nets:
            error("MFG-TRACE-010", "DesignPlan 网表引脚/网数与构建记录不一致",
                  {"pins": expected.pins, "nets": len(expected.nets)})
    if protel is not None and expected is not None:
        differences = compare_netlists(expected, protel)
        if differences:
            error("MFG-TRACE-009", "PCB 导出网表与 DesignPlan 期望网表不一致",
                  {"differences": differences[:12]})
        if protel.pins != trace.pins:
            error("MFG-TRACE-009", "PCB 导出网表引脚数与 DesignPlan 不一致",
                  {"expected": trace.pins, "actual": protel.pins})
    elif protel is None:
        error("MFG-TRACE-009", "缺少可解析的 Protel2 制造网表")
    if protel is not None and schematic is not None:
        differences = compare_netlists(schematic, protel)
        if differences:
            error("MFG-TRACE-009", "PCB 导出网表与原理图导出网表不一致",
                  {"differences": differences[:12]})
    if enet is not None and expected is not None:
        differences = compare_netlists(expected, enet)
        if differences:
            error("MFG-TRACE-009", "制造 .enet 与 DesignPlan 期望网表不一致",
                  {"differences": differences[:12]})

    # 4) 布线、DRC、连通性、独立重开不能只看一个总结布尔值。
    if not trace.pin_checks_ok:
        error("MFG-TRACE-004", "逐引脚网表校验未通过")
    if not trace.route_ok:
        error("MFG-TRACE-007", "PCB 布线裁决未通过")
    if not trace.connectivity_ok:
        error("MFG-TRACE-007", "PCB 铜箔连通性未通过")
    if trace.drc_total != 0:
        error("MFG-TRACE-007", "本次 PCB DRC 存在违规", {"total": trace.drc_total})
    if not trace.reopen_matches_original:
        error("MFG-TRACE-008", "独立重开结果与原始布线不一致")
    if trace.reopen_drc_total != 0:
        error("MFG-TRACE-008", "独立重开 DRC 存在违规", {"total": trace.reopen_drc_total})
    metrics = trace.pcb_metrics
    if int(metrics.get("trace_count") or 0) <= 0:
        error("MFG-TRACE-007", "本次 PCB 没有布线走线")
    if int(metrics.get("ratline_count") or 0) != 0:
        error("MFG-TRACE-007", "本次 PCB 仍有飞线", {"ratlines": metrics.get("ratline_count")})
    for label in ("shorts", "unconnected", "floating_copper"):
        if metrics.get(label):
            error("MFG-TRACE-007", f"本次 PCB 存在{label}", {"items": metrics.get(label)})
    return tuple(problems)


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
    except ValueError:
        return False
    return True
