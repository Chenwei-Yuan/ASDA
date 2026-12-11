"""官方 easyeda-eprj3-skill 后端（V0.3.0 M2）。

边界：
- 工程文件生成、系统库实例化、原理图/PCB 落盘：eprj3-skill 的 build.js。
- 板框、器件坐标、原理图引脚标签：ASDA 本模块生成。
- 自动布线：嘉立创 EDA 客户端 autoRouting（通过 eprj3 eda.js route）。
- 逐引脚网表比对、DRC 归因、验收报告：ASDA。

本模块不复制 eprj3 源码，只以独立 Node 进程调用其公开脚本。
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter
from typing import Any

from . import __version__
from .backend import RunResult, finalize_run
from .execution import BackendFingerprint, _git_commit, package_version
from .lceda import LcedaBackend, new_run_dir, write_json
from .netlist import render_protel2
from .planner import Component, DesignPlan

MM_TO_MIL = 1000.0 / 25.4
DEFAULT_TIMEOUTS = {
    "geometry": 240,
    "build": 900,
    "import": 180,
    "route": 900,
    "drc": 180,
    "netlist": 180,
    "sch_drc": 180,
    "screenshot": 180,
    "export": 240,
    "reopen": 240,
}


class Eprj3Error(RuntimeError):
    pass


@dataclass(frozen=True)
class StageTiming:
    name: str
    elapsed_s: float
    ok: bool
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "elapsed_s": round(self.elapsed_s, 3),
                "ok": self.ok, "detail": self.detail}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _extract_json(text: str) -> Any:
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char not in "{[":
            continue
        try:
            value, _ = decoder.raw_decode(text[index:])
            return value
        except json.JSONDecodeError:
            continue
    raise Eprj3Error("命令输出中没有可解析的 JSON：" + text[:500])


def _value(comp: Component) -> str:
    """把 ASDA 的展示值转成 eprj3 可解析的工程值。"""
    value = (comp.value or comp.mpn or comp.part).strip()
    return value.replace("kΩ", "k").replace("MΩ", "M").replace("Ω", "")


def _rotate(x: float, y: float, angle: int) -> tuple[float, float]:
    angle %= 360
    if angle == 0:
        return x, y
    if angle == 90:
        return -y, x
    if angle == 180:
        return -x, -y
    if angle == 270:
        return y, -x
    raise Eprj3Error(f"不支持的旋转角：{angle}")


def _pin_direction(angle: int) -> tuple[int, int]:
    angle %= 360
    return {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}[angle]


class Eprj3Backend:
    name = "eprj3"

    def __init__(
        self, *, skill_dir: str | Path | None = None, node: str | None = None,
        cli: str | None = None, root: str | Path | None = None,
        timeouts: dict[str, int] | None = None,
    ):
        default_skill = (
            Path(__file__).resolve().parents[2].parent
            / "04_第三方技术调研" / "01_源码" / "easyeda-eprj3-skill"
        )
        self.skill_dir = Path(skill_dir or os.getenv("EPRJ3_SKILL_DIR") or default_skill).resolve()
        self.node = node or shutil.which("node") or "node"
        self.cli = cli or os.getenv("LCEDA_PRO_CLI") or os.getenv("EASYEDA_PRO_CLI") or LcedaBackend._find_cli()
        self.root = root
        self.timeouts = {**DEFAULT_TIMEOUTS, **(timeouts or {})}
        self._stage_timings: list[StageTiming] = []

    # ------------------------------------------------------------------ setup
    def _env(self) -> dict[str, str]:
        env = os.environ.copy()
        if self.cli:
            env["LCEDA_PRO_CLI"] = self.cli
            env["EASYEDA_PRO_CLI"] = self.cli
        env.setdefault("PYTHONUTF8", "1")
        return env

    def _node(self, script: str, args: list[str], *, timeout: int, step: str) -> tuple[str, str, int, float]:
        path = self.skill_dir / "scripts" / script
        if not path.is_file():
            raise Eprj3Error(f"找不到 eprj3 脚本：{path}")
        command = [self.node, str(path), *args]
        started = perf_counter()
        try:
            proc = subprocess.run(
                command, cwd=str(self.skill_dir), env=self._env(),
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=timeout, check=False,
            )
        except subprocess.TimeoutExpired as exc:
            elapsed = perf_counter() - started
            self._stage_timings.append(StageTiming(step, elapsed, False, f"超时 {timeout}s"))
            raise Eprj3Error(f"{step} 超过 {timeout} 秒") from exc
        elapsed = perf_counter() - started
        stdout = proc.stdout or ""
        stderr = proc.stderr or ""
        self._stage_timings.append(StageTiming(step, elapsed, proc.returncode == 0, stderr[-300:]))
        return stdout, stderr, proc.returncode, elapsed

    def _json(self, script: str, args: list[str], *, timeout: int, step: str) -> Any:
        stdout, stderr, code, _ = self._node(script, args, timeout=timeout, step=step)
        if code:
            raise Eprj3Error(f"{step} 失败（exit={code}）：{stderr[-800:] or stdout[-800:]}")
        return _extract_json(stdout)

    def _eda(self, command: str, project: Path, args: list[str], *, timeout: int, step: str) -> Any:
        return self._json("eda.js", [command, "--dir", str(project), *args], timeout=timeout, step=step)

    # --------------------------------------------------------------- metadata
    def fingerprint(self) -> BackendFingerprint:
        version = package_version(self.skill_dir / "package.json")
        commit = _git_commit(self.skill_dir)
        eda_version = None
        try:
            doctor = self._json("eda.js", ["doctor"], timeout=60, step="doctor")
            if isinstance(doctor, dict):
                eda_version = (doctor.get("value") or {}).get("rawVersion") or (doctor.get("value") or {}).get("version")
        except Eprj3Error:
            pass
        return BackendFingerprint(
            backend=self.name,
            asda_version=__version__,
            asda_commit=_git_commit(Path(__file__).resolve().parents[2]),
            toolchain={
                "node": self._node_version(),
                "skill_dir": str(self.skill_dir),
                "skill_package_version": version,
                "cli": self.cli,
            },
            eda_version=str(eda_version) if eda_version else None,
            timeouts=dict(self.timeouts),
            capabilities={
                "project_create": True, "schematic": True, "pcb": True,
                "route": True, "netlist": True, "sch_drc": True, "pcb_drc": True,
                "reopen": True, "gerber": True, "pnp": True,
            },
            source={
                "kind": "external-process",
                "repository": "https://github.com/easyeda/easyeda-eprj3-skill",
                "license": "MIT",
                "version": version,
                "commit": commit,
            },
        )

    def _node_version(self) -> str | None:
        try:
            proc = subprocess.run([self.node, "--version"], capture_output=True, text=True, timeout=10, check=False)
        except (OSError, subprocess.SubprocessError):
            return None
        return (proc.stdout or "").strip() or None

    def doctor(self) -> dict:
        try:
            value = self._json("eda.js", ["doctor"], timeout=60, step="doctor")
        except Eprj3Error as exc:
            return {"ok": False, "backend": self.name, "error": str(exc)}
        value = value.get("value", value) if isinstance(value, dict) else {}
        return {"ok": bool(value.get("ok")), "backend": self.name, **value}

    # --------------------------------------------------------------- mapping
    def _parts(self, plan: DesignPlan) -> list[dict[str, Any]]:
        by_ref: dict[str, dict[str, str]] = {comp.ref: {} for comp in plan.components}
        for conn in plan.connections:
            by_ref[conn.ref][conn.pin] = conn.net
        parts = []
        for comp in plan.components:
            parts.append({
                "id": comp.ref,
                "ic": comp.mpn or comp.part,
                "lcsc": comp.lcsc,
                "value": _value(comp),
                "pins": dict(sorted(by_ref[comp.ref].items(), key=lambda item: int(item[0]))),
                "autoNC": True,
            })
        return parts

    def _base_design(self, plan: DesignPlan) -> dict[str, Any]:
        return {
            "name": plan.spec.name,
            "parts": self._parts(plan),
            "nets": list(plan.nets.keys()),
        }

    def _schematic_placements(self, plan: DesignPlan) -> dict[str, list[int]]:
        # 原理图单位是 10 mil；坐标只需要可读、互不重叠。
        slots = {
            "JH1": (180, 660), "JH2": (180, 400), "J1": (180, 140), "J2": (450, 140),
            "U1": (600, 660), "U2": (600, 400), "U3": (600, 140),
            "R1": (900, 660), "C1": (900, 530), "C2": (900, 400),
        }
        out: dict[str, list[int]] = {}
        used: set[tuple[int, int]] = set()
        for index, comp in enumerate(plan.components):
            slot = slots.get(comp.ref)
            if slot is None or slot in used:
                # 未命名器件按网格放，避免和已用槽位重合。
                for row in range(8):
                    candidate = (900, 660 - row * 100)
                    if candidate not in used:
                        slot = candidate
                        break
            used.add(slot)
            out[comp.ref] = [slot[0], slot[1], 0]
        return out

    def _pcb_placements(self, plan: DesignPlan) -> dict[str, list[float | int]]:
        width = plan.spec.board.width_mm * MM_TO_MIL
        height = plan.spec.board.height_mm * MM_TO_MIL
        out: dict[str, list[float | int]] = {}
        headers_15 = [c.ref for c in plan.components if c.part == "header_1x15"]
        headers_8 = [c.ref for c in plan.components if c.part.startswith("header_1x8")]
        muxes = [c.ref for c in plan.components if c.role in {"row_mux", "col_mux"} or c.part == "cd4051"]
        passives = [c.ref for c in plan.components if c.role in {"pulldown", "decoupling"}]

        if headers_15:
            out[headers_15[0]] = [round(width / 2, 2), round(height - 80, 2), 0]
        if len(headers_15) > 1:
            out[headers_15[1]] = [round(width / 2, 2), 80, 0]
        for index, ref in enumerate(headers_8):
            out[ref] = [80 if index == 0 else round(width - 80, 2), round(height / 2, 2), 90]
        if muxes:
            out[muxes[0]] = [round(width * 0.33, 2), round(height * 0.65, 2), 0]
        if len(muxes) > 1:
            out[muxes[1]] = [round(width * 0.33, 2), round(height * 0.35, 2), 0]
        if len(muxes) > 2:
            out[muxes[2]] = [round(width * 0.55, 2), round(height * 0.50, 2), 0]
        for index, ref in enumerate(passives):
            # 三个无源件纵向错开，避免 0603 焊盘互相侵入。
            y = round(height * (0.68 - index * 0.18), 2)
            out[ref] = [round(width * 0.78, 2), max(150.0, min(y, height - 150)), 0]

        # 兜底：没被规则覆盖的器件放到右侧空区。
        used = list(out.values())
        for comp in plan.components:
            if comp.ref in out:
                continue
            y = 120 + (len(used) % 6) * 150
            out[comp.ref] = [round(width * 0.82, 2), min(y, height - 120), 0]
            used.append(out[comp.ref])
        return out

    def _schematic(self, geometry: dict[str, Any], placements: dict[str, list[int]]) -> dict[str, Any]:
        wires = []
        for part in geometry.get("parts", []):
            ref = part.get("ref")
            if ref not in placements:
                continue
            x, y, angle = placements[ref]
            for pin in part.get("pins", []):
                net = pin.get("net")
                if not net or net == "NC":
                    continue
                px, py = _rotate(float(pin["at"][0]), float(pin["at"][1]), angle)
                ax, ay = x + px, y + py
                dx, dy = _pin_direction(int(pin.get("rotation", 0)) + angle)
                wires.append({
                    "net": net,
                    "points": [[ax, ay], [ax + dx * 35, ay + dy * 35]],
                    "label": True,
                })
        return {"place": placements, "wires": wires}

    def _pcb(self, plan: DesignPlan, placements: dict[str, list[float | int]]) -> dict[str, Any]:
        return {
            "mode": "placed-only",
            "place": placements,
            "rules": {
                "clearance": 10, "trackWidth": 10, "edgeClearance": 12,
                "minDrill": 12, "minRing": 4, "minAngle": 45,
            },
        }

    def _design(self, plan: DesignPlan, geometry: dict[str, Any]) -> dict[str, Any]:
        design = self._base_design(plan)
        design["powers"] = {
            "+5V": {"style": "up"},
            "GND": {"style": "down"},
        }
        design["board"] = {
            "width": round(plan.spec.board.width_mm * MM_TO_MIL, 3),
            "height": round(plan.spec.board.height_mm * MM_TO_MIL, 3),
            "layers": plan.spec.board.layers,
        }
        design["sch"] = self._schematic(geometry, self._schematic_placements(plan))
        design["pcb"] = self._pcb(plan, self._pcb_placements(plan))
        return design

    # ------------------------------------------------------------- verification
    @staticmethod
    def _netlist_errors(plan: DesignPlan, data: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        parts = {part.get("ref"): part for part in data.get("parts", [])}
        expected_pins = {(conn.ref, conn.pin): conn.net for conn in plan.connections}
        for comp in plan.components:
            actual_part = parts.get(comp.ref)
            if not actual_part:
                errors.append(f"网表缺少器件 {comp.ref}")
                continue
            actual = actual_part.get("pins") or {}
            for number in range(1, comp.pin_count + 1):
                pin = str(number)
                want = expected_pins.get((comp.ref, pin), "")
                got = actual.get(pin, "")
                if want != got:
                    errors.append(f"引脚 {comp.ref}.{pin} 网表为 {got!r}，预期 {want!r}")
        for name, endpoints in plan.nets.items():
            want = sorted(f"{ref}.{pin}" for ref, pin in endpoints)
            got = sorted(data.get("nets", {}).get(name, []))
            if want != got:
                errors.append(f"网络 {name} 端点不一致：预期 {want}，实际 {got}")
        extra = sorted(set(data.get("nets", {})) - set(plan.nets))
        if extra:
            errors.append("网表出现计划外网络：" + ", ".join(extra))
        return errors

    @staticmethod
    def _netlist_text(plan: DesignPlan, data: dict[str, Any]) -> str:
        lines = [f"# eprj3 netlist export {_now()}", f"# project {plan.spec.name}"]
        for part in data.get("parts", []):
            lines.append(f"{part.get('ref')} {part.get('footprint') or ''} {part.get('name') or ''}".rstrip())
        for name, pins in sorted((data.get("nets") or {}).items()):
            lines.append(f"{name}: {', '.join(sorted(pins))}")
        return "\n".join(lines) + "\n"

    # -------------------------------------------------------------------- run
    def run(self, plan: DesignPlan, project_dir: Path | None = None) -> RunResult:
        self._stage_timings = []
        directory = new_run_dir(project_dir or self.root, plan.spec.name)
        project = directory / "project"
        project.mkdir(parents=True, exist_ok=True)
        artifacts: dict[str, str] = {"project": str(project)}
        log: list[dict[str, Any]] = []
        notes: list[str] = [
            "工程文件生成：easyeda-eprj3-skill build.js（外部 Node 进程）。",
            "布局规划：ASDA Eprj3Backend 生成板框和器件坐标；未复制任何已有走线。",
            "自动布线：嘉立创 EDA 客户端 pcb_Document.autoRouting（eprj3 eda.js route）。",
            "网表/DRC/验收：ASDA 逐引脚比对与客户端 DRC；eprj3 本地检查只作预检。",
        ]
        errors: list[str] = []
        netlist_errors: list[str] = []
        drc_passed = False
        netlist_text = ""
        started = perf_counter()

        try:
            artifacts["plan"] = str(write_json(directory / "plan.json", plan.to_dict()))
            artifacts["expected_netlist"] = str(directory / "expected.net")
            Path(artifacts["expected_netlist"]).write_text(render_protel2(plan), encoding="utf-8")
            if plan.spec.source_path:
                source = Path(plan.spec.source_path)
                if source.is_file():
                    shutil.copyfile(source, directory / "input.yaml")
                    artifacts["input"] = str(directory / "input.yaml")

            fingerprint = self.fingerprint()
            artifacts["backend_fingerprint"] = str(write_json(directory / "backend_fingerprint.json", fingerprint.to_dict()))

            base = self._base_design(plan)
            base_path = write_json(directory / "design.base.json", base)
            geometry = self._json(
                "build.js", ["--design", str(base_path), "--dir", str(directory / "geometry"), "--geometry"],
                timeout=self.timeouts["geometry"], step="geometry",
            )
            artifacts["geometry"] = str(write_json(directory / "geometry.json", geometry))

            design = self._design(plan, geometry)
            design_path = write_json(directory / "design.json", design)
            artifacts["design"] = str(design_path)

            build_report = directory / "build.json"
            stdout, stderr, code, elapsed = self._node(
                "build.js",
                ["--design", str(design_path), "--dir", str(project), "--report", str(build_report)],
                timeout=self.timeouts["build"], step="build",
            )
            log.append({"step": "build", "exit_code": code, "elapsed_s": round(elapsed, 3),
                        "stdout": stdout[-2000:], "stderr": stderr[-2000:]})
            if build_report.is_file():
                artifacts["build_report"] = str(build_report)
                report = json.loads(build_report.read_text(encoding="utf-8-sig"))
                artifacts["build_gates"] = str(write_json(directory / "build_gates.json", {
                    "validate": report.get("validate"), "erc": report.get("erc"),
                    "lint": report.get("lint"), "netcheck": report.get("audit", {}).get("netcheck"),
                    "mode": report.get("pcb", {}).get("mode"),
                    "elapsed_ms": report.get("elapsed_ms"),
                }))
            if code:
                raise Eprj3Error(f"eprj3 build 失败（exit={code}）：{stderr[-1200:] or stdout[-1200:]}")

            # 离线写入 PCB 后补一次同步，避免 Netlist Error 徽标残留。
            try:
                imported = self._eda(
                    "run", project, ["--file", str(self._script("eprj3_import.js")), "--pcb", "--save"],
                    timeout=self.timeouts["import"], step="import",
                )
                artifacts["import"] = str(write_json(directory / "import.json", imported))
            except Eprj3Error as exc:
                notes.append("importChanges 未完成：" + str(exc))

            # 官方系统库器件默认不带 Value 字段（有 Supplier Part / MPN）。
            # 在布线前补齐并再次同步，保证 BOM/PnP 的 Value 不为空。
            try:
                attrs = self._eda(
                    "run", project, ["--file", str(self._script("eprj3_attrs.js")), "--save"],
                    timeout=self.timeouts["import"], step="attrs",
                )
                artifacts["attrs"] = str(write_json(directory / "attrs.json", attrs))
                imported_attrs = self._eda(
                    "run", project, ["--file", str(self._script("eprj3_import.js")), "--pcb", "--save"],
                    timeout=self.timeouts["import"], step="import_attrs",
                )
                artifacts["import_attrs"] = str(write_json(directory / "import_attrs.json", imported_attrs))
            except Eprj3Error as exc:
                notes.append("Value/LCSC/MPN 属性同步未完成：" + str(exc))

            # 真实自动布线，不使用设计计划中预先复制的走线。
            routed = self._eda("route", project, [], timeout=self.timeouts["route"], step="route")
            artifacts["route"] = str(write_json(directory / "route.json", routed))

            drc = self._eda(
                "run", project, ["--file", str(self._script("eprj3_drc.js")), "--pcb"],
                timeout=self.timeouts["drc"], step="drc",
            )
            drc_value = drc.get("value", drc) if isinstance(drc, dict) else {}
            drc_violations = drc_value.get("violations", []) if isinstance(drc_value, dict) else []
            drc_passed = isinstance(drc_value, dict) and drc_value.get("count", len(drc_violations)) == 0
            artifacts["pcb_drc"] = str(write_json(directory / "pcb_drc.json", drc_value))

            sch_drc = self._eda("sch-drc", project, [], timeout=self.timeouts["sch_drc"], step="sch_drc")
            artifacts["sch_drc"] = str(write_json(directory / "sch_drc.json", sch_drc))

            netlist_path = directory / "netlist.json"
            self._eda("netlist", project, ["--out", str(netlist_path)], timeout=self.timeouts["netlist"], step="netlist")
            data = json.loads(netlist_path.read_text(encoding="utf-8-sig"))
            artifacts["netlist_json"] = str(netlist_path)
            netlist_errors = self._netlist_errors(plan, data)
            netlist_text = self._netlist_text(plan, data)
            artifacts["netlist"] = str(directory / "netlist.net")
            Path(artifacts["netlist"]).write_text(netlist_text, encoding="utf-8")
            artifacts["netlist_check"] = str(write_json(directory / "netlist_check.json", {
                "errors": netlist_errors, "parts": data.get("stats", {}).get("parts"),
                "pins": data.get("stats", {}).get("pins"), "nets": data.get("stats", {}).get("nets"),
            }))

            screenshot_dir = directory / "screens"
            try:
                screenshot = self._eda(
                    "screenshot", project, ["--out", str(screenshot_dir), "--doc", "pcb"],
                    timeout=self.timeouts["screenshot"], step="screenshot",
                )
                artifacts["screens"] = str(screenshot_dir)
                artifacts["screenshot_meta"] = str(write_json(directory / "screenshot.json", screenshot))
            except Eprj3Error as exc:
                notes.append("PCB 截图未完成：" + str(exc))

            self._export(project, directory, artifacts, notes)

            reopened = self._reopen(plan, project, directory)
            artifacts["reopen"] = str(write_json(directory / "reopen.json", reopened))
            if not reopened.get("ok"):
                errors.extend(reopened.get("errors", ["独立重开未通过"]))
        except (Eprj3Error, OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
            errors.append(str(exc))
        finally:
            timing = [item.to_dict() for item in self._stage_timings]
            artifacts["timings"] = str(write_json(directory / "timings.json", {
                "total_s": round(perf_counter() - started, 3), "stages": timing,
            }))

        result = finalize_run(
            plan, directory, backend=self.name,
            netlist_text=netlist_text, drc_passed=drc_passed,
            drc_violations=[json.dumps(item, ensure_ascii=False) for item in (locals().get("drc_violations") or [])],
            log=log, notes=notes, run_errors=errors, artifacts=artifacts,
            netlist_errors=netlist_errors,
        )
        return result

    def _script(self, name: str) -> Path:
        return Path(__file__).resolve().parent / "js" / name

    def _export(self, project: Path, directory: Path, artifacts: dict[str, str], notes: list[str]) -> None:
        try:
            gerber = self._eda(
                "run", project, ["--file", str(self._script("eprj3_export_gerber.js")), "--pcb"],
                timeout=self.timeouts["export"], step="export_gerber",
            )
            value = gerber.get("value", gerber) if isinstance(gerber, dict) else {}
            if value.get("b64"):
                target = directory / (value.get("name") or "gerber.zip")
                target.write_bytes(base64.b64decode(value["b64"]))
                artifacts["gerber"] = str(target)
                artifacts["gerber_bytes"] = str(value.get("size"))
            else:
                notes.append("Gerber 导出未返回文件")
        except Eprj3Error as exc:
            notes.append("Gerber 导出未完成：" + str(exc))

        try:
            package = self._eda(
                "run", project, ["--file", str(self._script("eprj3_export_bom_pnp.js")), "--pcb"],
                timeout=self.timeouts["export"], step="export_bom_pnp",
            )
            value = package.get("value", package) if isinstance(package, dict) else {}
            for key, fallback in (("bom", "BOM_EDA.xlsx"), ("pnp", "PnP_EDA.csv")):
                item = value.get(key)
                if item and item.get("b64"):
                    target = directory / (item.get("name") or fallback)
                    target.write_bytes(base64.b64decode(item["b64"]))
                    artifacts[key] = str(target)
        except Eprj3Error as exc:
            notes.append("BOM/PnP 导出未完成：" + str(exc))

    def _reopen(self, plan: DesignPlan, project: Path, directory: Path) -> dict[str, Any]:
        """新会话重开：网表、器件数、走线数、DRC。"""
        errors: list[str] = []
        artifacts: dict[str, Any] = {}
        try:
            netlist_path = directory / "reopen_netlist.json"
            self._eda("netlist", project, ["--out", str(netlist_path)], timeout=self.timeouts["reopen"], step="reopen_netlist")
            data = json.loads(netlist_path.read_text(encoding="utf-8-sig"))
            net_errors = self._netlist_errors(plan, data)
            if net_errors:
                errors.extend(net_errors)
            artifacts["netlist"] = str(netlist_path)
            artifacts["netlist_errors"] = net_errors
            reopened = self._eda(
                "run", project, ["--file", str(self._script("eprj3_reopen.js")), "--pcb"],
                timeout=self.timeouts["reopen"], step="reopen_pcb",
            )
            value = reopened.get("value", reopened) if isinstance(reopened, dict) else {}
            artifacts["pcb"] = value
            if value.get("drcCount", 0) != 0:
                errors.append(f"独立重开 DRC 仍有 {value.get('drcCount')} 条")
        except (Eprj3Error, OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
            errors.append("独立重开失败：" + str(exc))
        return {"ok": not errors, "errors": errors, **artifacts}

    # ---------------------------------------------------------------- reopen API
    def reopen(
        self, plan: DesignPlan, manifest: Path, *,
        output_root: str | Path | None = None,
        page_source: str | None = None,
        expected_routing: dict | None = None,
    ) -> RunResult:
        """兼容 ExecutionBackend 的独立重开入口；manifest 为工程目录或 .eprj3。"""
        project = Path(manifest)
        if project.suffix == ".eprj3":
            project = project.parent
        directory = new_run_dir(output_root or self.root, "reopen-" + plan.spec.name)
        result = self._reopen(plan, project, directory)
        return finalize_run(
            plan, directory, backend=self.name, netlist_text="", drc_passed=result["ok"],
            run_errors=result.get("errors", []), artifacts={
                key: str(value) for key, value in result.items()
                if key in {"netlist", "pcb"} and isinstance(value, str)
            },
        )
