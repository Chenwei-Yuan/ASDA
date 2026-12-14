"""制造交付的编排层：路径约束、导出后端、验收、打包与人工放行。

设计边界
========
* 不接受模型给出的任意路径或命令。工程目录必须位于构造时给定的
  ``allowed_project_roots`` 内；输出目录在构造时固定；导出后端是显式注入的
  受控对象，本模块从不拼 shell 命令。
* "导出成功"与"制造放行"分离：前者只表示文件产出，后者要求全部验收项
  通过、包完整性复算通过，并且有独立的人工签核凭据。
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter
from typing import Any, Iterable, Mapping, Protocol, Sequence

from .checks import CheckContext, evaluate
from .formats import (
    DrillFile,
    FormatError,
    GerberArchive,
    read_bom,
    read_enet,
    read_excellon,
    read_gerber_archive,
    read_pnp,
    read_protel2,
    safe_basename,
)
from .models import (
    ARTIFACT_KINDS,
    Acceptance,
    Diagnostic,
    ExportPayload,
    ManufacturingError,
    ManufacturingPolicy,
    ManufacturingRequest,
    ManufacturingResult,
    ProjectIdentity,
    ReleaseAuthorization,
    ReleaseDecision,
    compact_json,
)
from .package import build_package, finalize_acceptance, verify_package
from .traceability import verify_traceability

_IDENTITY_FILE = "project_identity.json"
_FINGERPRINT_SUFFIXES = {".eprj3", ".esch2", ".epcb2", ".epan2"}
_FORBIDDEN_ACTORS = {"agent", "model", "assistant", "auto", "bot", "system", "ai", "llm"}
_CLOCK_TOLERANCE = 0


class ManufacturingProvider(Protocol):
    """受控导出后端。

    输入是已通过根目录校验的工程目录；输出必须是内存中的文件，路径由
    制造模块自行决定。任何异常都会被转成结构化失败，不会向外抛。
    """

    name: str

    def export(self, project_dir: Path, policy: ManufacturingPolicy) -> Sequence[ExportPayload]:
        ...


@dataclass(frozen=True)
class DirectoryProvider:
    """从受控目录读取已导出的文件，供离线验收与复现实验使用。

    mapping 固定为 ``{kind: 文件名}``，不做通配符搜索，避免把任意文件
    误当成交付物。
    """

    source: Path
    mapping: Mapping[str, str]
    name: str = "directory"

    def export(self, project_dir: Path, policy: ManufacturingPolicy) -> Sequence[ExportPayload]:
        root = Path(self.source).resolve()
        if not root.is_dir():
            raise ManufacturingError(f"导出源目录不存在：{root}")
        payloads: list[ExportPayload] = []
        for kind, filename in self.mapping.items():
            target = (root / filename).resolve()
            if not _inside(target, root):
                raise ManufacturingError(f"{kind} 文件越出导出源目录：{filename}")
            if not target.is_file():
                raise ManufacturingError(f"缺少 {kind} 文件：{filename}")
            payloads.append(ExportPayload(kind=kind, filename=target.name, data=target.read_bytes()))
        return payloads


@dataclass(frozen=True)
class StaticProvider:
    """测试与上层适配器使用：直接给内存字节。"""

    payloads: Sequence[ExportPayload]
    name: str = "static"

    def export(self, project_dir: Path, policy: ManufacturingPolicy) -> Sequence[ExportPayload]:
        return list(self.payloads)


class _FailingProvider:
    name = "failing"

    def __init__(self, message: str):
        self.message = message

    def export(self, project_dir: Path, policy: ManufacturingPolicy) -> Sequence[ExportPayload]:
        raise ManufacturingError(self.message)


class ManufacturingExporter:
    def __init__(
        self,
        *,
        policy: ManufacturingPolicy,
        output_root: str | Path,
        allowed_project_roots: Sequence[str | Path],
        provider: ManufacturingProvider,
        clock: Any = None,
    ):
        if not allowed_project_roots:
            raise ManufacturingError("必须至少指定一个受控工程根目录")
        self.policy = policy
        self.output_root = Path(output_root).resolve()
        self.allowed_project_roots = tuple(Path(root).resolve() for root in allowed_project_roots)
        for root in self.allowed_project_roots:
            if not root.is_dir():
                raise ManufacturingError(f"受控工程根目录不存在：{root}")
        self.provider = provider
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    # ------------------------------------------------------------------ public
    def export(self, request: ManufacturingRequest) -> ManufacturingResult:
        started = perf_counter()
        now = self.clock()
        if request.output_root is not None:
            requested = Path(request.output_root).resolve()
            if requested != self.output_root:
                return self._reject(
                    "输出目录不在受控范围", "MFG-PATH-002",
                    detail={"requested": str(requested), "controlled": str(self.output_root)},
                    started=started, now=now,
                )
        try:
            project = self._resolve_project(request.project_dir)
        except ManufacturingError as exc:
            return self._reject(str(exc), "MFG-PATH-001",
                                detail={"project": str(request.project_dir)}, started=started, now=now)
        if _inside(self.output_root, project):
            return self._reject("输出目录不能位于工程目录内", "MFG-PATH-002",
                                detail={"project": str(project)}, started=started, now=now)

        self.output_root.mkdir(parents=True, exist_ok=True)
        identity_before = self._identity(project)
        try:
            payloads = list(self.provider.export(project, self.policy))
        except Exception as exc:  # 受控后端失败：保留失败证据，不生成包
            return self._failure(
                identity_before, f"导出后端失败：{exc}", "MFG-EXPORT-001",
                started=started, now=now, detail={"provider": self.provider.name},
            )

        problems: list[Diagnostic] = []
        artifacts: dict[str, bytes] = {}
        filenames: dict[str, str] = {}
        drills: list[DrillFile] = []
        for payload in payloads:
            kind = payload.kind
            if kind not in ARTIFACT_KINDS:
                problems.append(Diagnostic("MFG-EXPORT-002", f"未知交付物类型：{kind}", artifact=str(kind)))
                continue
            name, issue = safe_basename(payload.filename)
            if issue:
                problems.append(Diagnostic("MFG-PATH-003", f"{kind} 文件名不安全：{issue}", artifact=kind))
                continue
            if not isinstance(payload.data, (bytes, bytearray)) or not payload.data:
                problems.append(Diagnostic("MFG-EXPORT-003", f"{kind} 内容为空", artifact=kind))
                continue
            if kind in artifacts:
                problems.append(Diagnostic("MFG-EXPORT-004", f"{kind} 重复导出", artifact=kind))
                continue
            artifacts[kind] = bytes(payload.data)
            filenames[kind] = name

        missing = [kind for kind in self.policy.required_kinds if kind not in artifacts]
        if missing:
            problems.append(Diagnostic(
                "MFG-EXPORT-002", "缺少必需交付物：" + "、".join(missing),
                detail={"missing": missing},
            ))
        if problems:
            return self._failure(
                identity_before, "导出未产出完整交付物", "MFG-EXPORT-002",
                started=started, now=now, diagnostics=problems,
            )

        archive = self._read_gerber(artifacts, problems)
        if "drill" in artifacts:
            try:
                drills.append(read_excellon(filenames["drill"], artifacts["drill"]))
            except FormatError as exc:
                problems.append(Diagnostic("MFG-DRILL-005", f"钻孔文件无法解析：{exc}", artifact="drill"))
        if archive is not None:
            for name, data in archive.drills.items():
                try:
                    drills.append(read_excellon(name, data))
                except FormatError as exc:
                    problems.append(Diagnostic("MFG-DRILL-005", f"{name} 无法解析：{exc}", artifact="drill"))

        bom = self._parse("bom", artifacts, problems, read_bom)
        pnp = self._parse("pnp", artifacts, problems, read_pnp)
        protel = self._parse("netlist", artifacts, problems, read_protel2)
        enet = self._parse("enet", artifacts, problems, read_enet)

        trace_diagnostics: list[Diagnostic] = []
        if self.policy.traceability is not None:
            try:
                trace_diagnostics = list(verify_traceability(
                    self.policy.traceability,
                    policy=self.policy,
                    project_dir=project,
                    identity=identity_before,
                    artifacts=artifacts,
                    protel=protel,
                    enet=enet,
                    allowed_roots=self.allowed_project_roots,
                ))
            except Exception as exc:
                trace_diagnostics.append(Diagnostic(
                    "MFG-TRACE-001", f"制造溯源复核失败：{exc}",
                    detail={"error": str(exc)},
                ))
        elif self.policy.require_traceability:
            trace_diagnostics.append(Diagnostic(
                "MFG-TRACE-001", "制造策略要求本次运行溯源，但未提供 TraceabilityEvidence",
            ))

        identity_after = self._identity(project)
        context = CheckContext(
            policy=self.policy,
            identity_before=identity_before,
            identity_after=identity_after,
            artifacts=artifacts,
            filenames=filenames,
            archive=archive,
            drills=tuple(drills),
            bom=bom,
            pnp=pnp,
            protel=protel,
            enet=enet,
            traceability=self.policy.traceability,
            traceability_diagnostics=tuple(trace_diagnostics),
        )
        acceptance = evaluate(context)
        for diagnostic in problems:
            acceptance.diagnostics.append(diagnostic)

        try:
            package = build_package(
                output_root=self.output_root, policy=self.policy, identity=identity_before,
                provider=self.provider.name, artifacts=[(kind, filenames[kind], data) for kind, data in artifacts.items()],
                acceptance=acceptance, archive=archive, now=now,
                traceability=self.policy.traceability.to_dict() if self.policy.traceability else None,
            )
        except (OSError, ValueError, ManufacturingError) as exc:
            return self._failure(
                identity_before, f"打包失败：{exc}", "MFG-EXPORT-005",
                started=started, now=now, diagnostics=problems,
            )

        integrity = verify_package(package.directory)
        finalize_acceptance(acceptance=acceptance, integrity=integrity, context=context)
        blocked = not acceptance.checks_ok or not integrity.ok
        self._write_acceptance(package.directory, acceptance, identity_before, integrity,
                               provider=self.provider.name, blocked=blocked,
                               package_sha256=package.package_sha256,
                               traceability=self.policy.traceability.to_dict() if self.policy.traceability else None)
        elapsed = round(perf_counter() - started, 3)
        ok = not blocked
        return ManufacturingResult(
            ok=ok,
            status="packaged" if ok else "blocked",
            export_ok=True,
            checks_ok=acceptance.checks_ok,
            release_ready=ok,
            released=False,
            provider=self.provider.name,
            project=identity_before,
            output_dir=str(package.directory),
            artifacts=dict(package.artifacts),
            manifest=str(package.manifest),
            package_zip=str(package.package_zip),
            package_sha256=package.package_sha256,
            checks=acceptance.checks,
            diagnostics=acceptance.diagnostics,
            elapsed_s=elapsed,
            acceptance_path=str(package.directory / "acceptance.json"),
            verification_path=str(package.directory / "verification.json"),
            traceability=self.policy.traceability.to_dict() if self.policy.traceability else None,
        )

    # ------------------------------------------------------------- 人工放行
    def authorize_release(
        self, result: ManufacturingResult, authorization: ReleaseAuthorization,
    ) -> ReleaseDecision:
        """人工放行。不满足条件时只返回拒绝原因，不写任何放行文件。"""
        diagnostics: list[Diagnostic] = []
        if self.policy.pending_human_release:
            return ReleaseDecision(
                False,
                "本轮仅生成待人工审核包，不提供程序化放行；请人工核对后走独立签核流程",
            )
        if not result.release_ready or not result.output_dir:
            return ReleaseDecision(False, "制造包未通过验收，不能放行")
        actor = authorization.authorized_by.strip()
        if not actor or actor.lower() in _FORBIDDEN_ACTORS:
            return ReleaseDecision(False, "放行人必须是独立的人工角色，不能是 agent/model/auto")
        if authorization.decision != "release":
            return ReleaseDecision(False, "人工决定为不放行")
        if not authorization.note.strip():
            return ReleaseDecision(False, "放行备注不能为空")
        if authorization.scope != result.package_sha256:
            return ReleaseDecision(
                False, "放行凭据指向的包哈希与当前包不一致",
                package_sha256=result.package_sha256,
            )
        directory = Path(result.output_dir).resolve()
        if not _inside(directory, self.output_root):
            return ReleaseDecision(False, "放行目录越出受控输出根")
        integrity = verify_package(directory)
        if not integrity.ok:
            return ReleaseDecision(False, "放行前完整性复算失败",
                                   diagnostics=[Diagnostic("MFG-INT-001", "; ".join(integrity.errors[:5]))])
        decision = {
            "schema": "asda.manufacturing.release/1",
            "released": True,
            "package_sha256": result.package_sha256,
            "authorized_by": actor,
            "authorized_at": authorization.authorized_at,
            "note": authorization.note,
            "decision": "release",
            "recorded_at": self.clock().isoformat(timespec="seconds"),
            "integrity_checked": True,
        }
        path = directory / "release_decision.json"
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(compact_json(decision) + "\n", encoding="utf-8")
        os.replace(temporary, path)
        blocked = directory / "BLOCKED.txt"
        if blocked.exists():
            blocked.unlink()
        result.released = True
        result.release_path = str(path)
        if result.acceptance_path:
            _patch_release(result.acceptance_path, decision)
        return ReleaseDecision(
            True, "已记录人工放行", package_sha256=result.package_sha256,
            authorized_by=actor, authorized_at=authorization.authorized_at,
            note=authorization.note, diagnostics=tuple(diagnostics),
        )

    # ------------------------------------------------------------------ 内部
    def _resolve_project(self, value: str | Path) -> Path:
        path = Path(value)
        if not path.is_absolute():
            raise ManufacturingError(f"工程路径必须是绝对路径：{value}")
        resolved = path.resolve()
        if not any(_inside(resolved, root) for root in self.allowed_project_roots):
            raise ManufacturingError("工程目录不在受控根目录内")
        if resolved.suffix == ".eprj3":
            resolved = resolved.parent
        if not resolved.is_dir():
            raise ManufacturingError(f"工程目录不存在：{resolved}")
        manifests = sorted(resolved.glob("*.eprj3"))
        if len(manifests) != 1:
            raise ManufacturingError(f"工程目录必须恰好包含一个 .eprj3，实际 {len(manifests)} 个")
        return resolved

    def _identity(self, project: Path) -> ProjectIdentity:
        manifest = next(iter(sorted(project.glob("*.eprj3"))))
        files = sorted(
            (path for path in project.rglob("*") if path.is_file() and path.suffix.lower() in _FINGERPRINT_SUFFIXES),
            key=lambda path: path.relative_to(project).as_posix(),
        )
        digest = hashlib.sha256()
        for path in files:
            relative = path.relative_to(project).as_posix()
            digest.update(relative.encode("utf-8") + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
        meta = _read_json(project / _IDENTITY_FILE) or {}
        backend = _read_json(project / "backend_fingerprint.json") or {}
        version = meta.get("design_version") or meta.get("version")
        name = meta.get("design_name") or meta.get("name") or manifest.stem
        return ProjectIdentity(
            name=str(name),
            version=str(version) if version else None,
            manifest=manifest.name,
            fingerprint=digest.hexdigest(),
            eda_version=backend.get("eda_version") or backend.get("edaVersion"),
            source_files=len(files),
            spec_name=meta.get("spec_name"),
        )

    @staticmethod
    def _read_gerber(artifacts: Mapping[str, bytes], problems: list[Diagnostic]) -> GerberArchive | None:
        data = artifacts.get("gerber")
        if data is None:
            return None
        try:
            return read_gerber_archive(data)
        except FormatError as exc:
            problems.append(Diagnostic("MFG-ZIP-006", f"Gerber ZIP 无法解析：{exc}", artifact="gerber"))
            return None

    @staticmethod
    def _parse(kind: str, artifacts: Mapping[str, bytes], problems: list[Diagnostic], reader):
        data = artifacts.get(kind)
        if data is None:
            return None
        try:
            return reader(data)
        except FormatError as exc:
            problems.append(Diagnostic(f"MFG-{kind.upper()}-006", f"{kind} 无法解析：{exc}", artifact=kind))
            return None

    def _failure(
        self, identity: ProjectIdentity, message: str, code: str, *, started: float,
        now: datetime, diagnostics: Iterable[Diagnostic] = (), detail: Mapping | None = None,
    ) -> ManufacturingResult:
        elapsed = round(perf_counter() - started, 3)
        directory = self.output_root / (
            f"{self.policy.design_name}-{self.policy.design_version}-mfg-failed-"
            f"{now:%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"
        )
        directory.mkdir(parents=True, exist_ok=True)
        record = {
            "schema": "asda.manufacturing.failure/1",
            "status": "export_failed",
            "project": identity.to_dict(),
            "provider": getattr(self.provider, "name", "unknown"),
            "message": message,
            "code": code,
            "detail": dict(detail or {}),
            "diagnostics": [item.to_dict() for item in diagnostics],
            "recorded_at": now.isoformat(timespec="seconds"),
        }
        (directory / "failure.json").write_text(compact_json(record) + "\n", encoding="utf-8")
        items = list(diagnostics) or [Diagnostic(code, message, detail=detail or {})]
        return ManufacturingResult(
            ok=False, status="export_failed", export_ok=False, checks_ok=False,
            release_ready=False, released=False, provider=getattr(self.provider, "name", "unknown"),
            project=identity, output_dir=str(directory), artifacts={}, manifest=None,
            package_zip=None, package_sha256=None, checks=[], diagnostics=items,
            elapsed_s=elapsed, acceptance_path=None, verification_path=None,
        )

    def _reject(
        self, message: str, code: str, *, detail: Mapping, started: float, now: datetime,
    ) -> ManufacturingResult:
        """输入不含法时直接拒绝，不落任何文件。"""
        identity = ProjectIdentity(
            name=self.policy.design_name, version=None, manifest="", fingerprint="", source_files=0,
        )
        return ManufacturingResult(
            ok=False, status="rejected", export_ok=False, checks_ok=False, release_ready=False,
            released=False, provider=getattr(self.provider, "name", "unknown"), project=identity,
            output_dir=None, artifacts={}, manifest=None, package_zip=None, package_sha256=None,
            checks=[], diagnostics=[Diagnostic(code, message, detail=detail)],
            elapsed_s=round(perf_counter() - started, 3),
        )

    def _write_acceptance(
        self, directory: Path, acceptance: Acceptance, identity: ProjectIdentity,
        integrity, *, provider: str, blocked: bool,
        package_sha256: str | None = None,
        traceability: Mapping[str, Any] | None = None,
    ) -> None:
        release_status = "blocked" if blocked else (
            "pending_human_review" if self.policy.pending_human_release else "release_ready"
        )
        payload = {
            "schema": "asda.manufacturing.acceptance/1",
            "export_ok": True,
            "checks_ok": acceptance.checks_ok,
            "release_ready": acceptance.checks_ok and integrity.ok,
            "released": False,
            "release_status": release_status,
            "provider": provider,
            "project": identity.to_dict(),
            "policy": self.policy.to_dict(),
            "package_sha256": package_sha256,
            "traceability": traceability,
            **acceptance.to_dict(),
            "verification": {
                "ok": integrity.ok,
                "package_sha256": integrity.package_sha256,
                "errors": integrity.errors,
            },
        }
        (directory / "acceptance.json").write_text(compact_json(payload) + "\n", encoding="utf-8")
        marker = directory / "BLOCKED.txt"
        if blocked:
            marker.write_text("制造验收未通过，禁止移交生产。原因见 acceptance.json。\n", encoding="utf-8")
        elif marker.exists():
            marker.unlink()
        pending = directory / "PENDING_HUMAN_RELEASE.txt"
        if not blocked and self.policy.pending_human_release:
            pending.write_text(
                "本包已通过文件级验收，但尚未取得人工放行。\n"
                "不得据此直接投产；请人工核对 acceptance.json、traceability 与原始工程后独立签核。\n",
                encoding="utf-8",
            )
        elif pending.exists():
            pending.unlink()


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
    except ValueError:
        return False
    return True


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _patch_release(path: str | Path, decision: Mapping[str, Any]) -> None:
    target = Path(path)
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    payload["released"] = True
    payload["release"] = dict(decision)
    target.write_text(compact_json(payload) + "\n", encoding="utf-8")


def stamp_project_identity(
    project_dir: str | Path, *, design_name: str, design_version: str, spec_name: str | None = None,
) -> Path:
    """在工程目录写入版本声明；由生成工程的一方在交付前调用。

    这不是"模型自证"：调用方是构建流程，字段来自 DesignPlan/YAML，而不是
    来自自由文本。制造模块只读取该文件，不信任它以外的版本口径。
    """
    project = Path(project_dir).resolve()
    manifests = sorted(project.glob("*.eprj3"))
    if len(manifests) != 1:
        raise ManufacturingError("工程目录必须恰好包含一个 .eprj3")
    manifest = manifests[0]
    payload = {
        "schema": "asda.project_identity/1",
        "design_name": design_name,
        "design_version": design_version,
        "spec_name": spec_name,
        "manifest": manifest.name,
        "manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    path = project / _IDENTITY_FILE
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(compact_json(payload) + "\n", encoding="utf-8")
    os.replace(temporary, path)
    return path


def failing_provider(message: str) -> ManufacturingProvider:
    """给测试与上层故障注入用。"""
    return _FailingProvider(message)
