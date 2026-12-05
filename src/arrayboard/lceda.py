"""嘉立创EDA专业版 CLI 后端。

依赖：安装嘉立创EDA专业版 V4.1.60+，启动客户端，并确保 `lceda-pro` 在 PATH。
所有调用都通过 `lceda-pro invoke --ext-uuid eda` 执行 JS。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

from .backend import RunResult, finalize_run
from .planner import DesignPlan


class LcedaError(RuntimeError):
    pass


COMMON_PATHS = [
    r"C:\Program Files\lceda-pro\lceda-pro.exe",
    r"C:\Program Files\EasyEDA-Pro\easyeda-pro.exe",
    r"C:\Program Files (x86)\lceda-pro\lceda-pro.exe",
]


class LcedaBackend:
    name = "lceda"

    def __init__(
        self,
        cli: str | None = None,
        *,
        headless: bool = False,
        keep_session: bool = False,
        with_pcb: bool = False,
    ):
        self.cli = cli or os.environ.get("LCEDA_CLI") or self._find_cli()
        self.headless = headless
        self.keep_session = keep_session
        self.with_pcb = with_pcb
        self.js_dir = Path(__file__).resolve().parent / "js"

    # ---------- 基础调用 ----------

    @staticmethod
    def _find_cli() -> str | None:
        for name in ("lceda-pro", "easyeda-pro"):
            found = shutil.which(name)
            if found:
                return found
        for path in COMMON_PATHS:
            if Path(path).exists():
                return path
        return None

    def _require_cli(self) -> str:
        if not self.cli:
            raise LcedaError(
                "找不到 lceda-pro。请安装嘉立创EDA专业版 V4.1.60+，"
                "或设置环境变量 LCEDA_CLI 指向可执行文件。"
            )
        return self.cli

    def _exec(self, args: list[str], timeout_s: int = 120) -> dict:
        cli = self._require_cli()
        try:
            proc = subprocess.run(
                [cli, *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise LcedaError(f"命令超时（{timeout_s}s）：{cli} {' '.join(args[:3])}") from exc
        stdout = (proc.stdout or "").strip()
        stderr = (proc.stderr or "").strip()
        if not stdout:
            raise LcedaError(
                f"命令没有返回 JSON（exit={proc.returncode}）：{stderr[:500]}"
            )
        try:
            payload = json.loads(stdout)
        except json.JSONDecodeError:
            start = stdout.find("{")
            end = stdout.rfind("}")
            if start < 0 or end <= start:
                raise LcedaError(f"无法解析 CLI 输出：{stdout[:500]}")
            payload = json.loads(stdout[start : end + 1])
        if not payload.get("ok"):
            error = payload.get("error") or {}
            raise LcedaError(
                f"CLI 调用失败：{error.get('code')} {error.get('message')}"
            )
        return payload

    def doctor(self) -> dict:
        if not self.cli:
            return {
                "ok": False,
                "backend": self.name,
                "error": "未找到 lceda-pro",
                "cli": None,
            }
        try:
            payload = self._exec(["doctor"], timeout_s=60)
        except LcedaError as exc:
            return {"ok": False, "backend": self.name, "error": str(exc), "cli": self.cli}
        value = payload.get("value") or {}
        return {
            "ok": True,
            "backend": self.name,
            "cli": self.cli,
            "connected": bool(value.get("connected")),
            "endpoint": value.get("endpoint"),
            "bridgeVersion": value.get("bridgeVersion"),
            "versionMatch": value.get("versionMatch"),
        }

    def _open_session(self) -> str:
        args = ["open"]
        if self.headless:
            args += ["--headless", "true"]
        payload = self._exec(args, timeout_s=120)
        value = payload.get("value") or {}
        session = value.get("sessionId")
        if not session:
            raise LcedaError("open 没有返回 sessionId")
        return str(session)

    def _close_session(self, session: str) -> None:
        if self.keep_session:
            return
        try:
            self._exec(["session", "close", "--session", session, "--destroy"], timeout_s=60)
        except LcedaError:
            pass

    def _invoke(
        self,
        session: str,
        js_file: str,
        args: dict[str, Any],
        *,
        timeout_ms: int = 600000,
    ) -> dict:
        code = (self.js_dir / js_file).read_text(encoding="utf-8")
        payload = self._exec(
            [
                "invoke",
                "--session",
                session,
                "--ext-uuid",
                "eda",
                "--code",
                code,
                "--args",
                json.dumps(args, ensure_ascii=False),
                "--timeout",
                str(timeout_ms),
            ],
            timeout_s=max(120, timeout_ms // 1000 + 60),
        )
        return payload.get("value") or {}

    # ---------- 主流程 ----------

    def run(self, plan: DesignPlan, project_dir: Path | None = None) -> RunResult:
        stamp = datetime.now().strftime("%m%d-%H%M%S")
        friendly = f"{plan.spec.title}-{stamp}"
        slug = f"{plan.spec.name}-{stamp.lower()}"
        log: list[dict] = []
        session: str | None = None

        try:
            doctor = self.doctor()
            if not doctor.get("ok") or not doctor.get("connected"):
                raise LcedaError(
                    "lceda-pro 未连接编辑器。请先手动启动嘉立创EDA专业版客户端，"
                    "再运行 `lceda-pro doctor` 确认 connected=true。"
                )

            session = self._open_session()
            log.append({"step": "open", "ok": True, "session": session})

            created = self._invoke(
                session,
                "create.js",
                {"friendlyName": friendly, "slug": slug, "description": plan.spec.description},
                timeout_ms=180000,
            )
            real_dir = Path(str(created.get("projectDir", "")))
            if not real_dir.exists():
                raise LcedaError(f"工程目录未创建：{real_dir}")
            log.append({"step": "create", "ok": True, "projectDir": str(real_dir)})

            placed = self._invoke(
                session,
                "place.js",
                {"plan": plan.to_dict(), "projectDir": str(real_dir).replace("\\", "/")},
                timeout_ms=900000,
            )
            log.append(
                {
                    "step": "place",
                    "ok": True,
                    "placed": len(placed.get("placed", [])),
                    "ports": placed.get("ports"),
                    "drcPassed": placed.get("drcPassed"),
                    "violations": placed.get("violations", []),
                }
            )

            exported = self._invoke(
                session,
                "export.js",
                {"plan": plan.to_dict(), "projectDir": str(real_dir).replace("\\", "/")},
                timeout_ms=300000,
            )
            log.append({"step": "export", "ok": True, "artifacts": exported.get("artifacts", [])})

            notes: list[str] = [
                f"工程目录：{real_dir}",
                "器件检索按立创编号优先，失败后回退 alternate_lcsc / mpn。",
            ]

            # PCB 为可选阶段：失败不影响原理图闭环，但会记录在备注里。
            pcb_value: dict[str, Any] | None = None
            if self.with_pcb:
                try:
                    pcb_value = self._invoke(
                        session,
                        "pcb.js",
                        {"plan": plan.to_dict(), "projectDir": str(real_dir).replace("\\", "/")},
                        timeout_ms=1800000,
                    )
                    log.append(
                        {
                            "step": "pcb",
                            "ok": True,
                            "layout": pcb_value.get("layout"),
                            "route": pcb_value.get("route"),
                            "drcPassed": pcb_value.get("drcPassed"),
                        }
                    )
                    notes.append(f"PCB DRC：{pcb_value.get('drcPassed')}")
                    if pcb_value.get("gerberError"):
                        notes.append(f"Gerber 导出失败：{pcb_value['gerberError']}")
                except LcedaError as exc:
                    log.append({"step": "pcb", "ok": False, "error": str(exc)})
                    notes.append(f"PCB 阶段失败（不影响原理图验收）：{exc}")
            else:
                notes.append("本次未启用 PCB 阶段（加 --pcb 开启）。")

            netlist_text = ""
            netlist_path = real_dir / "netlist.net"
            if netlist_path.exists():
                netlist_text = netlist_path.read_text(encoding="utf-8", errors="replace")
            elif exported.get("netlist"):
                netlist_text = str(exported["netlist"])

            result = finalize_run(
                plan,
                real_dir,
                backend=self.name,
                netlist_text=netlist_text,
                drc_passed=bool(placed.get("drcPassed")),
                drc_violations=list(placed.get("violations") or []),
                log=log,
                notes=notes,
            )

            for name, rel in (
                ("schematic_png", "schematic.png"),
                ("eda_bom", "eda_BOM.csv"),
            ):
                path = real_dir / rel
                if path.exists():
                    result.artifacts[name] = str(path)
            for gerber in real_dir.glob("*.zip"):
                result.artifacts.setdefault("gerber", str(gerber))
                break

            return result

        except LcedaError as exc:
            log.append({"step": "error", "ok": False, "error": str(exc)})
            return RunResult(
                ok=False,
                backend=self.name,
                project_dir=str(project_dir or ""),
                log=log,
                errors=[str(exc)],
            )
        finally:
            if session:
                self._close_session(session)
