"""制造交付包的写入与复算。

包结构（目录）：

    <design>-<version>-mfg-<UTC时间>-<短哈希>/
      artifacts/
        gerber.zip
        drill/<原钻孔文件名>.DRL
        bom.csv | bom.xlsx
        pnp.csv
        netlist.net
        design.enet
      manifest.json          文件清单 + SHA-256 + CRC32 + 工程指纹
      SHA256SUMS.txt         便于外部 sha256sum -c
      manufacturing_package.zip
      acceptance.json        验收结果（导出成功与制造放行分开）
      verification.json      ZIP 的 SHA-256 与逐条 CRC 复算
      BLOCKED.txt            仅在验收未通过时存在
      release_decision.json  仅在人工放行后存在

ZIP 内的条目按名称排序、时间戳固定为 1980-01-01，保证相同输入得到相同
包哈希；manifest 不记录 ZIP 自身哈希，避免自引用。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import time
import zipfile
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from .checks import CheckContext
from .formats import GerberArchive, safe_basename, safe_member_name
from .models import (
    Acceptance,
    ArtifactRecord,
    Check,
    ManufacturingPolicy,
    ProjectIdentity,
    Severity,
    compact_json,
)

SCHEMA = "asda.manufacturing.manifest/1"
_EXTENSIONS = {"bom": (".csv", ".xlsx", ".tsv"), "pnp": (".csv", ".xlsx", ".tsv")}


@dataclass(frozen=True)
class PackageResult:
    directory: Path
    artifacts: Mapping[str, str]
    records: tuple[ArtifactRecord, ...]
    manifest: Path
    package_zip: Path
    package_sha256: str
    verification: Mapping[str, Any]
    ok: bool


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _crc32(data: bytes) -> int:
    return zipfile.crc32(data) & 0xFFFFFFFF


def _target_name(kind: str, filename: str) -> str:
    name, problem = safe_basename(filename)
    if problem:
        raise ValueError(f"{kind} 文件名不安全：{problem}")
    suffix = Path(name).suffix.lower()
    if kind == "gerber":
        return "gerber.zip"
    if kind == "bom":
        return "bom" + (suffix if suffix in _EXTENSIONS["bom"] else ".csv")
    if kind == "pnp":
        return "pnp" + (suffix if suffix in _EXTENSIONS["pnp"] else ".csv")
    if kind == "netlist":
        return "netlist.net"
    if kind == "enet":
        return "design.enet"
    if kind == "drill":
        return "drill/" + (name if suffix else name + ".drl")
    raise ValueError(f"未知交付物类型：{kind}")


def build_package(
    *,
    output_root: Path,
    policy: ManufacturingPolicy,
    identity: ProjectIdentity,
    provider: str,
    artifacts: Sequence[tuple[str, str, bytes]],
    acceptance: Acceptance,
    archive: GerberArchive | None = None,
    now: datetime | None = None,
    source_date_epoch: int | None = None,
    traceability: Mapping[str, Any] | None = None,
) -> PackageResult:
    output_root.mkdir(parents=True, exist_ok=True)
    stamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    short = hashlib.sha256(
        (identity.fingerprint + policy.design_name + policy.design_version).encode("utf-8")
    ).hexdigest()[:8]
    final_name = f"{policy.design_name}-{policy.design_version}-mfg-{stamp:%Y%m%d-%H%M%S}-{short}"
    staging = Path(tempfile.mkdtemp(prefix=".mfg-staging-", dir=output_root))
    root = staging

    try:
        artifact_paths: dict[str, Path] = {}
        relative_by_kind: dict[str, str] = {}
        records: list[ArtifactRecord] = []
        written: dict[str, bytes] = {}
        used: set[str] = set()
        for kind, filename, data in artifacts:
            relative = _target_name(kind, filename)
            if kind == "drill":
                stem, suffix = Path(relative).stem, Path(relative).suffix
                counter = 2
                while relative.casefold() in used:
                    relative = f"drill/{stem}-{counter}{suffix}"
                    counter += 1
            if relative.casefold() in used:
                raise ValueError(f"交付物路径重复：{relative}")
            used.add(relative.casefold())
            target = root / "artifacts" / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            written[relative] = data
            artifact_paths[kind] = target
            relative_by_kind[kind] = relative
            records.append(ArtifactRecord(
                kind=kind, path=f"artifacts/{relative}", bytes=len(data),
                sha256=_sha256(data), crc32=_crc32(data),
            ))

        if archive is not None and "drill" not in artifact_paths:
            for name, data in sorted(archive.drills.items()):
                basename = Path(name).name
                relative = "drill/" + basename
                counter = 2
                while relative.casefold() in used:
                    stem, suffix = Path(basename).stem, Path(basename).suffix
                    relative = f"drill/{stem}-{counter}{suffix}"
                    counter += 1
                used.add(relative.casefold())
                target = root / "artifacts" / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                written[relative] = data
                records.append(ArtifactRecord(
                    kind="drill", path=f"artifacts/{relative}", bytes=len(data),
                    sha256=_sha256(data), crc32=_crc32(data),
                ))
        if not any(record.kind == "drill" for record in records):
            artifact_paths.pop("drill", None)

        manifest = {
            "schema": SCHEMA,
            "generated_at": stamp.isoformat(timespec="seconds"),
            "generator": {"name": "arrayboard.manufacturing", "version": _version()},
            "provider": provider,
            "policy": policy.to_dict(),
            "project": identity.to_dict(),
            "traceability": traceability,
            "artifacts": [record.to_dict() for record in records],
            "precheck": {
                "ok": acceptance.checks_ok,
                "errors": len(acceptance.errors),
                "warnings": len(acceptance.warnings),
            },
            "limits": {
                "max_artifact_bytes": policy.max_artifact_bytes,
                "max_total_bytes": policy.max_total_bytes,
            },
        }
        manifest_path = root / "manifest.json"
        manifest_path.write_text(compact_json(manifest) + "\n", encoding="utf-8")
        sums_path = root / "SHA256SUMS.txt"
        sums_path.write_text(
            "".join(f"{record.sha256}  {record.path}\n" for record in sorted(records, key=lambda r: r.path)),
            encoding="utf-8",
        )

        zip_path = root / "manufacturing_package.zip"
        members = ["manifest.json", "SHA256SUMS.txt", *(f"artifacts/{name}" for name in written)]
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive_file:
            for member in sorted(members):
                if member == "manifest.json":
                    payload = manifest_path.read_bytes()
                elif member == "SHA256SUMS.txt":
                    payload = sums_path.read_bytes()
                else:
                    payload = written[member[len("artifacts/"):]]
                info = zipfile.ZipInfo(member, date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o644 << 16
                archive_file.writestr(info, payload)

        package_sha = _sha256(zip_path.read_bytes())
        verification = _verify_zip(zip_path, written, manifest_path, sums_path)
        verification.update({
            "package": zip_path.name,
            "package_sha256": package_sha,
            "package_bytes": zip_path.stat().st_size,
        })
        verification_path = root / "verification.json"
        verification_path.write_text(compact_json(verification) + "\n", encoding="utf-8")

        acceptance_path = root / "acceptance.json"
        checks_ok = acceptance.checks_ok and verification["ok"]
        release_status = "blocked" if not checks_ok else (
            "pending_human_review" if policy.pending_human_release else "release_ready"
        )
        acceptance_path.write_text(compact_json({
            "schema": "asda.manufacturing.acceptance/1",
            "export_ok": True,
            "checks_ok": acceptance.checks_ok,
            "release_ready": checks_ok,
            "released": False,
            "release_status": release_status,
            "provider": provider,
            "project": identity.to_dict(),
            "policy": policy.to_dict(),
            "package_sha256": package_sha,
            "traceability": traceability,
            **acceptance.to_dict(),
            "verification": {
                "ok": verification["ok"],
                "package_sha256": package_sha,
                "crc_ok": verification["crc_ok"],
                "hash_ok": verification["hash_ok"],
            },
        }) + "\n", encoding="utf-8")
        if not checks_ok:
            (root / "BLOCKED.txt").write_text(
                "制造验收未通过，禁止移交生产。原因见 acceptance.json。\n", encoding="utf-8",
            )
        elif policy.pending_human_release:
            (root / "PENDING_HUMAN_RELEASE.txt").write_text(
                "本包已通过文件级验收，但尚未取得人工放行。\n"
                "不得据此直接投产；请人工核对 acceptance.json、traceability 与原始工程后独立签核。\n",
                encoding="utf-8",
            )

        final = output_root / final_name
        if final.exists():
            raise FileExistsError(f"输出目录已存在：{final}")
        _replace_with_retry(root, final)
        root = final
        mapping = {
            kind: str(final / "artifacts" / relative_by_kind[kind])
            for kind, _filename, _data in artifacts if kind in relative_by_kind
        }
        # 钻孔可能来自 ZIP 提取，按最终目录重新定位。
        for record in records:
            if record.kind == "drill":
                mapping.setdefault("drill", str(final / record.path))
        return PackageResult(
            directory=final,
            artifacts=mapping,
            records=tuple(records),
            manifest=final / "manifest.json",
            package_zip=final / "manufacturing_package.zip",
            package_sha256=package_sha,
            verification=verification,
            ok=bool(verification["ok"]),
        )
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def _replace_with_retry(source: Path, target: Path, attempts: int = 8) -> None:
    """Windows 上目录 rename 可能被杀软/索引器短暂占用，重试而不是误报失败。"""
    last: OSError | None = None
    for attempt in range(attempts):
        try:
            os.replace(source, target)
            return
        except OSError as exc:
            last = exc
            if attempt + 1 >= attempts:
                break
            time.sleep(0.05 * (attempt + 1))
    assert last is not None
    raise last


def _verify_zip(
    path: Path, written: Mapping[str, bytes], manifest: Path, sums: Path,
) -> dict[str, Any]:
    errors: list[str] = []
    entries: list[dict[str, Any]] = []
    try:
        with zipfile.ZipFile(path) as archive:
            bad = archive.testzip()
            if bad is not None:
                errors.append(f"CRC 校验失败：{bad}")
            names = [info.filename for info in archive.infolist() if not info.is_dir()]
            expected = sorted({"manifest.json", "SHA256SUMS.txt", *(f"artifacts/{name}" for name in written)})
            if sorted(names) != expected:
                errors.append("ZIP 条目与文件清单不一致")
            for info in archive.infolist():
                if info.is_dir():
                    continue
                payload = archive.read(info)
                crc_ok = (zipfile.crc32(payload) & 0xFFFFFFFF) == (info.CRC & 0xFFFFFFFF)
                if not crc_ok:
                    errors.append(f"{info.filename} CRC 不匹配")
                relative = info.filename
                source = None
                if relative == "manifest.json":
                    source = manifest.read_bytes()
                elif relative == "SHA256SUMS.txt":
                    source = sums.read_bytes()
                elif relative.startswith("artifacts/"):
                    source = written.get(relative[len("artifacts/"):])
                if source is not None and _sha256(payload) != _sha256(source):
                    errors.append(f"{info.filename} 内容与磁盘不一致")
                entries.append({
                    "name": relative,
                    "bytes": len(payload),
                    "crc32": f"{zipfile.crc32(payload) & 0xFFFFFFFF:08x}",
                    "sha256": _sha256(payload),
                    "crc_ok": crc_ok,
                })
    except (OSError, zipfile.BadZipFile) as exc:
        errors.append(f"ZIP 无法读取：{exc}")
    return {
        "ok": not errors,
        "crc_ok": not any("CRC" in error for error in errors),
        "hash_ok": not any("内容与磁盘" in error for error in errors),
        "entries": entries,
        "errors": errors,
    }


@dataclass
class IntegrityReport:
    ok: bool
    package_dir: str | None
    package_sha256: str | None
    checked: int
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "package_dir": self.package_dir,
            "package_sha256": self.package_sha256,
            "checked": self.checked,
            "errors": self.errors,
        }


def verify_package(package_dir: str | Path) -> IntegrityReport:
    """复算一个已交付目录：文件哈希、ZIP CRC、清单完整性。"""
    root = Path(package_dir).resolve()
    errors: list[str] = []
    manifest_path = root / "manifest.json"
    verification_path = root / "verification.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        verification = json.loads(verification_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return IntegrityReport(False, str(root), None, 0, [f"清单或校验文件不可读：{exc}"])

    checked = 0
    listed: set[str] = set()
    for record in manifest.get("artifacts", []):
        relative = str(record.get("path", ""))
        normalized, problem = safe_member_name(relative)
        if problem or not normalized.startswith("artifacts/"):
            errors.append(f"清单路径越界：{relative}")
            continue
        listed.add(normalized)
        target = root / normalized
        if not target.is_file():
            errors.append(f"缺少文件：{normalized}")
            continue
        payload = target.read_bytes()
        checked += 1
        if len(payload) != record.get("bytes"):
            errors.append(f"{normalized} 大小不一致")
        if _sha256(payload) != record.get("sha256"):
            errors.append(f"{normalized} SHA-256 不一致")
        if f"{_crc32(payload):08x}" != record.get("crc32"):
            errors.append(f"{normalized} CRC32 不一致")

    artifacts_dir = root / "artifacts"
    actual = {
        path.relative_to(root).as_posix()
        for path in artifacts_dir.rglob("*") if path.is_file()
    } if artifacts_dir.is_dir() else set()
    for extra in sorted(actual - listed):
        errors.append(f"未列入清单的文件：{extra}")

    sums_ok = True
    try:
        for line in (root / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            digest, name = line.split("  ", 1)
            target = root / name
            if not target.is_file() or _sha256(target.read_bytes()) != digest:
                sums_ok = False
                errors.append(f"SHA256SUMS 与文件不符：{name}")
    except (OSError, ValueError) as exc:
        sums_ok = False
        errors.append(f"SHA256SUMS 不可读：{exc}")

    zip_path = root / str(verification.get("package") or "manufacturing_package.zip")
    package_sha = None
    try:
        payload = zip_path.read_bytes()
        package_sha = _sha256(payload)
        if package_sha != verification.get("package_sha256"):
            errors.append("manufacturing_package.zip SHA-256 与校验文件不一致")
        with zipfile.ZipFile(zip_path) as archive:
            bad = archive.testzip()
            if bad is not None:
                errors.append(f"ZIP CRC 校验失败：{bad}")
            names = {info.filename for info in archive.infolist() if not info.is_dir()}
            expected = listed | {"manifest.json", "SHA256SUMS.txt"}
            if names != expected:
                errors.append("ZIP 条目与清单不一致")
            for name in sorted(names & listed):
                if _sha256(archive.read(name)) != _sha256((root / name).read_bytes()):
                    errors.append(f"ZIP 内 {name} 与磁盘文件不一致")
    except (OSError, zipfile.BadZipFile, zlib.error) as exc:
        # 篡改/损坏的 ZIP 在不同 zlib 版本下可能抛 zlib.error 而非返回 CRC 条目名。
        errors.append(f"制造包 ZIP 不可读：{exc}")

    if not sums_ok:
        errors.append("SHA256SUMS 校验未通过")
    return IntegrityReport(
        ok=not errors, package_dir=str(root), package_sha256=package_sha,
        checked=checked, errors=errors,
    )


def finalize_acceptance(
    *, acceptance: Acceptance, integrity: IntegrityReport, context: CheckContext,
) -> Acceptance:
    """把打包后的完整性结果并入验收，重新判定。"""
    context.package_verified = integrity.ok
    if not integrity.ok:
        from .models import Diagnostic  # 局部导入避免循环

        acceptance.diagnostics.append(Diagnostic(
            code="MFG-INT-001", message="制造包完整性复算失败",
            severity=Severity.ERROR, detail={"errors": integrity.errors[:20]},
        ))
    acceptance.checks = [check for check in acceptance.checks if check.id != "package.integrity"]
    acceptance.checks.append(Check(
        id="package.integrity",
        status="pass" if integrity.ok else "fail",
        summary="SHA-256 / CRC 复算通过" if integrity.ok else "完整性复算失败",
        metrics={"checked": integrity.checked, "errors": len(integrity.errors)},
    ))
    return acceptance


def _version() -> str:
    try:
        from .. import __version__

        return __version__
    except Exception:  # pragma: no cover - 独立运行时兜底
        return "unknown"
