"""命令行入口：python -m arrayboard ..."""

from __future__ import annotations

import argparse
import json
import sys
from time import perf_counter
from pathlib import Path

import yaml

from .agent import evaluate_text, spec_from_text
from . import __version__
from .backend import RunResult
from .domain.decision import DecisionEngine
from .domain.feedback import build_feedback
from .domain.knowledge import DomainError, KnowledgeBase
from .domain.pipeline import build_plan_from_decision
from .domain.requirements import load_requirement
from .execution import NativeCliBackend
from .lceda import LcedaBackend, new_run_dir, retain_input, write_json
from .llm import LLMConfig, LLMConfigError, LLMError, LLMGate, LLMPaidCallNotAuthorized
from .manufacturing import (
    ManufacturingExporter,
    ManufacturingPolicy,
    ManufacturingRequest,
    stamp_project_identity,
)
from .manufacturing.traceability import collect_traceability
from .manufacturing_native import NativeCliManufacturingProvider
from .mock import MockBackend
from .netlist import verify_netlist
from .planner import DesignPlan, build_plan
from .spec import SpecError, load_spec


def _add_spec_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("spec", help="YAML 规格文件路径")


def _add_llm_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--llm", action="store_true",
                        help="启用 LLM 解析；必须同时提供 --llm-config，禁止旧环境变量隐式调用")
    parser.add_argument("--llm-config", default=None, help="LLM YAML 配置（不含密钥值）")
    parser.add_argument("--llm-out", default=None, help="调用日志与预算账本目录")
    parser.add_argument("--llm-mode", choices=["mock", "real"], default="mock",
                        help="默认 mock；real 必须显式付费确认")
    parser.add_argument("--i-know-this-costs-money", action="store_true",
                        help="仅真实付费实验使用；明确确认会产生费用")


def _resolve_backend_name(args) -> str:
    """显式 --backend 优先；需要真实 EDA 时默认 native_cli，否则保持离线 mock。"""
    if getattr(args, "backend", None):
        return args.backend
    if getattr(args, "command", None) in {"decide-run", "agent-run"}:
        return "native_cli" if getattr(args, "command", None) == "decide-run" else (
            "native_cli" if getattr(args, "pcb", False) or getattr(args, "reopen", False) else "mock"
        )
    return "native_cli" if getattr(args, "pcb", False) or getattr(args, "reopen", False) else "mock"


def _backend(args):
    name = _resolve_backend_name(args)
    args.backend = name
    if name == "mock":
        return MockBackend(root=args.out)
    if name == "eprj3":
        from .eprj3 import Eprj3Backend
        return Eprj3Backend(cli=args.cli, root=args.out)
    inner = LcedaBackend(cli=args.cli, root=args.out, headless=args.headless, with_pcb=args.pcb,
                         with_route=getattr(args, "route", False))
    if name == "native_cli":
        return NativeCliBackend(inner)
    return inner


def _make_llm_gate(args, default_out: Path) -> LLMGate | None:
    """CLI 唯一的 LLM 门禁构造入口；未显式 --llm 时绝不发请求。"""
    llm_requested = bool(getattr(args, "llm", False))
    has_llm_flags = bool(
        getattr(args, "llm_config", None)
        or getattr(args, "llm_out", None)
        or getattr(args, "i_know_this_costs_money", False)
        or getattr(args, "llm_mode", "mock") == "real"
    )
    if not llm_requested:
        if has_llm_flags:
            raise LLMConfigError("--llm-config/--llm-out/--llm-mode real/--i-know-this-costs-money 必须与 --llm 一起使用")
        return None

    config_path = getattr(args, "llm_config", None)
    if not config_path:
        raise LLMConfigError("--llm 需要 --llm-config；旧环境变量隐式调用已停用")
    raw = yaml.safe_load(Path(config_path).read_text(encoding="utf-8")) or {}
    config = LLMConfig.from_mapping(raw)
    mode = getattr(args, "llm_mode", "mock")
    if mode == "real":
        if not getattr(args, "i_know_this_costs_money", False):
            raise LLMPaidCallNotAuthorized("真实付费调用未授权：缺少 --i-know-this-costs-money")
        if config.provider == "mock":
            raise LLMConfigError("--llm-mode real 不能使用 mock provider")
        if not config.allow_paid:
            raise LLMPaidCallNotAuthorized("真实付费调用未授权：配置 allow_paid 必须为 true")
        if not config.budget_ledger:
            raise LLMConfigError(
                "真实模式配置必须设置稳定的 budget_ledger；不得因更换 --out 目录重置授权预算"
            )
    elif config.provider != "mock":
        raise LLMConfigError("--llm-mode mock 只允许 mock provider；真实配置请显式 --llm-mode real")

    out = Path(getattr(args, "llm_out", None) or (default_out / "llm"))
    gate = LLMGate(config, out)
    preflight = gate.preflight()
    if not preflight["ok"]:
        gate.close()
        failed = ", ".join(item["id"] for item in preflight["checks"] if not item["ok"])
        raise LLMConfigError(f"LLM 预检失败：{failed}；未发起任何请求")
    return gate


