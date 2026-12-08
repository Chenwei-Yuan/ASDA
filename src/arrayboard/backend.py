"""执行后端抽象与统一收尾。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from .netlist import verify_netlist
from .planner import DesignPlan
from .report import (
    write_acceptance_report,
    write_bom_csv,
    write_host_pinmap_csv,
    write_pinmap_csv,
)


@dataclass
class RunResult:
    ok: bool
    backend: str
    project_dir: str
    artifacts: dict[str, str] = field(default_factory=dict)
    drc_passed: bool | None = None
    drc_violations: list[str] = field(default_factory=list)
    netlist_errors: list[str] = field(default_factory=list)
    netlist_text: str = ""
    log: list[dict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def summary(self) -> str:
        status = "PASS" if self.ok else "FAIL"
        return (
            f"[{status}] backend={self.backend} project={self.project_dir} "
            f"drc={self.drc_passed} netlist_errors={len(self.netlist_errors)} "
            f"artifacts={len(self.artifacts)}"
        )


class Backend(Protocol):
    name: str

    def doctor(self) -> dict:
        ...

    def run(self, plan: DesignPlan, project_dir: Path | None = None) -> RunResult:
        ...


def finalize_run(
    plan: DesignPlan,
    project_dir: Path,
    *,
    backend: str,
    netlist_text: str,
    drc_passed: bool | None,
    drc_violations: list[str] | None = None,
    log: list[dict] | None = None,
    notes: list[str] | None = None,
    run_errors: list[str] | None = None,
    artifacts: dict[str, str] | None = None,
    netlist_errors: list[str] | None = None,
) -> RunResult:
    """写出统一产物、比对网表、生成验收报告。"""
    project_dir = Path(project_dir)
    project_dir.mkdir(parents=True, exist_ok=True)

    artifacts = dict(artifacts or {})
    bom_path = write_bom_csv(plan, project_dir / "BOM.csv")
    pinmap_path = write_pinmap_csv(plan, project_dir / "pinmap.csv")
    host_path = write_host_pinmap_csv(plan, project_dir / "host_pins.csv")
    artifacts["bom"] = str(bom_path)
    artifacts["pinmap"] = str(pinmap_path)
    artifacts["host_pins"] = str(host_path)

    if netlist_errors is None:
        netlist_errors = verify_netlist(plan, netlist_text)
    if netlist_text and 'netlist' not in artifacts:
        netlist_path = project_dir / "netlist.net"
        netlist_path.write_text(netlist_text, encoding="utf-8")
        artifacts["netlist"] = str(netlist_path)

    report_path = write_acceptance_report(
        plan,
        project_dir / "acceptance_report.md",
        backend=backend,
        drc_passed=drc_passed,
        drc_violations=drc_violations or [],
        netlist_errors=netlist_errors,
        artifacts=artifacts,
        notes=notes,
        run_errors=run_errors,
        netlist_checked=bool(netlist_text),
    )
    artifacts["report"] = str(report_path)

    ok = bool(drc_passed) and not netlist_errors and not run_errors
    return RunResult(
        ok=ok,
        backend=backend,
        project_dir=str(project_dir),
        artifacts=artifacts,
        drc_passed=drc_passed,
        drc_violations=drc_violations or [],
        netlist_errors=netlist_errors,
        netlist_text=netlist_text,
        log=log or [],
        errors=run_errors or ([] if ok else ["DRC 或网表比对未通过"]),
        notes=notes or [],
    )
