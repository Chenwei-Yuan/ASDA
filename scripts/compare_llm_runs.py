"""Compare two or more V0.6.0-B evaluation runs and emit a Markdown table.

Each run is a directory containing ``result.json``. The script only reads
artifacts; it never launches new runs and never invents numbers.

Usage:
    python scripts/compare_llm_runs.py \
        --run mock=build/v060/llm_eval/mock \
        --run mock_gatefix=build/v060/llm_eval/mock_gatefix \
        --out docs/evidence/2026-12-14_run_comparison.md
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

METRIC_ROWS = [
    ("字段提取正确率", "field_accuracy", "pct"),
    ("语义阻断正确率", "blocking_accuracy", "pct"),
    ("错误放行数", "false_select", "int"),
    ("DesignPlan 完成率", "plan_completion_rate", "pct"),
    ("平均耗时 ms", "avg_latency_ms", "ms"),
    ("总成本 元", "total_cost_yuan", "yuan"),
]


def load(path: Path) -> dict:
    payload = json.loads((path / "result.json").read_text(encoding="utf-8"))
    return payload


def fmt(value, kind: str) -> str:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return "—"
    if kind == "pct":
        return f"{num:.2%}"
    if kind == "int":
        return f"{int(round(num))}"
    if kind == "ms":
        return f"{num:.3f}"
    return f"{num:.6f}"


def pick_group(payload: dict, preferred: str) -> tuple[str | None, dict]:
    """Return (group_name, group) tolerating older artifacts named B_llm_mock."""
    groups = payload.get("groups", {})
    if preferred in groups:
        return preferred, groups[preferred]
    for name in groups:
        if name.startswith("B_"):
            return name, groups[name]
    return None, {}


def schema_of(payload: dict, group: str) -> str:
    _, body = pick_group(payload, group)
    cases = body.get("cases", [])
    if cases and any("outcome" in c for c in cases):
        return "outcome"
    if cases and any("decision_status" in c for c in cases):
        return "decision_status"
    return "unknown"


def outcome_map(payload: dict, group: str) -> dict[str, str]:
    name, body = pick_group(payload, group)
    cases = body.get("cases", [])
    field = schema_of(payload, group)

    def status(case: dict) -> str:
        value = case.get(field)
        return str(value) if value else "未知"

    return {c["case_id"]: status(c) for c in cases}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", action="append", required=True, metavar="LABEL=DIR")
    parser.add_argument("--group", default="B_llm", help="比较哪一组（默认 B_llm）")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    runs: list[tuple[str, Path, dict]] = []
    for item in args.run:
        if "=" not in item:
            raise SystemExit(f"--run 需要 LABEL=DIR 形式：{item}")
        label, raw = item.split("=", 1)
        path = Path(raw)
        if not (path / "result.json").is_file():
            raise SystemExit(f"找不到 {path / 'result.json'}")
        runs.append((label, path, load(path)))
    if len(runs) < 2:
        raise SystemExit("至少需要两次运行才能比较")

    lines = ["# V0.6.0-B 运行对比", ""]
    lines.append("| 运行 | 模式 | 基线提交 | 案例哈希 | 生成时间 |")
    lines.append("|---|---|---|---|---|")
    for label, _, payload in runs:
        meta = payload.get("meta", {})
        lines.append(
            "| {l} | {m} | `{c}` | `{h}` | {t} |".format(
                l=label,
                m=meta.get("mode", "—"),
                c=str(meta.get("base_commit", "—"))[:7],
                h=str(meta.get("cases_sha256", "—"))[:12],
                t=meta.get("generated_at", "—"),
            )
        )
    lines.append("")

    lines.append("## 指标")
    lines.append("")
    header = "| 指标 | " + " | ".join(label for label, _, _ in runs) + " |"
    lines.append(header)
    lines.append("|---|" + "---:|" * len(runs))
    for name, key, kind in METRIC_ROWS:
        cells = []
        for _, _, payload in runs:
            _, body = pick_group(payload, args.group)
            metrics = body.get("metrics", {})
            cells.append(fmt(metrics.get(key), kind))
        lines.append(f"| {name} | " + " | ".join(cells) + " |")
    lines.append("")
    used = ", ".join(f"{label}={pick_group(payload, args.group)[0] or '缺失'}" for label, _, payload in runs)
    lines.append(f"取数分组：{used}")
    lines.append("")

    lines.append("## 逐例结果差异")
    lines.append("")
    base_label, _, base_payload = runs[0]
    base = outcome_map(base_payload, args.group)
    schemas = {label: schema_of(payload, args.group) for label, _, payload in runs}
    comparable = len(set(schemas.values())) == 1
    diffs: list[str] = []
    if not comparable:
        lines.append("参与比较的运行使用了不同结果字段，无法做逐例对齐：")
        lines.append("")
        for label, schema in schemas.items():
            lines.append(f"- `{label}`：`{schema}`")
        lines.append("")
        lines.append("只比较上表指标，不比较逐例判定；需要逐例比较时请用同一版本产出的运行。")
    else:
        for label, _, payload in runs[1:]:
            other = outcome_map(payload, args.group)
            for cid in sorted(set(base) | set(other)):
                a, b = base.get(cid), other.get(cid)
                if a != b:
                    diffs.append(f"| {cid} | {a} | {label}: {b} |")
    if diffs:
        lines.append(f"| 案例 | {base_label} | 其他运行 |")
        lines.append("|---|---|---|")
        lines.append("\n".join(diffs))
    elif comparable:
        lines.append(f"所有案例结果与 `{base_label}` 完全一致。")
    lines.append("")

    lines.append("## 口径")
    lines.append("")
    lines.append("- 只比较同一 `cases.yaml`（哈希见上表）下的产物；哈希不同则不可直接比较。")
    lines.append("- mock 与真实调用的结果不能混在一张表里下结论；模式列已标注。")
    lines.append("- 差异只在 11 个案例上成立，属于定性对照，不做统计显著性推断。")
    lines.append("")

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("\n".join(lines), encoding="utf-8", newline="\n")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
