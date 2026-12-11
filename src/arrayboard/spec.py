"""阵列板 Copilot —— 规格模型与校验。"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


class SpecError(ValueError):
    """规格文件不合法。"""


@dataclass(frozen=True)
class ArraySpec:
    rows: int
    cols: int
    pitch_mm: float
    connector: str
    r_ref_kohm: float = 10.0


@dataclass(frozen=True)
class HostSpec:
    board: str
    supply_v: float
    adc_pin: str


@dataclass(frozen=True)
class BoardSpec:
    width_mm: float
    height_mm: float
    layers: int


@dataclass(frozen=True)
class DesignSpec:
    name: str
    title: str
    description: str
    array: ArraySpec
    host: HostSpec
    board: BoardSpec
    source_path: str | None = None

    # ---------- 派生量 ----------

    @property
    def slug(self) -> str:
        """嘉立创工程名：只允许字母、数字、中划线。"""
        return self.name

    @property
    def rows(self) -> int:
        return self.array.rows

    @property
    def cols(self) -> int:
        return self.array.cols

    @property
    def row_muxes(self) -> int:
        return math.ceil(self.rows / 8)

    @property
    def col_muxes(self) -> int:
        return math.ceil(self.cols / 8)

    @property
    def mux_count(self) -> int:
        return self.row_muxes + self.col_muxes

    @property
    def electrode_count(self) -> int:
        return self.rows + self.cols

    @property
    def connector_count(self) -> int:
        return math.ceil(self.electrode_count / 8)

    @property
    def crosspoints(self) -> int:
        return self.rows * self.cols

    @property
    def connector_part(self) -> str:
        """阵列接口在 parts.yaml 中的角色键。"""
        return {"header-1x8": "header_1x8",
                "header-1x8-female": "header_1x8_female"}[self.array.connector]

    @property
    def needs_group_enable(self) -> bool:
        """每轴超过 8 路时，分别控制该轴两颗 mux 的 INH。"""
        return self.row_muxes > 1 or self.col_muxes > 1


def _req(mapping: dict[str, Any], key: str, where: str) -> Any:
    if key not in mapping:
        raise SpecError(f"{where} 缺少字段：{key}")
    return mapping[key]


def _as_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SpecError(f"{field} 必须是整数，当前为 {value!r}")
    return value


def _as_float(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SpecError(f"{field} 必须是数字，当前为 {value!r}")
    return float(value)


def load_spec(path: str | Path) -> DesignSpec:
    """读取并校验 YAML 规格。"""
    path = Path(path)
    if not path.exists():
        raise SpecError(f"规格文件不存在：{path}")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except (UnicodeError, OSError, yaml.YAMLError) as exc:
        raise SpecError(f"YAML 解析失败：{exc}") from exc
    if not isinstance(raw, dict):
        raise SpecError("规格文件顶层必须是映射（dict）")

    name = str(_req(raw, "name", "顶层")).strip()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,40}", name):
        raise SpecError(
            "name 只能包含小写字母、数字和中划线，长度 2–41，且不能以中划线开头"
        )
    title = str(_req(raw, "title", "顶层")).strip()
    description = str(raw.get("description", "")).strip()

    array_raw = _req(raw, "array", "顶层")
    if not isinstance(array_raw, dict):
        raise SpecError("array 必须是映射")
    rows = _as_int(_req(array_raw, "rows", "array"), "array.rows")
    cols = _as_int(_req(array_raw, "cols", "array"), "array.cols")
    if not (2 <= rows <= 16):
        raise SpecError(f"array.rows 必须在 2–16 之间，当前为 {rows}")
    if not (2 <= cols <= 16):
        raise SpecError(f"array.cols 必须在 2–16 之间，当前为 {cols}")
    pitch = _as_float(array_raw.get("pitch_mm", 20), "array.pitch_mm")
    if not (5 <= pitch <= 100):
        raise SpecError(f"array.pitch_mm 必须在 5–100 之间，当前为 {pitch}")
    connector = str(array_raw.get("connector", "header-1x8"))
    if connector not in ("header-1x8", "header-1x8-female"):
        raise SpecError(
            f"v1 只支持 connector: header-1x8 / header-1x8-female，当前为 {connector!r}"
        )
    r_ref = _as_float(array_raw.get("r_ref_kohm", 10), "array.r_ref_kohm")
    if not (0.1 <= r_ref <= 1000):
        raise SpecError(f"array.r_ref_kohm 必须在 0.1–1000 kΩ 之间，当前为 {r_ref}")

    for data in (raw, array_raw):
        if data.get("mux", "cd4051") != "cd4051":
            raise SpecError(f"V0.1 只支持 mux: cd4051，当前为 {data['mux']!r}")

    host_raw = _req(raw, "host", "顶层")
    if not isinstance(host_raw, dict):
        raise SpecError("host 必须是映射")
    board = str(host_raw.get("board", "nano"))
    if board != "nano":
        raise SpecError(f"v1 只支持 host.board: nano，当前为 {board!r}")
    supply = _as_float(host_raw.get("supply_v", 5), "host.supply_v")
    if supply != 5.0:
        raise SpecError(f"Nano + CD4051 的 host.supply_v 必须为 5，当前为 {supply}")
    adc_pin = str(host_raw.get("adc_pin", "A0"))
    if not re.fullmatch(r"A[0-7]", adc_pin):
        raise SpecError(f"host.adc_pin 必须是 A0–A7，当前为 {adc_pin!r}")

    board_raw = _req(raw, "board", "顶层")
    if not isinstance(board_raw, dict):
        raise SpecError("board 必须是映射")
    width = _as_float(_req(board_raw, "width_mm", "board"), "board.width_mm")
    height = _as_float(_req(board_raw, "height_mm", "board"), "board.height_mm")
    if not (30 <= width <= 100):
        raise SpecError(f"board.width_mm 必须在 30–100 之间，当前为 {width}")
    if not (30 <= height <= 100):
        raise SpecError(f"board.height_mm 必须在 30–100 之间，当前为 {height}")
    layers = _as_int(board_raw.get("layers", 2), "board.layers")
    if layers not in (2, 4):
        raise SpecError(f"board.layers 只支持 2 或 4，当前为 {layers}")

    return DesignSpec(
        name=name,
        title=title,
        description=description,
        array=ArraySpec(rows=rows, cols=cols, pitch_mm=pitch, connector=connector, r_ref_kohm=r_ref),
        host=HostSpec(board=board, supply_v=supply, adc_pin=adc_pin),
        board=BoardSpec(width_mm=width, height_mm=height, layers=layers),
        source_path=str(path),
    )
