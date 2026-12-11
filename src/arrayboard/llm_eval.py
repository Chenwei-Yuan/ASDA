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
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from .agent import SYSTEM_PROMPT_REQUIREMENT, parse_requirement_rules
from .domain.decision import DecisionEngine
from .domain.knowledge import DomainError, KnowledgeBase
from .domain.pipeline import build_plan_from_decision
from .domain.requirements import Requirement, requirement_from_mapping
from .llm import (
    LLMConfig,
    LLMError,
    LLMGate,
    LLMProtocolError,
    ScriptedTransport,
)
from .spec import SpecError


BASE_COMMIT = "982b01b"
EXPERIMENT_PROMPT_SUFFIX = """

实验附加规则（只用于 V0.6.0-B 对照）：
- 如果用户明确要求不支持的宿主（ESP32/STM32 等）、不支持的架构（CD4067/TIA/任意通用电路），
  或阵列规模自相矛盾，输出 {"error": "简短原因"}，不要猜测，不要选一个数字硬填。
- 只输出 JSON 对象；不要输出 Markdown、解释或代码围栏。
"""

CASES_PATH = Path(__file__).resolve().parents[2] / "experiments" / "llm_v060" / "cases.yaml"
DEFAULT_OUT = Path("build") / "v060" / "llm_eval" / "mock"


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
    latency_ms: float
    usage: dict[str, Any]
    cost_yuan: float
    field_matches: list[dict[str, Any]]
    fabricated_fields: list[str]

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
            "latency_ms": self.latency_ms,
            "usage": self.usage,
            "cost_yuan": self.cost_yuan,
            "field_matches": self.field_matches,
            "fabricated_fields": list(self.fabricated_fields),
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
) -> tuple[Requirement | None, str, str | None, bool, list[str], str | None]:
    if raw is None:
        return None, "parse_error", None, False, [], "raw 为空"
    if "error" in raw:
        return None, "blocked", None, False, [str(raw["error"])], f"model_error: {raw['error']}"
    try:
        requirement = requirement_from_mapping(raw, source=source)
    except DomainError as exc:
        return None, "validation_error", None, False, [str(exc)], str(exc)

    result = DecisionEngine(KnowledgeBase.load()).evaluate(requirement)
    plan_ok = False
    error: str | None = None
    if result.status == "selected":
        try:
            plan, consistency = build_plan_from_decision(
                result, requirement, config_dir=config_dir
            )
            plan_ok = bool(consistency.ok)
            if not plan_ok:
                error = "DesignPlan 与决策不一致"
        except DomainError as exc:
            error = f"DesignPlan 生成失败：{exc}"
    return (
        requirement,
        result.status,
        result.selected_topology,
        plan_ok,
        list(result.blocking_reasons),
        error,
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


def _run_rules(case: dict[str, Any], config_dir: Path) -> GroupRun:
    started = time.perf_counter()
    error: str | None = None
    raw: dict[str, Any] | None = None
    try:
        raw = parse_requirement_rules(case["text"])
    except (SpecError, DomainError) as exc:
        error = str(exc)
    latency_ms = round((time.perf_counter() - started) * 1000, 3)
    requirement, status, topology, plan_ok, reasons, plan_error = _decision_and_plan(
        raw, source=f"case:{case['id']}:rules", config_dir=config_dir
    )
    if error and plan_error is None:
        plan_error = error
    field_matches, fabricated = _field_compare(
        raw, case["expected"]["fields"], case["expected"].get("forbidden_fields")
    )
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
        latency_ms=latency_ms,
        usage={"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "source": "none"},
        cost_yuan=0.0,
        field_matches=field_matches,
        fabricated_fields=fabricated,
    )


def _run_llm(case: dict[str, Any], gate: LLMGate, config_dir: Path) -> GroupRun:
    started = time.perf_counter()
    error: str | None = None
    raw: dict[str, Any] | None = None
    usage: dict[str, Any] = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "source": "none"}
    cost = 0.0
    try:
        result = gate.parse_requirement(
            case["text"],
            SYSTEM_PROMPT_REQUIREMENT + EXPERIMENT_PROMPT_SUFFIX,
            case_id=case["id"],
        )
        raw = result.data
        usage = result.usage.to_dict()
        cost = result.cost_yuan
        if result.status == "model_error":
            error = str(raw.get("error", "model_error"))
    except (LLMError, LLMProtocolError) as exc:
        error = f"{getattr(exc, 'code', 'LLM-999')}: {exc}"
    latency_ms = round((time.perf_counter() - started) * 1000, 3)
    requirement, status, topology, plan_ok, reasons, plan_error = _decision_and_plan(
        raw, source=f"case:{case['id']}:llm_mock", config_dir=config_dir
    )
    if error and plan_error is None:
        plan_error = error
    field_matches, fabricated = _field_compare(
        raw, case["expected"]["fields"], case["expected"].get("forbidden_fields")
    )
    return GroupRun(
        group="B_llm_mock",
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
        latency_ms=latency_ms,
        usage=usage,
        cost_yuan=cost,
        field_matches=field_matches,
        fabricated_fields=fabricated,
    )


