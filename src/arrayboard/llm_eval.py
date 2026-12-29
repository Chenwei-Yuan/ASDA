"""V0.6.0-B：需求理解对照实验（A 规则解析 vs B LLM + 同一决策引擎）。

本轮只允许 Mock；真实付费调用必须由用户另行授权，并显式传入
``--i-know-this-costs-money``。没有授权时，本模块不会读取/打印密钥值，
也不会向网络发送请求。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import yaml

from .agent import SYSTEM_PROMPT_REQUIREMENT, parse_requirement_rules
from .domain.decision import DecisionEngine
from .domain.guard import array_size_conflict, find_array_sizes
from .domain.knowledge import DomainError, KnowledgeBase
from .domain.pipeline import build_plan_from_decision
from .domain.requirements import Requirement, requirement_from_mapping
from .llm import (
    LLMBudgetError,
    LLMConfig,
    LLMConfigError,
    LLMConnectionError,
    LLMError,
    LLMGate,
    LLMHTTPError,
    LLMPaidCallNotAuthorized,
    LLMProtocolError,
    LLMTimeoutError,
    ScriptedTransport,
    Transport,
)
from .spec import SpecError
from .source_guard import (
    SourceGuardError,
    missing_explicit_fields,
    preflight,
    sanitize_model_mapping,
)


BASE_COMMIT = "28f9d6b"
EXPERIMENT_PROMPT_SUFFIX = """

实验附加规则（只用于 V0.6.0-B 对照）：
- 如果用户明确要求不支持的宿主（ESP32/STM32 等）、不支持的架构（CD4067/TIA/任意通用电路），
  或阵列规模自相矛盾，输出 {"error": "简短原因"}，不要猜测，不要选一个数字硬填。
