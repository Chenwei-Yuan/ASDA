"""Agent 层：自然语言 -> 结构化 Requirement -> 领域决策 -> DesignPlan。

默认使用规则解析（零依赖、可离线测试）；
启用 LLM 时必须由 CLI `--llm --llm-config` 构造 LLMGate，旧环境变量隐式调用已停用。

边界：
- AI 只负责需求理解和解释，不计算电气数值、不补造传感器参数。
- 关键参数缺失时返回具体待确认字段；不生成 DesignPlan。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .domain.decision import DecisionEngine, DecisionResult
from .domain.feedback import FeedbackReport, build_feedback
from .domain.guard import cn_to_int
from .domain.knowledge import DomainError, KnowledgeBase
from .domain.pipeline import PlanConsistency, build_plan_from_decision
from .domain.requirements import (
    Requirement,
    build_requirement_draft,
    load_requirement,
)
from .llm import LLMConfigError, LLMGate, LLMPaidCallNotAuthorized
from .planner import DesignPlan
from .source_guard import (
    SourceGuardError,
    explicit_text_claims,
    missing_explicit_fields,
    preflight,
    sanitize_model_mapping,
)
from .spec import DesignSpec, SpecError, load_spec

SYSTEM_PROMPT = """你是柔性触觉阵列读出板的设计规格解析器。
把用户的一句话需求转换成严格 JSON，不要输出解释。
JSON 结构：
{
  "name": "小写字母/数字/中划线，2-41 位",
  "title": "中文标题",
  "description": "一句话说明",
  "array": {"rows": 2-16 的整数, "cols": 2-16 的整数, "pitch_mm": 5-100 的数字, "connector": "header-1x8"},
  "host": {"board": "nano", "supply_v": 5, "adc_pin": "A0"},
  "board": {"width_mm": 30-100 的数字, "height_mm": 30-100 的数字, "layers": 2}
}
规则：
- 只支持 Arduino Nano 宿主和 CD4051 扫描架构。
- 用户说“几乘几/几行几列”时填 rows/cols。
- 用户说“板子多大/板框”时填 board.width_mm/height_mm；没说就按 50×35。
- 用户没说电极间距就填 20。
- 不要编造用户没有提到的器件型号。
"""

SYSTEM_PROMPT_REQUIREMENT = """你是 ASDA 阵列决策引擎的需求解析器。
只把用户明确说出的内容转成 JSON，不要补造传感器阻值、预算、帧率或板框。
输出结构：
{
  "name": "小写字母/数字/中划线",
  "title": "中文标题",
  "array": {"rows": 2-16, "cols": 2-16, "pitch_mm": 5-100},
  "host": {"board": "nano", "supply_v": 5, "logic_v": 5, "adc_bits": 10,
           "adc_vref": 5, "gpio_available": 12, "adc_channels": 8, "adc_pin": "A0"},
  "constraints": {"max_cost_cny": 20, "min_fps": 20, "settle_us": 250,
                  "output_overhead_ms": 4, "r_rest_kohm": 18, "r_press_kohm": 2,
                  "r_ref_kohm": 10, "max_supply_ma": 100,
                  "board_max_mm": [45, 30], "accept_default_board": false}
}
规则：
- 用户没说出的字段直接省略，不要用常见值填充。
- 用户没有说板框时省略 board_max_mm；除非明确说“接受默认板框”。
- 用户说“150 FPS”时填 min_fps: 150；但没有 output_overhead_ms 时仍省略它。
- 不要编造 Rrest/Rpress/Rref、成本、帧率、板框或宿主能力。
"""


def _first_int(pattern: str, text: str) -> int | None:
    match = re.search(pattern, text)
    return int(match.group(1)) if match else None


def _number(pattern: str, text: str) -> float | None:
    match = re.search(pattern, text, re.IGNORECASE)
    return float(match.group(1)) if match else None


_SIZE_PATTERN = re.compile(r"(\d{1,2})\s*[xX×*乘]\s*(\d{1,2})")
_CN_SIZE_PATTERN = re.compile(r"([一二两三四五六七八九十]{1,3})\s*行\s*([一二两三四五六七八九十]{1,3})\s*列")
_BOARD_CUES = ("板框", "外形", "外廓", "尺寸", "板子", "PCB")
_UNIT_AFTER = re.compile(r"^\s*(mm|毫米|millimeter)", re.IGNORECASE)


def _is_board_dimension(text: str, start: int, end: int) -> bool:
    """板框尺寸不是阵列规模。实测反例：只说“板框45×30mm”时，旧逻辑把它当成阵列。"""
    if _UNIT_AFTER.match(text[end:]):
        return True
    return any(cue in text[max(0, start - 6):start] for cue in _BOARD_CUES)


def _array_size(text: str) -> tuple[int, int]:
    rows = cols = None
    for match in _SIZE_PATTERN.finditer(text):
        if _is_board_dimension(text, match.start(), match.end()):
            continue
        rows, cols = int(match.group(1)), int(match.group(2))
        break
    if rows is None:
        cn = _CN_SIZE_PATTERN.search(text)
        if cn:
            rows, cols = cn_to_int(cn.group(1)), cn_to_int(cn.group(2))
            if rows is None or cols is None:
                rows = cols = None
    if rows is None:
        r = _first_int(r"(\d{1,2})\s*行", text)
        c = _first_int(r"(\d{1,2})\s*列", text)
        if r is not None and c is not None:
            rows, cols = r, c
    if rows is None or cols is None:
        raise SpecError(
            "没识别出阵列规模。请写成“8×8”“8 行 8 列”这样的形式。"
        )
    if not (2 <= rows <= 16) or not (2 <= cols <= 16):
        raise SpecError(f"阵列规模必须在 2–16 之间，当前为 {rows}×{cols}")
    return rows, cols


def parse_text_rules(text: str) -> dict[str, Any]:
    """旧接口：自然语言 -> 旧 DesignSpec YAML 结构，保持兼容。"""
    text = text.strip()
    if not text:
        raise SpecError("输入为空")

    rows, cols = _array_size(text)

    # 板框：优先找“板框/板子/尺寸”后面的两个数。旧接口没有“待确认”语义，
    # 因此保留历史上的 50×35 默认值；新的 Requirement 接口不这样做。
    width, height = 50.0, 35.0
    m = re.search(
        r"(?:板框|板子|尺寸|board)[^\d]{0,10}(\d{2,3}(?:\.\d+)?)\s*[xX×*]\s*(\d{2,3}(?:\.\d+)?)",
        text,
    )
    if m:
        width, height = float(m.group(1)), float(m.group(2))

    if "esp32" in text.lower() or "esp32" in text:
        raise SpecError("v1 只支持 Arduino Nano 宿主，ESP32 宿主在路线图中。")
    if "4067" in text:
        raise SpecError("v1 只支持 CD4051 扫描架构，CD4067 在路线图中。")

    pitch = 20.0
    m = re.search(r"(?:间距|pitch)[^\d]{0,6}(\d+(?:\.\d+)?)", text)
    if m:
        pitch = float(m.group(1))

    slug = f"tactile-{rows}x{cols}-nano"
    return {
        "name": slug,
        "title": f"{rows}×{cols} 触觉阵列读出板",
        "description": f"由自然语言生成：{text[:80]}",
        "array": {
            "rows": rows,
            "cols": cols,
            "pitch_mm": pitch,
            "connector": "header-1x8",
        },
        "host": {"board": "nano", "supply_v": 5, "adc_pin": "A0"},
        "board": {
            "width_mm": width,
            "height_mm": height,
            "layers": 2,
        },
    }


def _host_board(text: str) -> str:
    lowered = text.lower()
    if "esp32" in lowered:
        return "esp32s3" if "s3" in lowered else "esp32"
    if "stm32" in lowered:
        return "stm32g431" if "g431" in lowered else "stm32"
    return "nano"


def parse_requirement_rules(text: str) -> dict[str, Any]:
    """自然语言 -> Requirement YAML 结构；不说出的字段不填。"""
    text = text.strip()
    if not text:
        raise SpecError("输入为空")
    # 旧接口（parse_text_rules）有这两条架构门禁，Requirement 接口此前漏了：
    # 文本里写着“用 CD4067 扫描架”仍然会被解析成 4×4 然后选 cd4051，属于错误放行。
    if "4067" in text:
        raise SpecError("v1 只支持 CD4051 扫描架构，CD4067 在路线图中。")
    rows, cols = _array_size(text)

    array: dict[str, Any] = {"rows": rows, "cols": cols, "pitch_mm": 20}
    pitch = _number(r"(?:间距|pitch)[^\d]{0,8}(\d+(?:\.\d+)?)", text)
    if pitch is not None:
        array["pitch_mm"] = pitch

    board_name = _host_board(text)
    host: dict[str, Any] = {"board": board_name}
    supply = _number(
        r"(?:供电|电源|系统|VCC|Vexc)[^\d]{0,8}(\d+(?:\.\d+)?)\s*V", text
    )
    if supply is None:
        supply = _number(r"(\d+(?:\.\d+)?)\s*V\s*(?:供电|电源|系统)", text)
    if supply is not None:
        host["supply_v"] = supply
    logic = _number(r"(?:逻辑|logic)[^\d]{0,8}(\d+(?:\.\d+)?)\s*V", text)
    if logic is not None:
        host["logic_v"] = logic
    adc_bits = _number(r"(\d+)\s*(?:bit|位)\s*(?:ADC|adc)?", text)
    if adc_bits is not None and int(adc_bits) in (10, 12, 16):
        host["adc_bits"] = int(adc_bits)
    adc_vref = _number(
        r"(?:ADC参考|ADC\s*Vref|参考电压|Vref)[^\d]{0,8}(\d+(?:\.\d+)?)\s*V", text
    )
    if adc_vref is not None:
        host["adc_vref"] = adc_vref
    gpio = _number(r"(\d{1,2})\s*(?:个)?\s*数字\s*GPIO", text)
    if gpio is None:
        gpio = _number(
            r"(?:可用|数字)\s*(\d{1,2})\s*(?:个)?\s*(?:数字)?\s*GPIO", text
        )
    if gpio is None:
        gpio = _number(r"GPIO\s*[:：=]?\s*(\d{1,2})(?!\s*路)", text)
    if gpio is not None:
        host["gpio_available"] = int(gpio)
    adc_channels = _number(r"(\d{1,2})\s*路\s*ADC", text)
    if adc_channels is not None:
        host["adc_channels"] = int(adc_channels)
    adc_pin = re.search(r"\bA[0-7]\b", text, re.IGNORECASE)
    if adc_pin:
        host["adc_pin"] = adc_pin.group(0).upper()

    constraints: dict[str, Any] = {}
    cost = _number(r"(?:预算|成本|不超过|最多)[^\d]{0,8}(\d+(?:\.\d+)?)\s*元", text)
    if cost is not None:
        constraints["max_cost_cny"] = cost
    min_fps = _number(r"(?:至少|≥|目标|要求|达到)?\s*(\d+(?:\.\d+)?)\s*(?:FPS|fps|帧/秒|帧)", text)
    if min_fps is not None:
        constraints["min_fps"] = min_fps
    settle = _number(
        r"(?:建立|稳定|settle)[^\d]{0,8}(\d+(?:\.\d+)?)\s*(?:us|µs|μs|微秒)", text
    )
    if settle is not None:
        constraints["settle_us"] = settle
    output = _number(
        r"(?:输出开销|串口开销|USB开销|输出)[^\d]{0,8}(\d+(?:\.\d+)?)\s*(?:ms|毫秒)",
        text,
    )
    if output is not None:
        constraints["output_overhead_ms"] = output
    r_rest = _number(r"(?:静息|未按压|rest)[^\d]{0,10}(\d+(?:\.\d+)?)\s*k", text)
    if r_rest is not None:
        constraints["r_rest_kohm"] = r_rest
    r_press = _number(r"(?:按压|press)[^\d]{0,10}(\d+(?:\.\d+)?)\s*k", text)
    if r_press is not None:
        constraints["r_press_kohm"] = r_press
    r_ref = _number(r"(?:参考电阻|Rref|r_ref)[^\d]{0,10}(\d+(?:\.\d+)?)\s*k", text)
    if r_ref is not None:
        constraints["r_ref_kohm"] = r_ref
    max_supply = _number(
        r"(?:供电电流|最大电流|电流)[^\d]{0,8}(\d+(?:\.\d+)?)\s*mA", text
    )
    if max_supply is not None:
        constraints["max_supply_ma"] = max_supply
    board_match = re.search(
        r"(?:板框|板子|尺寸|board)[^\d]{0,10}(\d{2,3}(?:\.\d+)?)\s*[xX×*]\s*(\d{2,3}(?:\.\d+)?)",
        text,
    )
    if board_match:
        constraints["board_max_mm"] = [float(board_match.group(1)), float(board_match.group(2))]
    elif any(term in text for term in ("接受默认板框", "默认板框", "默认尺寸", "按默认板")):
        constraints["accept_default_board"] = True
    if "已验证" in text or "EDA验证" in text or "EDA 验证" in text:
        constraints["require_evidence"] = "eda_validated"
    if "按扫描" in text and ("验收" in text or "FPS" in text or "帧率" in text):
        constraints["fps_basis"] = "scan"

    # 用同一套确定性 claims 补齐规则正则没覆盖的同义写法（例如
    # “5V”省略“供电”、“外形”代替“板框”）。这里只写用户原文明确
    # 说出的字段，不产生领域默认值。
    data_for_claims: dict[str, Any] = {
        "array": array,
        "host": host,
        "constraints": constraints,
    }
    for path, value in explicit_text_claims(text)["values"].items():
        if path in {
            "array.rows", "array.cols", "host.adc_bits",
            "host.gpio_available", "host.adc_channels",
        } and isinstance(value, float) and value.is_integer():
            value = int(value)
        parts = path.split(".")
        current: Any = data_for_claims
        for part in parts[:-1]:
            current = current.setdefault(part, {})
        current[parts[-1]] = value

    slug = f"nl-{rows}x{cols}-{board_name}"
    return {
        "name": slug,
        "title": f"{rows}×{cols} 触觉阵列（自然语言）",
        "array": array,
        "host": host,
        "constraints": constraints,
    }


def _gated_llm_json(
    text: str,
    system_prompt: str,
    *,
    llm_gate: LLMGate | None,
    case_id: str = "agent",
    llm_sink: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """唯一的 LLM 请求入口：必须由外部注入已构造的门禁。"""
    if llm_gate is None:
        raise LLMPaidCallNotAuthorized(
            "use_llm=True 但未注入 LLMGate；禁止使用旧 _llm_json 直接读环境变量发请求。"
            "请通过 CLI --llm --llm-config 构造门禁。"
        )
    result = llm_gate.complete(text, system_prompt, case_id=case_id)
    if llm_sink is not None:
        llm_sink.update({
            "call_id": result.call_id,
            "status": result.status,
            "provider": llm_gate.config.provider,
            "model": llm_gate.config.model,
            "usage": result.usage.to_dict(),
            "cost_yuan": result.cost_yuan,
            "elapsed_ms": result.elapsed_ms,
            "finish_reason": result.finish_reason,
            "reasoning_tokens": result.reasoning_tokens,
            "request_config_sha256": llm_gate.config.request_fingerprint(),
            "mock": llm_gate.config.provider == "mock",
        })
    return result.data


def _llm_json(text: str, system_prompt: str) -> dict[str, Any]:
    """旧内部函数已停用；保留名称只为明确报错，不再发起网络请求。"""
    raise LLMPaidCallNotAuthorized(
        "旧 _llm_json 已停用：真实调用必须经过 LLMGate 的预算、授权、日志与调用控制。"
    )


def _llm_chat(text: str) -> dict[str, Any]:
    raise LLMPaidCallNotAuthorized(
        "旧 _llm_chat 已停用：请使用 spec_from_text(..., llm_gate=gate)。"
    )


def spec_from_text(
    text: str,
    out_path: str | Path,
    *,
    use_llm: bool = False,
    llm_gate: LLMGate | None = None,
) -> DesignSpec:
    preflight_reasons = preflight(text)
    if preflight_reasons:
        raise DomainError("；".join(preflight_reasons))
    data = (
        _gated_llm_json(text, SYSTEM_PROMPT, llm_gate=llm_gate, case_id="parse")
        if use_llm
        else parse_text_rules(text)
    )
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return load_spec(out_path)


def requirement_from_text(
    text: str,
    out_path: str | Path,
    *,
    use_llm: bool = False,
    llm_gate: LLMGate | None = None,
    llm_sink: dict[str, Any] | None = None,
) -> Requirement:
    """返回 requirement/status/... 的唯一 Python 入口；LLM 路径同样受来源校验。"""
    preflight_reasons = [
        reason for reason in preflight(text)
        # 不支持的宿主由 requirement_from_mapping/DecisionEngine 统一给出
        # unsupported_host 反馈；这里只让来源矛盾/不支持架构在入口失败关闭。
        if not reason.startswith("不支持的宿主") and not reason.startswith("宿主表述矛盾")
    ]
    if preflight_reasons:
        raise DomainError("；".join(preflight_reasons))
    data = (
        _gated_llm_json(
            text, SYSTEM_PROMPT_REQUIREMENT,
            llm_gate=llm_gate,
            case_id="requirement",
            llm_sink=llm_sink,
        )
        if use_llm
        else parse_requirement_rules(text)
    )
    if use_llm:
        if isinstance(data, dict) and "error" in data:
            raise DomainError(str(data["error"]))
        try:
            data, _audit = sanitize_model_mapping(data, text)
        except SourceGuardError as exc:
            raise DomainError(str(exc)) from exc
        if llm_sink is not None:
            llm_sink["source_audit"] = _audit
        pending = tuple(_audit.get("pending_fields", ()))
    else:
        # 规则解析同样做双向完整性检查：原文明确但规则没抽到的字段，
        # 不用领域默认值冒充通过，而是进入待确认。
        pending = tuple(missing_explicit_fields(data, text))
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    draft = build_requirement_draft(text, pending)
    data["draft"] = draft
    out_path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    # 写盘后立即按真实加载路径回读，确保草案状态、原文指纹和 pending
    # 没有在 YAML 序列化/反序列化中丢失。返回对象也来自这条加载路径，
    # 后续 evaluate_text / CLI 不会拿到一个未持久化的临时状态。
    loaded = load_requirement(out_path)
    if loaded.source_sha256 != draft["source_sha256"]:
        raise DomainError("需求草案原文指纹保存后不一致")
    if set(loaded.pending_fields) != set(draft["pending_fields"]):
        raise DomainError("需求草案待确认字段保存后不一致")
    return loaded


@dataclass
class AgentOutcome:
    requirement: Requirement
    decision: DecisionResult
    plan: DesignPlan | None = None
    consistency: PlanConsistency | None = None
    feedback: FeedbackReport | None = None
    plan_error: list[str] = field(default_factory=list)
    llm: dict[str, Any] | None = None

    @property
    def confirmation_fields(self) -> tuple[str, ...]:
        return self.requirement.unconfirmed

    def to_dict(self) -> dict[str, Any]:
        return {
            "requirement": self.requirement.to_dict(),
            "decision": self.decision.to_dict(),
            "plan_consistency": None if self.consistency is None else self.consistency.to_dict(),
            "feedback": None if self.feedback is None else self.feedback.to_dict(),
            "plan_error": list(self.plan_error),
            "llm": None if self.llm is None else dict(self.llm),
            "plan": None if self.plan is None else {
                "meta": self.plan.meta,
                "spec": {
                    "name": self.plan.spec.name,
                    "title": self.plan.spec.title,
                    "rows": self.plan.spec.rows,
                    "cols": self.plan.spec.cols,
                    "board": self.plan.spec.board.__dict__,
                },
            },
        }


def evaluate_text(
    text: str,
    requirement_path: str | Path,
    *,
    use_llm: bool = False,
    llm_gate: LLMGate | None = None,
    knowledge_path: str | Path | None = None,
    config_dir: str | Path | None = None,
) -> AgentOutcome:
    llm_meta: dict[str, Any] | None = {} if use_llm else None
    requirement = requirement_from_text(
        text,
        requirement_path,
        use_llm=use_llm,
        llm_gate=llm_gate,
        llm_sink=llm_meta,
    )
    knowledge = KnowledgeBase.load(knowledge_path)
    result = DecisionEngine(knowledge).evaluate(requirement)

    plan: DesignPlan | None = None
    consistency: PlanConsistency | None = None
    plan_error: list[str] = []
    if result.status == "selected":
        try:
            plan, consistency = build_plan_from_decision(result, requirement, config_dir)
        except DomainError as exc:
            plan_error = [f"DesignPlan 生成失败：{exc}"]

    feedback = build_feedback(
        requirement,
        result,
        consistency=consistency,
        run_errors=plan_error,
    )
    return AgentOutcome(
        requirement=requirement,
        decision=result,
        plan=plan,
        consistency=consistency,
        feedback=feedback,
        plan_error=plan_error,
        llm=llm_meta or None,
    )
