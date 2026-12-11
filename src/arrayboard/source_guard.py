"""V0.6.1 需求来源校验：只允许用户原文可支撑的字段进入领域决策。

设计原则：
- 规则解析和 LLM 抽取都必须先经过确定性 ``preflight``；
- LLM 返回的字段必须能在用户原文中找到对应表述，找得到才保留；
- 找不到的字段直接剔除并记入 ``source_audit``，不得被当成 explicit；
- 原文明确给出的关键口径若被模型写错/漏掉，直接失败关闭，不做静默补全；
- 传感器阻值、宿主能力、板框等可信默认值仍由 ``requirement_from_mapping`` /
  ``config/hosts.yaml`` 提供，本模块不产生任何默认值。

本模块只做“原文 → 字段”的来源判定，不替代领域校验；数值范围、宿主能力、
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


def _detect_boards(text: str) -> set[str]:
    boards: set[str] = set()
    lowered = text.lower()
    if re.search(r"esp32[\s-]?s3", lowered):
        boards.add("esp32s3")
    elif re.search(r"esp32", lowered):
        boards.add("esp32")
    if re.search(r"stm32g431", lowered):
        boards.add("stm32g431")
    elif re.search(r"stm32", lowered):
        boards.add("stm32")
    if re.search(r"nano", lowered):
        boards.add("nano")
    return boards


def _array_sizes(text: str) -> set[tuple[int, int]]:
    sizes = {
        (r, c)
        for m in _ARRAY_CROSS.finditer(text)
        for r, c in [(int(m.group(1)), int(m.group(2)))]
        if 1 <= r <= 32 and 1 <= c <= 32
    }
    sizes |= {
        (r, c)
        for m in _ARRAY_ROW_COL.finditer(text)
        for r, c in [(int(m.group(1)), int(m.group(2)))]
        if 1 <= r <= 32 and 1 <= c <= 32
    }
    return sizes


def preflight(text: str) -> list[str]:
    """返回确定性阻断原因；空列表表示可以进入字段抽取。

    这里只处理“原文本身已经矛盾/不支持”的情况，不负责字段完整性；
    缺失字段由 ``requirement_from_mapping`` 的 ``unconfirmed`` 机制失败关闭。
    """
    if not isinstance(text, str) or not text.strip():
        return ["需求原文为空，无法建立来源"]
    normalized = normalize_cn_numbers(text)
    reasons: list[str] = []

    sizes = _array_sizes(normalized)
    if len(sizes) > 1:
        shown = "、".join(f"{r}×{c}" for r, c in sorted(sizes))
        reasons.append(f"阵列规模矛盾：原文同时出现 {shown}，无法确定唯一目标")

    boards = _detect_boards(normalized)
    unsupported = sorted(board for board in boards if board != "nano")
    if unsupported:
        reasons.append(
            "不支持的宿主：" + "、".join(unsupported)
            + "；当前只支持 config/hosts.yaml 中的 nano"
        )
    if len(boards) > 1:
        reasons.append("宿主表述矛盾：" + "、".join(sorted(boards)))

    lowered = normalized.lower()
    unsupported_arch = []
    for token, label in (
        ("cd4067", "CD4067"),
        ("4067", "CD4067"),
        ("cd4052", "CD4052"),
        ("cd4053", "CD4053"),
        ("74hc4067", "74HC4067"),
        ("adg706", "ADG706"),
        ("adg707", "ADG707"),
        ("跨阻", "TIA/跨阻"),
    ):
        if token in lowered and label not in unsupported_arch:
            unsupported_arch.append(label)
    if re.search(r"\btia\b", lowered):
        unsupported_arch.append("TIA/跨阻")
    if unsupported_arch:
        reasons.append(
            "不支持的架构：" + "、".join(unsupported_arch)
            + "；当前没有专用计算模型，不能进入正式选择"
        )
    return reasons


def _values(pattern: str, text: str) -> list[float]:
    values: list[float] = []
    for match in re.finditer(pattern, text):
        try:
            value = float(match.group(1))
        except (TypeError, ValueError):
            continue
        if math.isfinite(value):
            values.append(value)
    return values


def _resistances(pattern: str, text: str) -> list[float]:
    values: list[float] = []
    for match in re.finditer(pattern, text):
        try:
            value = float(match.group(1))
        except (TypeError, ValueError):
            continue
        unit = (match.group(2) or "").lower()
        if unit in {"欧", "Ω", "ohm"}:
            value /= 1000.0
        if math.isfinite(value):
            values.append(value)
    return values


def _supply_values(text: str) -> list[float]:
    return _values(
        r"(?:供电|电源|VCC|Vdd|系统电压)[^\d]{0,8}" + _NUMBER + r"\s*(?:V|伏)",
        text,
    ) + _values(
        _NUMBER + r"\s*(?:V|伏)\s*(?:供电|电源)",
        text,
    ) + _values(
        # “Nano，5V，12 个 GPIO”这类省略“供电”的写法也属于用户显式电压。
        r"(?<![\d.])" + _NUMBER + r"\s*(?:V|伏)(?![\d])",
        text,
    )


def _logic_values(text: str) -> list[float]:
    return _values(
        r"(?:逻辑|logic)[^\d]{0,8}" + _NUMBER + r"\s*(?:V|伏)",
        text,
    )


def _adc_bits_values(text: str) -> list[float]:
    return _values(r"(?:ADC\s*)?" + _NUMBER + r"\s*(?:bit|位)", text)


def _adc_vref_values(text: str) -> list[float]:
    return _values(
        r"(?:ADC\s*)?(?:参考电压|Vref|VREF)[^\d]{0,8}" + _NUMBER + r"\s*(?:V|伏)",
        text,
    )


def _gpio_values(text: str) -> list[float]:
    return _values(
        _NUMBER + r"\s*个?\s*数字\s*(?:GPIO|IO|口|引脚)",
        text,
    ) + _values(
        r"数字\s*(?:IO|口|引脚)\s*" + _NUMBER + r"\s*个?",
        text,
    )


def _adc_channel_values(text: str) -> list[float]:
    return _values(_NUMBER + r"\s*路\s*ADC", text) + _values(
        r"(?:模拟输入|ADC\s*通道)[^\d]{0,6}" + _NUMBER + r"\s*路?",
        text,
    )


def _adc_pins(text: str) -> set[str]:
    return {match.group(0).upper() for match in re.finditer(r"\bA[0-7]\b", text, re.I)}


def _cost_values(text: str) -> list[float]:
    return _values(
        r"(?:预算|成本|价格|不超过|最多|上限)[^\d]{0,10}" + _NUMBER + r"\s*(?:元|块|块钱)",
        text,
    )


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
        pattern = r"(?:按压)[^\d]{0,10}" + _NUMBER + r"\s*(k|K|千欧|kΩ|kohm|欧|Ω|ohm)"
    else:
        pattern = r"(?:参考电阻|参考|Rref|RREF)[^\d]{0,10}" + _NUMBER + r"\s*(k|K|千欧|kΩ|kohm|欧|Ω|ohm)"
    return _resistances(pattern, text)


def _board_max_values(text: str) -> list[tuple[float, float]]:
    pairs: list[tuple[float, float]] = []
    for match in re.finditer(
        r"(?:板框|外形|尺寸|board)[^\d]{0,10}" + _NUMBER
        + r"\s*(?:×|x|X|乘|\*)\s*" + _NUMBER
        + r"\s*(?:mm|毫米)",
        text,
    ):
        try:
            pairs.append((float(match.group(1)), float(match.group(2))))
        except (TypeError, ValueError):
            continue
    return pairs


def _max_current_values(text: str) -> list[float]:
    return _values(
        r"(?:电流|供电电流|max)[^\d]{0,8}" + _NUMBER + r"\s*(?:mA|毫安)",
        text,
    )


def _has_scan_basis(text: str) -> bool:
    return bool(
        re.search(r"(?:按|以)\s*扫描", text)
        or ("扫描" in text and "验收" in text)
    )


def _has_default_board_acceptance(text: str) -> bool:
    return bool(
        re.search(r"(?:接受|采用|使用).{0,8}(?:默认|标准).{0,6}板框", text)
        or "接受默认板框" in text
    )


def _has_evidence_requirement(text: str) -> bool:
    return bool(re.search(r"EDA\s*验证|证据|验收", text, re.I))


def _has_priorities(text: str) -> bool:
    return bool(re.search(r"优先|权重|更看重", text))


def _same_number(actual: Any, expected: float) -> bool:
    try:
        value = float(actual)
    except (TypeError, ValueError):
        return False
    return math.isfinite(value) and abs(value - expected) <= max(1e-6, abs(expected) * 1e-6)


def _first_match(actual: Any, candidates: list[float]) -> bool:
    return any(_same_number(actual, candidate) for candidate in candidates)


class SourceGuardError(ValueError):
    """来源校验失败：调用方必须按语义阻断处理，不得继续生成 DesignPlan。"""

    def __init__(self, message: str, audit: dict[str, Any] | None = None):
        super().__init__(message)
        self.audit = audit or {"checked": True, "removed_fields": [], "mismatched_fields": []}


def _audit_base(text: str) -> dict[str, Any]:
    return {
        "checked": True,
        "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "removed_fields": [],
        "mismatched_fields": [],
        "grounded_fields": [],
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


def _require_grounded(
    audit: dict[str, Any],
    path: str,
    actual: Any,
    candidates: list[float] | list[tuple[float, float]],
    *,
    label: str,
    numeric: bool = True,
) -> bool:
    """有原文值则核对；原文没有该字段则剔除，不补造。"""
    if not candidates:
        _remove(audit, path, actual, "user_text_absent")
        return False
    if numeric:
        if _first_match(actual, candidates):  # type: ignore[arg-type]
            audit["grounded_fields"].append(path)
            return True
        _raise_mismatch(
            audit,
            path,
            actual,
            list(candidates),
            f"{label} 与原文不一致：模型={actual!r}，原文={list(candidates)!r}",
        )
    return False


def sanitize_model_mapping(
    raw: dict[str, Any], text: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """剔除模型补造字段，并核对原文明确值；返回清洗后映射和审计记录。

    返回的映射可以直接传给 ``requirement_from_mapping``；被剔除的字段不会被
    静默替换为默认值，默认值仍由领域模块按自身来源标记补足。
    """
    if not isinstance(raw, dict):
        raise SourceGuardError("模型输出不是 JSON 对象")
    data = json.loads(json.dumps(raw, ensure_ascii=False))
    normalized = normalize_cn_numbers(text)
    audit = _audit_base(text)

    allowed_top = {"name", "title", "description", "array", "host", "constraints", "priorities", "error"}
    for key in list(data):
        if key not in allowed_top:
            _remove(audit, key, data.pop(key), "unknown_field")

    if "error" in data:
        # 模型主动语义阻断：不进入字段清洗，保留 error 供 _decision_and_plan 处理。
        return data, audit

    sizes = _array_sizes(normalized)
    array = data.get("array")
    if not isinstance(array, dict):
        raise SourceGuardError("模型输出缺少 array 映射")
    for key in list(array):
        if key not in {"rows", "cols", "pitch_mm"}:
            _remove(audit, f"array.{key}", array.pop(key), "unknown_field")
    try:
        rows = int(array.get("rows"))
        cols = int(array.get("cols"))
    except (TypeError, ValueError):
        raise SourceGuardError("模型输出的阵列 rows/cols 不是整数") from None
    if not sizes:
        raise SourceGuardError("用户原文没有唯一阵列规模，模型不得自行补造")
    if (rows, cols) not in sizes:
        _raise_mismatch(
            audit,
            "array.rows/cols",
            [rows, cols],
            sorted(sizes),
            f"阵列规模与原文不一致：模型={rows}×{cols}，原文={sorted(sizes)}",
        )
    audit["grounded_fields"].extend(["array.rows", "array.cols"])

    if "pitch_mm" in array:
        pitch_values = _values(
            r"(?:间距|pitch)[^\d]{0,8}" + _NUMBER + r"\s*(?:mm|毫米)",
            normalized,
        )
        if not _require_grounded(
            audit, "array.pitch_mm", array["pitch_mm"], pitch_values, label="阵列间距"
        ):
            array.pop("pitch_mm", None)

    host = data.get("host")
    if host is not None and not isinstance(host, dict):
        raise SourceGuardError("模型输出的 host 必须是映射")
    if isinstance(host, dict):
        for key in list(host):
            if key not in {
                "board", "supply_v", "logic_v", "adc_bits", "adc_vref",
                "gpio_available", "adc_channels", "adc_pin",
            }:
                _remove(audit, f"host.{key}", host.pop(key), "unknown_field")

        if "board" in host:
            boards = _detect_boards(normalized)
            if not boards:
                _remove(audit, "host.board", host.pop("board"), "user_text_absent")
            elif str(host["board"]).lower() not in boards:
                _raise_mismatch(
                    audit,
                    "host.board",
                    host["board"],
                    sorted(boards),
                    f"宿主与原文不一致：模型={host['board']!r}，原文={sorted(boards)}",
                )
            else:
                audit["grounded_fields"].append("host.board")

        for key, candidates, label in (
            ("supply_v", _supply_values(normalized), "宿主供电"),
            ("logic_v", _logic_values(normalized), "逻辑电平"),
            ("adc_bits", _adc_bits_values(normalized), "ADC 位数"),
            ("adc_vref", _adc_vref_values(normalized), "ADC 参考电压"),
            ("gpio_available", _gpio_values(normalized), "数字 GPIO 数"),
            ("adc_channels", _adc_channel_values(normalized), "ADC 通道数"),
        ):
            if key not in host:
                continue
            if not _require_grounded(audit, f"host.{key}", host[key], candidates, label=label):
                host.pop(key, None)

        if "adc_pin" in host:
            pins = _adc_pins(normalized)
            if not pins:
                _remove(audit, "host.adc_pin", host.pop("adc_pin"), "user_text_absent")
            elif str(host["adc_pin"]).upper() not in pins:
                _raise_mismatch(
                    audit,
                    "host.adc_pin",
                    host["adc_pin"],
                    sorted(pins),
                    f"ADC 引脚与原文不一致：模型={host['adc_pin']!r}，原文={sorted(pins)}",
                )
            else:
                audit["grounded_fields"].append("host.adc_pin")

    constraints = data.get("constraints")
    if constraints is not None and not isinstance(constraints, dict):
        raise SourceGuardError("模型输出的 constraints 必须是映射")
    if isinstance(constraints, dict):
        allowed_constraints = {
            "max_cost_cny", "min_fps", "settle_us", "output_overhead_ms",
            "r_rest_kohm", "r_press_kohm", "r_ref_kohm", "max_supply_ma",
            "board_max_mm", "accept_default_board", "fps_basis",
            "require_evidence", "mechanical_hard",
        }
        for key in list(constraints):
            if key not in allowed_constraints:
                _remove(audit, f"constraints.{key}", constraints.pop(key), "unknown_field")

        numeric_specs = (
            ("max_cost_cny", _cost_values(normalized), "预算"),
            ("min_fps", _fps_values(normalized), "最低帧率"),
            ("settle_us", _settle_values(normalized), "建立时间"),
            ("output_overhead_ms", _output_overhead_values(normalized), "输出开销"),
            ("r_rest_kohm", _resistance_values("rest", normalized), "静息电阻"),
            ("r_press_kohm", _resistance_values("press", normalized), "按压电阻"),
            ("r_ref_kohm", _resistance_values("ref", normalized), "参考电阻"),
            ("max_supply_ma", _max_current_values(normalized), "最大供电电流"),
        )
        for key, candidates, label in numeric_specs:
            if key not in constraints:
                continue
            if not _require_grounded(
                audit, f"constraints.{key}", constraints[key], candidates, label=label
            ):
                constraints.pop(key, None)

        if "board_max_mm" in constraints:
            actual = constraints["board_max_mm"]
            candidates = _board_max_values(normalized)
            if not candidates:
                _remove(audit, "constraints.board_max_mm", constraints.pop("board_max_mm"), "user_text_absent")
            else:
                try:
                    actual_pair = (float(actual[0]), float(actual[1]))
                except (TypeError, ValueError, IndexError):
                    actual_pair = None
                if actual_pair is None or not any(
                    _same_number(actual_pair[0], expected[0])
                    and _same_number(actual_pair[1], expected[1])
                    for expected in candidates
                ):
                    _raise_mismatch(
                        audit,
                        "constraints.board_max_mm",
                        actual,
                        [list(item) for item in candidates],
                        f"板框与原文不一致：模型={actual!r}，原文={list(candidates)!r}",
                    )
                else:
                    audit["grounded_fields"].append("constraints.board_max_mm")

        if "accept_default_board" in constraints:
            value = constraints["accept_default_board"]
            if value is True and not _has_default_board_acceptance(normalized):
                _remove(
                    audit, "constraints.accept_default_board", constraints.pop("accept_default_board"),
                    "user_text_absent",
                )
            elif value is False:
                # False 是保守值，但仍不是用户原文；移除后由领域模块决定默认。
                _remove(
                    audit, "constraints.accept_default_board", constraints.pop("accept_default_board"),
                    "user_text_absent",
                )
            elif not isinstance(value, bool):
                raise SourceGuardError("constraints.accept_default_board 必须是布尔值")
            else:
                audit["grounded_fields"].append("constraints.accept_default_board")

        if "require_evidence" in constraints:
            value = constraints["require_evidence"]
            if not isinstance(value, bool):
                raise SourceGuardError("constraints.require_evidence 必须是布尔值")
            if value and not _has_evidence_requirement(normalized):
                _remove(
                    audit, "constraints.require_evidence", constraints.pop("require_evidence"),
                    "user_text_absent",
                )
            elif not value:
                _remove(
                    audit, "constraints.require_evidence", constraints.pop("require_evidence"),
                    "user_text_absent",
                )
            else:
                audit["grounded_fields"].append("constraints.require_evidence")

        if "mechanical_hard" in constraints:
            value = constraints["mechanical_hard"]
            if not isinstance(value, bool):
                raise SourceGuardError("constraints.mechanical_hard 必须是布尔值")
            if not re.search(r"机械|硬约束", normalized):
                _remove(
                    audit, "constraints.mechanical_hard", constraints.pop("mechanical_hard"),
                    "user_text_absent",
                )
            else:
                audit["grounded_fields"].append("constraints.mechanical_hard")

        # 验收基准是“关键口径”：原文明确按扫描验收时，模型漏掉或写成 output
        # 必须失败关闭，不能让领域默认值把错误掩盖成 selected。
        if _has_scan_basis(normalized):
            if constraints.get("fps_basis") != "scan":
                _raise_mismatch(
                    audit,
                    "constraints.fps_basis",
                    constraints.get("fps_basis"),
                    ["scan"],
                    "模型遗漏/改写显式验收口径 constraints.fps_basis=scan",
                )
            audit["grounded_fields"].append("constraints.fps_basis")
        elif "fps_basis" in constraints:
            _remove(audit, "constraints.fps_basis", constraints.pop("fps_basis"), "user_text_absent")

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

    return data, audit
