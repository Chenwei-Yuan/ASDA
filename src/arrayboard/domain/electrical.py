"""确定性阵列电路计算：所有数值由公式和知识库参数产生，模型不得代填。"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any

from .knowledge import Topology
from .requirements import Requirement


@dataclass(frozen=True)
class ElectricalResult:
    topology_id: str
    row_banks: int
    col_banks: int
    mux_count: int
    levels: int
    channels_per_mux: int
    gpio_needed: int
    gpio_breakdown: dict[str, int]
    connector_count: int
    crosspoints: int
    settle_us: float
    adc_conversion_us: float
    overhead_us: float
    frame_time_ms: float
    max_fps: float
    adc_low_v: float
    adc_high_v: float
    adc_span_v: float
    adc_headroom_v: float
    sensitivity_mv_per_kohm_rest: float
    sensitivity_codes_per_kohm_rest: float
    supply_current_ma: float
    cost_low_cny: float
    cost_high_cny: float
    cost_mid_cny: float
    mechanical_load_mm2: float
    board_area_mm2: float | None
    mechanical_utilization: float | None
    checks: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def cost_status(self) -> str:
        return str(self.checks["cost"]["status"])

    @property
    def eligible(self) -> bool:
        return all(bool(item["ok"]) for item in self.checks.values() if item.get("hard", True))

    @property
    def warnings(self) -> list[str]:
        return [
            str(item["message"])
            for item in self.checks.values()
            if item.get("ok") and not item.get("hard", True) and item.get("message")
        ]

    @property
    def failures(self) -> list[str]:
        return [
            str(item["message"])
            for item in self.checks.values()
            if not item.get("ok", False) and item.get("hard", True)
        ]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def calculate(topology: Topology, req: Requirement) -> ElectricalResult:
    """按拓扑与需求计算通道、GPIO、分压、量程、灵敏度和帧预算。"""
    channels = topology.channels_per_mux
    row_banks = math.ceil(req.rows / channels)
    col_banks = math.ceil(req.cols / channels)
    mux_count = row_banks + col_banks
    levels = 1  # 当前两种候选都是一级模拟复用 + bank 使能，不是级联树。
    address_gpio = topology.address_gpio_per_axis * 2
    enable_gpio = topology.enable_gpio_per_extra_bank * max(0, row_banks - 1) \
        + topology.enable_gpio_per_extra_bank * max(0, col_banks - 1)
    adc_gpio = topology.adc_gpio
    gpio_needed = address_gpio + enable_gpio + adc_gpio
    connector_count = math.ceil((req.rows + req.cols) / channels)

    settle_us = req.settle_us if req.settle_us is not None else topology.default_settle_us
    point_us = settle_us + topology.adc_conversion_us + topology.overhead_us
    frame_time_ms = req.crosspoints * point_us / 1000.0
    max_fps = 1000.0 / frame_time_ms if frame_time_ms > 0 else 0.0

    r_on_total = 2.0 * topology.r_on_ohm
    denom = lambda r_kohm: r_kohm * 1000.0 + req.r_ref_kohm * 1000.0 + r_on_total
    adc_low = topology.excitation_v * req.r_ref_kohm * 1000.0 / denom(req.r_rest_kohm)
    adc_high = topology.excitation_v * req.r_ref_kohm * 1000.0 / denom(req.r_press_kohm)
    adc_span = adc_high - adc_low
    adc_headroom = min(adc_low, req.adc_vref - adc_high)
    # |dV/dR| = Vexc*Rref/(R+Rref+Ron)^2，R 用 Ω。
    dv_dr = topology.excitation_v * req.r_ref_kohm * 1000.0 / (denom(req.r_rest_kohm) ** 2)
    sensitivity_mv_per_kohm = abs(dv_dr) * 1000.0
    code_v = req.adc_vref / (2 ** req.adc_bits)
    sensitivity_codes_per_kohm = sensitivity_mv_per_kohm / 1000.0 / code_v
    selected_current_ma = topology.excitation_v / denom(req.r_press_kohm) * 1000.0
    supply_current_ma = selected_current_ma + mux_count * 0.02

    # 机械只做器件占位预算：DIP-16 约 160 mm²、排针连接器约 200 mm²，
    # 不使用电极中心距去反推整板尺寸（电极区通常在板外）。
    mechanical_load = mux_count * 160.0 + connector_count * 200.0
    board_area = None if req.board_max_mm is None else req.board_max_mm[0] * req.board_max_mm[1]
    mechanical_util = None if board_area is None else mechanical_load / (board_area * 0.6)

    checks: dict[str, dict[str, Any]] = {}

    def check(key: str, ok: bool, message: str, *, hard: bool = True, **extra: Any) -> None:
        checks[key] = {"ok": bool(ok), "message": message, "hard": hard, **extra}

    check(
        "capacity",
        req.rows <= topology.max_rows and req.cols <= topology.max_cols,
        f"容量 {topology.max_rows}×{topology.max_cols}，需求 {req.rows}×{req.cols}",
    )
    supply_match = abs(req.supply_v - topology.supply_v) <= 0.25
    check(
        "supply",
        supply_match,
        f"拓扑供电 {topology.supply_v:g} V，需求 {req.supply_v:g} V"
        + ("" if supply_match else "；未建模电平转换/独立电源"),
    )
    logic_match = abs(req.logic_v - topology.logic_v) <= 0.25
    check(
        "logic",
        logic_match,
        f"逻辑电平 {topology.logic_v:g} V，宿主 {req.logic_v:g} V"
        + ("" if logic_match else "；不能直接互连"),
    )
    check(
        "adc_bits",
        req.adc_bits >= topology.adc_bits_min,
        f"拓扑最少 {topology.adc_bits_min} bit ADC，宿主 {req.adc_bits} bit",
    )
    check(
        "gpio",
        req.gpio_available >= gpio_needed,
        f"需要 {gpio_needed} 个 GPIO（地址 {address_gpio} + 使能 {enable_gpio} + ADC {adc_gpio}），"
        f"可用 {req.gpio_available}",
    )
    check(
        "adc_channels",
        req.adc_channels >= 1,
        f"需要 1 路 ADC，宿主提供 {req.adc_channels}",
    )
    adc_ok = adc_low >= 0 and adc_high <= req.adc_vref
    check(
        "adc_range",
        adc_ok,
        f"分压输出 {adc_low:.3f}–{adc_high:.3f} V，ADC 量程 0–{req.adc_vref:g} V；"
        f"余量 {adc_headroom * 1000:.1f} mV",
    )
    if req.min_fps is not None:
        fps_ok = max_fps + 1e-9 >= req.min_fps
        check(
            "fps",
            fps_ok,
            f"预算 {max_fps:.2f} FPS，需求 ≥{req.min_fps:g} FPS",
        )
    current_ok = supply_current_ma <= req.max_supply_ma
    check(
        "supply_current",
        current_ok,
        f"估算 {supply_current_ma:.3f} mA，上限 {req.max_supply_ma:g} mA",
    )
    if req.max_cost_cny is None:
        cost_ok, cost_status = True, "unbounded"
        cost_message = f"估算 ¥{topology.cost_low_cny:g}–{topology.cost_high_cny:g}，未设上限"
    elif topology.cost_low_cny > req.max_cost_cny:
        cost_ok, cost_status = False, "over"
        cost_message = f"估算下限 ¥{topology.cost_low_cny:g} 超过上限 ¥{req.max_cost_cny:g}"
    elif topology.cost_high_cny <= req.max_cost_cny:
        cost_ok, cost_status = True, "within"
        cost_message = f"估算 ¥{topology.cost_low_cny:g}–{topology.cost_high_cny:g} 在上限 ¥{req.max_cost_cny:g} 内"
    else:
        cost_ok, cost_status = True, "marginal"
        cost_message = f"估算 ¥{topology.cost_low_cny:g}–{topology.cost_high_cny:g} 跨上限 ¥{req.max_cost_cny:g}，按可行但风险处理"
    check("cost", cost_ok, cost_message, hard=True, status=cost_status)

    if board_area is None:
        check(
            "mechanical",
            True,
            f"未提供板框上限；电极中心距 {req.pitch_mm:g} mm，器件占位约 {mechanical_load:.0f} mm²，未做机械排除",
            hard=False,
        )
    else:
        mech_ok = mechanical_util <= 1.0
        check(
            "mechanical",
            mech_ok,
            f"器件占位约 {mechanical_load:.0f} mm²，板框 {req.board_max_mm[0]:g}×{req.board_max_mm[1]:g} mm，"
            f"按 60% 可用面积估算占用 {mechanical_util * 100:.0f}%",
            hard=req.mechanical_hard,
        )

    return ElectricalResult(
        topology_id=topology.id,
        row_banks=row_banks,
        col_banks=col_banks,
        mux_count=mux_count,
        levels=levels,
        channels_per_mux=channels,
        gpio_needed=gpio_needed,
        gpio_breakdown={"address": address_gpio, "enable": enable_gpio, "adc": adc_gpio},
        connector_count=connector_count,
        crosspoints=req.crosspoints,
        settle_us=settle_us,
        adc_conversion_us=topology.adc_conversion_us,
        overhead_us=topology.overhead_us,
        frame_time_ms=frame_time_ms,
        max_fps=max_fps,
        adc_low_v=adc_low,
        adc_high_v=adc_high,
        adc_span_v=adc_span,
        adc_headroom_v=adc_headroom,
        sensitivity_mv_per_kohm_rest=sensitivity_mv_per_kohm,
        sensitivity_codes_per_kohm_rest=sensitivity_codes_per_kohm,
        supply_current_ma=supply_current_ma,
        cost_low_cny=topology.cost_low_cny,
        cost_high_cny=topology.cost_high_cny,
        cost_mid_cny=(topology.cost_low_cny + topology.cost_high_cny) / 2,
        mechanical_load_mm2=mechanical_load,
        board_area_mm2=board_area,
        mechanical_utilization=mechanical_util,
        checks=checks,
    )
