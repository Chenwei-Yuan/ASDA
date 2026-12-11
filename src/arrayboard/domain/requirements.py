"""阵列需求模型：只解析事实和约束，不生成数值。"""

from __future__ import annotations

import hashlib
import math
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .knowledge import ALLOWED_KNOWLEDGE_CATEGORIES, DomainError


DEFAULT_HOSTS_PATH = Path(__file__).resolve().parents[3] / "config" / "hosts.yaml"
HOSTS_PATH_ENV = "ASDA_HOSTS_CONFIG"
# 旧规格解析器的默认板框；只有用户在需求中明确接受默认板框时才使用。
DEFAULT_BOARD_MAX_MM = (50.0, 35.0)

# 自然语言需求草案的持久化元数据。旧的手写/独立结构化需求没有 draft，
# 仍按既有语义加载；只有由 requirement_from_text 生成的草案才带 draft，
# 用于把显式字段遗漏和原文指纹一起保存下来。
DRAFT_SCHEMA = "asda-requirement-draft-v1"
DRAFT_STATUSES = {"parsed", "needs_confirmation", "confirmed"}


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
    board_default_accepted: bool = False
    output_overhead_ms: float | None = None
    fps_basis: str = "output"
    adc_pin: str = "A0"
    host_valid: bool = True
    host_issues: tuple[str, ...] = ()
    parameter_sources: dict[str, str] = field(default_factory=dict)
    unconfirmed: tuple[str, ...] = ()
    # 原文明确、但模型抽取遗漏的字段。与 unconfirmed 分开保存，便于报告
    # 区分“领域默认值待确认”和“显式约束遗漏”。
    pending_fields: tuple[str, ...] = ()
    # 草案来源：structured=旧的手写/独立结构化需求；parsed=自然语言已解析但
    # 仍有领域默认值待确认；needs_confirmation=原文显式字段遗漏；confirmed=
    # 显式遗漏字段已经用户确认并通过重新校验。
    draft_status: str = "structured"
    source_sha256: str | None = None
    confirmed_fields: tuple[str, ...] = ()
    priorities: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_PRIORITIES))

    @property
    def crosspoints(self) -> int:
        return self.rows * self.cols

    @property
    def electrode_count(self) -> int:
        return self.rows + self.cols

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_mapping(self) -> dict[str, Any]:
        """把当前需求还原成可再次校验的映射。

        只写回“显式给出”的字段；默认假设、宿主能力默认值和未确认项继续省略，
        让 ``requirement_from_mapping`` 重新推导。这样 CorrectionLoop 不会把
        上一次的默认值误当成用户确认值，也不会保留过期的 host_valid/unconfirmed。
        """
        sources = self.parameter_sources
        raw: dict[str, Any] = {
            "name": self.name,
            "title": self.title,
            "array": {"rows": self.rows, "cols": self.cols},
            "host": {"board": self.host_board},
            "constraints": {},
            "priorities": dict(self.priorities),
        }
        if sources.get("array.pitch_mm") == "explicit":
            raw["array"]["pitch_mm"] = self.pitch_mm
        for field_name, source_key in (
            ("supply_v", "host.supply_v"),
            ("logic_v", "host.logic_v"),
            ("adc_bits", "host.adc_bits"),
            ("adc_vref", "host.adc_vref"),
            ("gpio_available", "host.gpio_available"),
            ("adc_channels", "host.adc_channels"),
            ("adc_pin", "host.adc_pin"),
        ):
            if sources.get(source_key) == "explicit":
                raw["host"][field_name] = getattr(self, field_name)
        for field_name, source_key in (
            ("max_cost_cny", "constraints.max_cost_cny"),
            ("min_fps", "constraints.min_fps"),
            ("settle_us", "constraints.settle_us"),
            ("output_overhead_ms", "constraints.output_overhead_ms"),
            ("r_rest_kohm", "constraints.r_rest_kohm"),
            ("r_press_kohm", "constraints.r_press_kohm"),
            ("r_ref_kohm", "constraints.r_ref_kohm"),
            ("max_supply_ma", "constraints.max_supply_ma"),
            ("require_evidence", "constraints.require_evidence"),
        ):
            if sources.get(source_key) == "explicit":
                raw["constraints"][field_name] = getattr(self, field_name)
        if sources.get("constraints.fps_basis") == "explicit":
            raw["constraints"]["fps_basis"] = self.fps_basis
        if self.mechanical_hard:
            raw["constraints"]["mechanical_hard"] = True
        if self.board_default_accepted:
            raw["constraints"]["accept_default_board"] = True
        elif sources.get("constraints.board_max_mm") == "explicit" and self.board_max_mm is not None:
            raw["constraints"]["board_max_mm"] = list(self.board_max_mm)
        return raw