def _print_result(result: RunResult) -> None:
    print(result.summary())
    if result.errors:
        print("错误：")
        for item in result.errors:
            print(f"  - {item}")
    if result.artifacts:
        print("产物：")
        for name, path in sorted(result.artifacts.items()):
            print(f"  - {name}: {path}")
    if result.netlist_errors:
        print("网表比对问题：")
        for item in result.netlist_errors[:20]:
            print(f"  - {item}")
    if result.drc_violations:
        print("DRC 违规：")
        for item in result.drc_violations[:20]:
            print(f"  - {item}")


def cmd_doctor(args) -> int:
    info = LcedaBackend(cli=args.cli).doctor()
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0 if info.get("ok") and info.get("connected") else 1


def cmd_plan(args) -> int:
    spec = load_spec(args.spec)
    plan = build_plan(spec, config_dir=args.config)
    data = plan.to_dict()
    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    print(f"工程：{spec.title}（{spec.name}）")
    print(
        f"阵列：{spec.rows}×{spec.cols}，{spec.electrode_count} 条电极，"
        f"{spec.crosspoints} 个交叉点"
    )
    print(
        f"扫描：{spec.row_muxes} 颗行 mux + {spec.col_muxes} 颗列 mux；"
        f"连接器 {spec.connector_count} 个"
    )
    print(
        f"统计：器件 {plan.meta['component_count']}，连接 {plan.meta['connection_count']}，"
        f"网络 {plan.meta['net_count']}，BOM {plan.meta['bom_lines']} 行"
    )
    print("BOM：")
    for item in plan.bom:
        print(
            f"  - {item['lcsc']:>8}  {item['mpn']:<24} "
            f"×{item['quantity']:<2} {','.join(item['refs'])}"
        )
    return 0


def _plan_for_run(args, path: str | Path) -> DesignPlan:
    start = perf_counter()
    try:
        return build_plan(load_spec(path), config_dir=args.config)
    except SpecError as exc:
        if args.backend in {"lceda", "native_cli", "eprj3"}:
            directory = new_run_dir(getattr(args, "project_dir", None) or args.out, "invalid-spec")
            retain_input(path, directory)
            write_json(directory / "execution.json", {
                "ok": False, "stage": "spec", "input": str(path), "error": str(exc),
                "duration_s": round(perf_counter() - start, 3),
            })
            print(f"失败证据：{directory}", file=sys.stderr)
        raise


def _expected_routing(result: RunResult) -> dict | None:
    path = Path(result.artifacts.get("pcb_route_verdict", ""))
    if not path.is_file():
        return None
    metrics = json.loads(path.read_text(encoding="utf-8")).get("metrics", {})
    return {"traces": metrics.get("trace_count"), "vias": metrics.get("via_count")}


def _reopen_generated(args, backend, plan: DesignPlan, result: RunResult) -> bool:
    if not (args.reopen or args.pcb) or (not result.ok and "pcb" not in result.artifacts):
        return result.ok
    reopened = backend.reopen(
        plan, Path(result.artifacts["project"]), output_root=Path(result.project_dir) / "reopen",
        expected_routing=_expected_routing(result),
    )
    _print_result(reopened)
    return result.ok and reopened.ok


def cmd_reopen(args) -> int:
    plan = build_plan(load_spec(args.spec), config_dir=args.config)
    backend = LcedaBackend(cli=args.cli, headless=not args.visible, root=args.out,
                           with_pcb=args.pcb, with_route=False)
    sibling = Path(args.manifest).resolve().parent.parent / "pcb_route_verdict.json"
    expected = None
    if sibling.is_file():
        metrics = json.loads(sibling.read_text(encoding="utf-8")).get("metrics", {})
        expected = {"traces": metrics.get("trace_count"), "vias": metrics.get("via_count")}
    result = backend.reopen(plan, Path(args.manifest), page_source=args.page, expected_routing=expected)
    _print_result(result)
    return 0 if result.ok else 1


