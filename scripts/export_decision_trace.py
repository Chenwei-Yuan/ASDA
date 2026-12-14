"""Export a de-identified decision trace from a V0.6.0-B LLM evaluation run.

Reads ``<run>/result.json`` and writes a Markdown log that shows, per case:
requirement text -> parse result -> decision status -> plan -> errors/blocks.

The exporter never re-runs anything and never invents data: every cell comes
from the run artifact, and the run's ``meta`` block (commit, case hash, whether
real calls were made) is copied verbatim at the top.

Usage:
    python scripts/export_decision_trace.py \
        --run build/v060/llm_eval/mock_gatefix \
        --out docs/evidence/2026-12-14_decision_trace.md
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

STATUS_ZH = {
    "selected": "选定方案",
    "needs_confirmation": "待人工确认",
    "conditional": "有条件通过",
    "blocked": "阻断",
    "semantic_block": "阻断（语义）",
    "parse_error": "解析失败",
    "model_error": "模型错误",
    "network_error": "网络错误",
    "budget_error": "预算拦截",
    "gate_error": "门禁拦截",
    "validation_error": "校验失败",
    "plan_error": "计划失败",
}


def _cell(value, limit: int = 0) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "是" if value else "否"
    text = str(value).replace("|", "\\|").replace("\n", " ")
    if limit and len(text) > limit:
        head = text[:limit]
        cut = head.rfind("；")
        if cut < limit * 0.5:
            cut = limit
        text = head[:cut] + "…"
    return text if text else "—"


def _fmt(x, digits: int = 4) -> str:
    try:
        return f"{float(x):.{digits}f}"
    except (TypeError, ValueError):
        return _cell(x)


def load_cases(run_dir: Path) -> tuple[dict, dict[str, dict], dict[str, dict]]:
    payload = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
    meta = payload.get("meta", {})
    groups = payload.get("groups", {})
    by_group: dict[str, dict[str, dict]] = {}
    for name, group in groups.items():
        by_group[name] = {c["case_id"]: c for c in group.get("cases", [])}
    return meta, groups, by_group


def build_markdown(run_dir: Path, meta: dict, groups: dict, by_group: dict) -> str:
    rule_cases = by_group.get("A_rules", {})
    llm_cases = by_group.get("B_llm", {})
    order = list(rule_cases.keys()) or list(llm_cases.keys())

    lines: list[str] = []
    lines.append("# V0.6.0-B 需求理解决策轨迹（脱敏）")
    lines.append("")
    lines.append(
        "本文件由 `scripts/export_decision_trace.py` 从本地实际运行产物 "
        f"`{run_dir.name}/result.json` 自动导出"
        f"（模式 {_cell(meta.get('mode'))}，真实模型调用 {_cell(meta.get('real_calls'))} 次），"
        "未人工改写任何判定。"
    )
    lines.append("")
    lines.append("| 项 | 值 |")
    lines.append("|---|---|")
    lines.append(f"| 实验 | {_cell(meta.get('experiment'))} |")
    lines.append(f"| 基线提交 | `{_cell(meta.get('base_commit'))}` |")
    lines.append(f"| 生成时间 | {_cell(meta.get('generated_at'))} |")
    lines.append(f"| 运行模式 | {_cell(meta.get('mode'))}（B 组 {_cell(meta.get('b_group'))} / {_cell(meta.get('b_mode'))}） |")
    lines.append(f"| 真实模型调用次数 | {_cell(meta.get('real_calls'))} |")
    lines.append(f"| 案例文件哈希 | `{_cell(meta.get('cases_sha256'))}` |")
    lines.append(f"| B 组为冻结 Mock | {_cell(meta.get('b_is_mock'))} |")
    lines.append("")
    lines.append(f"> {_cell(meta.get('caveat'))}")
    lines.append("")

    # ---- 汇总 ----
    lines.append("## 1. 两组结果对照")
    lines.append("")
    metrics = [
        ("字段提取正确率", "field_accuracy", "{:.2%}"),
        ("语义阻断正确率", "blocking_accuracy", "{:.2%}"),
        ("错误放行数", "false_select", "{}"),
        ("DesignPlan 完成率", "plan_completion_rate", "{:.2%}"),
        ("平均耗时 ms", "avg_latency_ms", "{:.3f}"),
        ("总成本 元", "total_cost_yuan", "{:.6f}"),
    ]
    a = groups.get("A_rules", {}).get("metrics", {})
    b = groups.get("B_llm", {}).get("metrics", {})
    lines.append("| 指标 | A 规则解析 | B LLM | B-A |")
    lines.append("|---|---:|---:|---:|")
    for label, key, fmt in metrics:
        av, bv = a.get(key), b.get(key)
        if isinstance(av, (int, float)) and isinstance(bv, (int, float)):
            lines.append(f"| {label} | {fmt.format(av)} | {fmt.format(bv)} | {fmt.format(bv - av)} |")
        else:
            lines.append(f"| {label} | {_cell(av)} | {_cell(bv)} | — |")
    lines.append("")

    # ---- 逐例 ----
    lines.append("## 2. 逐例轨迹")
    lines.append("")
    lines.append("| 案例 | 类别 | 需求（截断） | A 结果 | A 字段 | B 结果 | B 字段 | B 计划 | 阻断理由 |")
    lines.append("|---|---|---|---|---:|---|---:|---|---|")

    def field_count(case: dict) -> str:
        matches = case.get("field_matches") or []
        ok = sum(1 for m in matches if m.get("ok"))
        return f"{ok}/{len(matches)}" if matches else "—"

    for cid in order:
        rc = rule_cases.get(cid, {})
        lc = llm_cases.get(cid, {})
        text = (lc.get("text") or rc.get("text") or "").replace("\n", " ")
        short = text if len(text) <= 34 else text[:32] + "…"
        reason = "；".join(lc.get("blocking_reasons") or []) or _cell(lc.get("error"))
        lines.append(
            "| {cid} | {cat} | {text} | {a} | {af} | {b} | {bf} | {plan} | {reason} |".format(
                cid=cid,
                cat=_cell(lc.get("category") or rc.get("category")),
                text=_cell(short),
                a=_cell(STATUS_ZH.get(rc.get("outcome"), rc.get("outcome"))),
                af=field_count(rc),
                b=_cell(STATUS_ZH.get(lc.get("outcome"), lc.get("outcome"))),
                bf=field_count(lc),
                plan=_cell(lc.get("plan_ok")),
                reason=_cell(reason, limit=110),
            )
        )
    lines.append("")

    # ---- 失败与纠正 ----
    sec = 3
    lines.append(f"## {sec}. 失败点与纠正方式")
    sec += 1
    lines.append("")
    rows = []
    for cid in order:
        rc = rule_cases.get(cid, {})
        lc = llm_cases.get(cid, {})
        r_out = rc.get("outcome")
        l_out = lc.get("outcome")
        if r_out == l_out:
            continue
        rows.append((cid, r_out, l_out, lc.get("blocking_reasons") or [lc.get("error")]))
    if rows:
        lines.append("| 案例 | A 规则解析 | B LLM | B 给出的理由 |")
        lines.append("|---|---|---|---|")
        for cid, r_out, l_out, reason in rows:
            lines.append(
                f"| {cid} | {_cell(STATUS_ZH.get(r_out, r_out))} | {_cell(STATUS_ZH.get(l_out, l_out))} | {_cell('；'.join(x for x in reason if x))} |"
            )
    else:
        lines.append("本次运行两组结果完全一致，没有差异案例。")
    lines.append("")

    # ---- 有条件的案例 ----
    cond = [c for c in order if (llm_cases.get(c) or rule_cases.get(c) or {}).get("outcome") == "conditional"]
    if cond:
        lines.append(f"## {sec}. 有条件通过的案例")
        sec += 1
        lines.append("")
        for cid in cond:
            case = llm_cases.get(cid) or rule_cases[cid]
            lines.append(f"- **{cid}**：{_cell(case.get('text'))}")
            for item in case.get("blocking_reasons") or []:
                lines.append(f"  - 条件：{item}")
            topo = case.get("selected_topology")
            lines.append(f"  - 选定拓扑：{_cell(topo)}；已生成 DesignPlan：{_cell(case.get('plan_ok'))}")
        lines.append("")

    lines.append(f"## {sec}. 口径与边界")
    lines.append("")
    lines.append("- 只统计“需求理解 + 同一决策引擎 + 同一 DesignPlan”，不涉及从零自主绘制任意电路。")
    lines.append("- `parse_error` / `model_error` / `network_error` / `budget_error` / `gate_error` / `validation_error` / `plan_error` 一律不计为正确识别需求。")
    lines.append("- B 组为冻结 Mock 响应时只能验证协议、门禁、评分器和流程，不能证明真实 LLM 的增益；真实调用需另行授权并单独出具记录。")
    lines.append("- 文中不含密钥、账号或个人信息；`cases.yaml` 哈希见第 1 节。")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", required=True, type=Path, help="包含 result.json 的运行目录")
    parser.add_argument("--out", required=True, type=Path, help="输出 Markdown 路径")
    args = parser.parse_args()

    if not (args.run / "result.json").is_file():
        raise SystemExit(f"找不到 {args.run / 'result.json'}")

    meta, groups, by_group = load_cases(args.run)
    markdown = build_markdown(args.run, meta, groups, by_group)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(markdown, encoding="utf-8", newline="\n")
    print(f"wrote {args.out} ({len(markdown)} chars)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
