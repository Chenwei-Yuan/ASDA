"""用历史模型的原始响应做离线回放，检验新集成版本（V0.7.0）。

不发起任何网络请求：输入是历史 ``result.json`` 里每例保存的 ``raw``（模型已经返回、并通过
来源审计与预检的 JSON）与 ``requirement.unconfirmed``（当时决策实际使用的待确认字段），
用当前代码重新走“阵列规模冲突检测 → 决策 → 计划”并打分。

注意：保存下来的 ``raw`` 是**来源审计之后**的版本，所以回放**不重复调用**
``sanitize_model_mapping``；待确认字段直接取 ``requirement.unconfirmed``，与当时决策输入一致。
这样回放只检验 V0.7.0 相对历史版本的判定层变化，不虚构解析层结论。

用法::

    python scripts/replay_llm_runs.py \
        --cases experiments/llm_v060/cases_ext.yaml \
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


def load_cases(path: Path) -> dict[str, dict[str, Any]]:
    payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {str(case["id"]): case for case in payload.get("cases", [])}


def replay_row(row: dict[str, Any], case: dict[str, Any], config_dir: Path) -> GroupRun:
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else None
    text = row.get("text") or case.get("text", "")
    stored = row.get("requirement") if isinstance(row.get("requirement"), dict) else None
    pending = tuple((stored or {}).get("unconfirmed") or ())
    requirement, status, topology, plan_ok, reasons, plan_error, outcome = _decision_and_plan(
        raw,
        source=f"replay:{case['id']}",
        config_dir=config_dir,
        pending_fields=pending,
        forced_block=array_size_conflict(text),
        case_text=text,
    )
    field_matches, fabricated = _field_compare(
        raw, case["expected"]["fields"], case["expected"].get("forbidden_fields")
    )
    return GroupRun(
        group="B_replay",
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
        source_audit={
            "checked": True,
            "removed_fields": [],
            "mismatched_fields": [],
            "pending_fields": list(pending),
            "preflight_reasons": [],
            "replay": True,
        },
    )


def replay_run(name: str, run_dir: Path, cases: dict[str, dict[str, Any]], config_dir: Path) -> dict[str, Any]:
    result = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
    old_rows = {row["case_id"]: row for row in result["groups"]["B_llm"]["cases"]}
    rows: list[GroupRun] = []
    changes: list[dict[str, Any]] = []
    for case_id, case in cases.items():
        old = old_rows.get(case_id)
        if old is None:
            continue
        new_row = replay_row(old, case, config_dir)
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
                }
            )
    metrics = _summarize(rows, cases) if rows else {}
    return {"run": name, "dir": str(run_dir), "metrics": metrics, "changes": changes}


def render(data: dict[str, Any], cases_path: Path) -> str:
    a = data["a_new"]["metrics"]
    lines = [
        "# 历史模型响应离线回放（V0.7.0 集成线）",
        "",
        f"> 脚本：`scripts/replay_llm_runs.py`；案例集：`{cases_path}`；`cost=0`，未调用任何模型。",
        "> 回放只重跑 V0.7.0 的判定层（规模冲突检测 + 决策 + 计划），不重复来源审计；",
        "> 待确认字段取自历史 `requirement.unconfirmed`，与当时决策输入一致。",
        "",
        "## 新代码下的规则基线（17 例，A 组重跑）",
        "",
        "| 指标 | 数值 |",
        "|---|---|",
        f"| 字段准确率 | {a.get('field_accuracy')}（{a.get('field_ok')}/{a.get('field_total')}） |",
        f"| 硬阻断正确 | {a.get('blocked_correct')}/{a.get('blocking_cases')} |",
        f"| 待确认正确 | {a.get('confirmation_correct')}/{a.get('confirmation_cases')} |",
        f"| 错误放行 | {a.get('false_select')} |",
        f"| 误阻断 | {a.get('false_block')} |",
        f"| 计划完成率 | {a.get('plan_completion_rate')} |",
        "",
        "## 每个模型的回放结果",
        "",
        "| run | 字段准确率 | 错误放行 | 误阻断 | 判定变化例数 |",
        "|---|---|---|---|---|",
    ]
    for run in data["runs"]:
        metrics = run["metrics"]
        lines.append(
            f"| {run['run']} | {metrics.get('field_accuracy')} | {metrics.get('false_select')} "
            f"| {metrics.get('false_block')} | {len(run['changes'])} |"
        )
    lines += ["", "## 判定变化明细", ""]
    for run in data["runs"]:
        lines.append(f"### {run['run']}（{len(run['changes'])} 例变化）")
        lines.append("")
        if not run["changes"]:
            lines.append("- 无变化：新代码在同一份 raw 上给出与历史一致的判定。")
            lines.append("")
            continue
        for change in run["changes"]:
            lines.append(
                f"- {change['case_id']}：{change['old_status']}（plan={change['old_plan_ok']}）→ "
                f"{change['new_status']}（plan={change['new_plan_ok']}）；期望 {change['expected_status']}；"
                f"理由 {change['reason']}"
            )
        lines.append("")
    lines += [
        "## 判定口径",
        "",
        "- 回放的 `raw` 是历史 `result.json` 保存的、来源审计之后的模型输出，没有重新调用模型。",
        "- V0.7.0 判定层比历史运行多了文本层阵列规模冲突检测（`array_size_conflict`）；",
        "  因此历史上的错误放行（C07 类）应当转为 `blocked`，而不是维持 `selected`。",
        "- 变化只允许“错误放行 → 阻断”“过度阻断 → 选择/待确认”两个方向；出现反方向视为回放",
        "  发现的新缺陷，需要回到代码排查后再写结论。",
        "- 历史运行里 C09 由 `preflight` 拦截（文本即含 CD4067），A 组规则基线当时漏放行，",
        "  这条差异由 `parse_requirement_rules` 的架构门禁补齐，不回放模型侧。",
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

    print(json.dumps({
        "a_new": {k: a_new["metrics"].get(k) for k in (
            "field_accuracy", "field_ok", "field_total", "blocked_correct", "blocking_cases", "false_select")},
        "runs": {run["run"]: {"field_accuracy": run["metrics"].get("field_accuracy"),
                              "false_select": run["metrics"].get("false_select"),
                              "changes": len(run["changes"])} for run in runs},
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