def _as_number(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DomainError(f"{field_name} 必须是数字，当前为 {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise DomainError(f"{field_name} 必须是有限数，当前为 {value!r}")
    return number


def _as_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise DomainError(f"{field_name} 必须是整数，当前为 {value!r}")
    return value


def _path_set(values: tuple[str, ...] | list[str] | None) -> tuple[str, ...]:
    return tuple(sorted({
        str(item).strip() for item in (values or ()) if str(item).strip()
    }))


def text_sha256(text: str) -> str:
    """自然语言需求的原文指纹；只存哈希，不把原文写入需求文件。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def build_requirement_draft(
    text: str,
    pending_fields: tuple[str, ...] | list[str] = (),
    *,
    status: str | None = None,
    confirmed_fields: tuple[str, ...] | list[str] = (),
) -> dict[str, Any]:
    """构造可持久化的草案元数据；pending 非空时状态必须是待确认。"""
    pending = _path_set(pending_fields)
    confirmed = _path_set(confirmed_fields)
    if set(pending) & set(confirmed):
        raise DomainError("待确认字段与已确认字段不能重叠")
    if status is None:
        status = "needs_confirmation" if pending else "parsed"
    if status not in DRAFT_STATUSES:
        raise DomainError(f"未知需求草案状态：{status!r}")
    if pending and status != "needs_confirmation":
        raise DomainError("存在待确认字段时草案状态必须是 needs_confirmation")
    if not pending and status == "needs_confirmation":
        raise DomainError("草案状态为 needs_confirmation 但没有待确认字段")
    return {
        "schema": DRAFT_SCHEMA,
        "status": status,
        "source_sha256": text_sha256(text),
        "source_chars": len(text),
        "pending_fields": list(pending),
        "confirmed_fields": list(confirmed),
    }


def _read_requirement_draft(
    raw: dict[str, Any], source: str
) -> tuple[tuple[str, ...], str | None, str, tuple[str, ...]]:
    """读取并校验 draft；旧结构化需求没有 draft，直接返回兼容默认值。"""
    if "draft" not in raw:
        return (), None, "structured", ()
    draft = raw.get("draft")
    if not isinstance(draft, dict):
        raise DomainError(f"需求草案 draft 必须是映射（来源：{source}）")
    if draft.get("schema") != DRAFT_SCHEMA:
        raise DomainError(f"需求草案 schema 不受支持（来源：{source}）")
    status = str(draft.get("status", "")).strip()
    if status not in DRAFT_STATUSES:
        raise DomainError(f"需求草案状态不合法：{status!r}（来源：{source}）")
    digest = str(draft.get("source_sha256", "")).strip().lower()
    if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
        raise DomainError(f"需求草案原文指纹不合法（来源：{source}）")
    source_chars = draft.get("source_chars")
    if isinstance(source_chars, bool) or not isinstance(source_chars, int) or source_chars < 0:
        raise DomainError(f"需求草案原文字符数不合法（来源：{source}）")
    pending_raw = draft.get("pending_fields", [])
    confirmed_raw = draft.get("confirmed_fields", [])
    for key, value in (("pending_fields", pending_raw), ("confirmed_fields", confirmed_raw)):
        if not isinstance(value, list) or not all(
            isinstance(item, str) and item.strip() for item in value
        ):
            raise DomainError(f"需求草案 {key} 必须是字段路径列表（来源：{source}）")
    pending = _path_set(pending_raw)
    confirmed = _path_set(confirmed_raw)
    if set(pending) & set(confirmed):
        raise DomainError(f"需求草案的待确认字段与已确认字段重叠（来源：{source}）")
    if status == "needs_confirmation" and not pending:
        raise DomainError(f"需求草案标记待确认但没有 pending_fields（来源：{source}）")
    if status in {"parsed", "confirmed"} and pending:
        raise DomainError(f"需求草案状态 {status} 不能携带 pending_fields（来源：{source}）")
    return pending, digest, status, confirmed


def load_requirement(path: str | Path) -> Requirement:
    path = Path(path)
    if not path.is_file():
        raise DomainError(f"需求文件不存在：{path}")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise DomainError(f"需求 YAML 解析失败：{exc}") from exc
    return requirement_from_mapping(raw, source=str(path))


def requirement_from_mapping(
    raw: Any,
    *,
    source: str = "<mapping>",
    pending_fields: tuple[str, ...] | list[str] = (),
    draft_status: str | None = None,
    source_sha256: str | None = None,
    confirmed_fields: tuple[str, ...] | list[str] = (),
) -> Requirement:
    """唯一的需求校验入口：YAML 文件与自然语言抽取都走这里，不另开第二套规则。

    ``pending_fields`` 只由来源校验模块提供，表示“原文明确但模型遗漏”的字段。
    ``draft`` 是 requirement_from_text 写入 YAML 的元数据；加载时必须把其中的
    pending_fields 一并恢复，否则重新加载后会把未确认约束静默当成已确认。
    """
    if not isinstance(raw, dict):
        raise DomainError(f"需求顶层必须是映射（来源：{source}）")

    draft_pending, draft_sha, persisted_status, draft_confirmed = _read_requirement_draft(raw, source)
    extra_pending = _path_set(tuple(pending_fields or ()) + draft_pending)
    extra_confirmed = _path_set(tuple(confirmed_fields or ()) + draft_confirmed)
    if set(extra_pending) & set(extra_confirmed):
        raise DomainError(f"待确认字段与已确认字段重叠（来源：{source}）")
    if source_sha256 is not None:
        normalized_sha = str(source_sha256).strip().lower()
        if len(normalized_sha) != 64 or any(ch not in "0123456789abcdef" for ch in normalized_sha):
            raise DomainError(f"原文指纹不合法（来源：{source}）")
        if draft_sha is not None and normalized_sha != draft_sha:
            raise DomainError(f"原文指纹与需求草案不一致（来源：{source}）")
        draft_sha = normalized_sha
    if extra_pending:
        final_draft_status = "needs_confirmation"
    elif extra_confirmed:
        final_draft_status = "confirmed"
    elif draft_status is not None:
        if draft_status not in DRAFT_STATUSES | {"structured"}:
            raise DomainError(f"未知需求草案状态：{draft_status!r}（来源：{source}）")
        final_draft_status = draft_status
    else:
        final_draft_status = persisted_status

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

    board = str(host.get("board", "unknown")).strip()
    hosts_path = Path(os.environ.get(HOSTS_PATH_ENV) or DEFAULT_HOSTS_PATH)
    try:
        hosts = yaml.safe_load(hosts_path.read_text(encoding="utf-8-sig"))["hosts"]
    except (OSError, UnicodeError, yaml.YAMLError, KeyError, TypeError) as exc:
        raise DomainError(f"宿主库加载失败：{hosts_path}：{exc}") from exc
    profile = hosts.get(board) if isinstance(hosts, dict) else None

    sources: dict[str, str] = {"array.rows": "explicit", "array.cols": "explicit"}

    def pick(
        container: dict[str, Any],
        key: str,
        default: Any,
        label: str,
        *,
        missing: str = "default",
    ) -> Any:
        if key in container:
            sources[label] = "explicit"
            return container[key]
        sources[label] = missing
        return default

    pitch = _as_number(
        pick(array, "pitch_mm", 20, "array.pitch_mm", missing="assumption"),
        "array.pitch_mm",
    )
    if not (5 <= pitch <= 100):
        raise DomainError("array.pitch_mm 必须在 5–100 之间")

    host_supply = float(profile.get("supply_v", 5)) if profile else None
    host_logic = float(profile.get("logic_v", profile.get("supply_v", 5))) if profile else None
    host_adc_bits = int(profile.get("adc_bits", 10)) if profile else None
    host_adc_vref = float(profile.get("adc_vref", profile.get("supply_v", 5))) if profile else None
    host_digital = list(profile.get("digital_pins") or []) if profile else []
    host_adc = list(profile.get("adc_pins") or []) if profile else []

    supply = _as_number(
        pick(host, "supply_v", host_supply if host_supply is not None else 5,
             "host.supply_v", missing="host_default" if profile else "unconfirmed"),
        "host.supply_v",
    )
    logic = _as_number(
        pick(host, "logic_v", host_logic if host_logic is not None else supply,
             "host.logic_v", missing="host_default" if profile else "unconfirmed"),
        "host.logic_v",
    )
    adc_vref = _as_number(
        pick(host, "adc_vref", host_adc_vref if host_adc_vref is not None else supply,
             "host.adc_vref", missing="host_default" if profile else "unconfirmed"),
        "host.adc_vref",
    )
    adc_bits = _as_int(
        pick(host, "adc_bits", host_adc_bits if host_adc_bits is not None else 10,
             "host.adc_bits", missing="host_default" if profile else "unconfirmed"),
        "host.adc_bits",
    )
    if adc_bits not in (10, 12, 16):
        raise DomainError("host.adc_bits 只支持 10/12/16")
    gpio_available = _as_int(
        pick(host, "gpio_available", len(host_digital),
             "host.gpio_available", missing="host_capacity" if profile else "unconfirmed"),
        "host.gpio_available",
    )
    adc_channels = _as_int(
        pick(host, "adc_channels", len(host_adc) if profile else 1,
             "host.adc_channels", missing="host_capacity" if profile else "unconfirmed"),
        "host.adc_channels",
    )
    adc_pin = str(pick(host, "adc_pin", "A0", "host.adc_pin"))
    if gpio_available < 0 or adc_channels < 1:
        raise DomainError("host.gpio_available 必须 ≥0，adc_channels 必须为正整数")
    if supply <= 0 or logic <= 0 or adc_vref <= 0:
        raise DomainError("host.supply_v/logic_v/adc_vref 必须为正数")

    max_cost_raw = constraints.get("max_cost_cny")
    max_cost = None if max_cost_raw is None else _as_number(max_cost_raw, "constraints.max_cost_cny")
    sources["constraints.max_cost_cny"] = "explicit" if max_cost_raw is not None else "assumption"
    if max_cost is not None and max_cost <= 0:
        raise DomainError("constraints.max_cost_cny 必须为正数，0 不是有效预算")
    min_fps_raw = constraints.get("min_fps")
    min_fps = None if min_fps_raw is None else _as_number(min_fps_raw, "constraints.min_fps")
    sources["constraints.min_fps"] = "explicit" if min_fps_raw is not None else "assumption"
    if min_fps is not None and min_fps <= 0:
        raise DomainError("constraints.min_fps 必须为正数")
    output_raw = constraints.get("output_overhead_ms")
    output_overhead = None if output_raw is None else _as_number(output_raw, "constraints.output_overhead_ms")
    if output_overhead is not None and output_overhead < 0:
        raise DomainError("constraints.output_overhead_ms 不能为负数")
    # min_fps 指完整数据输出帧率；没有输出开销时该约束不可验证，记为 unconfirmed，
    # 由 electrical 的 pending 检查降级为待确认，不允许拿扫描上限顶替。
    if output_raw is not None:
        sources["constraints.output_overhead_ms"] = "explicit"
    elif min_fps is not None:
        sources["constraints.output_overhead_ms"] = "unconfirmed"
    else:
        sources["constraints.output_overhead_ms"] = "assumption"
    settle_raw = constraints.get("settle_us")
    settle_us = None if settle_raw is None else _as_number(settle_raw, "constraints.settle_us")
    sources["constraints.settle_us"] = "explicit" if settle_raw is not None else "assumption"
    if settle_us is not None and settle_us <= 0:
        raise DomainError("constraints.settle_us 必须为正数")
    # min_fps 默认指完整数据输出帧率；只有用户显式声明 fps_basis: scan 时才允许
    # 用扫描上限作为验收口径，并把该口径记入 parameter_sources 供审计。
    fps_basis = str(constraints.get("fps_basis", "output")).strip().lower()
    sources["constraints.fps_basis"] = "explicit" if "fps_basis" in constraints else "assumption"
    if fps_basis not in {"output", "scan"}:
        raise DomainError(f"constraints.fps_basis 只支持 output/scan，当前为 {fps_basis!r}")

    r_rest = _as_number(
        pick(constraints, "r_rest_kohm", 18, "constraints.r_rest_kohm", missing="unconfirmed"),
        "constraints.r_rest_kohm",
    )
    r_press = _as_number(
        pick(constraints, "r_press_kohm", 2, "constraints.r_press_kohm", missing="unconfirmed"),
        "constraints.r_press_kohm",
    )
    r_ref = _as_number(
        pick(constraints, "r_ref_kohm", 10, "constraints.r_ref_kohm", missing="unconfirmed"),
        "constraints.r_ref_kohm",
    )
    if min(r_rest, r_press, r_ref) <= 0:
        raise DomainError("r_rest_kohm/r_press_kohm/r_ref_kohm 必须为正数")
    if r_press > r_rest:
        raise DomainError("r_press_kohm 应小于或等于 r_rest_kohm（按压使电阻下降）")
    max_supply_ma = _as_number(
        pick(constraints, "max_supply_ma", 100, "constraints.max_supply_ma", missing="assumption"),
        "constraints.max_supply_ma",
    )
    if max_supply_ma <= 0:
        raise DomainError("constraints.max_supply_ma 必须为正数")

    require_evidence = str(
        pick(constraints, "require_evidence", "eda_validated",
             "constraints.require_evidence", missing="assumption")
    )
    if require_evidence not in {"none", "design_docs", "design_reviewed", "hardware_partial", "eda_validated"}:
        raise DomainError(f"constraints.require_evidence 不合法：{require_evidence!r}")

    accept_default_board = constraints.get("accept_default_board", False)
    if not isinstance(accept_default_board, bool):
        raise DomainError("constraints.accept_default_board 必须是布尔值")

    board_raw = constraints.get("board_max_mm")
    board_max: tuple[float, float] | None
    if board_raw is None:
        if accept_default_board:
            board_max = DEFAULT_BOARD_MAX_MM
            sources["constraints.board_max_mm"] = "default_accepted"
        else:
            board_max = None
            sources["constraints.board_max_mm"] = "unconfirmed"
    elif isinstance(board_raw, (list, tuple)) and len(board_raw) == 2:
        board_max = (
            _as_number(board_raw[0], "constraints.board_max_mm[0]"),
            _as_number(board_raw[1], "constraints.board_max_mm[1]"),
        )
        sources["constraints.board_max_mm"] = "explicit"
        if min(board_max) <= 0:
            raise DomainError("constraints.board_max_mm 必须为正数")
    else:
        raise DomainError("constraints.board_max_mm 必须是 [宽, 高] 两项")
    mechanical_hard = constraints.get("mechanical_hard", False)
    if not isinstance(mechanical_hard, bool):
        raise DomainError("constraints.mechanical_hard 必须是布尔值")

    host_issues: list[str] = []
    if profile is None:
        # 如果只是模型漏掉了用户明确说过的宿主，不把 unknown 当成
        # unsupported_host；由 pending_fields 进入待确认。
        if "host.board" not in extra_pending:
            host_issues.append(f"宿主 {board!r} 不在 config/hosts.yaml 的支持列表")
    else:
        if adc_bits > int(profile.get("adc_bits", adc_bits)):
            host_issues.append(f"需求 {adc_bits} bit ADC 超过宿主 {board} 的 {profile.get('adc_bits')} bit")
        if adc_vref > float(profile.get("adc_vref", adc_vref)) + 1e-9:
            host_issues.append(
                f"需求 ADC 参考 {adc_vref:g} V 超过宿主 {board} 的 {profile.get('adc_vref')} V"
            )
        if gpio_available > len(host_digital):
            host_issues.append(
                f"需求 {gpio_available} 个数字 GPIO 超过宿主 {board} 的 {len(host_digital)} 个"
            )
        if adc_channels > len(host_adc):
            host_issues.append(
                f"需求 {adc_channels} 路 ADC 超过宿主 {board} 的 {len(host_adc)} 路"
            )
        if adc_pin not in host_adc:
            host_issues.append(f"ADC 引脚 {adc_pin} 不在宿主 {board} 的 ADC 引脚列表")
        if not profile.get("plannable", True):
            host_issues.append(f"宿主 {board} 只有能力模型，不能生成 DesignPlan")

    # 板框与输出开销属于“工程可执行性”前置条件，由 electrical 的 pending 检查逐候选暴露，
    # 不在这里整体短路，以便决策仍能给出各拓扑的确定性数值。
    deferred_pending = {"constraints.board_max_mm", "constraints.output_overhead_ms"}
    unconfirmed = tuple(
        sorted(
            {
                key for key, value in sources.items()
                if value == "unconfirmed" and key not in deferred_pending
            }
            | set(extra_pending)
        )
    )
    host_valid = not host_issues and not any(
        name in {"host.supply_v", "host.logic_v", "host.adc_bits", "host.adc_vref",
                 "host.gpio_available", "host.adc_channels"} and src == "unconfirmed"
        for name, src in sources.items()
    ) and not any(name.startswith("host.") for name in extra_pending)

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
        host_board=board,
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
        board_default_accepted=accept_default_board and board_raw is None,
        output_overhead_ms=output_overhead,
        fps_basis=fps_basis,
        adc_pin=adc_pin,
        host_valid=host_valid,
        host_issues=tuple(host_issues),
        parameter_sources=sources,
        unconfirmed=unconfirmed,
        pending_fields=extra_pending,
        draft_status=final_draft_status,
        source_sha256=draft_sha,
        confirmed_fields=extra_confirmed,
        priorities=priorities,
    )
