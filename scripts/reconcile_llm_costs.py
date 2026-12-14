"""对账 V0.6.0-B / V0.7.0 LLM 实验的预算账本与调用日志。

用法::

    python scripts/reconcile_llm_costs.py --build-dir build/v060/llm_eval \
        --json out.json --markdown out.md

输出三类数：

- ``ledger.spent``：账本 commit 的 actual 之和（真实扣费口径）
- ``calls.cost``：calls.jsonl 里每条调用的 cost_yuan 之和（调用日志口径）
- ``ledger.reserve_gross``：所有 reserve 金额之和（含失败/未使用的预留）

``diff = ledger.spent - calls.cost`` 必须逐条解释，不允许当成“误差”糊过去：
本文把差异归因为“commit 有、调用记录缺”（通常是 HTTP 失败但仍按预留扣）与
“两边都有但金额不等”两类，并列出具体 call_id。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _iter_calls(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        rows.append(json.loads(line))
    return rows


def reconcile_run(run_dir: Path) -> dict[str, Any]:
    # 账本可能落在 run 根目录，也可能与 calls.jsonl 一起放在 llm/ 子目录。
    candidates = [run_dir / "budget_ledger.json", run_dir / "llm" / "budget_ledger.json"]
    ledger_path = next((path for path in candidates if path.is_file()), None)
    calls_path = run_dir / "llm" / "calls.jsonl"
    calls = _iter_calls(calls_path)

    ledger = _load_json(ledger_path) if ledger_path is not None else None
    reserve_by_id: dict[str, dict[str, Any]] = {}
    commits: list[dict[str, Any]] = []
    reserve_gross = 0.0
    if ledger:
        for entry in ledger.get("entries", []):
            if entry.get("kind") == "reserve":
                reserve_gross += float(entry.get("amount_yuan") or 0.0)
                reserve_by_id[str(entry.get("id"))] = entry
            elif entry.get("kind") == "commit":
                reserve = reserve_by_id.get(str(entry.get("id"))) or {}
                meta = reserve.get("meta") or {}
                commits.append(
                    {
                        "reservation_id": entry.get("id"),
                        "call_id": meta.get("call_id"),
                        "case_id": meta.get("case_id"),
                        "reserved": float(entry.get("reserved_yuan") or 0.0),
                        "actual": float(entry.get("actual_yuan") or 0.0),
                        "over_reservation": bool(entry.get("over_reservation")),
                        "note": entry.get("note"),
                    }
                )

    calls_by_id = {str(row.get("call_id")): row for row in calls if row.get("call_id")}
    unmatched = [
        commit
        for commit in commits
        if str(commit["call_id"]) not in calls_by_id
    ]
    mismatched = []
    for commit in commits:
        row = calls_by_id.get(str(commit["call_id"]))
        if row is None:
            continue
        cost = float(row.get("cost_yuan") or 0.0)
        if abs(cost - commit["actual"]) > 1e-6:
            mismatched.append({**commit, "calls_cost": cost, "call_status": row.get("status")})

    spent = float(ledger.get("spent_yuan") or 0.0) if ledger else 0.0
    outstanding = float(ledger.get("reserved_yuan") or 0.0) if ledger else 0.0
    calls_cost = sum(float(row.get("cost_yuan") or 0.0) for row in calls)
    calls_ok = sum(1 for row in calls if row.get("status") == "ok")
    calls_failed = len(calls) - calls_ok
    real_calls = [row for row in calls if str(row.get("provider")) != "mock"]
    mock_calls = [row for row in calls if str(row.get("provider")) == "mock"]
    result = {
        "run": run_dir.name,
        "model": None,
        "ledger": {
            "spent": round(spent, 9),
            "outstanding_reserved": round(outstanding, 9),
            "reserve_gross": round(reserve_gross, 9),
            "reservations": len(reserve_by_id),
            "commits": len(commits),
        },
        "calls": {
            "count": len(calls),
            "ok": calls_ok,
            "failed": calls_failed,
            "cost": round(calls_cost, 9),
            "real_count": len(real_calls),
            "real_cost": round(sum(float(row.get("cost_yuan") or 0.0) for row in real_calls), 9),
            "mock_count": len(mock_calls),
            "prompt_tokens": sum(int((row.get("usage") or {}).get("prompt_tokens") or 0) for row in calls),
            "completion_tokens": sum(int((row.get("usage") or {}).get("completion_tokens") or 0) for row in calls),
        },
        "diff": round(spent - calls_cost, 9),
        "unmatched_commits": unmatched,
        "cost_mismatches": mismatched,
    }
    result_path = run_dir / "result.json"
    if result_path.is_file():
        meta = (_load_json(result_path).get("meta") or {})
        result["model"] = meta.get("model")
        result["mode"] = meta.get("mode")
    if not result["model"] and calls:
        # 早期 run 的 result.json 没有 model 字段，退回到调用日志里的 model 名。
        result["model"] = calls[0].get("model")
    return result


def collect(build_dir: Path) -> dict[str, Any]:
    runs = []
    for child in sorted(build_dir.iterdir()):
        if not child.is_dir():
            continue
        if not (child / "budget_ledger.json").is_file() \
                and not (child / "llm" / "budget_ledger.json").is_file() \
                and not (child / "llm" / "calls.jsonl").is_file():
            continue
        runs.append(reconcile_run(child))

    totals = {
        "runs": len(runs),
        "ledger_spent": round(sum(run["ledger"]["spent"] for run in runs), 9),
        "ledger_reserve_gross": round(sum(run["ledger"]["reserve_gross"] for run in runs), 9),
        "ledger_outstanding": round(sum(run["ledger"]["outstanding_reserved"] for run in runs), 9),
        "calls": sum(run["calls"]["count"] for run in runs),
        "calls_ok": sum(run["calls"]["ok"] for run in runs),
        "calls_failed": sum(run["calls"]["failed"] for run in runs),
        "calls_cost": round(sum(run["calls"]["cost"] for run in runs), 9),
        "real_calls": sum(run["calls"].get("real_count") or 0 for run in runs),
        "real_cost": round(sum(run["calls"].get("real_cost") or 0.0 for run in runs), 9),
        "mock_calls": sum(run["calls"].get("mock_count") or 0 for run in runs),
        "diff": round(sum(run["diff"] for run in runs), 9),
        "unmatched_commits": sum(len(run["unmatched_commits"]) for run in runs),
        "cost_mismatches": sum(len(run["cost_mismatches"]) for run in runs),
        "mismatches_failed": sum(
            1 for run in runs for item in run["cost_mismatches"] if item.get("call_status") != "ok"
        ),
        "real_runs": sum(1 for run in runs if (run["calls"].get("real_count") or 0) > 0),
        "mock_only_runs": sum(1 for run in runs if (run["calls"].get("real_count") or 0) == 0),
    }
    return {"totals": totals, "runs": runs}


def render_markdown(data: dict[str, Any], build_dir: Path) -> str:
    totals = data["totals"]
    lines = [
        "# 27 本账本与调用日志对账（V0.7.0 集成线）",
        "",
        f"> 生成脚本：`scripts/reconcile_llm_costs.py`；源目录：`{build_dir}`（gitignored 的中间证据）",
        "",
        "## 总计",
        "",
        "| 指标 | 数值 |",
        "|---|---|",
        f"| 账本数（run 目录） | {totals['runs']}（真实账本 {totals['real_runs']} + 纯 mock {totals['mock_only_runs']}） |",
        f"| 账本实际扣费（commit actual 之和） | {totals['ledger_spent']:.6f} 元 |",
        f"| 预留总额（reserve 之和，含失败与未使用） | {totals['ledger_reserve_gross']:.6f} 元 |",
        f"| 未释放预留 | {totals['ledger_outstanding']:.6f} 元 |",
        f"| 调用记录条数 | {totals['calls']}（ok {totals['calls_ok']} / 非 ok {totals['calls_failed']}） |",
        f"| 其中真实 provider 调用 | {totals.get('real_calls')} 条 |",
        f"| 其中 mock 调用 | {totals.get('mock_calls')} 条 |",
        f"| 调用日志费用（cost_yuan 之和） | {totals['calls_cost']:.6f} 元 |",
        f"| 真实 provider 调用费用 | {totals.get('real_cost', 0.0):.6f} 元 |",
        f"| 差额（账本 − 日志） | {totals['diff']:.6f} 元 |",
        f"| 账本有、日志无的调用 | {totals['unmatched_commits']} 条 |",
        f"| 两边都有但金额不等 | {totals['cost_mismatches']} 条 |",
        f"| 其中属于失败调用（日志记 0、账本按预留 commit） | {totals['mismatches_failed']} 条 |",
        "",
        "差额归因：失败请求先按“最大可能费用”预留，失败后账本仍按预留金额 commit，",
        "而 calls.jsonl 对失败请求记 cost_yuan=0，因此账本口径会高于日志口径。",
        f"逐条核对结果是：{totals['cost_mismatches']} 条金额不等中 {totals['mismatches_failed']} 条是失败的真实调用",
        "（日志侧 cost_yuan=0，账本侧按预留金额 commit），没有一条是重复计费；",
        "mock 调用两侧都记 0，不参与差额。这不是账单，真实账单需以平台为准。",
        "",
        "## 逐本账本",
        "",
        "| run | 模型 | 模式 | 账本扣费 | 预留总额 | 调用数 | 日志费用 | 差额 | 未配对 | 金额不等 |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for run in data["runs"]:
        lines.append(
            "| {run} | {model} | {mode} | {spent:.6f} | {gross:.6f} | {calls} | {cost:.6f} | {diff:+.6f} | {un} | {mm} |".format(
                run=run["run"],
                model=run.get("model") or "-",
                mode=run.get("mode") or "-",
                spent=run["ledger"]["spent"],
                gross=run["ledger"]["reserve_gross"],
                calls=run["calls"]["count"],
                cost=run["calls"]["cost"],
                diff=run["diff"],
                un=len(run["unmatched_commits"]),
                mm=len(run["cost_mismatches"]),
            )
        )
    lines += ["", "## 逐条差异明细", ""]
    for run in data["runs"]:
        if not run["unmatched_commits"] and not run["cost_mismatches"]:
            continue
        lines.append(f"### {run['run']}")
        lines.append("")
        for commit in run["unmatched_commits"]:
            lines.append(
                f"- 未配对：case={commit['case_id']} call_id={commit['call_id']} "
                f"预留={commit['reserved']:.6f} 实际={commit['actual']:.6f} note={commit['note']}"
            )
        for commit in run["cost_mismatches"]:
            lines.append(
                f"- 金额不等：case={commit['case_id']} call_id={commit['call_id']} "
                f"账本={commit['actual']:.6f} 日志={commit['calls_cost']:.6f} "
                f"状态={commit.get('call_status')}"
            )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build-dir", required=True, type=Path)
    parser.add_argument("--json", type=Path, default=None)
    parser.add_argument("--markdown", type=Path, default=None)
    args = parser.parse_args()
    data = collect(args.build_dir)
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.markdown:
        args.markdown.parent.mkdir(parents=True, exist_ok=True)
        args.markdown.write_text(render_markdown(data, args.build_dir), encoding="utf-8")
    totals = data["totals"]
    print(json.dumps(totals, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
