"""候选拓扑决策：硬约束过滤 + 可解释确定性评分。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from .electrical import ElectricalResult, calculate
from .knowledge import EVIDENCE_RANK, DomainError, KnowledgeBase, Topology
from .requirements import Requirement


@dataclass
class CandidateDecision:
    topology_id: str
    display: str
    status: str  # eligible | excluded | candidate_only
    score: float | None
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    calculations: ElectricalResult | None = None
    evidence_level: str = ""
    evidence_note: str = ""
    limitations: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data = {
            "topology_id": self.topology_id,
            "display": self.display,
            "status": self.status,
            "score": None if self.score is None else round(self.score, 3),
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
    status: str  # selected | blocked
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


def _score(result: ElectricalResult, topology: Topology, req: Requirement) -> float:
    max_cost = req.max_cost_cny if req.max_cost_cny is not None else max(50.0, result.cost_high_cny * 2)
    cost_score = 1.0 - _clamp(result.cost_mid_cny / max_cost)
    if req.min_fps is None:
        performance_score = 1.0
    else:
        performance_score = _clamp(result.max_fps / (req.min_fps * 2.0))
    gpio_score = 1.0 - _clamp(result.gpio_needed / max(req.gpio_available, 1))
    simplicity_score = 1.0 - _clamp((result.mux_count + result.connector_count) / 12.0)
    evidence_score = topology.evidence_rank / 3.0
    weighted = (
        req.priorities["cost"] * cost_score
        + req.priorities["performance"] * performance_score
        + req.priorities["gpio"] * gpio_score
        + req.priorities["simplicity"] * simplicity_score
        + req.priorities["evidence"] * evidence_score
    )
    return weighted * 100.0


class DecisionEngine:
    def __init__(self, knowledge: KnowledgeBase | None = None):
        self.knowledge = knowledge or KnowledgeBase.load()

    def evaluate(self, req: Requirement) -> DecisionResult:
        required_rank = -1 if req.require_evidence == "none" else EVIDENCE_RANK.get(req.require_evidence, 3)
        decisions: list[CandidateDecision] = []

        for topology in self.knowledge.topologies.values():
            calc = calculate(topology, req)
            reasons: list[str] = []
            warnings = list(calc.warnings)

            if topology.status == "candidate_only":
                status = "candidate_only"
                reasons.append(
                    f"资料等级 {topology.evidence_level}，低于本轮可选门槛；"
                    "只保留为待验证选项，不参与选择"
                )
            else:
                status = "eligible"
                for key, item in calc.checks.items():
                    if item.get("hard", True) and not item.get("ok", False):
                        status = "excluded"
                        reasons.append(str(item.get("message", key)))
                if topology.evidence_rank < required_rank:
                    status = "excluded"
                    reasons.append(
                        f"证据等级 {topology.evidence_level} 低于需求要求的 {req.require_evidence}"
                    )
                if status == "eligible" and not reasons:
                    reasons.append("硬约束通过")

            score = _score(calc, topology, req) if status == "eligible" else None
            decisions.append(CandidateDecision(
                topology_id=topology.id,
                display=topology.display,
                status=status,
                score=score,
                reasons=reasons,
                warnings=warnings,
                calculations=calc,
                evidence_level=topology.evidence_level,
                evidence_note=topology.evidence_note,
                limitations=list(topology.limitations),
            ))

        eligible = [c for c in decisions if c.status == "eligible"]
        eligible.sort(key=lambda c: (-(c.score or 0), c.calculations.cost_mid_cny, c.topology_id))
        selected = eligible[0] if eligible else None

        if selected:
            status = "selected"
            selected_topology = selected.topology_id
            blocking_reasons: list[str] = []
            explanation = self._explain_selected(req, selected, decisions)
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
            f"GPIO：{calc.gpio_needed} 个（地址 {calc.gpio_breakdown['address']}、"
            f"使能 {calc.gpio_breakdown['enable']}、ADC {calc.gpio_breakdown['adc']}），"
            f"可用 {req.gpio_available}。",
            f"分压：{calc.adc_low_v:.3f}–{calc.adc_high_v:.3f} V，"
            f"量程余量 {calc.adc_headroom_v * 1000:.1f} mV；"
            f"静息灵敏度 {calc.sensitivity_mv_per_kohm_rest:.3f} mV/kΩ。",
            f"时间：{calc.settle_us:g} µs 建立 + {calc.adc_conversion_us:g} µs ADC + "
            f"{calc.overhead_us:g} µs 开销，单帧 {calc.frame_time_ms:.2f} ms，"
            f"上限 {calc.max_fps:.1f} FPS。",
        ]
        if req.min_fps is not None:
            lines.append(f"性能：需求 ≥{req.min_fps:g} FPS，预算 {calc.max_fps:.1f} FPS。")
        lines.append(f"成本：估算 ¥{calc.cost_low_cny:g}–{calc.cost_high_cny:g}（{calc.cost_status}）。")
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
            if candidate.status == "candidate_only":
                lines.append(f"未选 {candidate.topology_id}：{candidate.reasons[0]}。")
            elif candidate.status == "excluded" and candidate.reasons:
                lines.append(f"排除 {candidate.topology_id}：{candidate.reasons[0]}。")
        return lines

    def _blocking_reasons(self, req: Requirement, decisions: list[CandidateDecision]) -> list[str]:
        reasons: list[str] = []
        for candidate in decisions:
            if candidate.status == "candidate_only":
                reasons.append(
                    f"{candidate.topology_id} 只有 {candidate.evidence_level} 资料，"
                    "未达到可选证据门槛"
                )
                continue
            if candidate.status == "excluded":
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
