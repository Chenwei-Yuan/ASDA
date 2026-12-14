"""制造验收规则。

规则只读模型、不写文件。每条规则产出 :class:`Check`，所有问题汇总为
带稳定代码的 :class:`Diagnostic`。error 阻断放行，warning 仅记录。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Mapping

from .formats import (
    BomTable,
    DrillFile,
    GerberArchive,
    NetlistModel,
    PnpTable,
    compare_netlists,
)
from .models import (
    Acceptance,
    Check,
    Diagnostic,
    ManufacturingPolicy,
    ProjectIdentity,
    Severity,
    TraceabilityEvidence,
)

_LCSC_RE = re.compile(r"^C\d{3,}$")
_EDA_VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")


@dataclass
class CheckContext:
    policy: ManufacturingPolicy
    identity_before: ProjectIdentity
    identity_after: ProjectIdentity
    artifacts: Mapping[str, bytes]
    filenames: Mapping[str, str] = field(default_factory=dict)
    archive: GerberArchive | None = None
    drills: tuple[DrillFile, ...] = ()
    bom: BomTable | None = None
    pnp: PnpTable | None = None
    protel: NetlistModel | None = None
    enet: NetlistModel | None = None
    format_diagnostics: tuple[Diagnostic, ...] = ()
    package_verified: bool | None = None
    traceability: TraceabilityEvidence | None = None
    traceability_diagnostics: tuple[Diagnostic, ...] = ()


def evaluate(context: CheckContext) -> Acceptance:
    acceptance = Acceptance()
    checks: list[Check] = []

    def add(check: Check) -> None:
        checks.append(check)

    def error(code: str, message: str, *, artifact: str | None = None, detail: Mapping | None = None) -> None:
        acceptance.diagnostics.append(Diagnostic(
            code=code, message=message, severity=Severity.ERROR,
            artifact=artifact, detail=detail or {},
        ))

    def warn(code: str, message: str, *, artifact: str | None = None, detail: Mapping | None = None) -> None:
        acceptance.diagnostics.append(Diagnostic(
            code=code, message=message, severity=Severity.WARNING,
            artifact=artifact, detail=detail or {},
        ))

    # ---------------------------------------------------------- 交付物齐备
    before = len(acceptance.errors)
    total = 0
    for kind in context.policy.required_kinds:
        data = context.artifacts.get(kind)
        if data is None:
            error("MFG-ART-001", f"缺少必需交付物：{kind}", artifact=kind)
            continue
        if not data:
            error("MFG-ART-002", f"交付物为空：{kind}", artifact=kind)
            continue
        if len(data) > context.policy.max_artifact_bytes:
            error("MFG-ART-003", f"{kind} 超过单文件大小上限", artifact=kind,
                  detail={"bytes": len(data), "limit": context.policy.max_artifact_bytes})
        total += len(data)
    if total > context.policy.max_total_bytes:
        error("MFG-ART-004", "交付物总大小超过上限",
              detail={"bytes": total, "limit": context.policy.max_total_bytes})
    add(_check("artifacts.required", before, acceptance, f"{len(context.artifacts)} 类交付物，共 {total} 字节"))

    # ---------------------------------------------------------- 路径安全
    before = len(acceptance.errors)
    unsafe = list((context.archive.unsafe_names if context.archive else ()))
    for kind, name in context.filenames.items():
        if "/" in name or "\\" in name or name in {"", ".", ".."}:
            unsafe.append(f"{kind}:{name}")
    if unsafe:
        error("MFG-PATH-003", "交付物或 ZIP 条目包含越界路径",
              detail={"names": unsafe[:20]})
    add(_check("paths.safety", before, acceptance, "ZIP 条目与交付物文件名均在包内"))

    # ---------------------------------------------------------- Gerber ZIP
    before = len(acceptance.errors)
    archive = context.archive
    if archive is None:
        error("MFG-ZIP-001", "缺少可解析的 Gerber ZIP", artifact="gerber")
        add(_check("gerber.zip", before, acceptance, "Gerber ZIP 不可用"))
    else:
        if not archive.crc_ok:
            error("MFG-ZIP-002", "Gerber ZIP 存在 CRC 校验失败的条目", artifact="gerber")
        if archive.duplicate_names:
            error("MFG-ZIP-004", "Gerber ZIP 存在重复条目",
                  artifact="gerber", detail={"names": list(archive.duplicate_names[:20])})
        missing: list[str] = []
        if archive.suffix_count({".gtl": "top"}) < 1 or archive.suffix_count({".gbl": "bottom"}) < 1:
            missing.append("顶层/底层铜箔")
        if archive.suffix_count({".gto": "top"}) < 1:
            missing.append("顶层丝印")
        if archive.suffix_count({".gbo": "bottom"}) < 1 and context.policy.min_copper_layers > 1:
            missing.append("底层丝印")
        if archive.suffix_count({".gts": "top"}) < 1 or archive.suffix_count({".gbs": "bottom"}) < 1:
            missing.append("阻焊层")
        if archive.suffix_count({".gko": "outline"}) < 1 and not any(
            ".gko" in name.lower() or "outline" in name.lower() for name in archive.layers
        ):
            missing.append("板框")
        copper = sum(1 for info in archive.gerber_files.values()
                     if info.file_function and "copper" in info.file_function.lower())
        if copper < context.policy.min_copper_layers and len(archive.layers) < context.policy.min_copper_layers:
            missing.append("铜层数量")
        if missing:
            error("MFG-ZIP-003", "Gerber 缺少必需层：" + "、".join(missing),
                  artifact="gerber", detail={"layers": sorted(archive.layers)})
        if archive.problems:
            for problem in archive.problems[:20]:
                error("MFG-ZIP-005", problem, artifact="gerber")
        add(_check("gerber.zip", before, acceptance,
                   f"{len(archive.entries)} 条目 / {len(archive.layers)} 层 / CRC={'ok' if archive.crc_ok else 'bad'}"))

    # ---------------------------------------------------------- 钻孔
    before = len(acceptance.errors)
    drills = context.drills
    if context.policy.require_drill and not drills:
        error("MFG-DRILL-001", "未找到钻孔文件（Gerber ZIP 内无 Excellon）", artifact="drill")
    holes = 0
    for drill in drills:
        holes += drill.holes
        for problem in drill.problems:
            error("MFG-DRILL-002", f"{drill.name}：{problem}", artifact="drill",
                  detail={"file": drill.name})
        if drill.holes == 0:
            error("MFG-DRILL-003", f"{drill.name} 没有钻孔坐标", artifact="drill")
    if drills and holes == 0:
        error("MFG-DRILL-003", "全部钻孔文件的孔数均为 0", artifact="drill")
    units = {drill.units for drill in drills if drill.units != "unknown"}
    if len(units) > 1:
        warn("MFG-DRILL-004", f"钻孔文件混用单位：{sorted(units)}", artifact="drill")
    add(_check("drill.files", before, acceptance,
               f"{len(drills)} 个钻孔文件 / {holes} 个孔 / 单位={','.join(sorted(units)) or '未知'}"))

    # ---------------------------------------------------------- BOM 结构
    before = len(acceptance.errors)
    bom = context.bom
    if bom is None:
        error("MFG-BOM-001", "BOM 不可解析", artifact="bom")
        add(_check("bom.structure", before, acceptance, "BOM 不可用"))
    else:
        for problem in bom.problems:
            error("MFG-BOM-001", problem, artifact="bom")
        fields = set()
        for row in bom.rows:
            fields.update(row.fields)
        if not bom.rows:
            error("MFG-BOM-001", "BOM 没有器件行", artifact="bom")
        duplicated = sorted({ref for ref in bom.refs if bom.refs.count(ref) > 1})
        if duplicated:
            error("MFG-BOM-005", "BOM 位号重复", artifact="bom", detail={"refs": duplicated[:20]})
        for row in bom.rows:
            if row.quantity != len(row.refs):
                error("MFG-BOM-005", f"BOM 行数量与位号数不一致：{row.quantity} ≠ {len(row.refs)}",
                      artifact="bom", detail={"refs": list(row.refs)})
        add(_check("bom.structure", before, acceptance,
                   f"{len(bom.rows)} 行 / {len(bom.refs)} 个位号 / 表头第 {bom.header_row + 1} 行"))

    # ---------------------------------------------------------- BOM 属性
    before = len(acceptance.errors)
    if bom is not None:
        missing_columns = [
            label for label, key in (
                ("Footprint", "footprint"), ("Supplier Part", "supplier_part"),
                ("Manufacturer Part", "manufacturer_part"), ("Value/Comment", "value"),
            ) if not any(key in row.fields for row in bom.rows)
        ]
        if missing_columns:
            error("MFG-BOM-002", "BOM 缺少必需列：" + "、".join(missing_columns),
                  artifact="bom", detail={"columns": list(bom.columns)})
        missing_values: list[str] = []
        for row in bom.rows:
            for key, label in (
                ("footprint", "Footprint"), ("supplier_part", "Supplier Part"),
                ("manufacturer_part", "Manufacturer Part"), ("value", "Value/Comment"),
            ):
                if not str(row.fields.get(key, "")).strip():
                    missing_values.append(f"{','.join(row.refs)}:{label}")
            supplier = str(row.fields.get("supplier", "")).upper()
            supplier_part = str(row.fields.get("supplier_part", "")).strip()
            if "LCSC" in supplier and supplier_part and not _LCSC_RE.match(supplier_part):
                missing_values.append(f"{','.join(row.refs)}:Supplier Part 非 LCSC 编号")
        if missing_values:
            error("MFG-BOM-003", "BOM 器件属性缺失或格式无效",
                  artifact="bom", detail={"items": missing_values[:30]})
        add(_check("bom.attributes", before, acceptance,
                   f"{len(missing_values)} 处属性问题" if missing_values else "属性完整"))
    else:
        add(_check("bom.attributes", before, acceptance, "跳过：BOM 不可用"))

    # ---------------------------------------------------------- BOM 与网表位号
    before = len(acceptance.errors)
    reference = context.enet or context.protel
    if bom is None or reference is None:
        add(_check("bom.refs", before, acceptance, "跳过：缺少 BOM 或网表"))
    else:
        bom_refs, net_refs = set(bom.refs), set(reference.refs)
        missing = sorted(net_refs - bom_refs)
        extra = sorted(bom_refs - net_refs)
        if missing:
            error("MFG-BOM-004", "BOM 漏掉网表中的器件", artifact="bom",
                  detail={"missing": missing[:20]})
        if extra:
            error("MFG-BOM-004", "BOM 含网表中不存在的器件", artifact="bom",
                  detail={"extra": extra[:20]})
        add(_check("bom.refs", before, acceptance,
                   f"BOM {len(bom_refs)} / 网表 {len(net_refs)} 位号"))

    # ---------------------------------------------------------- PnP
    before = len(acceptance.errors)
    pnp = context.pnp
    if pnp is None:
        error("MFG-PNP-001", "PnP 不可解析", artifact="pnp")
        add(_check("pnp.structure", before, acceptance, "PnP 不可用"))
    else:
        for problem in pnp.problems:
            error("MFG-PNP-001", problem, artifact="pnp")
        duplicated = sorted({ref for ref in pnp.refs if pnp.refs.count(ref) > 1})
        if duplicated:
            error("MFG-PNP-005", "PnP 位号重复", artifact="pnp", detail={"refs": duplicated[:20]})
        rows_without = [row.designator for row in pnp.rows if row.rotation < 0 or row.layer == "?"]
        if rows_without:
            error("MFG-PNP-002", "PnP 行缺少有效旋转角或层属性",
                  artifact="pnp", detail={"refs": rows_without[:20]})
        add(_check("pnp.structure", before, acceptance,
                   f"{len(pnp.rows)} 行 / 单位={pnp.units}"))

    before = len(acceptance.errors)
    if pnp is not None:
        expected = set(bom.refs) if bom is not None else set(context.enet.refs if context.enet else ())
        actual = set(pnp.refs)
        if not expected:
            add(_check("pnp.coverage", before, acceptance, "跳过：缺少 BOM/网表位号基准"))
        else:
            missing = sorted(expected - actual)
            extra = sorted(actual - expected)
            if missing:
                error("MFG-PNP-003", "PnP 缺少器件", artifact="pnp", detail={"missing": missing[:20]})
            if extra:
                error("MFG-PNP-003", "PnP 含 BOM 之外的器件", artifact="pnp", detail={"extra": extra[:20]})
            outside: list[str] = []
            width, height = context.policy.board_width_mm, context.policy.board_height_mm
            if width and height:
                tolerance = context.policy.position_tolerance_mm
                for row in pnp.rows:
                    if not (-tolerance <= row.x <= width + tolerance and -tolerance <= row.y <= height + tolerance):
                        outside.append(f"{row.designator}({row.x},{row.y})")
            if outside:
                error("MFG-PNP-004", "PnP 坐标超出板框", artifact="pnp",
                      detail={"refs": outside[:20], "board_mm": [width, height]})
            add(_check("pnp.coverage", before, acceptance,
                       f"PnP {len(actual)} / 预期 {len(expected)} 位号"
                       + (f" / 越界 {len(outside)}" if outside else "")))
    else:
        add(_check("pnp.coverage", before, acceptance, "跳过：PnP 不可用"))

    # ---------------------------------------------------------- 网表
    before = len(acceptance.errors)
    for model in (context.protel, context.enet):
        if model is not None:
            for problem in model.problems:
                error("MFG-NET-001", f"{model.format}：{problem}", artifact=model.format)
    if context.protel is None:
        error("MFG-NET-001", "缺少 Protel2 网表", artifact="netlist")
    if context.enet is None:
        error("MFG-NET-001", "缺少 .enet 网表", artifact="enet")
    add(_check("netlist.structure", before, acceptance,
               f"Protel2 {context.protel.pins if context.protel else 0} 引脚 / "
               f".enet {context.enet.pins if context.enet else 0} 引脚"))

    before = len(acceptance.errors)
    if context.protel is not None and context.enet is not None:
        differences = compare_netlists(context.protel, context.enet)
        if differences:
            error("MFG-NET-002", "两份网表不一致", detail={"differences": differences})
        add(_check("netlist.consistency", before, acceptance,
                   "两份网表逐引脚一致" if not differences else f"{len(differences)} 处差异"))
    else:
        add(_check("netlist.consistency", before, acceptance, "跳过：缺少一份网表"))

    # ---------------------------------------------------------- 版本与来源
    before = len(acceptance.errors)
    policy, identity = context.policy, context.identity_before
    if identity.version is None:
        error("MFG-VER-001", "工程缺少版本声明（project_identity.json）")
    elif identity.version != policy.design_version:
        error("MFG-VER-001", "工程版本与交付版本不一致",
              detail={"project": identity.version, "expected": policy.design_version})
    if not (identity.name == policy.design_name
            or identity.name.startswith(policy.design_name + "-")
            or identity.name.startswith(policy.design_name + "_")):
        error("MFG-VER-002", "工程名称与交付对象不一致",
              detail={"project": identity.name, "expected": policy.design_name})
    add(_check("version.project", before, acceptance,
               f"工程 {identity.name} {identity.version or '未声明'}"))

    before = len(acceptance.errors)
    if bom is not None and bom.project_title:
        if bom.project_title not in {identity.name, policy.design_name} and not identity.name.startswith(
            bom.project_title + "-"
        ) and not identity.name.startswith(bom.project_title + "_"):
            error("MFG-VER-002", "BOM 的 Project Title 与工程不一致",
                  detail={"bom": bom.project_title, "project": identity.name})
    eda_versions = set()
    for drill in context.drills:
        match = _EDA_VERSION_RE.search(drill.client or "")
        if match:
            eda_versions.add(match.group(0))
    project_versions = {
        match.group(0) for value in (identity.eda_version,) if value
        if (match := _EDA_VERSION_RE.search(value))
    }
    if eda_versions and project_versions and eda_versions != project_versions:
        error("MFG-VER-002", "导出文件记录的 EDA 版本与工程指纹不一致",
              detail={"exports": sorted(eda_versions), "project": sorted(project_versions)})
    add(_check("version.exports", before, acceptance,
               f"导出 EDA 版本={','.join(sorted(eda_versions)) or '未记录'}"))

    before = len(acceptance.errors)
    if identity.fingerprint != context.identity_after.fingerprint:
        error("MFG-VER-003", "导出期间工程源文件发生变化",
              detail={"before": identity.fingerprint, "after": context.identity_after.fingerprint})
    add(_check("version.stable", before, acceptance, "导出前后工程指纹一致"))

    # ---------------------------------------------------------- 包完整性
    before = len(acceptance.errors)
    if context.package_verified is None:
        add(_check("package.integrity", before, acceptance, "跳过：尚未打包"))
    elif not context.package_verified:
        error("MFG-INT-001", "打包后完整性复算失败")
        add(_check("package.integrity", before, acceptance, "完整性复算失败"))
    else:
        add(_check("package.integrity", before, acceptance, "SHA-256 / CRC 复算通过"))

    # ---------------------------------------------------------- 本次运行溯源
    before = len(acceptance.errors)
    if context.policy.traceability is not None:
        trace = context.policy.traceability
        for diagnostic in context.traceability_diagnostics:
            acceptance.diagnostics.append(diagnostic)
        if not context.traceability_diagnostics:
            add(_check(
                "traceability.design", before, acceptance,
                f"计划 {trace.plan_id} / {trace.pins} 引脚 / PCB {trace.pcb_metrics.get('trace_count', 0)} 走线",
            ))
        else:
            add(_check("traceability.design", before, acceptance, "本次运行证据不一致"))
    elif context.policy.require_traceability:
        error("MFG-TRACE-001", "制造策略要求本次运行溯源，但未提供 TraceabilityEvidence")
        add(_check("traceability.design", before, acceptance, "缺少本次运行溯源"))
    else:
        add(_check("traceability.design", before, acceptance, "跳过：未要求运行溯源"))

    for diagnostic in context.format_diagnostics:
        acceptance.diagnostics.append(diagnostic)
    acceptance.metrics = {
        "artifacts": len(context.artifacts),
        "artifact_bytes": sum(len(value) for value in context.artifacts.values()),
        "gerber_entries": len(archive.entries) if archive else 0,
        "gerber_layers": len(archive.layers) if archive else 0,
        "drill_files": len(drills),
        "drill_holes": holes,
        "bom_rows": len(bom.rows) if bom else 0,
        "bom_refs": len(bom.refs) if bom else 0,
        "pnp_rows": len(pnp.rows) if pnp else 0,
        "net_pins": (context.enet or context.protel).pins if (context.enet or context.protel) else 0,
    }
    acceptance.checks = checks
    return acceptance


def _check(identifier: str, before: int, acceptance: Acceptance, summary: str) -> Check:
    failed = len(acceptance.errors) > before
    return Check(id=identifier, status="fail" if failed else "pass", summary=summary)
