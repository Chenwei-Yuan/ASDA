"""候选拓扑决策：硬约束过滤 + 可解释确定性评分。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from .electrical import SUPPORTED_R_REF_KOHM, ElectricalResult, calculate
from .knowledge import EVIDENCE_RANK, DomainError, KnowledgeBase, Topology
from .requirements import Requirement


@dataclass
class CandidateDecision:
    topology_id: str
    display: str
    status: str  # eligible | conditional | excluded | not_implemented | needs_confirmation
    score: float | None
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    calculations: ElectricalResult | None = None
    evidence_level: str = ""
    evidence_note: str = ""
    limitations: list[str] = field(default_factory=list)
    score_inputs: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data = {
            "topology_id": self.topology_id,
            "display": self.display,
            "status": self.status,
            "score": None if self.score is None else round(self.score, 3),
            "score_inputs": dict(self.score_inputs),
            "reasons": list(self.reasons),
            "warnings": list(self.warnings),
            "evidence_level": self.evidence_level,
            "evidence_note": self.evidence_note,
            "limitations": list(self.limitations),
            "calculations": None if self.calculations is None else self.calculations.to_dict(),
        }
        return data


@dataclass
class DecisionResult:
    requirement: Requirement
    status: str  # selected | conditional | blocked | needs_confirmation
    selected_topology: str | None
    candidates: list[CandidateDecision]
    explanation: list[str]
    blocking_reasons: list[str]
    score_weights: dict[str, float]
    knowledge_version: str

    @property
    def selected(self) -> CandidateDecision | None:
        if not self.selected_topology:
            return None
        return next((c for c in self.candidates if c.topology_id == self.selected_topology), None)

    @property
    def rejected(self) -> list[CandidateDecision]:
        return [c for c in self.candidates if c.topology_id != self.selected_topology]

    def to_dict(self) -> dict[str, Any]:
        return {
            "requirement": self.requirement.to_dict(),
            "status": self.status,
            "selected_topology": self.selected_topology,
            "score_weights": self.score_weights,
            "knowledge_version": self.knowledge_version,
            "explanation": list(self.explanation),
            "blocking_reasons": list(self.blocking_reasons),
            "candidates": [c.to_dict() for c in self.candidates],
        }


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _score(
    result: ElectricalResult, topology: Topology, req: Requirement
) -> tuple[float, dict[str, Any]]:
    max_cost = req.max_cost_cny if req.max_cost_cny is not None else max(50.0, result.cost_high_cny * 2)
    cost_score = 1.0 - _clamp(result.cost_mid_cny / max_cost)
    if req.min_fps is None:
        performance_score = 1.0
        performance_basis = "not_required"
        fps_used = None
    else:
        # min_fps 是完整数据输出帧率，不是扫描上限；未建模时不能参与评分。
        if req.fps_basis == "scan":
            fps_used = result.scan_fps
            performance_basis = "scan_fps_accepted"
        else:
            fps_used = result.output_fps
            performance_basis = "output_fps"
        performance_score = 0.0 if fps_used is None else _clamp(fps_used / (req.min_fps * 2.0))
    # GPIO 评分必须使用数字控制引脚，ADC 单独计，不能用总信号引脚数。
    gpio_score = 1.0 - _clamp(result.digital_gpio_needed / max(req.gpio_available, 1))
    simplicity_score = 1.0 - _clamp((result.mux_count + result.connector_count) / 12.0)
    evidence_score = topology.evidence_rank / 3.0
    weighted = (
        req.priorities["cost"] * cost_score
        + req.priorities["performance"] * performance_score
        + req.priorities["gpio"] * gpio_score
        + req.priorities["simplicity"] * simplicity_score
        + req.priorities["evidence"] * evidence_score
    )
    inputs = {
        "cost_mid_cny": result.cost_mid_cny,
        "cost_limit_cny": req.max_cost_cny,
        "performance_basis": performance_basis,
        "fps_used": fps_used,
        "min_fps": req.min_fps,
        "gpio_basis": "digital_gpio_needed",
        "gpio_used": result.digital_gpio_needed,
        "gpio_available": req.gpio_available,
        "adc_needed": result.adc_needed,
        "total_signal_pins": result.gpio_needed,
        "mux_count": result.mux_count,
        "connector_count": result.connector_count,
    }
    return weighted * 100.0, inputs


class DecisionEngine:
    def __init__(self, knowledge: KnowledgeBase | None = None):
        self.knowledge = knowledge or KnowledgeBase.load()

    def evaluate(self, req: Requirement) -> DecisionResult:
        # 未知宿主是硬阻塞，不应先被“宿主字段未确认”掩盖成 needs_confirmation。
        if not req.host_valid and any("不在 config/hosts.yaml" in issue for issue in req.host_issues):
            reason = "；".join(req.host_issues)
            candidates = [
                CandidateDecision(
                    topology_id=topology.id,
                    display=topology.display,
                    status="excluded",
                    score=None,
                    reasons=[reason],
                    calculations=None,
                    evidence_level=topology.evidence_level,
                    evidence_note=topology.evidence_note,
                    limitations=list(topology.limitations),
                )
                for topology in self.knowledge.topologies.values()
            ]
            return DecisionResult(
                requirement=req,
                status="blocked",
                selected_topology=None,
                candidates=candidates,
                explanation=["宿主不在支持库，拒绝生成候选或数值。"],
                blocking_reasons=[reason],
                score_weights=dict(req.priorities),
                knowledge_version=self.knowledge.updated,
            )

        if req.unconfirmed:
            candidates = [
                CandidateDecision(
                    topology_id=topology.id,
                    display=topology.display,
                    status="needs_confirmation",
                    score=None,
                    reasons=[f"关键参数未确认：{', '.join(req.unconfirmed)}"],
                    calculations=None,
                    evidence_level=topology.evidence_level,
                    evidence_note=topology.evidence_note,
                    limitations=list(topology.limitations),
                )
                for topology in self.knowledge.topologies.values()
            ]
            missing = "、".join(req.unconfirmed)
            return DecisionResult(
                requirement=req,
                status="needs_confirmation",
                selected_topology=None,
                candidates=candidates,
                explanation=[f"关键参数缺失：{missing}；不生成电气数值，也不进入 DesignPlan。"],
                blocking_reasons=[f"待确认参数：{missing}"],
                score_weights=dict(req.priorities),
                knowledge_version=self.knowledge.updated,
            )

        required_rank = -1 if req.require_evidence == "none" else EVIDENCE_RANK.get(req.require_evidence, 3)
        if not any(abs(req.r_ref_kohm - value) < 1e-9 for value in SUPPORTED_R_REF_KOHM):
            reason = (
                f"器件库只支持 Rref={SUPPORTED_R_REF_KOHM} kΩ，"
                f"需求为 {req.r_ref_kohm:g} kΩ；不计算、不进入 DesignPlan"
            )
            candidates = [
                CandidateDecision(
                    topology_id=topology.id,
                    display=topology.display,
                    status="excluded",
                    score=None,
                    reasons=[reason],
                    calculations=None,
                    evidence_level=topology.evidence_level,
                    evidence_note=topology.evidence_note,
                    limitations=list(topology.limitations),
                )
                for topology in self.knowledge.topologies.values()
            ]
            return DecisionResult(
                requirement=req,
                status="blocked",
                selected_topology=None,
                candidates=candidates,
                explanation=["参考电阻不在已登记器件库范围内，拒绝生成误导性工程。"],
                blocking_reasons=[reason],
                score_weights=dict(req.priorities),
                knowledge_version=self.knowledge.updated,
            )

        decisions: list[CandidateDecision] = []

        for topology in self.knowledge.topologies.values():
            reasons: list[str] = []
            calc = None

            if not req.host_valid:
                status = "excluded"
                reasons.extend(req.host_issues or ("宿主能力不满足",))
            elif topology.supported_hosts and req.host_board not in topology.supported_hosts:
                status = "excluded"
                reasons.append(
                    f"拓扑支持宿主 {', '.join(topology.supported_hosts)}，需求为 {req.host_board}"
                )
            elif not topology.model_implemented:
                status = "not_implemented"
                reasons.append(
                    f"{topology.model} 专用计算模型未实现；不输出电气计算结果，不参与选择"
                )
            else:
                calc = calculate(topology, req)
                hard = calc.hard_failures
                reasons.extend(hard)
                if hard:
                    status = "excluded"
                elif calc.pending_reasons:
                    # 约束缺少证据（如未给板框、未给输出开销）时既不是通过也不是硬失败。
                    status = "needs_confirmation"
                    reasons.extend(calc.pending_reasons)
                elif calc.conditional_reasons:
                    status = "conditional"
                    reasons.extend(calc.conditional_reasons)
                elif topology.evidence_rank < required_rank:
                    status = "excluded"
                    reasons.append(
                        f"证据等级 {topology.evidence_level} 低于需求要求的 {req.require_evidence}"
                    )
                else:
                    status = "eligible"
                    reasons.append("硬约束通过")

            score = None
            score_inputs: dict[str, Any] = {}
            if status == "eligible" and calc:
                score, score_inputs = _score(calc, topology, req)
            decisions.append(CandidateDecision(
                topology_id=topology.id,
                display=topology.display,
                status=status,
                score=score,
                score_inputs=score_inputs,
                reasons=reasons,
                warnings=list(calc.warnings) if calc else [],
                calculations=calc,
                evidence_level=topology.evidence_level,
                evidence_note=topology.evidence_note,
                limitations=list(topology.limitations),
            ))

        eligible = [c for c in decisions if c.status == "eligible"]
        eligible.sort(key=lambda c: (-(c.score or 0), c.calculations.cost_mid_cny, c.topology_id))
        selected = eligible[0] if eligible else None
        conditional = [c for c in decisions if c.status == "conditional"]
        pending = [c for c in decisions if c.status == "needs_confirmation"]

        if selected:
            status = "selected"
            selected_topology = selected.topology_id
            blocking_reasons: list[str] = []
            explanation = self._explain_selected(req, selected, decisions)
        elif pending:
            status = "needs_confirmation"
            selected_topology = None
            blocking_reasons = [
                f"{c.topology_id}: {reason}" for c in pending for reason in c.reasons
            ] + ["存在待确认约束；补齐参数后重新计算，不得进入 DesignPlan。"]
            explanation = [
                "电气计算已完成，但帧率/板框等关键约束缺少证据，无法判定为满足硬约束，已标为待确认。"
            ]
        elif conditional:
            status = "conditional"
            selected_topology = None
            blocking_reasons = [
                f"{c.topology_id}: {reason}"
                for c in conditional
                for reason in c.reasons
            ] + ["没有候选完全满足硬约束；需确认预算/参数后才能进入真实 EDA。"]
            explanation = ["存在硬约束基本可行、但预算跨上限的候选，已标为 conditional，未选择。"]
        else:
            status = "blocked"
            selected_topology = None
            blocking_reasons = self._blocking_reasons(req, decisions)
            explanation = ["没有满足硬约束的可选拓扑，已明确阻塞。"]

        return DecisionResult(
            requirement=req,
            status=status,
            selected_topology=selected_topology,
            candidates=decisions,
            explanation=explanation,
            blocking_reasons=blocking_reasons,
            score_weights=dict(req.priorities),
            knowledge_version=self.knowledge.updated,
        )

    def _explain_selected(
        self, req: Requirement, selected: CandidateDecision, decisions: list[CandidateDecision]
    ) -> list[str]:
        calc = selected.calculations
        assert calc is not None
        lines = [
            f"选择 {selected.display}（{selected.topology_id}，得分 {selected.score:.1f}）。",
            f"容量：{req.rows}×{req.cols} = {req.crosspoints} 交叉点；"
            f"{calc.row_banks}+{calc.col_banks} 个 bank，{calc.mux_count} 颗 mux，"
            f"{calc.levels} 级模拟复用，{calc.connector_count} 个接口连接器。",
            f"GPIO：数字 {calc.digital_gpio_needed} 个（地址 {calc.gpio_breakdown['address']}、"
            f"INH {calc.gpio_breakdown['inh']}），ADC {calc.adc_needed} 路，"
            f"合计 {calc.gpio_needed} 个信号引脚；可用数字 {req.gpio_available}、ADC {req.adc_channels}。",
            f"分压：{calc.adc_low_v:.3f}–{calc.adc_high_v:.3f} V，"
            f"量程余量 {calc.adc_headroom_v * 1000:.1f} mV；"
            f"静息灵敏度 {calc.sensitivity_mv_per_kohm_rest:.3f} mV/kΩ"
            f"（{calc.sensitivity_codes_per_kohm_rest:.3f} codes/kΩ）。",
            f"时间：{calc.settle_us:g} µs 建立 + {calc.adc_conversion_us:g} µs ADC + "
            f"{calc.overhead_us:g} µs 开销，单次扫描 {calc.frame_time_ms:.2f} ms，"
            f"扫描上限 {calc.scan_fps:.1f} FPS。",
        ]
        if calc.output_fps is None:
            lines.append("完整数据输出帧率未建模：串口/USB 开销待实测，不以扫描上限冒充输出帧率。")
        else:
            lines.append(
                f"完整输出：+{calc.output_overhead_ms:g} ms/帧，"
                f"{calc.output_fps:.1f} FPS。"
            )
        if req.min_fps is not None:
            if req.fps_basis == "scan":
                lines.append(
                    f"性能：需求 ≥{req.min_fps:g} FPS；用户显式接受按扫描上限 {calc.scan_fps:.1f} FPS 验收"
                    + (f"（完整输出另为 {calc.output_fps:.1f} FPS）。" if calc.output_fps is not None else "（完整输出开销未计入）。")
                )
            else:
                lines.append(
                    f"性能：需求 ≥{req.min_fps:g} FPS；扫描上限 {calc.scan_fps:.1f} FPS，"
                    f"完整输出 {calc.output_fps:.1f} FPS；评分使用完整输出帧率。"
                )
        lines.append(f"成本：估算 ¥{calc.cost_low_cny:g}–{calc.cost_high_cny:g}（{calc.cost_status}）。")
        if req.fps_basis == "scan":
            performance_text = (
                f"扫描上限 {calc.scan_fps:.1f} FPS（用户显式接受该验收口径"
                + (f"；完整输出另为 {calc.output_fps:.1f} FPS" if calc.output_fps is not None else "；完整输出开销未计入")
                + "）"
            )
        elif calc.output_fps is not None:
            performance_text = f"完整输出 {calc.output_fps:.1f} FPS（不是扫描 {calc.scan_fps:.1f} FPS）"
        else:
            performance_text = "完整输出帧率未建模（不是扫描上限）"
        lines.append(
            f"评分口径：数字 GPIO {calc.digital_gpio_needed}（不是总信号 {calc.gpio_needed}），"
            f"性能 {performance_text}。"
        )
        if calc.board_area_mm2 is None:
            lines.append(f"机械：电极中心距 {req.pitch_mm:g} mm；未提供板框上限，仅记录器件占位。")
        else:
            lines.append(
                f"机械：占位约 {calc.mechanical_load_mm2:.0f} mm²，板框 "
                f"{req.board_max_mm[0]:g}×{req.board_max_mm[1]:g} mm，"
                f"占用 {calc.mechanical_utilization * 100:.0f}%"
                f"（{'硬约束' if req.mechanical_hard else '仅提示'}）。"
            )

        rejected = [c for c in decisions if c.topology_id != selected.topology_id]
        for candidate in rejected:
            if candidate.status in {"not_implemented", "conditional", "excluded", "needs_confirmation"} and candidate.reasons:
                label = {
                    "not_implemented": "未实现",
                    "conditional": "预算待确认",
                    "needs_confirmation": "待确认",
                    "excluded": "排除",
                }[candidate.status]
                lines.append(f"{label} {candidate.topology_id}：{candidate.reasons[0]}。")
        return lines

    def _blocking_reasons(self, req: Requirement, decisions: list[CandidateDecision]) -> list[str]:
        reasons: list[str] = []
        for candidate in decisions:
            if candidate.status == "not_implemented":
                reasons.append(f"{candidate.topology_id}：{candidate.reasons[0]}")
                continue
            if candidate.status in {"excluded", "conditional"}:
                reasons.extend(f"{candidate.topology_id}: {reason}" for reason in candidate.reasons)
        if not reasons:
            reasons.append("没有候选拓扑完成硬约束计算")
        reasons.append(
            f"需求 {req.rows}×{req.cols}、{req.supply_v:g} V、{req.gpio_available} GPIO、"
            f"预算 {req.max_cost_cny if req.max_cost_cny is not None else '未设'}；"
            "请补充/放宽约束或先验证候选架构"
        )
        return reasons

    def summary(self) -> dict[str, Any]:
        return self.knowledge.summary()