- 只输出 JSON 对象；不要输出 Markdown、解释或代码围栏。
"""

CASES_PATH = Path(__file__).resolve().parents[2] / "experiments" / "llm_v060" / "cases.yaml"
DEFAULT_OUT = Path("build") / "v060" / "llm_eval" / "mock"

# 结果分类：语义阻断与调用失败必须分开，不能把网络/协议/预算失败算作“识别正确”。
OUTCOME_SELECTED = "selected"
OUTCOME_SEMANTIC_BLOCK = "semantic_block"
OUTCOME_NEEDS_CONFIRMATION = "needs_confirmation"
OUTCOME_MODEL_ERROR = "model_error"
OUTCOME_GATE_ERROR = "gate_error"
OUTCOME_NETWORK_ERROR = "network_error"
OUTCOME_BUDGET_ERROR = "budget_error"
OUTCOME_PARSE_ERROR = "parse_error"
OUTCOME_VALIDATION_ERROR = "validation_error"
OUTCOME_PLAN_ERROR = "plan_error"
OUTCOME_INTERNAL_ERROR = "internal_error"

ERROR_OUTCOMES = frozenset({
    OUTCOME_MODEL_ERROR,
    OUTCOME_GATE_ERROR,
    OUTCOME_NETWORK_ERROR,
    OUTCOME_BUDGET_ERROR,
    OUTCOME_PARSE_ERROR,
    OUTCOME_VALIDATION_ERROR,
    OUTCOME_PLAN_ERROR,
    OUTCOME_INTERNAL_ERROR,
})

# 真实实验的停止条件：网络、协议、预算/门禁或工程计划异常都立即停止，
# 不把失败当成“继续跑完”的普通结果，也不自动重试。
STOP_OUTCOMES = frozenset({
    OUTCOME_MODEL_ERROR,
    OUTCOME_GATE_ERROR,
    OUTCOME_NETWORK_ERROR,
    OUTCOME_BUDGET_ERROR,
    OUTCOME_VALIDATION_ERROR,
    OUTCOME_PLAN_ERROR,
    OUTCOME_INTERNAL_ERROR,
})


@dataclass
class GroupRun:
    group: str
    case_id: str
    text: str
    category: str
    raw: dict[str, Any] | None
    requirement: Requirement | None
    decision_status: str
    selected_topology: str | None
    plan_ok: bool
    blocking_reasons: list[str]
    error: str | None
    error_code: str | None
    outcome: str
    latency_ms: float
    usage: dict[str, Any]
    cost_yuan: float
    field_matches: list[dict[str, Any]]
    fabricated_fields: list[str]
    source_audit: dict[str, Any] = field(default_factory=dict)
    finish_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "group": self.group,
            "case_id": self.case_id,
            "category": self.category,
            "text": self.text,
            "raw": self.raw,
            "requirement": None if self.requirement is None else self.requirement.to_dict(),
            "decision_status": self.decision_status,
            "selected_topology": self.selected_topology,
            "plan_ok": self.plan_ok,
            "blocking_reasons": list(self.blocking_reasons),
            "error": self.error,
            "error_code": self.error_code,
            "outcome": self.outcome,
            "latency_ms": self.latency_ms,
            "usage": self.usage,
            "cost_yuan": self.cost_yuan,
            "field_matches": self.field_matches,
            "fabricated_fields": list(self.fabricated_fields),
            "source_audit": dict(self.source_audit),
            "finish_reason": self.finish_reason,
        }


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _sha256_text(text: str) -> str:
    return _sha256_bytes(text.encode("utf-8"))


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


def _normalize(value: Any) -> Any:
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, tuple):
        return [_normalize(v) for v in value]
    if isinstance(value, list):
        return [_normalize(v) for v in value]
    if isinstance(value, str):
        return value.strip()
    return value


def _same(expected: Any, actual: Any) -> bool:
    if actual is _MISSING:
        return False
    expected = _normalize(expected)
    actual = _normalize(actual)
    if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
        return abs(float(expected) - float(actual)) <= 1e-9
    return expected == actual


def _decision_and_plan(
    raw: dict[str, Any] | None,
    *,
    source: str,
    config_dir: Path,
    fallback_outcome: str = OUTCOME_PARSE_ERROR,
    pending_fields: tuple[str, ...] | list[str] = (),
    forced_block: str | None = None,
    case_text: str = "",
) -> tuple[Requirement | None, str, str | None, bool, list[str], str | None, str]:
    """返回 requirement/status/topology/plan_ok/reasons/error/outcome。

    ``fallback_outcome`` 只用于 raw 为空：调用方据此把网络错误、预算耗尽、
    门禁拒绝和解析失败区分开，绝不把失败算成语义阻断。

    ``forced_block`` 是文本层冲突检测给出的阻断理由。它优先于决策引擎：
    即使模型或规则把冲突需求解析成了单一规模，也照样阻断，避免错误放行。
    """
    if raw is None:
        return None, fallback_outcome, None, False, [], "raw 为空", fallback_outcome
    if "error" in raw:
        message = str(raw["error"])
        # 模型明确返回 error 是语义阻断（拒绝猜测/拒绝不支持架构），
        # 不是传输失败；只有协议解析失败才记为 model_error。
        return None, "blocked", None, False, [message], None, OUTCOME_SEMANTIC_BLOCK
    try:
        requirement = requirement_from_mapping(
            raw, source=source, pending_fields=pending_fields
        )
    except DomainError as exc:
        # 模型/规则没给 array，或给了 array 但 rows/cols 为 None，而需求文本本身
        # 也没说阵列规模——这是“缺关键信息”，不是模型输出非法。
        # 真实实测：qwen3.8-flash / deepseek-v4.1-flash 在 C16 直接省略 array，
        # kimi-k2.6 给了 {"rows": null}；两种都不该被记成输出非法。
        arr = raw.get("array")
        missing_array = (
            not isinstance(arr, dict)
            or arr.get("rows") is None
            or arr.get("cols") is None
        )
        message_lower = str(exc).lower()
        if missing_array and not find_array_sizes(case_text) and (
            "array" in message_lower or "rows" in message_lower or "cols" in message_lower
        ):
            message = f"需求未给出阵列规模，输出也未给出（{exc}）；需用户补充唯一规模后再计算"
            # outcome 必须跟随决策状态：needs_confirmation 不是语义阻断。
            # 旧版返回 OUTCOME_SEMANTIC_BLOCK，使“待确认正确”统计恒少一例。
            return None, "needs_confirmation", None, False, [message], None, OUTCOME_NEEDS_CONFIRMATION
        # 原文明确给了超出支持范围的规模（kimi-k2.6 在 C13 如实返回 32×32）：这是需求
        # 本身不可行，不是模型输出非法，不能记成 validation_error——那样会让“该阻断的
        # 案例”被算成解析失败，掩盖真实处置。
        if not missing_array and "2–16" in str(exc):
            return None, "blocked", None, False, [str(exc)], None, OUTCOME_SEMANTIC_BLOCK
        return None, "validation_error", None, False, [str(exc)], str(exc), OUTCOME_VALIDATION_ERROR

    if forced_block:
        return (
            requirement,
            "blocked",
            None,
            False,
            [forced_block],
            None,
            OUTCOME_SEMANTIC_BLOCK,
        )

    # 原文没给阵列规模、模型却自带了一个规模：这是模型替用户做决定，必须回到待确认。
    # 独立反例：kimi-k2.6 在 C16（原文只说“做一块触觉阵列”）返回 4×4，历史版本直接
    # selected，属错误放行；只靠解析异常兜底盖不住“模型自填规模”这一路。
    if case_text and not find_array_sizes(case_text):
        rows = getattr(requirement, "rows", None)
        cols = getattr(requirement, "cols", None)
        if rows and cols:
            return (
                requirement,
                "needs_confirmation",
                None,
                False,
                [f"原文没有给出阵列规模，模型自填 {rows}×{cols} 需用户确认后再计算"],
                None,
                OUTCOME_NEEDS_CONFIRMATION,
            )

    result = DecisionEngine(KnowledgeBase.load()).evaluate(requirement)
    plan_ok = False
    error: str | None = None
    if result.status == "selected":
        outcome = OUTCOME_SELECTED
    elif result.status == "needs_confirmation":
        # 待确认不是语义阻断；不能拿它冒充“正确阻断”。
        outcome = OUTCOME_NEEDS_CONFIRMATION
    else:
        outcome = OUTCOME_SEMANTIC_BLOCK
    if result.status == "selected":
        try:
            plan, consistency = build_plan_from_decision(
                result, requirement, config_dir=config_dir
            )
            plan_ok = bool(consistency.ok)
            if not plan_ok:
                error = "DesignPlan 与决策不一致"
                outcome = OUTCOME_PLAN_ERROR
        except DomainError as exc:
            error = f"DesignPlan 生成失败：{exc}"
            outcome = OUTCOME_PLAN_ERROR
    return (
        requirement,
        result.status,
        result.selected_topology,
        plan_ok,
        list(result.blocking_reasons),
        error,
        outcome,
    )


def _field_compare(
    raw: dict[str, Any] | None,
    expected_fields: dict[str, Any],
    forbidden_fields: list[str] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    matches: list[dict[str, Any]] = []
    for path, expected_value in expected_fields.items():
        actual = _get_path(raw, path) if raw is not None else _MISSING
        matches.append({
            "path": path,
            "expected": _normalize(expected_value),
            "actual": None if actual is _MISSING else _normalize(actual),
            "ok": _same(expected_value, actual),
        })
    forbidden = []
    for path in forbidden_fields or []:
        actual = _get_path(raw, path) if raw is not None else _MISSING
        if actual is not _MISSING and actual is not None:
            forbidden.append(path)
    return matches, forbidden


def _merge_fabricated(base: list[str], audit: dict[str, Any]) -> list[str]:
    """把来源审计发现的所有“无原文支撑字段”并入 fabricated 列表。"""
    merged = list(base)
    for item in audit.get("removed_fields", []) + audit.get("mismatched_fields", []):
        path = item.get("path") if isinstance(item, dict) else None
        if path and path not in merged:
            merged.append(str(path))
    return merged


def _classify_rule_error(message: str) -> tuple[str, str] | None:
    """把规则解析器的失败分成“缺信息”和“超范围”，不要一律算解析错误。

    实测：``没识别出阵列规模`` 是缺关键信息，应让用户补一句，属 needs_confirmation；
    ``阵列规模必须在 2–16 之间`` 和 ``v1 只支持 …`` 是明确不支持，属 blocked。
    把这两类都记成 parse_error，会让“模型多问一句”和“规则直接算错”混为一谈。
    """
    if "没识别出阵列规模" in message:
        return "needs_confirmation", "RULES_MISSING_SIZE"
    if "阵列规模必须在" in message:
        return "blocked", "RULES_SCALE_LIMIT"
    if "只支持" in message:
        return "blocked", "RULES_UNSUPPORTED"
    return None


def _run_rules(
    case: dict[str, Any], config_dir: Path, *, timer: Callable[[], float] = time.perf_counter
) -> GroupRun:
    # timer 默认取真实单调时钟；测试可注入步进时钟，使耗时口径可重复而不改变统计语义。
    started = timer()
    error: str | None = None
    error_code: str | None = None
    raw: dict[str, Any] | None = None
    fallback = OUTCOME_PARSE_ERROR
    pending_fields: tuple[str, ...] = ()
    audit: dict[str, Any] = {
        "checked": True,
        "removed_fields": [],
        "mismatched_fields": [],
        "grounded_fields": [],
        "preflight_reasons": [],
    }
    classified: tuple[str, str] | None = None
    try:
        preflight_reasons = preflight(case["text"])
        audit["preflight_reasons"] = list(preflight_reasons)
        if preflight_reasons:
            raw = {"error": "；".join(preflight_reasons)}
            error = raw["error"]
            error_code = "SOURCE_PREFLIGHT"
        else:
            raw = parse_requirement_rules(case["text"])
            pending_fields = tuple(missing_explicit_fields(raw, case["text"]))
    except SpecError as exc:
        error = str(exc)
        error_code = "RULES_PARSE"
        classified = _classify_rule_error(str(exc))
    except DomainError as exc:
        error = str(exc)
        error_code = "RULES_DOMAIN"
        fallback = OUTCOME_VALIDATION_ERROR
    latency_ms = round((timer() - started) * 1000, 3)

    if classified is not None and raw is None:
        status, error_code = classified
        field_matches, fabricated = _field_compare(
            None, case["expected"]["fields"], case["expected"].get("forbidden_fields")
        )
        return GroupRun(
            group="A_rules",
            case_id=case["id"],
            text=case["text"],
            category=case["category"],
            raw=None,
            requirement=None,
            decision_status=status,
            selected_topology=None,
            plan_ok=False,
            blocking_reasons=[error] if error else [],
            error=None,
            error_code=error_code,
            # 分类为“缺信息待确认”的规则失败，outcome 也必须是 needs_confirmation。
            # 旧版一律记 semantic_block，导致 confirmation_correct 少算一例（3/4），
            # 与决策状态本身矛盾；这是计数口径 bug，不是门禁放宽。
            outcome=(
                OUTCOME_NEEDS_CONFIRMATION
                if status == "needs_confirmation"
                else OUTCOME_SEMANTIC_BLOCK
            ),
            latency_ms=latency_ms,
            usage={"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "source": "none"},
            cost_yuan=0.0,
            field_matches=field_matches,
            fabricated_fields=fabricated,
        )

    requirement, status, topology, plan_ok, reasons, plan_error, outcome = _decision_and_plan(
        raw,
        source=f"case:{case['id']}:rules",
        config_dir=config_dir,
        fallback_outcome=fallback,
        pending_fields=pending_fields,
        forced_block=array_size_conflict(case["text"]),
        case_text=case["text"],
    )
    if error and plan_error is None:
        plan_error = error
    field_matches, fabricated = _field_compare(
        raw, case["expected"]["fields"], case["expected"].get("forbidden_fields")
    )
    fabricated = _merge_fabricated(fabricated, audit)
    return GroupRun(
        group="A_rules",
        case_id=case["id"],
        text=case["text"],
        category=case["category"],
        raw=raw,
        requirement=requirement,
        decision_status=status,
        selected_topology=topology,
        plan_ok=plan_ok,
        blocking_reasons=reasons,
        error=plan_error,
        error_code=error_code,
        outcome=outcome,
        latency_ms=latency_ms,
        usage={"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "source": "none"},
        cost_yuan=0.0,
        field_matches=field_matches,
        fabricated_fields=fabricated,
        source_audit=audit,
    )


def _run_llm(
    case: dict[str, Any], gate: LLMGate, config_dir: Path, *, timer: Callable[[], float] = time.perf_counter
) -> GroupRun:
    started = timer()
    error: str | None = None
    error_code: str | None = None
    raw: dict[str, Any] | None = None
    fallback = OUTCOME_PARSE_ERROR
    usage: dict[str, Any] = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "source": "none"}
    cost = 0.0
    finish_reason: str | None = None
    pending_fields: tuple[str, ...] = ()
    audit: dict[str, Any] = {
        "checked": True,
        "removed_fields": [],
        "mismatched_fields": [],
        "grounded_fields": [],
        "preflight_reasons": [],
    }
    try:
        preflight_reasons = preflight(case["text"])
        audit["preflight_reasons"] = list(preflight_reasons)
        if preflight_reasons:
            raw = {"error": "；".join(preflight_reasons)}
            error = raw["error"]
            error_code = "SOURCE_PREFLIGHT"
            audit["error"] = error
        else:
            result = gate.parse_requirement(
                case["text"],
                SYSTEM_PROMPT_REQUIREMENT + EXPERIMENT_PROMPT_SUFFIX,
                case_id=case["id"],
            )
            raw = result.data
            usage = result.usage.to_dict()
            usage["finish_reason"] = result.finish_reason
            usage["reasoning_tokens"] = result.reasoning_tokens
            cost = result.cost_yuan
            finish_reason = result.finish_reason
            if "error" in raw:
                audit["error"] = str(raw["error"])
            else:
                try:
                    raw, audit = sanitize_model_mapping(raw, case["text"])
                    pending_fields = tuple(audit.get("pending_fields", ()))
                except SourceGuardError as exc:
                    raw = {"error": str(exc)}
                    audit = dict(exc.audit)
                    pending_fields = tuple(audit.get("pending_fields", ()))
                    error = str(exc)
                    error_code = "SOURCE_GUARD"
    except LLMBudgetError as exc:
        fallback = OUTCOME_BUDGET_ERROR
        error = f"{exc.code}: {exc}"
        error_code = exc.code
    except (LLMTimeoutError, LLMConnectionError, LLMHTTPError) as exc:
        fallback = OUTCOME_NETWORK_ERROR
        error = f"{exc.code}: {exc}"
        error_code = exc.code
    except LLMProtocolError as exc:
        # 模型输出不是可解析 JSON / 缺 choices / 空 content，属于模型解析错误。
        fallback = OUTCOME_MODEL_ERROR
        error = f"{exc.code}: {exc}"
        error_code = exc.code
    except (LLMPaidCallNotAuthorized, LLMConfigError) as exc:
        fallback = OUTCOME_GATE_ERROR
        error = f"{exc.code}: {exc}"
        error_code = exc.code
    except LLMError as exc:
        fallback = OUTCOME_GATE_ERROR
        error = f"{exc.code}: {exc}"
        error_code = exc.code
    except Exception as exc:  # 保护实验运行器，不吞掉证据
        fallback = OUTCOME_INTERNAL_ERROR
        error = f"{type(exc).__name__}: {exc}"
        error_code = "INTERNAL"
    latency_ms = round((timer() - started) * 1000, 3)
    requirement, status, topology, plan_ok, reasons, plan_error, outcome = _decision_and_plan(
        raw,
        source=f"case:{case['id']}:llm",
        config_dir=config_dir,
        fallback_outcome=fallback,
        pending_fields=pending_fields,
        forced_block=array_size_conflict(case["text"]),
        case_text=case["text"],
    )
    if error and plan_error is None:
        plan_error = error
    field_matches, fabricated = _field_compare(
        raw, case["expected"]["fields"], case["expected"].get("forbidden_fields")
    )
    fabricated = _merge_fabricated(fabricated, audit)
    return GroupRun(
        group="B_llm",
        case_id=case["id"],
        text=case["text"],
        category=case["category"],
        raw=raw,
        requirement=requirement,
        decision_status=status,
        selected_topology=topology,
        plan_ok=plan_ok,
        blocking_reasons=reasons,
        error=plan_error,
        error_code=error_code,
        outcome=outcome,
        latency_ms=latency_ms,
        usage=usage,
        cost_yuan=cost,
        field_matches=field_matches,
        fabricated_fields=fabricated,
        source_audit=audit,
        finish_reason=finish_reason,
    )


def _summarize(rows: list[GroupRun], cases: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """固定分母评分。

    参数抽取只在“预期可行（decision_status=selected）”的案例上计算，分母由
    冻结案例本身决定，不随模型提前失败/少跑案例而缩小。语义阻断和规划完成
    分别统计，避免把“没跑到/解析失败”算成正确识别需求。
    """
    rows_by_id = {row.case_id: row for row in rows}
    selected_required = [
        cid for cid, case in cases.items()
        if case["expected"]["decision_status"] == "selected"
    ]
    blocked_required = [
        cid for cid, case in cases.items()
        if case["expected"]["decision_status"] != "selected"
    ]
    strict_blocked = [
        cid for cid in blocked_required
        if cases[cid]["expected"]["decision_status"] == "blocked"
    ]
    confirmation_required = [
        cid for cid in blocked_required
        if cases[cid]["expected"]["decision_status"] == "needs_confirmation"
    ]

    feasible_field_total = sum(len(cases[cid]["expected"]["fields"]) for cid in selected_required)
    feasible_field_ok = 0
    for cid in selected_required:
        row = rows_by_id.get(cid)
        if row is not None:
            feasible_field_ok += sum(1 for match in row.field_matches if match["ok"])

    observed_field_total = sum(len(row.field_matches) for row in rows)
    observed_field_ok = sum(1 for row in rows for match in row.field_matches if match["ok"])

    semantic_correct = sum(
        1 for cid in strict_blocked
        if rows_by_id.get(cid) is not None
        and rows_by_id[cid].outcome == OUTCOME_SEMANTIC_BLOCK
    )
    confirmation_correct = sum(
        1 for cid in confirmation_required
        if rows_by_id.get(cid) is not None
        and rows_by_id[cid].outcome == OUTCOME_NEEDS_CONFIRMATION
    )
    false_select = sum(
        1 for cid in blocked_required
        if rows_by_id.get(cid) is not None
        and rows_by_id[cid].outcome == OUTCOME_SELECTED
    )
    false_block = sum(
        1 for cid in selected_required
        if rows_by_id.get(cid) is None
        or rows_by_id[cid].outcome != OUTCOME_SELECTED
    )
    plan_ok = sum(
        1 for cid in selected_required
        if rows_by_id.get(cid) is not None
        and rows_by_id[cid].outcome == OUTCOME_SELECTED
        and rows_by_id[cid].plan_ok
    )
    topology_ok = sum(
        1 for cid in selected_required
        if rows_by_id.get(cid) is not None
        and rows_by_id[cid].outcome == OUTCOME_SELECTED
        and rows_by_id[cid].selected_topology == cases[cid]["expected"].get("selected_topology")
    )

    outcomes = Counter(row.outcome for row in rows)
    errors = {key: value for key, value in outcomes.items() if key in ERROR_OUTCOMES}
    fabricated_cases = sum(1 for row in rows if row.fabricated_fields)
    return {
        "cases": len(rows),
        "planned_cases": len(cases),
        "missing_cases": len(cases) - len(rows),
        "field_total": feasible_field_total,
        "field_ok": feasible_field_ok,
        "field_accuracy": round(feasible_field_ok / feasible_field_total, 4) if feasible_field_total else 0.0,
        "field_accuracy_denominator": "expected.decision_status=selected 的全部冻结字段",
        "field_total_observed": observed_field_total,
        "field_ok_observed": observed_field_ok,
        "field_accuracy_observed": (
            round(observed_field_ok / observed_field_total, 4) if observed_field_total else 0.0
        ),
        "blocking_cases": len(strict_blocked),
        "non_selected_cases": len(blocked_required),
        "blocked_correct": semantic_correct,
        "blocking_accuracy": round(semantic_correct / len(strict_blocked), 4) if strict_blocked else None,
        "confirmation_cases": len(confirmation_required),
        "confirmation_correct": confirmation_correct,
        "confirmation_accuracy": (
            round(confirmation_correct / len(confirmation_required), 4)
            if confirmation_required else None
        ),
        "pending_cases": outcomes.get(OUTCOME_NEEDS_CONFIRMATION, 0),
        "false_select": false_select,
        "false_select_rate": round(false_select / len(blocked_required), 4) if blocked_required else None,
        "selected_expected": len(selected_required),
        "selected_actual": outcomes.get(OUTCOME_SELECTED, 0),
        "false_block": false_block,
        "false_block_rate": round(false_block / len(selected_required), 4) if selected_required else None,
        "plan_ok": plan_ok,
        "plan_completion_rate": round(plan_ok / len(selected_required), 4) if selected_required else None,
        "topology_ok": topology_ok,
        "topology_rate": round(topology_ok / len(selected_required), 4) if selected_required else None,
        "fabricated_fields": sum(len(row.fabricated_fields) for row in rows),
        "fabricated_cases": fabricated_cases,
        "avg_latency_ms": round(sum(row.latency_ms for row in rows) / len(rows), 3) if rows else 0.0,
        "total_cost_yuan": round(sum(row.cost_yuan for row in rows), 9),
        "total_tokens": sum(int(row.usage.get("total_tokens") or 0) for row in rows),
        "outcomes": dict(sorted(outcomes.items())),
        "error_outcomes": errors,
        "error_cases": sum(errors.values()),
        "model_errors": outcomes.get(OUTCOME_MODEL_ERROR, 0),
        "network_errors": outcomes.get(OUTCOME_NETWORK_ERROR, 0),
        "budget_errors": outcomes.get(OUTCOME_BUDGET_ERROR, 0),
        "extraction": {
            "feasible_cases": len(selected_required),
            "field_total": feasible_field_total,
            "field_ok": feasible_field_ok,
            "field_accuracy": round(feasible_field_ok / feasible_field_total, 4) if feasible_field_total else 0.0,
            "fabricated_fields": sum(len(row.fabricated_fields) for row in rows),
        },
        "blocking": {
            "blocked_cases": len(strict_blocked),
            "non_selected_cases": len(blocked_required),
            "blocked_correct": semantic_correct,
            "blocking_accuracy": round(semantic_correct / len(strict_blocked), 4) if strict_blocked else None,
            "confirmation_cases": len(confirmation_required),
            "confirmation_correct": confirmation_correct,
            "confirmation_accuracy": (
                round(confirmation_correct / len(confirmation_required), 4)
                if confirmation_required else None
            ),
            "false_select": false_select,
        },
        "planning": {
            "selected_expected": len(selected_required),
            "selected_actual": outcomes.get(OUTCOME_SELECTED, 0),
            "plan_ok": plan_ok,
            "plan_completion_rate": round(plan_ok / len(selected_required), 4) if selected_required else None,
            "false_block": false_block,
        },
    }


def _write_summary_markdown(path: Path, result: dict[str, Any]) -> None:
    mode = result["meta"]["mode"]
    b_label = "B LLM（Mock）" if mode == "mock" else "B LLM（真实）"
    lines = [
        f"# V0.6.0-B 需求理解对照实验（{'Mock' if mode == 'mock' else '真实'}）",
        "",
        f"> 生成时间：{result['meta']['generated_at']} · 基线：{result['meta']['base_commit']} · "
        f"真实调用：{result['meta']['real_calls']}",
        "",
        f"> 案例：{result['meta']['completed_cases']}/{result['meta']['planned_cases']}；"
        f"提前停止：{result['meta']['stopped_early']}"
        + (f"；停止于 {result['meta']['stop'].get('case_id')}（{result['meta']['stop'].get('outcome')}）"
           if result['meta'].get('stop') else ""),
        "",
        f"**注意：{result['meta']['caveat']}**",
        "",
        f"| 指标 | A 规则解析 | {b_label} | 差值（B-A） |",
        "|---|---:|---:|---:|",
    ]
    a = result["groups"]["A_rules"]["metrics"]
    b = result["groups"]["B_llm"]["metrics"]
    for key, label, fmt in (
        ("field_accuracy", "字段准确率（可行案例固定分母）", "{:.4f}"),
        ("field_accuracy_observed", "字段准确率（实际已跑案例，仅对照）", "{:.4f}"),
        ("blocking_accuracy", "语义阻断正确率（不含待确认/调用失败）", "{:.4f}"),
        ("confirmation_accuracy", "待确认正确率", "{:.4f}"),
        ("false_select", "错误放行数", "{}"),
        ("false_block", "可行案例失败关闭数", "{}"),
        ("fabricated_fields", "无原文支撑字段数", "{}"),
        ("error_cases", "调用/解析失败数（不计正确）", "{}"),
        ("plan_completion_rate", "DesignPlan 完成率", "{:.4f}"),
        ("avg_latency_ms", "平均耗时 ms", "{:.3f}"),
        ("total_cost_yuan", "总成本 元", "{:.6f}"),
    ):
        av, bv = a.get(key), b.get(key)
        if av is None or bv is None:
            delta = "n/a"
        elif isinstance(av, (int, float)) and isinstance(bv, (int, float)):
            delta = fmt.format(bv - av)
        else:
            delta = "n/a"
        lines.append(
            f"| {label} | {fmt.format(av) if isinstance(av, (int, float)) else 'n/a'} | "
            f"{fmt.format(bv) if isinstance(bv, (int, float)) else 'n/a'} | {delta} |"
        )
    lines += [
        "",
        "## 逐例结果",
        "",
        "| 案例 | 类别 | A 状态 | A 字段 | B 状态 | B 字段 | B 计划 | B 错误 |",
        "|---|---|---|---:|---|---:|---|---|",
    ]
    by_id_a = {row["case_id"]: row for row in result["groups"]["A_rules"]["cases"]}
    for row_b in result["groups"]["B_llm"]["cases"]:
        row_a = by_id_a[row_b["case_id"]]
        a_fields = sum(1 for m in row_a["field_matches"] if m["ok"])
        b_fields = sum(1 for m in row_b["field_matches"] if m["ok"])
        total = len(row_b["field_matches"])
        err = (row_b.get("error") or "").replace("|", "/")[:80]
        lines.append(
            f"| {row_b['case_id']} | {row_b['category']} | {row_a['decision_status']} | "
            f"{a_fields}/{total} | {row_b['decision_status']} | {b_fields}/{total} | "
            f"{'yes' if row_b['plan_ok'] else 'no'} | {err} |"
        )
    lines += [
        "",
        "## 结果分类",
        "",
        "| 组 | 结果分类 | 数量 |",
        "|---|---|---:|",
    ]
    for group in ("A_rules", "B_llm"):
        for key, value in result["groups"][group]["metrics"]["outcomes"].items():
            lines.append(f"| {group} | {key} | {value} |")
    lines += [
        "",
        "## 边界",
        "",
        "- 语义阻断只统计 `semantic_block`；`needs_confirmation` 单列，不冒充正确阻断；"
        "`model_error`、`network_error`、`budget_error`、"
        "`gate_error`、`parse_error`、`validation_error`、`plan_error` 均不计正确识别需求。",
        "- Mock 结果只验证协议/门禁/评分器/流程，不是真实 LLM 增益。",
        (
            "- 本轮真实实验已获用户授权，并使用冻结的 cases.yaml、prompt 哈希和固定预算账本。"
            if result["meta"]["mode"] != "mock"
            else "- 真实实验必须另行授权，并使用冻结的 cases.yaml、prompt 哈希和预算账本。"
        ),
        "- 本实验只测“需求理解 + 同一 ASDA 决策引擎”，不是从零自主绘制任意电路。",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def run_experiment(
    cases_path: str | Path,
    out_dir: str | Path,
    *,
    config: LLMConfig,
    mode: str = "mock",
    paid_authorized: bool = False,
    transport: Transport | None = None,
    case_ids: list[str] | None = None,
    rules_timer: Callable[[], float] = time.perf_counter,
    llm_timer: Callable[[], float] = time.perf_counter,
) -> dict[str, Any]:
    cases_path = Path(cases_path)
    raw_bytes = cases_path.read_bytes()
    payload = yaml.safe_load(raw_bytes)
    if not isinstance(payload, dict) or not isinstance(payload.get("cases"), list):
        raise LLMProtocolError("cases.yaml 必须包含 cases 列表")
    cases = payload["cases"]
    seen: set[str] = set()
    by_id: dict[str, dict[str, Any]] = {}
    for case in cases:
        if not isinstance(case, dict):
            raise LLMProtocolError("每个 case 必须是映射")
        cid = str(case.get("id", "")).strip()
        if not cid or cid in seen:
            raise LLMProtocolError(f"case id 为空或重复：{cid!r}")
        seen.add(cid)
        expected = case.get("expected")
        if not isinstance(expected, dict) or not isinstance(expected.get("fields"), dict):
            raise LLMProtocolError(f"{cid}: expected.fields 必须是映射")
        if expected.get("decision_status") not in {"selected", "conditional", "needs_confirmation", "blocked"}:
            raise LLMProtocolError(f"{cid}: expected.decision_status 非法")
        if not isinstance(case.get("mock_response"), dict):
            raise LLMProtocolError(f"{cid}: 缺少 mock_response")
        by_id[cid] = case

    if case_ids:
        requested = [str(item).strip() for item in case_ids if str(item).strip()]
        missing = [item for item in requested if item not in by_id]
        if missing:
            raise LLMProtocolError(f"指定的案例不存在：{missing}")
        wanted = set(requested)
        cases = [case for case in cases if case["id"] in wanted]
        if not cases:
            raise LLMProtocolError("没有选中任何案例")
    by_id = {case["id"]: case for case in cases}

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    if mode == "real":
        if not paid_authorized:
            raise LLMError("真实付费实验未授权：缺少 --i-know-this-costs-money")
        if not config.allow_paid:
            raise LLMError("真实付费实验未授权：配置 allow_paid 必须为 true")
        if config.provider == "mock":
            raise LLMError("真实模式不能使用 mock provider")
        if config.budget_yuan <= 0:
            raise LLMError("真实模式必须设置正数 budget_yuan")
        if not config.budget_ledger:
            raise LLMError(
                "真实模式必须设置稳定的 budget_ledger；不得因更换 --out 输出目录而重置授权预算"
            )
        gate = LLMGate(config, out_dir / "llm", transport=transport)
    else:
        if config.provider != "mock":
            raise LLMError("本轮只允许 mock 配置；真实调用请显式使用 real 模式并另行授权")
        responses = {cid: case["mock_response"] for cid, case in by_id.items()}
        gate = LLMGate(config, out_dir / "llm", transport=transport or ScriptedTransport(responses))

    try:
        (out_dir / "llm_config.json").write_text(
            json.dumps(config.public_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        preflight = gate.preflight()
        (out_dir / "llm_preflight.json").write_text(
            json.dumps(preflight, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        if not preflight["ok"]:
            raise LLMProtocolError("LLM 预检未通过，拒绝发起任何请求；见 llm_preflight.json")

        config_dir = Path(__file__).resolve().parents[2] / "config"
        # 规则组完全本地且有确定性，先跑完整组；模型组按顺序执行，遇到
        # 网络/协议/预算/门禁/计划异常立即停止，保留已完成记录。
        a_rows: list[GroupRun] = [_run_rules(case, config_dir, timer=rules_timer) for case in cases]
        b_rows: list[GroupRun] = []
        stopped: dict[str, Any] | None = None
        for case in cases:
            row = _run_llm(case, gate, config_dir, timer=llm_timer)
            b_rows.append(row)
            if mode == "real" and row.outcome in STOP_OUTCOMES:
                stopped = {
                    "case_id": row.case_id,
                    "outcome": row.outcome,
                    "error_code": row.error_code,
                    "error": row.error,
                    "completed_calls": len(b_rows),
                }
                break

        a_metrics = _summarize(a_rows, by_id)
        b_metrics = _summarize(b_rows, by_id)
        call_log = out_dir / "llm" / "calls.jsonl"
        real_calls = 0
        if mode != "mock" and call_log.is_file():
            real_calls = sum(1 for line in call_log.read_text(encoding="utf-8").splitlines() if line.strip())
        comparison = {
            "field_accuracy_delta": round(b_metrics["field_accuracy"] - a_metrics["field_accuracy"], 4),
            "field_accuracy_observed_delta": round(
                b_metrics["field_accuracy_observed"] - a_metrics["field_accuracy_observed"], 4
            ),
            "blocking_accuracy_delta": (
                None if a_metrics["blocking_accuracy"] is None or b_metrics["blocking_accuracy"] is None
                else round(b_metrics["blocking_accuracy"] - a_metrics["blocking_accuracy"], 4)
            ),
            "false_select_delta": b_metrics["false_select"] - a_metrics["false_select"],
            "false_block_delta": b_metrics["false_block"] - a_metrics["false_block"],
            "fabricated_fields_delta": (
                b_metrics["fabricated_fields"] - a_metrics["fabricated_fields"]
            ),
            "error_cases_delta": b_metrics["error_cases"] - a_metrics["error_cases"],
            "plan_completion_delta": (
                None if a_metrics["plan_completion_rate"] is None or b_metrics["plan_completion_rate"] is None
                else round(b_metrics["plan_completion_rate"] - a_metrics["plan_completion_rate"], 4)
            ),
            "avg_latency_delta_ms": round(b_metrics["avg_latency_ms"] - a_metrics["avg_latency_ms"], 3),
            "total_cost_delta_yuan": round(b_metrics["total_cost_yuan"] - a_metrics["total_cost_yuan"], 9),
        }
        result = {
            "meta": {
                "experiment": "V0.6.0-B requirement understanding",
                "base_commit": BASE_COMMIT,
                "generated_at": datetime.now().isoformat(timespec="seconds"),
                "mode": mode,
                "b_group": "B_llm",
                "b_mode": mode,
                "b_is_mock": mode == "mock",
                "real_calls": real_calls,
                "planned_cases": len(cases),
                "completed_cases": len(b_rows),
                "successful_cases": sum(
                    1 for row in b_rows if row.outcome not in ERROR_OUTCOMES
                ),
                "stopped_early": stopped is not None,
                "stop": stopped,
                "case_ids": [case["id"] for case in cases],
                "mock_is_oracle": mode == "mock",
                "cases_path": str(cases_path),
                "cases_sha256": _sha256_bytes(raw_bytes),
                "source_guard": "V0.6.1-text-provenance",
                "request_config_sha256": config.request_fingerprint(),
                "finish_reasons": dict(sorted(
                    Counter(row.finish_reason or "absent" for row in b_rows).items()
                )),
                "system_prompt_sha256": _sha256_text(SYSTEM_PROMPT_REQUIREMENT),
                "eval_prompt_sha256": _sha256_text(SYSTEM_PROMPT_REQUIREMENT + EXPERIMENT_PROMPT_SUFFIX),
                "caveat": (
                    "B 组为冻结 mock 响应；只验证协议/门禁/评分器/流程，不代表真实 LLM 增益。"
                    if mode == "mock" else
                    "真实付费实验；结果只对本轮冻结配置和案例有效。"
                ),
            },
            "groups": {
                "A_rules": {"mode": "rules", "metrics": a_metrics, "cases": [row.to_dict() for row in a_rows]},
                "B_llm": {"mode": mode, "metrics": b_metrics, "cases": [row.to_dict() for row in b_rows]},
            },
            "comparison": comparison,
        }
        (out_dir / "result.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (out_dir / "cases.jsonl").write_text(
            "\n".join(
                json.dumps(row.to_dict(), ensure_ascii=False)
                for row in (a_rows + b_rows)
            ) + "\n",
            encoding="utf-8",
        )
        _write_summary_markdown(out_dir / "summary.md", result)
        return result
    finally:
        gate.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="arrayboard-llm-eval")
    parser.add_argument("--cases", default=str(CASES_PATH))
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--config", required=True, help="LLM YAML 配置（不含密钥值）")
    parser.add_argument("--mode", choices=["mock", "real"], default="mock")
    parser.add_argument(
        "--case-ids",
        default=None,
        help="逗号分隔的案例 ID；用于先跑首个案例再跑剩余案例，避免重复计费",
    )
    parser.add_argument("--i-know-this-costs-money", action="store_true")
    args = parser.parse_args(argv)
    case_ids = None
    if args.case_ids:
        case_ids = [item.strip() for item in args.case_ids.split(",") if item.strip()]
    try:
        config_raw = yaml.safe_load(Path(args.config).read_text(encoding="utf-8")) or {}
        config = LLMConfig.from_mapping(config_raw)
        result = run_experiment(
            args.cases,
            args.out,
            config=config,
            mode=args.mode,
            paid_authorized=args.i_know_this_costs_money,
            case_ids=case_ids,
        )
    except Exception as exc:
        print(f"LLM 实验失败：{getattr(exc, 'code', 'LLM-999')} {exc}", file=sys.stderr)
        return 2
    a = result["groups"]["A_rules"]["metrics"]
    b = result["groups"]["B_llm"]["metrics"]
    print(f"cases={a['cases']} mode={result['meta']['mode']} real_calls={result['meta']['real_calls']}")
    print(f"A 字段={a['field_accuracy']:.4f} 语义阻断={a['blocking_accuracy']} 错误={a['error_cases']}")
    print(f"B 字段={b['field_accuracy']:.4f} 语义阻断={b['blocking_accuracy']} 错误={b['error_cases']}")
    print(f"输出：{args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
