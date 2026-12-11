"""单一可信设计数据源：需求 → 决策 → DesignPlan，并做工程一致性校验。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..planner import DesignPlan, build_plan
from ..spec import ArraySpec, BoardSpec, DesignSpec, HostSpec
from .decision import DecisionResult
from .knowledge import DomainError
from .requirements import Requirement


@dataclass
class PlanConsistency:
    ok: bool
    checks: list[dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "checks": self.checks}


def _check(name: str, expected: Any, actual: Any) -> dict[str, Any]:
    return {
        "name": name,
        "expected": expected,
        "actual": actual,
        "ok": expected == actual,
    }


def spec_from_decision(result: DecisionResult, requirement: Requirement) -> DesignSpec:
    """只接受 selected；blocked/conditional/needs_confirmation 不生成工程。"""
    if result.status != "selected" or result.selected is None:
        raise DomainError(
            f"决策状态为 {result.status}，不允许生成 DesignPlan："
            + "; ".join(result.blocking_reasons)
        )
    calc = result.selected.calculations
    if calc is None:
        raise DomainError("选中候选没有电气计算结果，拒绝生成 DesignPlan")
    if requirement.board_max_mm is None:
        raise DomainError("缺少 board_max_mm，无法确定板框")

    width, height = requirement.board_max_mm
    return DesignSpec(
        name=f"tactile-{requirement.rows}x{requirement.cols}-{requirement.host_board}",
        title=f"{requirement.title or requirement.name}（决策驱动）",
        description=(
            f"{result.selected.topology_id}；需求 {requirement.name}；"
            f"Rref={requirement.r_ref_kohm:g} kΩ；单一数据源生成"
        ),
        array=ArraySpec(
            rows=requirement.rows,
            cols=requirement.cols,
            pitch_mm=requirement.pitch_mm,
            connector="header-1x8",
            r_ref_kohm=requirement.r_ref_kohm,
        ),
        host=HostSpec(
            board=requirement.host_board,
            supply_v=requirement.supply_v,
            adc_pin=requirement.adc_pin,
        ),
        board=BoardSpec(width_mm=width, height_mm=height, layers=2),
    )


def verify_plan_against_decision(
    plan: DesignPlan, result: DecisionResult, requirement: Requirement
) -> PlanConsistency:
    if result.selected is None or result.selected.calculations is None:
        return PlanConsistency(False, [{
            "name": "decision_selected", "expected": True, "actual": False, "ok": False,
        }])
    calc = result.selected.calculations
    spec = plan.spec
    checks = [
        _check("rows", requirement.rows, spec.rows),
        _check("cols", requirement.cols, spec.cols),
        _check("pitch_mm", requirement.pitch_mm, spec.array.pitch_mm),
        _check("r_ref_kohm", requirement.r_ref_kohm, spec.array.r_ref_kohm),
        _check("host_board", requirement.host_board, spec.host.board),
        _check("supply_v", requirement.supply_v, spec.host.supply_v),
        _check("adc_pin", requirement.adc_pin, spec.host.adc_pin),
        _check("mux_count", calc.mux_count, spec.mux_count),
        _check("connector_count", calc.connector_count, spec.connector_count),
        _check("topology_id", result.selected.topology_id, plan.meta.get("topology_id")),
        _check("plan_r_ref_kohm", requirement.r_ref_kohm, plan.meta.get("r_ref_kohm")),
    ]

    # 宿主导出的真实信号：地址 + 独立 INH + ADC，按引脚去重。
    host_signal_pins = [
        pin for pin in plan.host_pins
        if pin.get("net") and pin["net"] not in {"+5V", "GND"}
    ]
    digital_pins = {
        (pin["header"], pin["pin"]) for pin in host_signal_pins
        if pin["net"].startswith(("RA_", "CA_", "ROW_EN", "COL_EN"))
    }
    adc_pins = {
        (pin["header"], pin["pin"]) for pin in host_signal_pins if pin["net"] == "ADC"
    }
    checks.append(_check("plan_digital_gpio", calc.digital_gpio_needed, len(digital_pins)))
    checks.append(_check("plan_adc_channels", calc.adc_needed, len(adc_pins)))
    checks.append(_check(
        "plan_gpio_available",
        True,
        len(digital_pins) <= requirement.gpio_available,
    ))
    checks.append(_check(
        "plan_adc_available",
        True,
        len(adc_pins) <= requirement.adc_channels,
    ))
    checks.append(_check(
        "board_within_limit",
        True,
        requirement.board_max_mm is not None
        and spec.board.width_mm <= requirement.board_max_mm[0]
        and spec.board.height_mm <= requirement.board_max_mm[1],
    ))
    return PlanConsistency(all(item["ok"] for item in checks), checks)


def build_plan_from_decision(
    result: DecisionResult, requirement: Requirement, config_dir: str | Path | None = None
) -> tuple[DesignPlan, PlanConsistency]:
    if result.status != "selected":
        raise DomainError(f"决策状态为 {result.status}，不能生成 DesignPlan")
    if requirement.pending_fields:
        raise DomainError(
            "需求仍有未确认字段，不能生成 DesignPlan："
            + ", ".join(requirement.pending_fields)
        )
    spec = spec_from_decision(result, requirement)
    plan = build_plan(spec, config_dir=config_dir)
    plan.meta["topology_id"] = result.selected_topology
    consistency = verify_plan_against_decision(plan, result, requirement)
    return plan, consistency