def cmd_run(args) -> int:
    args.backend = _resolve_backend_name(args)
    plan = _plan_for_run(args, args.spec)
    backend = _backend(args)
    result = backend.run(plan, Path(args.project_dir) if args.project_dir else None)
    _print_result(result)
    return 0 if _reopen_generated(args, backend, plan, result) else 1


def cmd_run_all(args) -> int:
    args.backend = _resolve_backend_name(args)
    specs_dir = Path(args.specs_dir)
    files = sorted(specs_dir.glob("*.yaml"))
    if not files:
        print(f"没有找到规格：{specs_dir}")
        return 1
    failures = 0
    for path in files:
        print(f"\n=== {path.name} ===")
        try:
            plan = _plan_for_run(args, path)
        except SpecError as exc:
            print(f"规格错误：{exc}", file=sys.stderr)
            failures += 1
            continue
        backend = _backend(args)
        result = backend.run(plan, None)
        print(result.summary())
        if not _reopen_generated(args, backend, plan, result):
            failures += 1
            for item in result.errors:
                print(f"  - {item}")
    print(f"\n共 {len(files)} 个案例，失败 {failures} 个")
    return 0 if failures == 0 else 1


def cmd_parse(args) -> int:
    out_path = Path(args.out)
    gate = _make_llm_gate(args, out_path.parent)
    try:
        spec = spec_from_text(args.text, args.out, use_llm=args.llm, llm_gate=gate)
    finally:
        if gate is not None:
            gate.close()
    print(f"已生成规格：{args.out}")
    print(
        f"{spec.rows}×{spec.cols}，{spec.board.width_mm}×{spec.board.height_mm} mm，"
        f"宿主 {spec.host.board}"
    )
    return 0


def cmd_verify(args) -> int:
    spec = load_spec(args.spec)
    plan = build_plan(spec, config_dir=args.config)
    text = Path(args.netlist).read_text(encoding="utf-8", errors="replace")
    errors = verify_netlist(plan, text)
    if errors:
        print(f"FAIL：{len(errors)} 个问题")
        for item in errors:
            print(f"  - {item}")
        return 1
    print("PASS：网表与规划一致")
    return 0


