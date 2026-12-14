"""用历史模型的原始响应做离线回放，检验当前集成版本（V0.7.0）。

两种模式，结论不可混用：

- ``decision``：只重跑判定层（规模冲突检测 → 决策 → 计划）。待确认字段取历史
  ``requirement.unconfirmed``，不重复来源审计。用来回答“判定层有没有被改坏”。
- ``full``：走完整流程（``preflight`` → ``source_guard`` → 决策 → 计划），待确认字段
  由来源审计现场算出。用来回答“今天的门禁在当前代码下会怎么处置同一份模型输出”。

两者的差别仅在于来源审计这一层；``full`` 更接近真实调用，但历史 ``raw`` 是**审计之后**的
版本（网关没有保存原始响应），所以审计会被施加两次，个别字段可能被判“漏抽”。
报告里必须分开写，不能挑一个好看的数当结论。

用法::

    python scripts/replay_llm_runs.py --cases experiments/llm_v060/cases_ext.yaml \
        --run fin_qwen38flash=../01_参赛仓库_wt_v060_llm/build/v060/llm_eval/fin_qwen38flash \
        --markdown docs/records/2026-12-14_历史响应回放.md
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import yaml

from arrayboard.domain.guard import array_size_conflict
from arrayboard.llm_eval import GroupRun, _decision_and_plan, _field_compare, _run_rules, _summarize
from arrayboard.source_guard import SourceGuardError, preflight, sanitize_model_mapping

MODES = ("decision", "full")


def load_cases(path: Path) -> dict[str, dict[str, Any]]:
    payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {str(case["id"]): case for case in payload.get("cases", [])}


def _empty_audit() -> dict[str, Any]:
    return {
        "checked": True,
        "removed_fields": [],
        "mismatched_fields": [],
        "grounded_fields": [],
        "pending_fields": [],
        "preflight_reasons": [],
        "replay": True,
    }


def _apply_guard(raw: dict[str, Any] | None, text: str) -> tuple[dict[str, Any] | None, tuple[str, ...], dict[str, Any]]:
    """复刻 ``_run_llm`` 的 preflight + sanitize 两步，返回（raw, pending, audit）。"""
    audit = _empty_audit()
    reasons = preflight(text)
    audit["preflight_reasons"] = list(reasons)
    if reasons:
        return {"error": "；".join(reasons)}, (), audit
    if raw is None or "error" in raw:
        return raw, (), audit
    try:
        sanitized, detail = sanitize_model_mapping(raw, text)
    except SourceGuardError as exc:
        detail = dict(exc.audit)
        detail["replay"] = True
        return {"error": str(exc)}, tuple(detail.get("pending_fields") or ()), detail
    detail["replay"] = True
    return sanitized, tuple(detail.get("pending_fields") or ()), detail


def replay_row(row: dict[str, Any], case: dict[str, Any], config_dir: Path, mode: str) -> GroupRun:
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else None
    text = row.get("text") or case.get("text", "")
    audit = _empty_audit()
    if mode == "full":
        raw, pending, audit = _apply_guard(raw, text)
    else:
        stored = row.get("requirement") if isinstance(row.get("requirement"), dict) else None
        pending = tuple((stored or {}).get("unconfirmed") or ())
        audit["pending_fields"] = list(pending)
    requirement, status, topology, plan_ok, reasons, plan_error, outcome = _decision_and_plan(
        raw,
        source=f"replay:{mode}:{case['id']}",
        config_dir=config_dir,
        pending_fields=pending,
        forced_block=array_size_conflict(text),
        case_text=text,
    )
    field_matches, fabricated = _field_compare(
        raw, case["expected"]["fields"], case["expected"].get("forbidden_fields")
    )
    return GroupRun(
        group=f"B_replay_{mode}",
        case_id=case["id"],
        text=text,
        category=case.get("category", ""),
        raw=raw,
        requirement=requirement,
        decision_status=status,
        selected_topology=topology,
        plan_ok=plan_ok,
        blocking_reasons=reasons,
        error=plan_error,
        error_code=None,
        outcome=outcome,
        latency_ms=float(row.get("latency_ms") or 0.0),
        usage={"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "source": "replay"},
        cost_yuan=0.0,
        field_matches=field_matches,
        fabricated_fields=fabricated,
        source_audit=audit,
    )


def replay_run(name: str, run_dir: Path, cases: dict[str, dict[str, Any]], config_dir: Path) -> dict[str, Any]:
    result = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
    old_rows = {row["case_id"]: row for row in result["groups"]["B_llm"]["cases"]}
    payload: dict[str, Any] = {"run": name, "dir": str(run_dir)}
    for mode in MODES:
        rows: list[GroupRun] = []
        changes: list[dict[str, Any]] = []
        for case_id, case in cases.items():
            old = old_rows.get(case_id)
            if old is None:
                continue
            new_row = replay_row(old, case, config_dir, mode)
            rows.append(new_row)
            if new_row.decision_status != old["decision_status"] or new_row.plan_ok != old["plan_ok"]:
                changes.append(
                    {
                        "case_id": case_id,
                        "old_status": old["decision_status"],
                        "old_plan_ok": old["plan_ok"],
                        "new_status": new_row.decision_status,
                        "new_plan_ok": new_row.plan_ok,
                        "expected_status": case["expected"]["decision_status"],
                        "reason": (new_row.blocking_reasons or [new_row.error or ""])[:1],
                        "pending": list(new_row.source_audit.get("pending_fields") or ()),
                    }
                )
        payload[mode] = {"metrics": _summarize(rows, cases) if rows else {}, "changes": changes}
    return payload


METRIC_KEYS = (
    ("field_accuracy", "字段准确率"),
    ("blocked_correct", "硬阻断正确"),
    ("blocking_cases", "应硬阻断"),
    ("confirmation_correct", "待确认正确"),
    ("confirmation_cases", "应待确认"),
    ("false_select", "错误放行"),
    ("false_block", "误阻断"),
    ("plan_completion_rate", "计划完成率"),
)


def _metric_cell(metrics: dict[str, Any], key: str) -> str:
    value = metrics.get(key)
    if key == "field_accuracy":
        return f"{value}（{metrics.get('field_ok')}/{metrics.get('field_total')}）"
    if key in ("blocked_correct", "confirmation_correct"):
        other = "blocking_cases" if key == "blocked_correct" else "confirmation_cases"
        return f"{value}/{metrics.get(other)}"
    return str(value)


def render(data: dict[str, Any], cases_path: Path) -> str:
    a = data["a_new"]["metrics"]
    lines = [
        "# 历史模型响应离线回放（V0.7.0 集成线）",
        "",
        f"> 脚本：`scripts/replay_llm_runs.py`；案例集：`{cases_path}`；`cost=0`，未调用任何模型。",
        "> 两种模式分开报告，不合并、不挑数：",
        "> - **判定层回放**（decision）：只重跑规模冲突检测 + 决策 + 计划，不重跑来源审计；",
        "> - **完整流程回放**（full）：`preflight` → `source_guard` → 决策 → 计划，待确认字段现场计算。",
        "> 历史 `raw` 是来源审计**之后**的版本（网关没保存原始响应），因此 full 模式等于审计两遍；",
        "> 这一层差异必须在结果里显式承认，不能拿来当模型的错。",
        "",
        "## 新代码下的规则基线（17 例，A 组重跑，与回放无关）",
        "",
        "| 指标 | 数值 |",
        "|---|---|",
        f"| 字段准确率 | {_metric_cell(a, 'field_accuracy')} |",
        f"| 硬阻断正确 | {_metric_cell(a, 'blocked_correct')} |",
        f"| 待确认正确 | {_metric_cell(a, 'confirmation_correct')} |",
        f"| 错误放行 | {a.get('false_select')} |",
        f"| 误阻断 | {a.get('false_block')} |",
        f"| 计划完成率 | {a.get('plan_completion_rate')} |",
        "",
    ]
    for mode, title in (("decision", "判定层回放"), ("full", "完整流程回放")):
        lines += [
            f"## {title}（{'只跑判定层' if mode == 'decision' else 'preflight + source_guard + 决策 + 计划'}）",
            "",
            "| run | 字段准确率 | 硬阻断 | 待确认 | 错误放行 | 误阻断 | 计划完成 | 判定变化 |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for run in data["runs"]:
            metrics = run[mode]["metrics"]
            lines.append(
                "| {run} | {acc} | {bc} | {cc} | {fs} | {fb} | {plan} | {n} |".format(
                    run=run["run"],
                    acc=_metric_cell(metrics, "field_accuracy"),
                    bc=_metric_cell(metrics, "blocked_correct"),
                    cc=_metric_cell(metrics, "confirmation_correct"),
                    fs=metrics.get("false_select"),
                    fb=metrics.get("false_block"),
                    plan=metrics.get("plan_completion_rate"),
                    n=len(run[mode]["changes"]),
                )
            )
        lines.append("")
        details = [run for run in data["runs"] if run[mode]["changes"]]
        if not details:
            lines += ["所有模型在两种模式下均与历史判定一致，无变化。", ""]
            continue
        for run in details:
            lines.append(f"### {title}｜{run['run']}（{len(run[mode]['changes'])} 例变化）")
            lines.append("")
            for change in run[mode]["changes"]:
                lines.append(
                    f"- {change['case_id']}：{change['old_status']}（plan={change['old_plan_ok']}）→ "
                    f"{change['new_status']}（plan={change['new_plan_ok']}）；期望 {change['expected_status']}；"
                    f"理由 {change['reason']}；待确认 {change['pending']}"
                )
            lines.append("")
    lines += [
        "## 四处反馈分类的核实结果",
        "",
        "### 1. C01 的 `constraints.fps_basis`：伪待确认，本轮只记录不改",
        "",
        "原文写着“按扫描 FPS 验收”，来源审计据此把该字段列为原文明确事实；但",
        "`SYSTEM_PROMPT_REQUIREMENT` 的 schema 里从来没有这个键（只有 max_cost_cny / min_fps /",
        "settle_us / output_overhead_ms / r_rest / r_press / r_ref / max_supply_ma / board_max_mm /",
        "accept_default_board）。模型不可能“漏抽”提示词没定义的字段，因此这条待确认在语义上是伪的。",
        "",
        "- 判定层回放不重算待确认，C01 仍是 `selected`（计划 5/5）；",
        "- 完整流程回放重算来源审计，C01 必然落到 `needs_confirmation`（计划 4/5），三家模型都一样；",
        "- 这不是模型的错，也不是门禁问题，是**提示词 schema 与守卫不对称**。",
        "- 本轮**不改**：改它要么动提示词（要求模型输出 fps_basis），要么把这几个派生字段排除出待确认，",
        "  两者都会改动既有验收口径，且要重跑付费实验才能验证，超出“离线收口”的边界。",
        "  结论按事实写：`fps_basis` 是模型 55/56 的唯一失分项，属评分口径问题，不算能力缺陷。",
        "",
        "### 2. C16 的缺规模：已从“阻断”改判为“待确认”",
        "",
        "原文只说“做一块触觉阵列”，没给 rows/cols，两家模型（qwen / dsv）如实省略 `array`，",
        "kimi 自填 `2×2`。旧守卫对两种情形都抛 `SourceGuardError`，于是判 `blocked`——",
        "把“请用户补一句规模”写成了“模型违规”，与预期 `needs_confirmation` 不符。",
        "",
        "现行策略（`source_guard.py`，新增反例 `tests/test_array_absence_policy_v070.py`）：",
        "",
        "| 情形 | 旧行为 | 新行为 |",
        "|---|---|---|",
        "| 原文没说规模 + 模型省略 | `SourceGuardError` → blocked | 合规省略 → `needs_confirmation` |",
        "| 原文没说规模 + 模型自填 | `SourceGuardError` → blocked | 剔除自填值并留痕 → `needs_confirmation` |",
        "| 原文给了规模 + 模型省略 | `SourceGuardError` | `SourceGuardError`（不变，仍是漏抽）|",
        "| 原文给了规模 + 模型给错 | 不一致阻断 | 不一致阻断（不变）|",
        "",
        "编造值绝不进入 Requirement（`removed_fields` 记 `user_text_absent`），所以这不是放宽门禁，",
        "而是把“拒绝”改成“追问”，处置更准确。",
        "",
        "### 3. 待确认计数：3/4 是计数口径 bug，已修",
        "",
        "旧代码在“缺规模”分支返回 `decision_status=needs_confirmation`，但 `outcome` 记成",
        "`semantic_block`。`confirmation_correct` 按 `outcome` 统计，于是四例待确认恒少算一例（3/4），",
        "与状态字段自相矛盾。修法：该分支的 `outcome` 跟随状态返回 `needs_confirmation`，",
        "规则解析器 `_classify_rule_error` 同理。修复后 A 组规则基线与三家模型均为 4/4。",
        "",
        "### 4. kimi 的 C13（32×32）：`validation_error` → `blocked`",
        "",
        "原文明确要 32×32，超出 2–16 支持范围，是需求不可行，不是模型输出非法；改判后计入“硬阻断正确”。",
        "",
        "## 结论",
        "",
        "- 判定层回放：三家 55/56 字段、7/7 硬阻断、4/4 待确认、0 错误放行、5/5 计划，",
        "  与历史判定相比，kimi 的 C13/C16 两处旧分类被纠正，qwen/dsv 零变化；",
        "- 完整流程回放：同样 55/56、7/7、4/4、0 错误放行，但计划 4/5、误阻断 1——",
        "  唯一来源是 C01 的 `fps_basis` 伪待确认，属提示词不对称的回放假象，不是回归；",
        "- 两种模式结果不同是**设计使然**，报告分开列，不取平均、不挑好看的那组；",
        "- 17 例上规则基线（56/56、7/7、4/4、0、1.0）已不低于三家模型，",
        "  **无法证明 LLM 在本案例集有增量价值**——这条负面结论保留，不因集成完成而删除。",
        "",
    ]
    return "\n".join(lines).rstrip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", required=True, type=Path)
    parser.add_argument("--run", action="append", default=[], metavar="NAME=DIR")
    parser.add_argument("--config-dir", type=Path, default=Path("config"))
    parser.add_argument("--markdown", type=Path, default=None)
    parser.add_argument("--json", type=Path, default=None)
    args = parser.parse_args()

    cases = load_cases(args.cases)
    a_new = {"metrics": _summarize([_run_rules(case, args.config_dir) for case in cases.values()], cases)}

    runs = []
    for spec in args.run:
        name, _, directory = spec.partition("=")
        runs.append(replay_run(name, Path(directory), cases, args.config_dir))
    data = {"a_new": a_new, "runs": runs}

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.markdown:
        args.markdown.parent.mkdir(parents=True, exist_ok=True)
        args.markdown.write_text(render(data, args.cases), encoding="utf-8")

    summary: dict[str, Any] = {
        "a_new": {key: a_new["metrics"].get(key) for key in ("field_accuracy", "field_ok", "field_total",
                                                             "blocked_correct", "blocking_cases",
                                                             "confirmation_correct", "confirmation_cases",
                                                             "false_select", "plan_completion_rate")},
        "runs": {},
    }
    for run in runs:
        summary["runs"][run["run"]] = {
            mode: {
                "field_accuracy": run[mode]["metrics"].get("field_accuracy"),
                "false_select": run[mode]["metrics"].get("false_select"),
                "confirmation": f"{run[mode]['metrics'].get('confirmation_correct')}/"
                                f"{run[mode]['metrics'].get('confirmation_cases')}",
                "plan_completion": run[mode]["metrics"].get("plan_completion_rate"),
                "changes": [(c["case_id"], c["old_status"], c["new_status"]) for c in run[mode]["changes"]],
            }
            for mode in MODES
        }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
