"""阵列需求模型：只解析事实和约束，不生成数值。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .knowledge import ALLOWED_KNOWLEDGE_CATEGORIES, DomainError


PRIORITY_KEYS = ("cost", "performance", "gpio", "simplicity", "evidence")
DEFAULT_PRIORITIES = {
    "cost": 0.35,
    "performance": 0.25,
    "gpio": 0.15,
    "simplicity": 0.15,
    "evidence": 0.10,
}


@dataclass(frozen=True)
class Requirement:
    name: str
    title: str
    rows: int
    cols: int
    pitch_mm: float
    host_board: str
    supply_v: float
    logic_v: float
    adc_bits: int
    adc_vref: float
    gpio_available: int
    adc_channels: int
    max_cost_cny: float | None
    min_fps: float | None
    settle_us: float | None
    r_rest_kohm: float
    r_press_kohm: float
    r_ref_kohm: float
    max_supply_ma: float
    require_evidence: str
    board_max_mm: tuple[float, float] | None = None
    mechanical_hard: bool = False
    priorities: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_PRIORITIES))

    @property
    def crosspoints(self) -> int:
        return self.rows * self.cols

    @property
    def electrode_count(self) -> int:
        return self.rows + self.cols

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _as_number(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DomainError(f"{field_name} 必须是数字，当前为 {value!r}")
    return float(value)


def _as_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise DomainError(f"{field_name} 必须是整数，当前为 {value!r}")
    return value


def load_requirement(path: str | Path) -> Requirement:
    path = Path(path)
    if not path.is_file():
        raise DomainError(f"需求文件不存在：{path}")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise DomainError(f"需求 YAML 解析失败：{exc}") from exc
    if not isinstance(raw, dict):
        raise DomainError("需求文件顶层必须是映射")

    array = raw.get("array")
    host = raw.get("host")
    constraints = raw.get("constraints") or {}
    if not isinstance(array, dict):
        raise DomainError("缺少 array 映射")
    if not isinstance(host, dict):
        raise DomainError("缺少 host 映射")
    if not isinstance(constraints, dict):
        raise DomainError("constraints 必须是映射")

    rows = _as_int(array.get("rows"), "array.rows")
    cols = _as_int(array.get("cols"), "array.cols")
    if not (2 <= rows <= 16 and 2 <= cols <= 16):
        raise DomainError("array.rows/cols 必须在 2–16 之间")
    pitch = _as_number(array.get("pitch_mm", 20), "array.pitch_mm")
    if not (5 <= pitch <= 100):
        raise DomainError("array.pitch_mm 必须在 5–100 之间")

    supply = _as_number(host.get("supply_v", 5), "host.supply_v")
    logic = _as_number(host.get("logic_v", supply), "host.logic_v")
    adc_vref = _as_number(host.get("adc_vref", supply), "host.adc_vref")
    adc_bits = _as_int(host.get("adc_bits", 10), "host.adc_bits")
    if adc_bits not in (10, 12, 16):
        raise DomainError("host.adc_bits 只支持 10/12/16")
    gpio_available = _as_int(host.get("gpio_available", 14), "host.gpio_available")
    adc_channels = _as_int(host.get("adc_channels", 8), "host.adc_channels")
    if gpio_available < 1 or adc_channels < 1:
        raise DomainError("host.gpio_available/adc_channels 必须为正整数")

    max_cost_raw = constraints.get("max_cost_cny")
    max_cost = None if max_cost_raw is None else _as_number(max_cost_raw, "constraints.max_cost_cny")
    min_fps_raw = constraints.get("min_fps")
    min_fps = None if min_fps_raw is None else _as_number(min_fps_raw, "constraints.min_fps")
    settle_raw = constraints.get("settle_us")
    settle_us = None if settle_raw is None else _as_number(settle_raw, "constraints.settle_us")

    r_rest = _as_number(constraints.get("r_rest_kohm", 18), "constraints.r_rest_kohm")
    r_press = _as_number(constraints.get("r_press_kohm", 2), "constraints.r_press_kohm")
    r_ref = _as_number(constraints.get("r_ref_kohm", 10), "constraints.r_ref_kohm")
    if min(r_rest, r_press, r_ref) <= 0:
        raise DomainError("r_rest_kohm/r_press_kohm/r_ref_kohm 必须为正数")
    if r_press > r_rest:
        raise DomainError("r_press_kohm 应小于或等于 r_rest_kohm（按压使电阻下降）")
    max_supply_ma = _as_number(constraints.get("max_supply_ma", 100), "constraints.max_supply_ma")
    if max_supply_ma <= 0:
        raise DomainError("constraints.max_supply_ma 必须为正数")

    require_evidence = str(constraints.get("require_evidence", "eda_validated"))
    if require_evidence not in {"none", "design_docs", "design_reviewed", "hardware_partial", "eda_validated"}:
        raise DomainError(f"constraints.require_evidence 不合法：{require_evidence!r}")

    board_raw = constraints.get("board_max_mm")
    board_max: tuple[float, float] | None
    if board_raw is None:
        board_max = None
    elif isinstance(board_raw, (list, tuple)) and len(board_raw) == 2:
        board_max = (
            _as_number(board_raw[0], "constraints.board_max_mm[0]"),
            _as_number(board_raw[1], "constraints.board_max_mm[1]"),
        )
        if min(board_max) <= 0:
            raise DomainError("constraints.board_max_mm 必须为正数")
    else:
        raise DomainError("constraints.board_max_mm 必须是 [宽, 高] 两项")
    mechanical_hard = constraints.get("mechanical_hard", False)
    if not isinstance(mechanical_hard, bool):
        raise DomainError("constraints.mechanical_hard 必须是布尔值")

    raw_priorities = raw.get("priorities") or {}
    if not isinstance(raw_priorities, dict):
        raise DomainError("priorities 必须是映射")
    priorities = dict(DEFAULT_PRIORITIES)
    for key, value in raw_priorities.items():
        if key not in PRIORITY_KEYS:
            raise DomainError(f"priorities 含未知键：{key!r}")
        priorities[key] = _as_number(value, f"priorities.{key}")
        if priorities[key] < 0:
            raise DomainError(f"priorities.{key} 不能为负数")
    total = sum(priorities.values())
    if total <= 0:
        raise DomainError("priorities 权重和必须大于 0")
    priorities = {key: value / total for key, value in priorities.items()}

    return Requirement(
        name=str(raw.get("name", "")).strip(),
        title=str(raw.get("title", "")).strip(),
        rows=rows,
        cols=cols,
        pitch_mm=pitch,
        host_board=str(host.get("board", "unknown")).strip(),
        supply_v=supply,
        logic_v=logic,
        adc_bits=adc_bits,
        adc_vref=adc_vref,
        gpio_available=gpio_available,
        adc_channels=adc_channels,
        max_cost_cny=max_cost,
        min_fps=min_fps,
        settle_us=settle_us,
        r_rest_kohm=r_rest,
        r_press_kohm=r_press,
        r_ref_kohm=r_ref,
        max_supply_ma=max_supply_ma,
        require_evidence=require_evidence,
        board_max_mm=board_max,
        mechanical_hard=mechanical_hard,
        priorities=priorities,
    )
