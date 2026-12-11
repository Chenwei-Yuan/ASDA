"""ASDA 制造交付模块（V0.5.0）。

对外只暴露四类能力：

* :class:`ManufacturingExporter` —— 受控导出、验收、打包、人工放行；
* :func:`verify_package` —— 对已交付目录做 SHA-256 / CRC / 清单复算；
* :class:`SchematicReviewAdapter` —— 官方 schematic-review 的最小只读接入；
* 数据模型与稳定诊断代码（见 :mod:`arrayboard.manufacturing.models`）。

快速接入::

    from arrayboard.manufacturing import (
        ManufacturingExporter, ManufacturingPolicy, ManufacturingRequest,
        DirectoryProvider, ReleaseAuthorization,
    )

    exporter = ManufacturingExporter(
        policy=ManufacturingPolicy(design_name="tactile-4x4-nano", design_version="0.5.0",
                                   board_width_mm=45.0, board_height_mm=30.0),
        output_root="build/v050/manufacturing",
        allowed_project_roots=["build/v050/runs"],
        provider=DirectoryProvider(Path(exported_dir), {
            "gerber": "ASDA_Gerber.zip", "bom": "ASDA_BOM.csv",
            "pnp": "ASDA_PnP.csv", "netlist": "netlist.net", "enet": "design.enet",
        }),
    )
    result = exporter.export(ManufacturingRequest(project_dir=project))
    if result.release_ready:
        exporter.authorize_release(result, ReleaseAuthorization(
            authorized_by="Yuan", authorized_at="2026-12-11T14:00:00+08:00",
            note="人工核对 Gerber/BOM/PnP 后放行", scope=result.package_sha256,
        ))
"""

from .exporter import (
    DirectoryProvider,
    ManufacturingExporter,
    ManufacturingProvider,
    StaticProvider,
    failing_provider,
    stamp_project_identity,
)
from .formats import (
    BomTable,
    DrillFile,
    FormatError,
    GerberArchive,
    NetlistModel,
    PnpTable,
    compare_netlists,
    read_bom,
    read_enet,
    read_excellon,
    read_gerber_archive,
    read_pnp,
    read_protel2,
)
from .models import (
    Acceptance,
    ArtifactRecord,
    Check,
    Diagnostic,
    ExportPayload,
    ManufacturingError,
    ManufacturingPolicy,
    ManufacturingRequest,
    ManufacturingResult,
    ProjectIdentity,
    ReleaseAuthorization,
    ReleaseDecision,
    Severity,
    TraceabilityEvidence,
)
from .package import IntegrityReport, PackageResult, build_package, verify_package
from .review import ReviewFinding, ReviewResult, SchematicReviewAdapter, blocking_findings
from .traceability import collect_traceability, verify_traceability

__all__ = [
    "Acceptance",
    "ArtifactRecord",
    "BomTable",
    "Check",
    "Diagnostic",
    "DirectoryProvider",
    "DrillFile",
    "ExportPayload",
    "FormatError",
    "GerberArchive",
    "IntegrityReport",
    "ManufacturingError",
    "ManufacturingExporter",
    "ManufacturingPolicy",
    "ManufacturingProvider",
    "ManufacturingRequest",
    "ManufacturingResult",
    "NetlistModel",
    "PackageResult",
    "PnpTable",
    "ProjectIdentity",
    "ReleaseAuthorization",
    "ReleaseDecision",
    "ReviewFinding",
    "ReviewResult",
    "SchematicReviewAdapter",
    "Severity",
    "StaticProvider",
    "TraceabilityEvidence",
    "blocking_findings",
    "build_package",
    "collect_traceability",
    "compare_netlists",
    "failing_provider",
    "read_bom",
    "read_enet",
    "read_excellon",
    "read_gerber_archive",
    "read_pnp",
    "read_protel2",
    "stamp_project_identity",
    "verify_package",
    "verify_traceability",
]