def _decision_artifacts(result, requirement, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "decision.json").write_text(
        json.dumps(result.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _write_feedback(out: Path, feedback) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "feedback.json").write_text(
        json.dumps(feedback.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _print_feedback(feedback) -> None:
    if feedback is None:
        return
    if feedback.issues:
        print("待确认/失败项：")
        for item in feedback.issues:
            print(f"  - {item}")
    if feedback.actions:
        print("下一步建议（不会自动放宽约束）：")
        for action in feedback.actions:
            print(f"  - [{action.code}] {action.message}")
    print(f"纠错状态：attempt {feedback.attempt}/{feedback.max_attempts}；{feedback.next_step}")


def _spec_cross_check(path: str | Path, requirement, result) -> dict:
    """对用户提供的旧 spec 做交叉核对，不作为 DesignPlan 的来源。"""
    spec = load_spec(path)
    calc = result.selected.calculations if result.selected else None
    checks = {
        "rows": spec.rows == requirement.rows,
        "cols": spec.cols == requirement.cols,
        "r_ref_kohm": abs(spec.array.r_ref_kohm - requirement.r_ref_kohm) < 1e-9,
        "host_board": spec.host.board == requirement.host_board,
        "supply_v": abs(spec.host.supply_v - requirement.supply_v) < 1e-9,
        "adc_pin": spec.host.adc_pin == requirement.adc_pin,
        "mux_count": bool(calc and spec.mux_count == calc.mux_count),
        "connector_count": bool(calc and spec.connector_count == calc.connector_count),
    }
    return {"ok": all(checks.values()), "spec": str(path), "checks": checks}


def cmd_decide(args) -> int:
    requirement = load_requirement(args.requirements)
    knowledge = KnowledgeBase.load(args.knowledge)
    result = DecisionEngine(knowledge).evaluate(requirement)
    out = Path(args.out) if args.out else Path("build") / "v041" / "decisions" / requirement.name
    _decision_artifacts(result, requirement, out)

    consistent = result.status == "selected"
    feedback = build_feedback(requirement, result)
    payload = result.to_dict()
    if args.spec:
        if result.status == "selected":
            plan, consistency = build_plan_from_decision(result, requirement, args.config)
            (out / "plan.json").write_text(
                json.dumps(plan.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
            )
            payload["plan_consistency"] = consistency.to_dict()
            payload["plan_consistency"]["decision_plan_ok"] = consistency.ok
            payload["spec_cross_check"] = _spec_cross_check(args.spec, requirement, result)
            consistent = consistency.ok and payload["spec_cross_check"]["ok"]
            payload["plan_consistency"]["ok"] = consistent
            feedback = build_feedback(requirement, result, consistency=consistency)
            print(f"DesignPlan（决策驱动）：{out / 'plan.json'}（一致性 {consistent}）")
        else:
            consistent = False
            payload["plan_consistency"] = {
                "ok": False,
                "reason": f"决策状态 {result.status}，未生成 DesignPlan",
            }
            print(f"未生成 DesignPlan：决策状态 {result.status}")

    payload["feedback"] = feedback.to_dict()
    _write_feedback(out, feedback)
    (out / "decision.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"需求：{requirement.title or requirement.name}（{requirement.rows}×{requirement.cols}）")
    print(f"决策：{result.status}，选择 {result.selected_topology or '无'}")
    for line in result.explanation:
        print(f"  - {line}")
    if result.blocking_reasons:
        print("阻塞原因：")
        for line in result.blocking_reasons:
            print(f"  - {line}")
    _print_feedback(feedback)
    print(f"决策证据：{out / 'decision.json'}")
    return 0 if result.status == "selected" and consistent else 1


def _manufacture_generated(args, plan: DesignPlan, run_result: RunResult) -> bool:
    """对本次真实运行做制造导出与文件级验收；不自动人工放行。"""
    run_root = Path(run_result.project_dir).resolve()
    manifest = Path(run_result.artifacts.get("project", "")).resolve()
    if not manifest.is_file():
        print("FAIL：制造导出找不到本次工程清单。", file=sys.stderr)
        return False
    project = manifest.parent
    backend_fp = run_root / "backend_fingerprint.json"
    if backend_fp.is_file():
        (project / "backend_fingerprint.json").write_bytes(backend_fp.read_bytes())
    try:
        stamp_project_identity(
            project, design_name=plan.spec.name, design_version=__version__,
            spec_name=plan.spec.name,
        )
        trace = collect_traceability(
            run_root, project, design_name=plan.spec.name, design_version=__version__,
        )
        policy = ManufacturingPolicy(
            design_name=plan.spec.name,
            design_version=__version__,
            board_width_mm=plan.spec.board.width_mm,
            board_height_mm=plan.spec.board.height_mm,
            traceability=trace,
            require_traceability=True,
            pending_human_release=True,
        )
        provider = NativeCliManufacturingProvider(
            LcedaBackend(
                cli=args.cli, root=run_root, headless=args.headless, with_pcb=True,
            ),
        )
        exporter = ManufacturingExporter(
            policy=policy,
            output_root=run_root / "manufacturing",
            allowed_project_roots=[run_root],
            provider=provider,
        )
        result = exporter.export(ManufacturingRequest(project_dir=project))
    except Exception as exc:
        print(f"FAIL：制造导出或验收异常：{exc}", file=sys.stderr)
        return False

    payload = result.to_dict()
    payload["traceability"] = trace.to_dict()
    write_json(run_root / "manufacturing.json", payload)
    print(f"制造：{result.summary()}")
    if result.diagnostics:
        print("制造诊断：")
        for item in result.diagnostics:
            print(f"  - {item.code}: {item.message}")
    if result.output_dir:
        print(f"制造包：{result.output_dir}")
    return bool(result.ok and result.release_ready and not result.released)


def cmd_agent_run(args) -> int:
    """自然语言 → Requirement → 决策 → DesignPlan → 可选真实执行。"""
    args.backend = _resolve_backend_name(args)
    out = Path(args.out) if args.out else Path("build") / "v050" / "agent" / "run"
    out.mkdir(parents=True, exist_ok=True)
    gate = _make_llm_gate(args, out)
    try:
        outcome = evaluate_text(
            args.text,
            out / "requirement.yaml",
            use_llm=args.llm,
            llm_gate=gate,
            knowledge_path=args.knowledge,
            config_dir=args.config,
        )
    finally:
        if gate is not None:
            gate.close()
    result = outcome.decision
    _decision_artifacts(result, outcome.requirement, out)

    print(f"需求：{outcome.requirement.title or outcome.requirement.name}"
          f"（{outcome.requirement.rows}×{outcome.requirement.cols}）")
    print(f"决策：{result.status}，选择 {result.selected_topology or '无'}")
    for line in result.explanation:
        print(f"  - {line}")
    if result.blocking_reasons:
        print("阻塞原因：")
        for line in result.blocking_reasons:
            print(f"  - {line}")

    if outcome.plan is not None:
        (out / "plan.json").write_text(
            json.dumps(outcome.plan.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
        )
    if outcome.consistency is not None:
        (out / "plan_consistency.json").write_text(
            json.dumps(outcome.consistency.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
        )

    if result.status != "selected":
        if outcome.feedback:
            _write_feedback(out, outcome.feedback)
            _print_feedback(outcome.feedback)
        print("BLOCKED：自然语言需求未得到 selected 决策，拒绝进入 EDA。", file=sys.stderr)
        (out / "agent.json").write_text(
            json.dumps(outcome.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return 3

    if outcome.plan is None or outcome.consistency is None or not outcome.consistency.ok:
        feedback = build_feedback(
            outcome.requirement, result,
            consistency=outcome.consistency,
            run_errors=outcome.plan_error,
        )
        _write_feedback(out, feedback)
        _print_feedback(feedback)
        (out / "agent.json").write_text(
            json.dumps(outcome.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print("FAIL：决策与 DesignPlan 不一致，拒绝进入 EDA。", file=sys.stderr)
        return 4

    backend = _backend(args)
    run_result = backend.run(
        outcome.plan,
        Path(args.project_dir) if args.project_dir else None,
    )
    _print_result(run_result)
    ok = _reopen_generated(args, backend, outcome.plan, run_result)
    if not ok:
        feedback = build_feedback(
            outcome.requirement, result,
            consistency=outcome.consistency,
            run_errors=run_result.errors or ["真实 EDA 执行或独立重开未通过"],
        )
        _write_feedback(out, feedback)
        _print_feedback(feedback)
        outcome.feedback = feedback
        (out / "agent.json").write_text(
            json.dumps(outcome.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return 1

    if getattr(args, "manufacture", False):
        manufactured = _manufacture_generated(args, outcome.plan, run_result)
        if not manufactured:
            feedback = build_feedback(
                outcome.requirement, result,
                consistency=outcome.consistency,
                run_errors=["制造导出或文件级验收未通过，已保留失败证据"],
            )
            _write_feedback(out, feedback)
            _print_feedback(feedback)
            outcome.feedback = feedback
            (out / "agent.json").write_text(
                json.dumps(outcome.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
            )
            return 1

    if outcome.feedback:
        _write_feedback(out, outcome.feedback)
    (out / "agent.json").write_text(
        json.dumps(outcome.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"完成：{out}")
    return 0


def cmd_decide_run(args) -> int:
    args.backend = _resolve_backend_name(args)
    requirement = load_requirement(args.requirements)
    knowledge = KnowledgeBase.load(args.knowledge)
    result = DecisionEngine(knowledge).evaluate(requirement)
    out = Path(args.out) if args.out else Path("build") / "v041" / "runs" / requirement.name
    _decision_artifacts(result, requirement, out)
    print(f"决策：{result.status}，选择 {result.selected_topology or '无'}")
    for line in result.explanation:
        print(f"  - {line}")
    if result.blocking_reasons:
        print("阻塞原因：")
        for line in result.blocking_reasons:
            print(f"  - {line}")

    if result.status != "selected":
        feedback = build_feedback(requirement, result)
        _write_feedback(out, feedback)
        _print_feedback(feedback)
        print("BLOCKED：决策未选中候选，拒绝进入真实 EDA。", file=sys.stderr)
        return 3

    plan, consistency = build_plan_from_decision(result, requirement, args.config)
    (out / "plan.json").write_text(
        json.dumps(plan.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (out / "plan_consistency.json").write_text(
        json.dumps(consistency.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"DesignPlan（决策驱动）：{out / 'plan.json'}（一致性 {consistency.ok}）")
    if not consistency.ok:
        feedback = build_feedback(requirement, result, consistency=consistency)
        _write_feedback(out, feedback)
        _print_feedback(feedback)
        for item in consistency.checks:
            if not item["ok"]:
                print(
                    f"  - {item['name']}: 期望 {item['expected']}，实际 {item['actual']}",
                    file=sys.stderr,
                )
        print("FAIL：决策与 DesignPlan 不一致，拒绝进入真实 EDA。", file=sys.stderr)
        return 4

    backend = _backend(args)
    run_result = backend.run(plan, Path(args.project_dir) if args.project_dir else None)
    _print_result(run_result)
    ok = _reopen_generated(args, backend, plan, run_result)
    if not ok:
        feedback = build_feedback(
            requirement, result,
            consistency=consistency,
            run_errors=run_result.errors or ["真实 EDA 执行或独立重开未通过"],
        )
        _write_feedback(out, feedback)
        _print_feedback(feedback)
        return 1
    return 0


def cmd_knowledge(args) -> int:
    knowledge = KnowledgeBase.load(args.knowledge)
    summary = knowledge.summary()
    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="arrayboard",
        description="阵列板 Copilot：柔性触觉阵列读出板自动设计 Agent",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("doctor", help="检查 lceda-pro 是否连接编辑器")
    p.add_argument("--cli", default=None)
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("plan", help="只做电气规划，不碰 EDA")
    _add_spec_arg(p)
    p.add_argument("--config", default=None, help="config 目录")
    p.add_argument("--json-out", default=None)
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("run", help="生成一个案例")
    _add_spec_arg(p)
    p.add_argument("--backend", choices=["mock", "lceda", "native_cli", "eprj3"], default=None,
                   help="显式后端；缺省时纯离线用 mock，--pcb/--reopen 用 native_cli")
    p.add_argument("--config", default=None)
    p.add_argument("--out", default=None, help="案例输出根目录")
    p.add_argument("--project-dir", default=None, help="指定输出目录（真实模式从此目录下创建独立案例）")
    p.add_argument("--cli", default=None)
    p.add_argument("--headless", action="store_true")
    p.add_argument("--pcb", action="store_true", help="生成未布线 PCB，保存后独立重开并核对")
    p.add_argument("--route", action="store_true", help="在 PCB 上自动布线并做物理连通性与 DRC 验收")
    p.add_argument("--reopen", action="store_true", help="从归档独立重开并复验真实网表和 DRC")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("run-all", help="跑 specs 目录下全部案例")
    p.add_argument("--specs-dir", default="specs")
    p.add_argument("--backend", choices=["mock", "lceda", "native_cli", "eprj3"], default=None,
                   help="显式后端；缺省时纯离线用 mock，--pcb/--reopen 用 native_cli")
    p.add_argument("--config", default=None)
    p.add_argument("--out", default=None)
    p.add_argument("--cli", default=None)
    p.add_argument("--headless", action="store_true")
    p.add_argument("--pcb", action="store_true", help="生成未布线 PCB，保存后独立重开并核对")
    p.add_argument("--route", action="store_true", help="在 PCB 上自动布线并做验收")
    p.add_argument("--reopen", action="store_true", help="逐一从归档独立重开并复验")
    p.set_defaults(func=cmd_run_all)

    p = sub.add_parser("reopen", help="用独立 EDA 会话验收归档工程")
    _add_spec_arg(p)
    p.add_argument("manifest", help="EPRJ3 工程清单路径")
    p.add_argument("--page", help="工程内的 .esch2 路径，缺省使用生成报告定位")
    p.add_argument("--out", help="重开证据根目录")
    p.add_argument("--cli", help="EDA CLI 可执行文件路径")
    p.add_argument("--config", help="器件配置目录")
    p.add_argument("--visible", action="store_true", help="使用可见编辑器会话")
    p.add_argument("--pcb", action="store_true", help="同时重开并核对关联的 PCB")
    p.set_defaults(func=cmd_reopen)

    p = sub.add_parser("decide", help="按需求生成候选拓扑与选择依据（离线）")
    p.add_argument("--requirements", required=True, help="需求 YAML")
    p.add_argument("--knowledge", default=None, help="领域知识 YAML")
    p.add_argument("--spec", default=None, help="可选：复用现有 DesignPlan 的规格 YAML")
    p.add_argument("--config", default=None)
    p.add_argument("--out", default=None, help="决策证据目录")
    p.set_defaults(func=cmd_decide)

    p = sub.add_parser("agent-run", help="自然语言需求 → 决策 → DesignPlan → 可选执行")
    p.add_argument("text", help="自然语言需求")
    p.add_argument("--out", default=None, help="需求、决策、计划与反馈证据目录")
    p.add_argument("--knowledge", default=None, help="领域知识 YAML")
    p.add_argument("--config", default=None)
    p.add_argument("--backend", choices=["mock", "lceda", "native_cli", "eprj3"], default=None,
                   help="缺省时离线用 mock；带 --pcb/--reopen 用 native_cli")
    p.add_argument("--project-dir", default=None)
    p.add_argument("--cli", default=None)
    p.add_argument("--headless", action="store_true")
    p.add_argument("--pcb", action="store_true")
    p.add_argument("--route", action="store_true")
    p.add_argument("--reopen", action="store_true")
    p.add_argument("--manufacture", action="store_true",
                   help="在真实工程上导出 Gerber/BOM/PnP/网表并做文件级验收（不自动放行）")
    _add_llm_args(p)
    p.set_defaults(func=cmd_agent_run)

    p = sub.add_parser("decide-run", help="决策直接驱动 DesignPlan 与真实 EDA")
    p.add_argument("--requirements", required=True, help="需求 YAML")
    p.add_argument("--knowledge", default=None, help="领域知识 YAML")
    p.add_argument("--backend", choices=["mock", "lceda", "native_cli", "eprj3"], default=None,
                   help="缺省 native_cli；不允许在 blocked/conditional 时静默执行")
    p.add_argument("--config", default=None)
    p.add_argument("--out", default=None, help="决策与运行证据根目录")
    p.add_argument("--project-dir", default=None)
    p.add_argument("--cli", default=None)
    p.add_argument("--headless", action="store_true")
    p.add_argument("--pcb", action="store_true")
    p.add_argument("--route", action="store_true")
    p.add_argument("--reopen", action="store_true")
    p.set_defaults(func=cmd_decide_run)

    p = sub.add_parser("knowledge", help="输出领域知识库摘要")
    p.add_argument("--knowledge", default=None)
    p.add_argument("--json-out", default=None)
    p.set_defaults(func=cmd_knowledge)

    p = sub.add_parser("parse", help="自然语言 -> YAML 规格")
    p.add_argument("text")
    p.add_argument("--out", required=True)
    _add_llm_args(p)
    p.set_defaults(func=cmd_parse)

    p = sub.add_parser("verify", help="用已有网表核对规划")
    _add_spec_arg(p)
    p.add_argument("netlist")
    p.add_argument("--config", default=None)
    p.set_defaults(func=cmd_verify)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "command", None) in {"run", "run-all", "decide-run", "agent-run"}:
        # 先解析默认后端，再做 --pcb/--reopen 校验；否则未显式 --backend 会被误判为 mock。
        args.backend = _resolve_backend_name(args)
    if getattr(args, "reopen", False) and args.backend not in {"lceda", "native_cli", "eprj3"}:
        parser.error("--reopen 需要真实 EDA 后端")
    if getattr(args, "pcb", False) and getattr(args, "backend", "lceda") not in {"lceda", "native_cli", "eprj3"}:
        parser.error("--pcb 需要真实 EDA 后端")
    if getattr(args, "route", False) and not getattr(args, "pcb", False):
        parser.error("--route 需要 --pcb")
    if getattr(args, "manufacture", False) and not (
        getattr(args, "pcb", False) and getattr(args, "route", False) and getattr(args, "reopen", False)
    ):
        parser.error("--manufacture 需要 --pcb --route --reopen")
    try:
        return int(args.func(args))
    except SpecError as exc:
        print(f"规格错误：{exc}", file=sys.stderr)
        return 2
    except DomainError as exc:
        print(f"领域错误：{exc}", file=sys.stderr)
        return 2
    except LLMError as exc:
        print(f"LLM 门禁错误（{getattr(exc, 'code', 'LLM-999')}）：{exc}", file=sys.stderr)
        return 5
    except KeyboardInterrupt:
        print("已中断", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())