def _summarize(rows: list[GroupRun], cases: dict[str, dict[str, Any]]) -> dict[str, Any]:
    field_total = sum(len(row.field_matches) for row in rows)
    field_ok = sum(1 for row in rows for m in row.field_matches if m["ok"])
    blocked_required = [row for row in rows if cases[row.case_id]["expected"]["decision_status"] != "selected"]
    selected_required = [row for row in rows if cases[row.case_id]["expected"]["decision_status"] == "selected"]
    blocked_correct = sum(1 for row in blocked_required if row.decision_status != "selected")
    false_select = sum(1 for row in blocked_required if row.decision_status == "selected")
    false_block = sum(1 for row in selected_required if row.decision_status != "selected")
    plan_ok = sum(1 for row in selected_required if row.plan_ok)
    topology_ok = sum(
        1 for row in selected_required
        if row.decision_status == "selected"
        and row.selected_topology == cases[row.case_id]["expected"].get("selected_topology")
    )
    return {
        "cases": len(rows),
        "field_total": field_total,
        "field_ok": field_ok,
        "field_accuracy": round(field_ok / field_total, 4) if field_total else 0.0,
        "blocking_cases": len(blocked_required),
        "blocked_correct": blocked_correct,
        "blocking_accuracy": round(blocked_correct / len(blocked_required), 4) if blocked_required else None,
        "false_select": false_select,
        "false_select_rate": round(false_select / len(blocked_required), 4) if blocked_required else None,
        "selected_expected": len(selected_required),
        "selected_actual": sum(1 for row in rows if row.decision_status == "selected"),
        "false_block": false_block,
        "plan_ok": plan_ok,
        "plan_completion_rate": round(plan_ok / len(selected_required), 4) if selected_required else None,
        "topology_ok": topology_ok,
        "fabricated_fields": sum(len(row.fabricated_fields) for row in rows),
        "avg_latency_ms": round(sum(row.latency_ms for row in rows) / len(rows), 3) if rows else 0.0,
        "total_cost_yuan": round(sum(row.cost_yuan for row in rows), 9),
        "total_tokens": sum(int(row.usage.get("total_tokens") or 0) for row in rows),
    }


