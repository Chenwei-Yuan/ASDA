"""V0.6.2 显式硬约束的双向完整性校验。

设计原则：
- 规则解析和 LLM 抽取都必须先经过确定性 ``preflight``；
- LLM 返回的字段必须能在用户原文中找到对应表述，找得到才保留；
- 找不到的字段直接剔除并记入 ``source_audit``，不得被当成 explicit；
- 原文明确给出的字段，模型漏掉时进入 ``pending_fields``（待确认），
  不得由领域默认值静默放宽；
- 原文明确给出的字段被模型写错时直接失败关闭；
- 数值必须结合语义角色（供电/参考电压/逻辑电平）、单位、否定和冲突判断；
- 传感器阻值、宿主能力、板框等可信默认值仍由 ``requirement_from_mapping`` /
  ``config/hosts.yaml`` 提供，本模块不产生任何默认值。

本模块只做“原文 → 字段”的判定，不替代领域校验；数值范围、宿主能力、
拓扑支持等仍由 ``domain.requirements`` 与 ``DecisionEngine`` 负责。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any

_CN_DIGITS = {
    "零": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000, "万": 10000}
# 只转换“数字 + 量词/单位”里的中文数字，避免把“统一/一致/唯一”等词改坏。
_CN_TOKEN = re.compile(
    r"(?<![\d])([零一二三四五六七八九十百千万两]+)(?=(行|列|伏|个|路|块|帧|微|毫|千|欧|"
    r"乘|×|x|X|\*|位|元|米|秒|次|颗|根|条|张|层|针|脚))"
)
_ARRAY_CROSS = re.compile(r"(\d{1,3})\s*(?:[xX×*]|乘)\s*(\d{1,3})")
_ARRAY_ROW_COL = re.compile(r"(\d{1,3})\s*行\s*(\d{1,3})\s*列")
_NUMBER = r"(\d+(?:\.\d+)?)"
_VOLTAGE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(?:V|伏)(?![\d])", re.I)
_CLAUSE_BOUNDARY = re.compile(r"[，,、;；。\n]|且|并且|而")
_BOARD_PREFIX = re.compile(
    r"(?:板框|板子|外形|尺寸|board|pcb)[^\n，,。；;]{0,18}$", re.I
)
_NEGATION_TAIL = re.compile(
    r"(?:不(?!仅|但|只)|不要|不用|不使用|不采用|不选|禁止|排除|避免|放弃|无需|"
    r"not|no|without|excluding|不支持|不能|不可)"
    r"(?:\s*(?:使用|采用|用|要|选|支持|using|use|to))*\s*$",
    re.I,
)


def _cn_to_int(token: str) -> int:
    total = 0
    section = 0
    number = 0
    for char in token:
        if char in _CN_DIGITS:
            number = _CN_DIGITS[char]
        elif char in _CN_UNITS:
            unit = _CN_UNITS[char]
            if unit == 10000:
                section = (section + number) * unit
                total += section
                section = 0
                number = 0
            elif unit == 1000 and 0 < section < 1000:
                # 口语写法“十八千/十千”按 (section+number)*1000 处理。
                section = (section + number) * unit
                number = 0
            else:
                if number == 0:
                    number = 1
                section += number * unit
                number = 0
    return total + section + number


def normalize_cn_numbers(text: str) -> str:
    """把“四行四列/五伏/二百五十微秒”规范化成阿拉伯数字，保留原意。"""

    def replace(match: re.Match[str]) -> str:
        return str(_cn_to_int(match.group(1)))

    return _CN_TOKEN.sub(replace, text)


def _clause_bounds(text: str, start: int, end: int) -> tuple[int, int]:
    left = 0
    right = len(text)
    for match in _CLAUSE_BOUNDARY.finditer(text):
        if match.end() <= start:
            left = match.end()
        elif match.start() >= end:
            right = match.start()
            break
    return left, right


def _clause_text(text: str, start: int, end: int) -> str:
    left, right = _clause_bounds(text, start, end)
    return text[left:right]


def _is_negated(text: str, start: int) -> bool:
    """判断 ``start`` 前的同一分句里是否有否定词。

    只回看当前分句，避免把上一句的“不要”错误套到下一句。
    """
    left, _ = _clause_bounds(text, start, start)
    prefix = text[left:start]
    return bool(_NEGATION_TAIL.search(prefix))


def _positive_mentions(text: str, pattern: str) -> list[int]:
    return [
        match.start()
        for match in re.finditer(pattern, text, re.I)
        if not _is_negated(text, match.start())
    ]


def _detect_boards(text: str) -> set[str]:
    boards: set[str] = set()
    lowered = text.lower()
    if _positive_mentions(lowered, r"esp32[\s-]?s3"):
        boards.add("esp32s3")
    elif _positive_mentions(lowered, r"esp32"):
        boards.add("esp32")
    if _positive_mentions(lowered, r"stm32g431"):
        boards.add("stm32g431")
    elif _positive_mentions(lowered, r"stm32"):
        boards.add("stm32")
    if _positive_mentions(lowered, r"nano"):
        boards.add("nano")
    return boards


def _array_sizes(text: str) -> set[tuple[int, int]]:
    """只提取阵列规模，排除板框/外形尺寸。

    板框通常写成 ``30×25mm`` 或 ``板框 30×25``；阵列规模不会带 mm，
    也不会紧跟在“板框/尺寸/外形”之后。这个区分避免把 4×4 阵列 +
    30×25mm 板框误判成两个阵列规模。
    """
    sizes: set[tuple[int, int]] = set()

    def add(match: re.Match[str]) -> None:
        tail = text[match.end(): match.end() + 12]
        if re.match(r"\s*(?:mm|毫米)", tail, re.I):
            return
        if re.match(r"\s*(?:板框|板子|外形|尺寸|board|pcb)", tail, re.I):
            return
        prefix = text[max(0, match.start() - 28): match.start()]
        if _BOARD_PREFIX.search(prefix):
            return
        try:
            rows, cols = int(match.group(1)), int(match.group(2))
        except (TypeError, ValueError):
            return
        if 1 <= rows <= 32 and 1 <= cols <= 32:
            sizes.add((rows, cols))

    for match in _ARRAY_CROSS.finditer(text):
        add(match)
    for match in _ARRAY_ROW_COL.finditer(text):
        add(match)
    return sizes


def _unique_numbers(values: list[float]) -> list[float]:
    out: list[float] = []
    for value in values:
        if not any(_same_number(value, previous) for previous in out):
            out.append(value)
    return out


def _unique_pairs(values: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for value in values:
        if not any(
            _same_number(value[0], previous[0]) and _same_number(value[1], previous[1])
            for previous in out
        ):
            out.append(value)
    return out


def _values(pattern: str, text: str) -> list[float]:
    values: list[float] = []
    for match in re.finditer(pattern, text, re.I):
        try:
            value = float(match.group(1))
        except (TypeError, ValueError, IndexError):
            continue
        if math.isfinite(value):
            values.append(value)
    return _unique_numbers(values)


def _resistances(pattern: str, text: str) -> list[float]:
    values: list[float] = []
    for match in re.finditer(pattern, text, re.I):
        try:
            value = float(match.group(1))
        except (TypeError, ValueError, IndexError):
            continue
        unit = (match.group(2) or "").lower()
        if unit in {"欧", "Ω", "ohm"}:
            value /= 1000.0
        if math.isfinite(value):
            values.append(value)
    return _unique_numbers(values)


def _voltage_role(text: str, start: int, end: int) -> str | None:
    """按最近的语义标记判断电压属于供电、参考还是逻辑电平。"""
    left, right = _clause_bounds(text, start, end)
    clause = text[left:right]
    rel_start, rel_end = start - left, end - left
    markers = (
        ("vref", re.compile(r"ADC\s*Vref|Vref|VREF|参考电压|参考|reference", re.I)),
        ("logic", re.compile(r"逻辑|logic|IO\s*电平|数字电平", re.I)),
        ("supply", re.compile(r"供电|电源|VCC|Vdd|系统电压|Vexc|激励|supply|power", re.I)),
    )
    best: str | None = None
    best_distance = 10_000
    for role, pattern in markers:
        for match in pattern.finditer(clause):
            if match.end() <= rel_start:
                distance = rel_start - match.end()
            elif match.start() >= rel_end:
                distance = match.start() - rel_end
            else:
                distance = 0
            if distance < best_distance:
                best_distance = distance
                best = role
    return best if best_distance <= 12 else None


def _voltage_values(text: str, role: str) -> list[float]:
    values: list[float] = []
    for match in _VOLTAGE.finditer(text):
        try:
            value = float(match.group(1))
        except (TypeError, ValueError):
            continue
        if math.isfinite(value) and _voltage_role(text, match.start(), match.end()) == role:
            values.append(value)
    return _unique_numbers(values)


def _supply_values(text: str) -> list[float]:
    explicit = _voltage_values(text, "supply")
    if explicit:
        return explicit
    # “Nano，5V，12 个 GPIO”这类省略“供电”的写法：只接受没有
    # ADC/Vref/逻辑标记的裸电压，避免把 ADC 参考 3.3V 当成供电。
    bare: list[float] = []
    for match in _VOLTAGE.finditer(text):
        role = _voltage_role(text, match.start(), match.end())
        if role is not None:
            continue
        clause = _clause_text(text, match.start(), match.end())
        if re.search(r"ADC|Vref|VREF|参考|逻辑|logic", clause, re.I):
            continue
        try:
            value = float(match.group(1))
        except (TypeError, ValueError):
            continue
        if math.isfinite(value):
            bare.append(value)
    return _unique_numbers(bare)


def _logic_values(text: str) -> list[float]:
    return _voltage_values(text, "logic")


def _adc_bits_values(text: str) -> list[float]:
    return _values(r"(?:ADC\s*)?(\d{1,2})\s*(?:bit|位)", text)


def _adc_vref_values(text: str) -> list[float]:
    return _voltage_values(text, "vref")


def _gpio_values(text: str) -> list[float]:
    patterns = (
        r"(?:可用|数字)?\s*(?:GPIO|IO|引脚|口)\s*(?:仅|只有|可用|数量)?\s*[:：=]?\s*(\d{1,3})\s*个?",
        r"(\d{1,3})\s*个?\s*(?:数字\s*)?(?:GPIO|IO|数字口|数字引脚)",
        r"数字\s*(?:IO|口|引脚)\s*(\d{1,3})\s*个?",
    )
    values: list[float] = []
    for pattern in patterns:
        values.extend(_values(pattern, text))
    return _unique_numbers(values)


def _adc_channel_values(text: str) -> list[float]:
    return _unique_numbers(
        _values(r"(\d{1,3})\s*路\s*(?:ADC|模拟输入)", text)
        + _values(
            r"(?:模拟输入|ADC\s*通道|ADC)\s*(?:仅|可用|数量)?\s*[:：=]?\s*(\d{1,3})\s*路?",
            text,
        )
    )


def _adc_pins(text: str) -> set[str]:
    return {match.group(0).upper() for match in re.finditer(r"\bA[0-7]\b", text, re.I)}


def _cost_values(text: str) -> list[float]:
    """提取预算值，并识别同一预算分句里的多个金额。

    “预算10元与60元”不是一个合法区间，必须保留两个值让上层判定冲突；
    “预算10元到60元”才是区间，取上限 60 元。
    """
    values: list[float] = []
    for marker in re.finditer(r"(?:预算|成本|价格|不超过|最多|上限)", text):
        left, right = _clause_bounds(text, marker.start(), marker.end())
        clause = text[left:right]
        amounts = [
            (float(match.group(1)), match.start(), match.end())
            for match in re.finditer(r"(\d+(?:\.\d+)?)\s*(?:元|块|块钱)", clause)
        ]
        if len(amounts) >= 2:
            between = clause[amounts[0][2]: amounts[1][1]]
            if re.search(r"(?:到|至|~|～|-|—)", between):
                values.append(max(amounts[0][0], amounts[1][0]))
            else:
                values.extend(value for value, _, _ in amounts)
        elif amounts:
            values.append(amounts[0][0])
    return _unique_numbers([value for value in values if math.isfinite(value)])


def _fps_values(text: str) -> list[float]:
    return _values(_NUMBER + r"\s*(?:FPS|fps|帧/秒|帧)", text)


def _settle_values(text: str) -> list[float]:
    return _values(
        r"(?:建立|稳定|settle)[^\d]{0,10}" + _NUMBER + r"\s*(?:us|µs|μs|微秒)",
        text,
    )


def _output_overhead_values(text: str) -> list[float]:
    return _values(
        r"(?:输出|串口|USB)[^\d]{0,12}" + _NUMBER + r"\s*(?:ms|毫秒)",
        text,
    )


def _resistance_values(kind: str, text: str) -> list[float]:
    if kind == "rest":
        pattern = r"(?:静息|未按压|rest)[^\d]{0,10}" + _NUMBER + r"\s*(k|K|千欧|kΩ|kohm|欧|Ω|ohm)"
    elif kind == "press":
        pattern = r"(?<!未)按压[^\d]{0,10}" + _NUMBER + r"\s*(k|K|千欧|kΩ|kohm|欧|Ω|ohm)"
    else:
        pattern = r"(?:参考电阻|参考|Rref|RREF)[^\d]{0,10}" + _NUMBER + r"\s*(k|K|千欧|kΩ|kohm|欧|Ω|ohm)"
    return _resistances(pattern, text)


def _board_max_values(text: str) -> list[tuple[float, float]]:
    pairs: list[tuple[float, float]] = []
    for match in re.finditer(
        r"(?:板框|外形|尺寸|board)[^\d]{0,10}" + _NUMBER
        + r"\s*(?:×|x|X|乘|\*)\s*" + _NUMBER
        + r"\s*(?:mm|毫米)?",
        text,
        re.I,
    ):
        try:
            pair = (float(match.group(1)), float(match.group(2)))
        except (TypeError, ValueError):
            continue
        if min(pair) > 0:
            pairs.append(pair)
    return _unique_pairs(pairs)


def _max_current_values(text: str) -> list[float]:
    return _values(
        r"(?:电流|供电电流|max)[^\d]{0,8}" + _NUMBER + r"\s*(?:mA|毫安)",
        text,
    )


def _has_scan_basis(text: str) -> bool:
    for match in re.finditer(r"(?:按|以)\s*扫描|扫描[^，,。；;]{0,10}验收", text, re.I):
        if not _is_negated(text, match.start()):
            return True
    return False


def _has_default_board_acceptance(text: str) -> bool:
    for match in re.finditer(
        r"(?:接受|采用|使用)[^，,。；;]{0,10}(?:默认|标准)[^，,。；;]{0,8}板框|接受默认板框",
        text,
    ):
        if not _is_negated(text, match.start()):
            return True
    return False


def _has_evidence_requirement(text: str) -> bool:
    return bool(
        re.search(r"EDA\s*验证|硬件(?:部分)?验证|设计评审|设计文档|证据等级", text, re.I)
    )


def _evidence_level(text: str) -> str | None:
    if re.search(r"(?:不要求|无需|不需要)[^，,。；;]{0,6}(?:证据|验证)", text):
        return "none"
    if re.search(r"硬件部分验证", text):
        return "hardware_partial"
    if re.search(r"设计评审", text):
        return "design_reviewed"
    if re.search(r"设计文档", text):
        return "design_docs"
    if re.search(r"EDA\s*验证", text, re.I):
        return "eda_validated"
    return None


def _has_priorities(text: str) -> bool:
    return bool(re.search(r"优先|权重|更看重", text))


def _same_number(actual: Any, expected: float) -> bool:
    if isinstance(actual, bool):
        return False
    try:
        value = float(actual)
    except (TypeError, ValueError):
        return False
    return math.isfinite(value) and abs(value - expected) <= max(1e-6, abs(expected) * 1e-6)


def _claim_number(
    claims: dict[str, Any],
    conflicts: list[str],
    path: str,
    values: list[float],
    label: str,
    unit: str = "",
) -> None:
    unique = _unique_numbers(values)
    if len(unique) > 1:
        shown = "、".join(f"{value:g}{unit}" for value in unique)
        conflicts.append(f"{label}矛盾：原文同时出现 {shown}，无法确定唯一值")
    elif len(unique) == 1:
        claims[path] = unique[0]


def explicit_text_claims(text: str) -> dict[str, Any]:
    """返回原文可确定的显式字段、冲突和规范化文本。

    ``values`` 只包含用户原文明确说出的字段；没有说出的字段不会出现在这里，
    也不会由本模块补默认值。
    """
    normalized = normalize_cn_numbers(text)
    claims: dict[str, Any] = {}
    conflicts: list[str] = []

    sizes = sorted(_array_sizes(normalized))
    if len(sizes) > 1:
        shown = "、".join(f"{rows}×{cols}" for rows, cols in sizes)
        conflicts.append(f"阵列规模矛盾：原文同时出现 {shown}，无法确定唯一目标")
    elif len(sizes) == 1:
        rows, cols = sizes[0]
        claims["array.rows"] = rows
        claims["array.cols"] = cols

    _claim_number(
        claims, conflicts, "array.pitch_mm",
        _values(r"(?:间距|pitch)[^\d]{0,8}" + _NUMBER + r"\s*(?:mm|毫米)", normalized),
        "阵列间距", "mm",
    )

    boards = sorted(_detect_boards(normalized))
    if len(boards) > 1:
        conflicts.append("宿主表述矛盾：" + "、".join(boards))
    elif len(boards) == 1:
        claims["host.board"] = boards[0]

    _claim_number(claims, conflicts, "host.supply_v", _supply_values(normalized), "宿主供电", "V")
    _claim_number(claims, conflicts, "host.logic_v", _logic_values(normalized), "逻辑电平", "V")
    _claim_number(claims, conflicts, "host.adc_bits", _adc_bits_values(normalized), "ADC 位数", "bit")
    _claim_number(claims, conflicts, "host.adc_vref", _adc_vref_values(normalized), "ADC 参考电压", "V")
    _claim_number(claims, conflicts, "host.gpio_available", _gpio_values(normalized), "数字 GPIO 数", "个")
    _claim_number(claims, conflicts, "host.adc_channels", _adc_channel_values(normalized), "ADC 通道数", "路")

    pins = sorted(_adc_pins(normalized))
    if len(pins) > 1:
        conflicts.append("ADC 引脚矛盾：原文同时出现 " + "、".join(pins))
    elif len(pins) == 1:
        claims["host.adc_pin"] = pins[0]

    _claim_number(
        claims, conflicts, "constraints.max_cost_cny", _cost_values(normalized), "预算", "元"
    )
    _claim_number(
        claims, conflicts, "constraints.min_fps", _fps_values(normalized), "最低帧率", "FPS"
    )
    _claim_number(
        claims, conflicts, "constraints.settle_us", _settle_values(normalized), "建立时间", "us"
    )
    _claim_number(
        claims, conflicts, "constraints.output_overhead_ms",
        _output_overhead_values(normalized), "输出开销", "ms",
    )
    _claim_number(
        claims, conflicts, "constraints.r_rest_kohm",
        _resistance_values("rest", normalized), "静息电阻", "kΩ",
    )
    _claim_number(
        claims, conflicts, "constraints.r_press_kohm",
        _resistance_values("press", normalized), "按压电阻", "kΩ",
    )
    _claim_number(
        claims, conflicts, "constraints.r_ref_kohm",
        _resistance_values("ref", normalized), "参考电阻", "kΩ",
    )
    _claim_number(
        claims, conflicts, "constraints.max_supply_ma",
        _max_current_values(normalized), "最大供电电流", "mA",
    )

    board_pairs = _board_max_values(normalized)
    if len(board_pairs) > 1:
        shown = "、".join(f"{w:g}×{h:g}mm" for w, h in board_pairs)
        conflicts.append(f"板框尺寸矛盾：原文同时出现 {shown}，无法确定唯一值")
    elif len(board_pairs) == 1:
        claims["constraints.board_max_mm"] = list(board_pairs[0])

    if _has_default_board_acceptance(normalized):
        claims["constraints.accept_default_board"] = True
    if _has_scan_basis(normalized):
        claims["constraints.fps_basis"] = "scan"
    evidence = _evidence_level(normalized)
    if evidence is not None:
        claims["constraints.require_evidence"] = evidence
    if re.search(
        r"机械[^，,。；;]{0,10}(?:硬约束|硬性)|(?:硬约束|硬性)[^，,。；;]{0,10}机械",
        normalized,
    ):
        claims["constraints.mechanical_hard"] = True

    return {"values": claims, "conflicts": conflicts, "normalized": normalized}


def preflight(text: str) -> list[str]:
    """返回确定性阻断原因；空列表表示可以进入字段抽取。

    这里只处理“原文本身已经矛盾/不支持”的情况，不负责字段完整性；
    显式字段缺失由 ``sanitize_model_mapping`` 记入 pending，最终由
    ``Requirement.unconfirmed`` 进入待确认状态，不静默放宽。
    """
    if not isinstance(text, str) or not text.strip():
        return ["需求原文为空，无法建立来源"]
    claimed = explicit_text_claims(text)
    normalized = claimed["normalized"]
    reasons: list[str] = list(claimed["conflicts"])

    boards = _detect_boards(normalized)
    unsupported = sorted(board for board in boards if board != "nano")
    if unsupported:
        reasons.append(
            "不支持的宿主：" + "、".join(unsupported)
            + "；当前只支持 config/hosts.yaml 中的 nano"
        )
    if len(boards) > 1:
        # 已在 explicit_text_claims 里记录一条，不重复追加。
        if not any(reason.startswith("宿主表述矛盾") for reason in reasons):
            reasons.append("宿主表述矛盾：" + "、".join(sorted(boards)))

    lowered = normalized.lower()
    unsupported_arch: list[str] = []
    tokens = (
        (r"cd4067", "CD4067"),
        (r"(?<![A-Za-z])4067", "CD4067"),
        (r"cd4052", "CD4052"),
        (r"cd4053", "CD4053"),
        (r"74hc4067", "74HC4067"),
        (r"adg706", "ADG706"),
        (r"adg707", "ADG707"),
    )
    for pattern, label in tokens:
        if label in unsupported_arch:
            continue
        for match in re.finditer(pattern, lowered):
            if not _is_negated(normalized, match.start()):
                unsupported_arch.append(label)
                break
    for match in re.finditer(r"\btia\b", lowered):
        if not _is_negated(normalized, match.start()) and "TIA/跨阻" not in unsupported_arch:
            unsupported_arch.append("TIA/跨阻")
    if "跨阻" in lowered:
        for match in re.finditer("跨阻", normalized):
            if not _is_negated(normalized, match.start()) and "TIA/跨阻" not in unsupported_arch:
                unsupported_arch.append("TIA/跨阻")
    if unsupported_arch:
        reasons.append(
            "不支持的架构：" + "、".join(unsupported_arch)
            + "；当前没有专用计算模型，不能进入正式选择"
        )
    return reasons


class SourceGuardError(ValueError):
    """来源校验失败：调用方必须按语义阻断处理，不得继续生成 DesignPlan。"""

    def __init__(self, message: str, audit: dict[str, Any] | None = None):
        super().__init__(message)
        self.audit = audit or {
            "checked": True,
            "removed_fields": [],
            "mismatched_fields": [],
            "pending_fields": [],
        }


def _audit_base(text: str) -> dict[str, Any]:
    return {
        "checked": True,
        "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "removed_fields": [],
        "mismatched_fields": [],
        "pending_fields": [],
        "grounded_fields": [],
        "explicit_fields": [],
        "conflicts": [],
        "error": None,
    }


def _remove(audit: dict[str, Any], path: str, value: Any, reason: str) -> None:
    audit["removed_fields"].append({"path": path, "value": value, "reason": reason})


def _raise_mismatch(
    audit: dict[str, Any], path: str, value: Any, expected: list[Any] | None, message: str
) -> None:
    audit["mismatched_fields"].append(
        {"path": path, "value": value, "expected": expected, "reason": message}
    )
    audit["error"] = message
    raise SourceGuardError(message, audit)


def _get_path(mapping: Any, path: str) -> Any:
    current = mapping
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return _MISSING
        current = current[part]
    return current


class _Missing:
    pass


_MISSING = _Missing()


def _pop_path(mapping: dict[str, Any], path: str) -> tuple[bool, Any]:
    parts = path.split(".")
    current: Any = mapping
    for part in parts[:-1]:
        if not isinstance(current, dict) or part not in current:
            return False, None
        current = current[part]
    if not isinstance(current, dict) or parts[-1] not in current:
        return False, None
    return True, current.pop(parts[-1])


def _check_number(
    container: dict[str, Any],
    key: str,
    path: str,
    claims: dict[str, Any],
    audit: dict[str, Any],
    label: str,
) -> None:
    if key not in container:
        return
    expected = claims.get(path, _MISSING)
    if expected is _MISSING:
        _remove(audit, path, container.pop(key), "user_text_absent")
        return
    actual = container[key]
    if not _same_number(actual, float(expected)):
        _raise_mismatch(
            audit, path, actual, [expected],
            f"{label} 与原文不一致：模型={actual!r}，原文={expected!r}",
        )
    audit["grounded_fields"].append(path)


def _check_exact(
    container: dict[str, Any],
    key: str,
    path: str,
    claims: dict[str, Any],
    audit: dict[str, Any],
    label: str,
) -> None:
    if key not in container:
        return
    expected = claims.get(path, _MISSING)
    if expected is _MISSING:
        _remove(audit, path, container.pop(key), "user_text_absent")
        return
    actual = container[key]
    if path == "host.adc_pin":
        matches = str(actual).strip().upper() == str(expected).strip().upper()
    else:
        matches = actual == expected
    if not matches:
        _raise_mismatch(
            audit, path, actual, [expected],
            f"{label} 与原文不一致：模型={actual!r}，原文={expected!r}",
        )
    audit["grounded_fields"].append(path)


def _check_bool(
    container: dict[str, Any],
    key: str,
    path: str,
    claims: dict[str, Any],
    audit: dict[str, Any],
    label: str,
) -> None:
    if key not in container:
        return
    actual = container[key]
    if not isinstance(actual, bool):
        raise SourceGuardError(f"{label} 必须是布尔值")
    expected = claims.get(path, _MISSING)
    if expected is _MISSING:
        _remove(audit, path, actual, "user_text_absent")
        container.pop(key, None)
        return
    if actual is not expected:
        _raise_mismatch(
            audit, path, actual, [expected],
            f"{label} 与原文不一致：模型={actual!r}，原文={expected!r}",
        )
    audit["grounded_fields"].append(path)


def missing_explicit_fields(data: dict[str, Any], text: str) -> list[str]:
    """返回原文明确、但 ``data`` 中缺失的字段路径（供规则与 LLM 共用）。"""
    claims = explicit_text_claims(text)["values"]
    return sorted(path for path in claims if _get_path(data, path) is _MISSING)


def sanitize_model_mapping(
    raw: dict[str, Any], text: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """剔除模型补造字段、核对原文明确值，并记录显式字段遗漏。

    返回的映射可以直接传给 ``requirement_from_mapping``；被剔除的字段不会被
    静默替换为默认值。原文明确但模型漏掉的字段写入 ``audit['pending_fields']``，
    由调用方传给 ``requirement_from_mapping(pending_fields=...)``，使决策进入
    ``needs_confirmation``，而不是使用领域默认值返回 selected。
    """
    if not isinstance(raw, dict):
        raise SourceGuardError("模型输出不是 JSON 对象")
    claimed = explicit_text_claims(text)
    audit = _audit_base(text)
    audit["explicit_fields"] = sorted(claimed["values"])
    audit["conflicts"] = list(claimed["conflicts"])
    if claimed["conflicts"]:
        audit["error"] = "；".join(claimed["conflicts"])
        raise SourceGuardError(audit["error"], audit)

    data = json.loads(json.dumps(raw, ensure_ascii=False))
    claims: dict[str, Any] = claimed["values"]
    normalized: str = claimed["normalized"]

    allowed_top = {"name", "title", "description", "array", "host", "constraints", "priorities", "error"}
    for key in list(data):
        if key not in allowed_top:
            _remove(audit, key, data.pop(key), "unknown_field")

    if "error" in data:
        # 模型主动语义阻断：不进入字段清洗，保留 error 供调用方处理。
        return data, audit

    array = data.get("array")
    text_has_size = "array.rows" in claims and "array.cols" in claims
    if not isinstance(array, dict):
        if text_has_size:
            # 原文明确给了规模、模型却整块漏掉：这是漏抽，必须报错。
            raise SourceGuardError("用户原文给了阵列规模，模型输出缺少 array 映射")
        # 原文没给规模、模型也没给：提示词本来就要求“说不出的字段直接省略”，
        # 这是合规省略。交给判定层按“缺关键信息”判 needs_confirmation，
        # 不能在这里记成来源审计失败（那会把该问用户的问题写成模型违规）。
        audit["array_omitted"] = "model_omitted_user_unspecified"
        data.pop("array", None)
    else:
        for key in list(array):
            if key not in {"rows", "cols", "pitch_mm"}:
                _remove(audit, f"array.{key}", array.pop(key), "unknown_field")
        if not text_has_size:
            # 原文没说规模，模型自己补了一份：不采信、不报错、整块剔除，
            # 由判定层返回“需用户补充阵列规模”。编造值绝不进入 Requirement。
            for key in ("rows", "cols", "pitch_mm"):
                if key in array:
                    _remove(audit, f"array.{key}", array.pop(key), "user_text_absent")
            data.pop("array", None)
            audit["array_omitted"] = "fabricated_size_removed"
        else:
            try:
                rows = int(array.get("rows"))
                cols = int(array.get("cols"))
            except (TypeError, ValueError):
                raise SourceGuardError("模型输出的阵列 rows/cols 不是整数") from None
            if rows != claims["array.rows"] or cols != claims["array.cols"]:
                _raise_mismatch(
                    audit,
                    "array.rows/cols",
                    [rows, cols],
                    [claims["array.rows"], claims["array.cols"]],
                    f"阵列规模与原文不一致：模型={rows}×{cols}，"
                    f"原文={claims['array.rows']}×{claims['array.cols']}",
                )
            audit["grounded_fields"].extend(["array.rows", "array.cols"])
            _check_number(array, "pitch_mm", "array.pitch_mm", claims, audit, "阵列间距")

    host = data.get("host")
    if host is not None and not isinstance(host, dict):
        raise SourceGuardError("模型输出的 host 必须是映射")
    if isinstance(host, dict):
        allowed_host = {
            "board", "supply_v", "logic_v", "adc_bits", "adc_vref",
            "gpio_available", "adc_channels", "adc_pin",
        }
        for key in list(host):
            if key not in allowed_host:
                _remove(audit, f"host.{key}", host.pop(key), "unknown_field")

        if "board" in host:
            expected = claims.get("host.board", _MISSING)
            actual = host["board"]
            if expected is _MISSING:
                _remove(audit, "host.board", host.pop("board"), "user_text_absent")
            elif str(actual).lower() != str(expected).lower():
                _raise_mismatch(
                    audit, "host.board", actual, [expected],
                    f"宿主与原文不一致：模型={actual!r}，原文={expected!r}",
                )
            else:
                audit["grounded_fields"].append("host.board")

        _check_number(host, "supply_v", "host.supply_v", claims, audit, "宿主供电")
        _check_number(host, "logic_v", "host.logic_v", claims, audit, "逻辑电平")
        _check_number(host, "adc_bits", "host.adc_bits", claims, audit, "ADC 位数")
        _check_number(host, "adc_vref", "host.adc_vref", claims, audit, "ADC 参考电压")
        _check_number(host, "gpio_available", "host.gpio_available", claims, audit, "数字 GPIO 数")
        _check_number(host, "adc_channels", "host.adc_channels", claims, audit, "ADC 通道数")
        _check_exact(host, "adc_pin", "host.adc_pin", claims, audit, "ADC 引脚")

    constraints = data.get("constraints")
    if constraints is None:
        # 整个 constraints 缺失是合法的“模型没给”；显式约束会在最后统一
        # 进入 pending_fields，不会被领域默认值掩盖。
        constraints = {}
        data["constraints"] = constraints
    if not isinstance(constraints, dict):
        raise SourceGuardError("模型输出的 constraints 必须是映射")

    allowed_constraints = {
        "max_cost_cny", "min_fps", "settle_us", "output_overhead_ms",
        "r_rest_kohm", "r_press_kohm", "r_ref_kohm", "max_supply_ma",
        "board_max_mm", "accept_default_board", "fps_basis",
        "require_evidence", "mechanical_hard",
    }
    for key in list(constraints):
        if key not in allowed_constraints:
            _remove(audit, f"constraints.{key}", constraints.pop(key), "unknown_field")

    for key, path, label in (
        ("max_cost_cny", "constraints.max_cost_cny", "预算"),
        ("min_fps", "constraints.min_fps", "最低帧率"),
        ("settle_us", "constraints.settle_us", "建立时间"),
        ("output_overhead_ms", "constraints.output_overhead_ms", "输出开销"),
        ("r_rest_kohm", "constraints.r_rest_kohm", "静息电阻"),
        ("r_press_kohm", "constraints.r_press_kohm", "按压电阻"),
        ("r_ref_kohm", "constraints.r_ref_kohm", "参考电阻"),
        ("max_supply_ma", "constraints.max_supply_ma", "最大供电电流"),
    ):
        _check_number(constraints, key, path, claims, audit, label)

    if "board_max_mm" in constraints:
        actual = constraints["board_max_mm"]
        expected = claims.get("constraints.board_max_mm", _MISSING)
        if expected is _MISSING:
            _remove(audit, "constraints.board_max_mm", constraints.pop("board_max_mm"), "user_text_absent")
        else:
            try:
                actual_pair = (float(actual[0]), float(actual[1]))
            except (TypeError, ValueError, IndexError):
                actual_pair = None
            expected_pair = (float(expected[0]), float(expected[1]))
            if actual_pair is None or not (
                _same_number(actual_pair[0], expected_pair[0])
                and _same_number(actual_pair[1], expected_pair[1])
            ):
                _raise_mismatch(
                    audit, "constraints.board_max_mm", actual, [list(expected_pair)],
                    f"板框与原文不一致：模型={actual!r}，原文={list(expected_pair)!r}",
                )
            audit["grounded_fields"].append("constraints.board_max_mm")

    _check_bool(
        constraints, "accept_default_board", "constraints.accept_default_board",
        claims, audit, "接受默认板框",
    )
    _check_bool(
        constraints, "mechanical_hard", "constraints.mechanical_hard",
        claims, audit, "机械硬约束",
    )

    if "fps_basis" in constraints:
        expected = claims.get("constraints.fps_basis", _MISSING)
        actual = constraints["fps_basis"]
        if expected is _MISSING:
            _remove(audit, "constraints.fps_basis", constraints.pop("fps_basis"), "user_text_absent")
        elif str(actual).strip().lower() != str(expected).lower():
            _raise_mismatch(
                audit, "constraints.fps_basis", actual, [expected],
                f"验收口径与原文不一致：模型={actual!r}，原文={expected!r}",
            )
        else:
            audit["grounded_fields"].append("constraints.fps_basis")

    if "require_evidence" in constraints:
        expected = claims.get("constraints.require_evidence", _MISSING)
        actual = constraints["require_evidence"]
        if expected is _MISSING:
            _remove(
                audit, "constraints.require_evidence",
                constraints.pop("require_evidence"), "user_text_absent",
            )
        elif str(actual) != str(expected):
            _raise_mismatch(
                audit, "constraints.require_evidence", actual, [expected],
                f"证据要求与原文不一致：模型={actual!r}，原文={expected!r}",
            )
        else:
            audit["grounded_fields"].append("constraints.require_evidence")

    priorities = data.get("priorities")
    if priorities is not None:
        if not isinstance(priorities, dict):
            raise SourceGuardError("模型输出的 priorities 必须是映射")
        if not _has_priorities(normalized):
            _remove(audit, "priorities", data.pop("priorities"), "user_text_absent")
        else:
            for key in list(priorities):
                if key not in {"cost", "performance", "gpio", "simplicity", "evidence"}:
                    _remove(audit, f"priorities.{key}", priorities.pop(key), "unknown_field")

    # 双向完整性：原文明确、模型没有给出的字段进入待确认，不补默认值。
    # 已知不对称：`fps_basis` / `require_evidence` / `mechanical_hard` 只由规则从原文派生，
    # 不在 SYSTEM_PROMPT_REQUIREMENT 的 schema 里，模型永远“缺”这三个字段，
    # 会把带“按扫描 FPS 验收”的需求稳定推成待确认。这是提示词与守卫不对称造成的
    # 伪待确认，已在 V0.7.0 验收报告记录；改它需要动提示词并重跑付费实验，本轮不改。
    pending: list[str] = []
    for path in claims:
        if _get_path(data, path) is _MISSING:
            pending.append(path)
    audit["pending_fields"] = sorted(set(pending))
    audit["grounded_fields"] = sorted(set(audit["grounded_fields"]))
    return data, audit
