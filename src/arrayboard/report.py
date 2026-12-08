"""报告输出：引脚表、BOM、验收报告。"""

from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from .planner import DesignPlan


def _write_csv(path: Path, header: list[str], rows: Iterable[list[Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)


def write_pinmap_csv(plan: DesignPlan, path: str | Path) -> Path:
    path = Path(path)
    header = [
        "axis",
        "index",
        "net",
        "mux",
        "channel",
        "mux_pin",
        "connector",
        "connector_pin",
        "addr_a",
        "addr_b",
        "addr_c",
        "enable_net",
        "host_addr",
        "host_enable",
        "selected_inh",
        "deselected_inh",
    ]
    rows = [[row.get(key, "") for key in header] for row in plan.pinmap]
    _write_csv(path, header, rows)
    return path


def write_bom_csv(plan: DesignPlan, path: str | Path) -> Path:
    path = Path(path)
    header = ["No.", "Quantity", "Value", "Designator", "Footprint", "LCSC", "MPN"]
    rows = []
    for i, item in enumerate(plan.bom, start=1):
        rows.append(
            [
                i,
                item["quantity"],
                item["value"],
                ",".join(item["refs"]),
                item["footprint"],
                item["lcsc"],
                item["mpn"],
            ]
        )
    _write_csv(path, header, rows)
    return path


def write_host_pinmap_csv(plan: DesignPlan, path: str | Path) -> Path:
    path = Path(path)
    header = ["header", "pin", "signal", "net"]
    rows = [[row["header"], row["pin"], row["signal"], row["net"]] for row in plan.host_pins]
    _write_csv(path, header, rows)
    return path


def write_acceptance_report(
    plan: DesignPlan,
    path: str | Path,
    *,
    backend: str,
    drc_passed: bool | None,
    drc_violations: list[str],
    netlist_errors: list[str],
    artifacts: dict[str, str],
    notes: list[str] | None = None,
    run_errors: list[str] | None = None,
    netlist_checked: bool = True,
) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    meta = plan.meta
    status = "PASS" if (drc_passed and not netlist_errors and not run_errors) else "FAIL"

    lines: list[str] = []
    lines.append(f"# 验收报告｜{plan.spec.title}")
    lines.append("")
    lines.append(f"- 工程名：`{plan.spec.name}`")
    lines.append(f"- 生成时间：{now}")
    lines.append(f"- 后端：`{backend}`")
    lines.append(f"- 结论：**{status}**")
    lines.append("")
    lines.append("## 1. 规格")
    lines.append("")
    lines.append(f"- 阵列：{meta['rows']} 行 × {meta['cols']} 列，共 {meta['crosspoints']} 个交叉点")
    lines.append(f"- 电极：{meta['electrode_count']} 条")
    lines.append(f"- 扫描：{meta['row_muxes']} 颗行 mux + {meta['col_muxes']} 颗列 mux")
    lines.append(f"- 宿主：{plan.spec.host.board} @ {plan.spec.host.supply_v} V，ADC = {plan.spec.host.adc_pin}")
    lines.append(f"- 板框：{plan.spec.board.width_mm} × {plan.spec.board.height_mm} mm，{plan.spec.board.layers} 层")
    lines.append("")
    lines.append("## 2. 生成统计")
    lines.append("")
    lines.append(f"- 器件：{meta['component_count']} 个")
    lines.append(f"- 连接：{meta['connection_count']} 条")
    lines.append(f"- 网络：{meta['net_count']} 个")
    lines.append(f"- BOM 行：{meta['bom_lines']} 行")
    lines.append("")
    lines.append("## 3. 检查结果")
    lines.append("")
    drc_status = '未取得回读' if drc_passed is None else ('PASS' if drc_passed else 'FAIL')
    lines.append(f"- 原理图 DRC：{drc_status}")
    if drc_violations:
        for item in drc_violations:
            lines.append(f"  - {item}")
    netlist_status = ('FAIL' if netlist_errors else 'PASS') if netlist_checked else '未执行'
    lines.append(f"- 网表比对：{netlist_status}")
    if netlist_errors:
        for item in netlist_errors:
            lines.append(f"  - {item}")
    lines.append("")
    lines.append("## 4. 产物")
    lines.append("")
    if artifacts:
        for name, location in artifacts.items():
            lines.append(f"- {name}: `{location}`")
    else:
        lines.append("- 无")
    lines.append("")
    if notes:
        lines.append("## 5. 备注")
        lines.append("")
        for note in notes:
            lines.append(f"- {note}")
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")
    return path