def _write_summary_markdown(path: Path, result: dict[str, Any]) -> None:
    lines = [
        "# V0.6.0-B 需求理解对照实验（Mock）",
        "",
        f"> 生成时间：{result['meta']['generated_at']} · 基线：{result['meta']['base_commit']} · 真实调用：0",
        "",
        "**注意：B 组是冻结的 mock 响应，只验证协议、门禁、评分器和实验流程；不能当作真实 LLM 增益证据。**",
        "",
        "| 指标 | A 规则解析 | B LLM Mock | 差值（B-A） |",
        "|---|---:|---:|---:|",
    ]
    a = result["groups"]["A_rules"]["metrics"]
    b = result["groups"]["B_llm_mock"]["metrics"]
    for key, label, fmt in (
        ("field_accuracy", "字段提取正确率", "{:.4f}"),
        ("blocking_accuracy", "错误阻断正确率", "{:.4f}"),
        ("false_select", "错误放行数", "{}"),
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
        lines.append(f"| {label} | {fmt.format(av) if isinstance(av, (int, float)) else 'n/a'} | "
                     f"{fmt.format(bv) if isinstance(bv, (int, float)) else 'n/a'} | {delta} |")
    lines += [
        "",
        "## 逐例结果",
        "",
        "| 案例 | 类别 | A 状态 | A 字段 | B 状态 | B 字段 | B 计划 |",
        "|---|---|---|---:|---|---:|---|",
    ]
    by_id_a = {row["case_id"]: row for row in result["groups"]["A_rules"]["cases"]}
    for row_b in result["groups"]["B_llm_mock"]["cases"]:
        row_a = by_id_a[row_b["case_id"]]
        a_fields = sum(1 for m in row_a["field_matches"] if m["ok"])
        b_fields = sum(1 for m in row_b["field_matches"] if m["ok"])
        total = len(row_b["field_matches"])
        lines.append(
            f"| {row_b['case_id']} | {row_b['category']} | {row_a['decision_status']} | "
            f"{a_fields}/{total} | {row_b['decision_status']} | {b_fields}/{total} | "
            f"{'yes' if row_b['plan_ok'] else 'no'} |"
        )
    lines += [
        "",
        "## 边界",
        "",
        "- 本轮没有真实 API 请求，不能计算真实模型成本或真实增益。",
        "- 真实实验必须另行授权，并使用冻结的 cases.yaml、prompt 哈希和预算账本。",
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

    if mode == "real":
        if not paid_authorized:
            raise LLMError("真实付费实验未授权：缺少 --i-know-this-costs-money")
        if not config.allow_paid:
            raise LLMError("真实付费实验未授权：配置 allow_paid 必须为 true")
        if config.provider == "mock":
            raise LLMError("真实模式不能使用 mock provider")
        if config.budget_yuan <= 0:
            raise LLMError("真实模式必须设置正数 budget_yuan")
        gate = LLMGate(config, Path(out_dir) / "llm")
    else:
        if config.provider != "mock":
            raise LLMError("本轮只允许 mock 配置；真实调用请显式使用 real 模式并另行授权")
        responses = {cid: case["mock_response"] for cid, case in by_id.items()}
        gate = LLMGate(config, Path(out_dir) / "llm", transport=ScriptedTransport(responses))

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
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
    a_rows: list[GroupRun] = []
    b_rows: list[GroupRun] = []
    for case in cases:
        a_rows.append(_run_rules(case, config_dir))
        b_rows.append(_run_llm(case, gate, config_dir))

    a_metrics = _summarize(a_rows, by_id)
    b_metrics = _summarize(b_rows, by_id)
    call_log = out_dir / "llm" / "calls.jsonl"
    real_calls = 0
    if mode != "mock" and call_log.is_file():
        real_calls = sum(1 for line in call_log.read_text(encoding="utf-8").splitlines() if line.strip())
    comparison = {
        "field_accuracy_delta": round(b_metrics["field_accuracy"] - a_metrics["field_accuracy"], 4),
        "false_select_delta": b_metrics["false_select"] - a_metrics["false_select"],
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
            "real_calls": real_calls,
            "mock_is_oracle": mode == "mock",
            "cases_path": str(cases_path),
            "cases_sha256": _sha256_bytes(raw_bytes),
            "system_prompt_sha256": _sha256_text(SYSTEM_PROMPT_REQUIREMENT),
            "eval_prompt_sha256": _sha256_text(SYSTEM_PROMPT_REQUIREMENT + EXPERIMENT_PROMPT_SUFFIX),
            "caveat": (
                "B 组为冻结 mock 响应；只验证协议/门禁/评分器/流程，不代表真实 LLM 增益。"
                if mode == "mock" else
                "真实付费实验；结果只对本轮冻结配置和案例有效。"
            ),
        },
        "groups": {
            "A_rules": {"metrics": a_metrics, "cases": [row.to_dict() for row in a_rows]},
            "B_llm_mock": {"metrics": b_metrics, "cases": [row.to_dict() for row in b_rows]},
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="arrayboard-llm-eval")
    parser.add_argument("--cases", default=str(CASES_PATH))
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--config", required=True, help="LLM YAML 配置（不含密钥值）")
    parser.add_argument("--mode", choices=["mock", "real"], default="mock")
    parser.add_argument("--i-know-this-costs-money", action="store_true")
    args = parser.parse_args(argv)
    try:
        config_raw = yaml.safe_load(Path(args.config).read_text(encoding="utf-8")) or {}
        config = LLMConfig.from_mapping(config_raw)
        result = run_experiment(
            args.cases,
            args.out,
            config=config,
            mode=args.mode,
            paid_authorized=args.i_know_this_costs_money,
        )
    except Exception as exc:
        print(f"LLM 实验失败：{getattr(exc, 'code', 'LLM-999')} {exc}", file=sys.stderr)
        return 2
    a = result["groups"]["A_rules"]["metrics"]
    b = result["groups"]["B_llm_mock"]["metrics"]
    print(f"cases={a['cases']} mode={result['meta']['mode']} real_calls={result['meta']['real_calls']}")
    print(f"A 字段={a['field_accuracy']:.4f} 错误放行={a['false_select']} 计划={a['plan_completion_rate']}")
    print(f"B 字段={b['field_accuracy']:.4f} 错误放行={b['false_select']} 计划={b['plan_completion_rate']}")
    print(f"输出：{args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
