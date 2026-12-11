"""制造交付模块的数据模型。

本层只描述事实与判定，不做文件 I/O，也不接受外部任意命令。所有路径在
进入这里之前必须已经过 :mod:`arrayboard.manufacturing.exporter` 的根目录
包含性检查。
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

ARTIFACT_KINDS: tuple[str, ...] = ("gerber", "drill", "bom", "pnp", "netlist", "enet")
REQUIRED_KINDS: tuple[str, ...] = ("gerber", "bom", "pnp", "netlist", "enet")

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,31}$")


class Severity(str, Enum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


class ManufacturingError(RuntimeError):
    """输入或环境不满足制造导出的前置条件。"""


@dataclass(frozen=True)
class Diagnostic:
    """一条可机读的验收诊断。code 稳定，message 面向人。"""

    code: str
    message: str
    severity: Severity = Severity.ERROR
    artifact: str | None = None
    detail: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        value = {
            "code": self.code,
            "severity": self.severity.value,
            "message": self.message,
        }
        if self.artifact:
            value["artifact"] = self.artifact
        if self.detail:
            value["detail"] = _jsonable(self.detail)
        return value


@dataclass(frozen=True)
class Check:
    """单条验收项。status 只取 pass/fail/skip。"""

    id: str
    status: str
    summary: str
    metrics: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "status": self.status,
            "summary": self.summary,
            "metrics": _jsonable(self.metrics),
        }


@dataclass(frozen=True)
class ExportPayload:
    """受控导出后端返回的一份原始文件。

    filename 只能是文件名，不能带目录；真正的落盘路径由本模块决定。
    """

    kind: str
    filename: str
    data: bytes


@dataclass(frozen=True)
class ProjectIdentity:
    """一次导出所针对的工程身份。"""

    name: str
    version: str | None
    manifest: str
    fingerprint: str
    eda_version: str | None = None
    source_files: int = 0
    spec_name: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "manifest": self.manifest,
            "fingerprint": self.fingerprint,
            "eda_version": self.eda_version,
            "source_files": self.source_files,
            "spec_name": self.spec_name,
        }


@dataclass(frozen=True)
class TraceabilityEvidence:
    """把制造包绑定到本次运行的设计计划、PCB 与重开证据。

    所有 SHA-256 均由构建流程在本次运行目录上计算；制造验收会重新读取
    证据目录并逐项复算，历史文件不能只靠文件名冒充本次导出。
    """

    evidence_dir: str
    plan_sha256: str
    expected_netlist_sha256: str
    schematic_netlist_sha256: str
    netlist_diff_sha256: str
    route_verdict_sha256: str
    route_drc_sha256: str
    reopen_sha256: str
    backend_fingerprint_sha256: str
    project_fingerprint: str
    pcb_fingerprint: str
    plan_name: str
    plan_version: str | None
    plan_id: str
    pins: int
    nets: int
    pin_checks_ok: bool
    route_ok: bool
    connectivity_ok: bool
    drc_total: int
    reopen_matches_original: bool
    reopen_drc_total: int
    backend: Mapping[str, Any] = field(default_factory=dict)
    pcb_metrics: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": "asda.manufacturing.traceability/1",
            "evidence_dir": self.evidence_dir,
            "plan_sha256": self.plan_sha256,
            "expected_netlist_sha256": self.expected_netlist_sha256,
            "schematic_netlist_sha256": self.schematic_netlist_sha256,
            "netlist_diff_sha256": self.netlist_diff_sha256,
            "route_verdict_sha256": self.route_verdict_sha256,
            "route_drc_sha256": self.route_drc_sha256,
            "reopen_sha256": self.reopen_sha256,
            "backend_fingerprint_sha256": self.backend_fingerprint_sha256,
            "project_fingerprint": self.project_fingerprint,
            "pcb_fingerprint": self.pcb_fingerprint,
            "plan_name": self.plan_name,
            "plan_version": self.plan_version,
            "plan_id": self.plan_id,
            "pins": self.pins,
            "nets": self.nets,
            "pin_checks_ok": self.pin_checks_ok,
            "route_ok": self.route_ok,
            "connectivity_ok": self.connectivity_ok,
            "drc_total": self.drc_total,
            "reopen_matches_original": self.reopen_matches_original,
            "reopen_drc_total": self.reopen_drc_total,
            "backend": _jsonable(self.backend),
            "pcb_metrics": _jsonable(self.pcb_metrics),
        }


@dataclass(frozen=True)
class ManufacturingPolicy:
    """制造放行口径。由代码/配置构造，不接受模型自由填写。

    design_version 是本次交付应声称的版本；工程内 project_identity.json
    与之不符时，导出照常完成但验收失败（保留证据，不放行）。

    pending_human_release=True 时只生成待人工审核包：不写 release_decision，
    不接受 authorized_by 字符串作为放行凭据。
    """

    design_name: str
    design_version: str
    board_width_mm: float | None = None
    board_height_mm: float | None = None
    required_kinds: tuple[str, ...] = REQUIRED_KINDS
    require_drill: bool = True
    min_copper_layers: int = 2
    release_requires_human: bool = True
    max_artifact_bytes: int = 64 * 1024 * 1024
    max_total_bytes: int = 256 * 1024 * 1024
    position_tolerance_mm: float = 1.0
    traceability: TraceabilityEvidence | None = None
    require_traceability: bool = False
    pending_human_release: bool = False

    def __post_init__(self) -> None:
        if not _NAME_RE.match(self.design_name):
            raise ManufacturingError(f"非法设计名：{self.design_name!r}")
        if not _VERSION_RE.match(self.design_version):
            raise ManufacturingError(f"非法设计版本：{self.design_version!r}")
        for label, value in (("板宽", self.board_width_mm), ("板高", self.board_height_mm)):
            if value is not None and (not math.isfinite(value) or value <= 0):
                raise ManufacturingError(f"{label}必须是有限正数：{value!r}")
        if self.min_copper_layers < 2:
            raise ManufacturingError("两层板至少需要 2 个铜层")
        if self.max_artifact_bytes <= 0 or self.max_total_bytes <= 0:
            raise ManufacturingError("文件大小上限必须为正")
        unknown = set(self.required_kinds) - set(ARTIFACT_KINDS)
        if unknown:
            raise ManufacturingError(f"未知的交付物类型：{sorted(unknown)}")
        if self.require_traceability and self.traceability is None:
            raise ManufacturingError("要求溯源时必须提供 TraceabilityEvidence")

    def to_dict(self) -> dict[str, Any]:
        return {
            "design_name": self.design_name,
            "design_version": self.design_version,
            "board_width_mm": self.board_width_mm,
            "board_height_mm": self.board_height_mm,
            "required_kinds": list(self.required_kinds),
            "require_drill": self.require_drill,
            "min_copper_layers": self.min_copper_layers,
            "release_requires_human": self.release_requires_human,
            "max_artifact_bytes": self.max_artifact_bytes,
            "max_total_bytes": self.max_total_bytes,
            "position_tolerance_mm": self.position_tolerance_mm,
            "traceability": self.traceability.to_dict() if self.traceability else None,
            "require_traceability": self.require_traceability,
            "pending_human_release": self.pending_human_release,
        }


@dataclass(frozen=True)
class ManufacturingRequest:
    """一次制造交付请求。

    output_root 若给出，必须与 exporter 构造时的受控目录一致；这只是让调用
    方显式确认落点，不是让模型自选目录。
    """

    project_dir: Path
    output_root: Path | None = None


@dataclass(frozen=True)
class ArtifactRecord:
    kind: str
    path: str
    bytes: int
    sha256: str
    crc32: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "path": self.path,
            "bytes": self.bytes,
            "sha256": self.sha256,
            "crc32": f"{self.crc32:08x}",
        }


@dataclass
class Acceptance:
    """验收结果。checks_ok 只看是否存在 error 级诊断。"""

    checks: list[Check] = field(default_factory=list)
    diagnostics: list[Diagnostic] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)

    @property
    def errors(self) -> list[Diagnostic]:
        return [item for item in self.diagnostics if item.severity is Severity.ERROR]

    @property
    def warnings(self) -> list[Diagnostic]:
        return [item for item in self.diagnostics if item.severity is Severity.WARNING]

    @property
    def checks_ok(self) -> bool:
        return not self.errors and all(check.status != "fail" for check in self.checks)

    def to_dict(self) -> dict[str, Any]:
        return {
            "checks_ok": self.checks_ok,
            "error_count": len(self.errors),
            "warning_count": len(self.warnings),
            "checks": [item.to_dict() for item in self.checks],
            "diagnostics": [item.to_dict() for item in self.diagnostics],
            "metrics": _jsonable(self.metrics),
        }


@dataclass(frozen=True)
class ReleaseAuthorization:
    """人工放行凭据。

    scope 必须是验收时看到的 package sha256；本模块拒绝 agent/model/auto
    作为放行人，避免把模型输出伪装成人工签核。
    """

    authorized_by: str
    authorized_at: str
    note: str
    scope: str
    decision: str = "release"


@dataclass(frozen=True)
class ReleaseDecision:
    released: bool
    reason: str
    package_sha256: str | None = None
    authorized_by: str | None = None
    authorized_at: str | None = None
    note: str | None = None
    diagnostics: Sequence[Diagnostic] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "released": self.released,
            "reason": self.reason,
            "package_sha256": self.package_sha256,
            "authorized_by": self.authorized_by,
            "authorized_at": self.authorized_at,
            "note": self.note,
            "diagnostics": [item.to_dict() for item in self.diagnostics],
        }


@dataclass
class ManufacturingResult:
    """导出 + 验收 + 打包的统一结果。

    export_ok      文件是否全部产出并落盘
    checks_ok      制造验收是否通过
    release_ready  可提交人工放行（不等于已放行）
    released       已取得人工放行凭据
    """

    ok: bool
    status: str
    export_ok: bool
    checks_ok: bool
    release_ready: bool
    released: bool
    provider: str
    project: ProjectIdentity
    output_dir: str | None
    artifacts: dict[str, str]
    manifest: str | None
    package_zip: str | None
    package_sha256: str | None
    checks: list[Check]
    diagnostics: list[Diagnostic]
    elapsed_s: float
    acceptance_path: str | None = None
    verification_path: str | None = None
    release_path: str | None = None
    traceability: Mapping[str, Any] | None = None

    def summary(self) -> str:
        release = "released" if self.released else ("ready" if self.release_ready else "blocked")
        return (
            f"[{self.status.upper()}] {self.project.name} {self.project.version or '?'} "
            f"export_ok={self.export_ok} checks_ok={self.checks_ok} release={release} "
            f"errors={len([d for d in self.diagnostics if d.severity is Severity.ERROR])}"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "status": self.status,
            "export_ok": self.export_ok,
            "checks_ok": self.checks_ok,
            "release_ready": self.release_ready,
            "released": self.released,
            "provider": self.provider,
            "project": self.project.to_dict(),
            "output_dir": self.output_dir,
            "artifacts": dict(self.artifacts),
            "manifest": self.manifest,
            "package_zip": self.package_zip,
            "package_sha256": self.package_sha256,
            "checks": [item.to_dict() for item in self.checks],
            "diagnostics": [item.to_dict() for item in self.diagnostics],
            "elapsed_s": self.elapsed_s,
            "acceptance": self.acceptance_path,
            "verification": self.verification_path,
            "release_decision": self.release_path,
            "traceability": _jsonable(self.traceability),
        }


def _jsonable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def compact_json(value: Any) -> str:
    return json.dumps(_jsonable(value), ensure_ascii=False, indent=2, sort_keys=True)


def error_codes(diagnostics: Iterable[Diagnostic]) -> set[str]:
    return {item.code for item in diagnostics if item.severity is Severity.ERROR}
