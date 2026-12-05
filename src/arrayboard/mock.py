"""Mock 后端：不依赖嘉立创EDA，用于 CI 和规划器回归。"""

from __future__ import annotations

import json
from pathlib import Path

from .backend import RunResult, finalize_run
from .netlist import render_protel2
from .planner import DesignPlan


class MockBackend:
    name = "mock"

    def __init__(self, root: str | Path | None = None):
        self.root = Path(root) if root else Path("build") / "mock"

    def doctor(self) -> dict:
        return {"ok": True, "backend": self.name, "connected": True}

    def run(self, plan: DesignPlan, project_dir: Path | None = None) -> RunResult:
        project_dir = Path(project_dir) if project_dir else self.root / plan.spec.name
        project_dir.mkdir(parents=True, exist_ok=True)

        plan_path = project_dir / "plan.json"
        plan_path.write_text(
            json.dumps(plan.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        (project_dir / "project.json").write_text(
            json.dumps(
                {
                    "name": plan.spec.name,
                    "title": plan.spec.title,
                    "backend": self.name,
                    "components": len(plan.components),
                    "connections": len(plan.connections),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        netlist_text = render_protel2(plan)
        log = [
            {"step": "create", "ok": True, "project": plan.spec.name},
            {"step": "place", "ok": True, "components": len(plan.components)},
            {"step": "connect", "ok": True, "connections": len(plan.connections)},
            {"step": "drc", "ok": True, "violations": 0},
        ]

        result = finalize_run(
            plan,
            project_dir,
            backend=self.name,
            netlist_text=netlist_text,
            drc_passed=True,
            drc_violations=[],
            log=log,
            notes=[
                "Mock 后端只验证规划、网表比对与报告链路，不代表嘉立创EDA真实生成结果。",
                "真实运行请使用 `--backend lceda`，并确保专业版客户端已启动。",
            ],
        )
        result.artifacts["plan"] = str(plan_path)
        return result
