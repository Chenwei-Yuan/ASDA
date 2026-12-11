"""有限次、可审计的决策/工程失败反馈。

这里只生成“下一步可以做什么”，不自动放宽硬约束、不替用户改预算、
不修改需求，也不把失败工程标记为成功。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from .decision import DecisionEngine, DecisionResult
from .pipeline import PlanConsistency
from .requirements import DomainError, Requirement, requirement_from_mapping


MAX_CORRECTION_ATTEMPTS = 2

# CorrectionLoop 只允许用户覆盖“输入字段”；这些字段是校验后推导出来的，
# 不能由 overrides 直接改写，否则会把过期/伪造状态带入下一次决策。
_DERIVED_FIELDS = {
    "host_valid",
    "host_issues",
    "parameter_sources",
    "unconfirmed",
    "crosspoints",
    "electrode_count",
}

_FIELD_TARGETS: dict[str, tuple[str, str] | None] = {
    "name": None,
    "title": None,
    "rows": ("array", "rows"),
    "cols": ("array", "cols"),
    "pitch_mm": ("array", "pitch_mm"),
    "host_board": ("host", "board"),
    "supply_v": ("host", "supply_v"),
    "logic_v": ("host", "logic_v"),
    "adc_bits": ("host", "adc_bits"),
    "adc_vref": ("host", "adc_vref"),
    "gpio_available": ("host", "gpio_available"),
    "adc_channels": ("host", "adc_channels"),
    "adc_pin": ("host", "adc_pin"),
    "max_cost_cny": ("constraints", "max_cost_cny"),
    "min_fps": ("constraints", "min_fps"),
    "settle_us": ("constraints", "settle_us"),
    "output_overhead_ms": ("constraints", "output_overhead_ms"),
    "r_rest_kohm": ("constraints", "r_rest_kohm"),
    "r_press_kohm": ("constraints", "r_press_kohm"),
    "r_ref_kohm": ("constraints", "r_ref_kohm"),
    "max_supply_ma": ("constraints", "max_supply_ma"),
    "require_evidence": ("constraints", "require_evidence"),
    "fps_basis": ("constraints", "fps_basis"),
    "mechanical_hard": ("constraints", "mechanical_hard"),
    "board_max_mm": ("constraints", "board_max_mm"),
    "board_default_accepted": ("constraints", "accept_default_board"),
    "priorities": None,
}

_ALLOWED_OVERRIDES = set(_FIELD_TARGETS)


def _confirmed_paths(field_name: str, value: Any) -> tuple[str, ...]:
    """把用户 override 映射回 pending_fields 的路径。

    只有实际给出值（不是 None）且对应到字段的覆盖，才算确认了一个待确认项；
    ``board_default_accepted=True`` 确认的是默认板框，而不是 accept 标志本身。
    """
    if value is None:
        return ()
    if field_name == "board_default_accepted":
        paths = ["constraints.accept_default_board"]
        if value is True:
            paths.append("constraints.board_max_mm")
        return tuple(paths)
    if field_name == "board_max_mm":
        return ("constraints.board_max_mm", "constraints.accept_default_board")
    target = _FIELD_TARGETS.get(field_name)
    return (".".join(target),) if target else ()


@dataclass(frozen=True)
class FeedbackAction:
    code: str
    field: str
    message: str
    current: Any = None
    required: Any = None
    safe: bool = True
    requires_user_decision: bool = True


@dataclass
class FeedbackReport:
    status: str
    attempt: int
    max_attempts: int
    issues: list[str] = field(default_factory=list)
    actions: list[FeedbackAction] = field(default_factory=list)
    can_retry: bool = False
    next_step: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "attempt": self.attempt,
            "max_attempts": self.max_attempts,
            "issues": list(self.issues),
            "actions": [asdict(action) for action in self.actions],
            "can_retry": self.can_retry,
            "next_step": self.next_step,
        }


_CONFIRMATION_ACTIONS = {
    "constraints.r_rest_kohm": (
        "constraints.r_rest_kohm",
        "补充静息电阻 Rrest（kΩ）；不要由模型猜一个触觉传感器阻值。",
    ),
    "constraints.r_press_kohm": (
        "constraints.r_press_kohm",
        "补充按压电阻 Rpress（kΩ），并保证 Rpress ≤ Rrest。",
    ),
    "constraints.r_ref_kohm": (
        "constraints.r_ref_kohm",
        "补充参考电阻 Rref（kΩ）；当前器件库只登记了 10 kΩ。",
    ),
    "constraints.board_max_mm": (
        "constraints.board_max_mm",
        "补充板框 [宽, 高] mm；若确实接受旧默认 50×35 mm，请显式设置 accept_default_board: true。",
    ),
    "constraints.output_overhead_ms": (
        "constraints.output_overhead_ms",
        "补充每帧输出开销 ms；否则不能确认完整数据输出帧率，扫描 FPS 不能代替。",
    ),
}


def _action(
    code: str,
    field_name: str,
    message: str,
    *,
    current: Any = None,
    required: Any = None,
) -> FeedbackAction:
    return FeedbackAction(
        code=code,
        field=field_name,
        message=message,
        current=current,
        required=required,
    )


def _consistency_issues(consistency: PlanConsistency | None) -> list[str]:
    if consistency is None or consistency.ok:
        return []
    return [
        f"{item['name']}: 期望 {item.get('expected')}，实际 {item.get('actual')}"
        for item in consistency.checks
        if not item.get("ok", False)
    ]


def build_feedback(
    requirement: Requirement,
    result: DecisionResult,
    *,
    consistency: PlanConsistency | None = None,
    run_errors: list[str] | None = None,
    attempt: int = 0,
    max_attempts: int = MAX_CORRECTION_ATTEMPTS,
) -> FeedbackReport:
    """根据决策/规划/执行状态生成可执行但不越权的下一步。"""
    attempts_exhausted = attempt >= max_attempts
    issues: list[str] = []
    actions: list[FeedbackAction] = []
    status = result.status

    if status == "needs_confirmation":
        # unconfirmed 只包含会短路决策的关键电气参数；板框/输出开销由
        # electrical 的 pending 检查暴露，仍需从 parameter_sources 读取。
        pending_keys = list(requirement.unconfirmed)
        pending_keys.extend(
            key for key, source in requirement.parameter_sources.items()
            if source == "unconfirmed" and key not in pending_keys
        )
        if requirement.board_max_mm is None and "constraints.board_max_mm" not in pending_keys:
            pending_keys.append("constraints.board_max_mm")
        if (
            requirement.min_fps is not None
            and requirement.output_overhead_ms is None
            and "constraints.output_overhead_ms" not in pending_keys
        ):
            pending_keys.append("constraints.output_overhead_ms")
        for key in pending_keys:
            field_name, message = _CONFIRMATION_ACTIONS.get(
                key,
                (key, f"补充 {key} 的明确值或确认其假设来源。"),
            )
            issues.append(f"待确认参数：{key}")
            actions.append(_action("missing_parameter", field_name, message))
        if not actions:
            issues.extend(result.blocking_reasons or ["决策要求补充参数"])
            actions.append(_action(
                "missing_parameter",
                "requirements",
                "补充待确认参数后重新运行；不得由模型补造传感器阻值、板框或输出开销。",
            ))

    elif status == "blocked":
        reason_text = " ".join(result.blocking_reasons)
        if "不在 config/hosts.yaml" in reason_text or requirement.host_issues:
            issues.extend(requirement.host_issues or ["宿主能力不满足"])
            actions.append(_action(
                "unsupported_host",
                "host.board",
                "改用 hosts.yaml 已登记的宿主（当前仅 nano），或先补充该宿主的供电、逻辑、ADC 和引脚能力；不要修改宿主名称冒充支持。",
                current=requirement.host_board,
                required="nano 或已登记宿主",
            ))
        if "GPIO" in reason_text or "数字 GPIO" in reason_text:
            issues.append(
                f"数字 GPIO 需要 {requirement.rows}x{requirement.cols} 所需数量，"
                f"当前可用 {requirement.gpio_available}"
            )
            actions.append(_action(
                "gpio_short",
                "host.gpio_available",
                "减少阵列规模、改用多级扩展方案，或在宿主能力允许时显式增加可用数字 GPIO；不得把 ADC 引脚重复计入数字 GPIO。",
                current=requirement.gpio_available,
            ))
        if "预算" in reason_text or "跨越上限" in reason_text or "cost" in reason_text.lower():
            issues.append("预算区间跨越硬上限" if "跨越上限" in reason_text else "预算不足")
            actions.append(_action(
                "budget",
                "constraints.max_cost_cny",
                "由用户决定是否提高预算，或接受 conditional 只做方案评估；不能自动改预算后宣称满足。",
                current=requirement.max_cost_cny,
            ))
        if "FPS" in reason_text or "帧率" in reason_text:
            issues.append("性能约束不满足")
            actions.append(_action(
                "performance",
                "constraints.min_fps",
                "降低目标帧率、减少阵列规模，或补充实测的输出开销/建立时间后重算；不能用扫描上限替代完整输出帧率。",
                current=requirement.min_fps,
            ))
        if "Rref" in reason_text or "参考电阻" in reason_text:
            issues.append("参考电阻不在已登记器件库")
            actions.append(_action(
                "rref_unsupported",
                "constraints.r_ref_kohm",
                "改用器件库已登记的 10 kΩ，或先登记新的 Rref 器件与封装；不能只改计算值。",
                current=requirement.r_ref_kohm,
            ))
        if not actions:
            issues.extend(result.blocking_reasons or ["没有满足硬约束的候选"])
            actions.append(_action(
                "blocked",
                "requirements",
                "保留失败证据，补充或调整一个明确约束后重新运行；不得放宽硬约束或把失败标记为成功。",
            ))

    elif status == "conditional":
        issues.extend(result.blocking_reasons or ["存在待确认项"])
        actions.append(_action(
            "conditional",
            "constraints.max_cost_cny",
            "确认预算是否可接受，或提高预算后重算；conditional 不得静默进入真实 EDA。",
            current=requirement.max_cost_cny,
        ))

    consistency_issues = _consistency_issues(consistency)
    if consistency_issues:
        issues.extend(consistency_issues)
        actions.append(_action(
            "plan_mismatch",
            "design_plan",
            "修正单一设计数据源后重跑；保留 plan.json/decision.json 诊断，不得把不一致工程送入 EDA。",
        ))

    if run_errors:
        issues.extend(run_errors)
        actions.append(_action(
            "engineering_failure",
            "execution",
            "保留 execution.json、网表/DRC/重开证据，先修复工程或环境问题；不得把失败工程标记为成功。",
        ))

    can_retry = bool(actions) and not attempts_exhausted
    next_step = (
        "已到本轮纠错上限，停止自动重试并等待用户决定。"
        if attempts_exhausted and actions
        else ("按上述字段补充/确认后重新决策。" if actions else "无需纠错。")
    )
    return FeedbackReport(
        status=status,
        attempt=attempt,
        max_attempts=max_attempts,
        issues=issues,
        actions=actions,
        can_retry=can_retry,
        next_step=next_step,
    )


@dataclass
class CorrectionAttempt:
    attempt: int
    overrides: dict[str, Any]
    status: str
    selected_topology: str | None
    feedback: FeedbackReport

    def to_dict(self) -> dict[str, Any]:
        return {
            "attempt": self.attempt,
            "overrides": dict(self.overrides),
            "status": self.status,
            "selected_topology": self.selected_topology,
            "feedback": self.feedback.to_dict(),
        }


class CorrectionLoop:
    """最多有限次的离线重算；overrides 必须由用户明确给出。

    这不是自动放宽约束：调用方只能传入用户确认的字段，且每次尝试都会保留
    Requirement、决策状态和反馈，形成可审计历史。
    """

    def __init__(
        self,
        requirement: Requirement,
        engine: DecisionEngine,
        *,
        max_attempts: int = MAX_CORRECTION_ATTEMPTS,
    ):
        if max_attempts < 0:
            raise ValueError("max_attempts 不能为负数")
        self.requirement = requirement
        self.engine = engine
        self.max_attempts = max_attempts
        self.history: list[CorrectionAttempt] = []

    def retry(self, **overrides: Any) -> tuple[Requirement, DecisionResult, FeedbackReport]:
        if len(self.history) >= self.max_attempts:
            raise RuntimeError("已达到本轮纠错重算上限")
        unknown = sorted(set(overrides) - _ALLOWED_OVERRIDES - _DERIVED_FIELDS)
        if unknown:
            raise ValueError(f"未知需求字段：{', '.join(unknown)}")
        derived = sorted(set(overrides) & _DERIVED_FIELDS)
        if derived:
            raise ValueError(f"派生字段不能由纠错覆盖，必须重新校验：{', '.join(derived)}")
        raw = self.requirement.to_mapping()
        newly_confirmed: set[str] = set()
        for field_name, value in overrides.items():
            target = _FIELD_TARGETS[field_name]
            newly_confirmed.update(_confirmed_paths(field_name, value))
            if field_name == "board_default_accepted":
                if not isinstance(value, bool):
                    raise ValueError("board_default_accepted 必须是布尔值")
                if value:
                    raw["constraints"].pop("board_max_mm", None)
                    raw["constraints"]["accept_default_board"] = True
                else:
                    raw["constraints"].pop("accept_default_board", None)
                continue
            if field_name == "board_max_mm":
                if value is None:
                    raw["constraints"].pop("board_max_mm", None)
                else:
                    raw["constraints"]["board_max_mm"] = list(value) if isinstance(value, (list, tuple)) else value
                raw["constraints"].pop("accept_default_board", None)
                continue
            if field_name == "priorities":
                if not isinstance(value, dict):
                    raise ValueError("priorities 必须是映射")
                raw["priorities"] = dict(value)
                continue
            if target is None:
                raw[field_name] = value
                continue
            section, key = target
            raw[section][key] = value
        remaining_pending = tuple(
            path for path in self.requirement.pending_fields
            if path not in newly_confirmed
        )
        confirmed_fields = tuple(sorted(
            set(self.requirement.confirmed_fields) | newly_confirmed
        ))
        try:
            updated = requirement_from_mapping(
                raw,
                source=f"correction attempt {len(self.history) + 1}",
                pending_fields=remaining_pending,
                draft_status=(
                    "needs_confirmation" if remaining_pending
                    else ("confirmed" if confirmed_fields else self.requirement.draft_status)
                ),
                source_sha256=self.requirement.source_sha256,
                confirmed_fields=confirmed_fields,
            )
        except DomainError as exc:
            raise ValueError(f"纠错参数未通过需求校验：{exc}") from exc
        attempt = len(self.history) + 1
        result = self.engine.evaluate(updated)
        feedback = build_feedback(
            updated,
            result,
            attempt=attempt,
            max_attempts=self.max_attempts,
        )
        self.requirement = updated
        self.history.append(CorrectionAttempt(
            attempt=attempt,
            overrides=dict(overrides),
            status=result.status,
            selected_topology=result.selected_topology,
            feedback=feedback,
        ))
        return updated, result, feedback

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_attempts": self.max_attempts,
            "attempts": [item.to_dict() for item in self.history],
        }

