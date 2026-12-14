"""与模型无关的阵列规模冲突检测。

动机：C07 那条需求“做一块 4×4 触觉阵列，但按 5×5 交付”在真实模型上出现过
错误放行——模型只抄了前一个数，后面的 5×5 被丢掉，随后决策引擎按 4×4 正常
出图。这类冲突不该由模型单独判断，必须在文本层拦一次，且拦截结果不依赖
任何模型输出。

检测范围刻意收窄，避免把板框尺寸当成阵列规模：

- 只认两位以内的“N×M”和“N 行 M 列”；
- 两个维度都必须在 2..32 之间（板框 45×30、65×45 这类至少有一维超界，被排除）；
- 同一段文本里出现两个不同规模才判冲突，单个规模一律放行。
"""

from __future__ import annotations

import re

MIN_SIDE = 2
MAX_SIDE = 32

_CN_DIGITS = {
    "零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}

_ASCII_PAIR = re.compile(r"(?<![\d.])(\d{1,2})\s*[×xX*]\s*(\d{1,2})(?![\d.])")
_ASCII_ROWS = re.compile(r"(\d{1,2})\s*行\s*(\d{1,2})\s*列")
_CN_ROWS = re.compile(r"([一二两三四五六七八九十]{1,3})\s*行\s*([一二两三四五六七八九十]{1,3})\s*列")


def _cn_to_int(token: str) -> int | None:
    """把“四”“十二”“二十”这类中文数字转成整数。"""
    if not token:
        return None
    if token == "十":
        return 10
    if "十" in token:
        head, _, tail = token.partition("十")
        tens = _CN_DIGITS.get(head, 0) if head else 1
        ones = _CN_DIGITS.get(tail, 0) if tail else 0
        return tens * 10 + ones
    if len(token) == 1:
        return _CN_DIGITS.get(token)
    return None


def _plausible(rows: int, cols: int) -> bool:
    return MIN_SIDE <= rows <= MAX_SIDE and MIN_SIDE <= cols <= MAX_SIDE


_BOARD_WORDS = ("板框", "外形", "外廓", "尺寸", "板子", "PCB", "板材")
_UNIT_TAIL = re.compile(r"^\s*(mm|毫米|millimeter)", re.IGNORECASE)


def _is_board_outline(text: str, start: int, end: int) -> bool:
    """紧接 mm 或紧跟“板框/外形/尺寸”的量，是板框而不是阵列规模。

    实测反例：``间距20mm，板框30×20mm`` 的两个维度都在 2..32，只靠范围挡不住，
    必须看上下文。阵列规模的写法通常是“4×4 触觉阵列”，后面不会直接跟 mm。
    """
    if _UNIT_TAIL.match(text[end:]):
        return True
    head = text[max(0, start - 6):start]
    return any(word in head for word in _BOARD_WORDS)


def find_array_sizes(text: str) -> list[tuple[int, int]]:
    """按出现顺序返回文本中被判定为阵列规模的 (rows, cols)。"""
    found: list[tuple[int, int]] = []
    for match in _ASCII_PAIR.finditer(text):
        if _is_board_outline(text, match.start(), match.end()):
            continue
        rows, cols = int(match.group(1)), int(match.group(2))
        if _plausible(rows, cols):
            found.append((rows, cols))
    for match in _ASCII_ROWS.finditer(text):
        if _is_board_outline(text, match.start(), match.end()):
            continue
        rows, cols = int(match.group(1)), int(match.group(2))
        if _plausible(rows, cols):
            found.append((rows, cols))
    for match in _CN_ROWS.finditer(text):
        if _is_board_outline(text, match.start(), match.end()):
            continue
        rows, cols = _cn_to_int(match.group(1)), _cn_to_int(match.group(2))
        if rows is not None and cols is not None and _plausible(rows, cols):
            found.append((rows, cols))
    return found


def array_size_conflict(text: str) -> str | None:
    """文本里同时出现两个不同阵列规模时返回阻断理由，否则返回 None。"""
    sizes = sorted(set(find_array_sizes(text)))
    if len(sizes) < 2:
        return None
    rendered = " 与 ".join(f"{rows}×{cols}" for rows, cols in sizes)
    return (
        f"需求文本中同时出现 {rendered}，无法确定目标阵列规模；"
        "该冲突由文本规则判定，与模型输出无关，需用户明确唯一规模后重试。"
    )
