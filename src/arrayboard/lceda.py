"""Schematic generation through the desktop JLCEDA Pro CLI."""

from __future__ import annotations

import base64
import binascii
import csv
import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter, sleep
from typing import Any
from uuid import uuid4

from . import pcb, route
from .archive import archive_target
from .backend import RunResult, finalize_run
from .netlist import parse_protel2, parse_protel2_parts, render_protel2, verify_netlist
from .planner import DesignPlan


class LcedaError(RuntimeError):
    pass


DRC_EXPLANATIONS = {
    "ATTRMATCHCODE": "EDA 检出器件属性与供应商编号的标准化匹配差异。库和网表物料字段另行核对，原始警告保留。",
}
FORMAT_EXPLANATIONS = {
    "COMPANION_MISSING": "检查器提示缺少配套记录。当前客户端的图页和默认模板文档未写入 CANVAS 时，编辑器使用默认画布。",
    "REF_UNVERIFIABLE": "当前文件的记录流不含引用目标，检查器无法跨文件核对。工程清单另行核对生成页归属。",
}


def write_json(path: Path, value: Any) -> Path:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def new_run_dir(root: str | Path | None, name: str) -> Path:
    prefix = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = (Path(root) if root else Path("build/lceda")) / f"{name}-{prefix}-{uuid4().hex[:8]}"
    path = path.resolve()
    path.mkdir(parents=True, exist_ok=False)
    return path


def retain_input(spec_path: str | Path, directory: Path) -> None:
    if Path(spec_path).is_file():
        shutil.copyfile(spec_path, directory / "input.yaml")


class LcedaBackend:
    name = "lceda"
    js_dir = Path(__file__).resolve().parent / "js"

    def __init__(
        self, cli: str | None = None, *, root: str | Path | None = None,
        headless: bool = False, keep_session: bool = False, with_pcb: bool = False,
        with_route: bool = False,
    ):
        self.cli = cli or os.getenv("LCEDA_CLI") or self._find_cli()
        self.root = root
        self.headless = headless
        self.keep_session = keep_session
        self.with_pcb = with_pcb
        self.with_route = with_route

    @staticmethod
    def _find_cli() -> str | None:
        for name in ("lceda-pro", "easyeda-pro"):
            if found := shutil.which(name):
                return found
        for root in (os.getenv("ProgramFiles"), os.getenv("ProgramFiles(x86)")):
            if root:
                for folder, executable in (("lceda-pro", "lceda-pro.exe"), ("EasyEDA-Pro", "easyeda-pro.exe")):
                    path = Path(root, folder, executable)
                    if path.is_file():
                        return str(path)
        return None

    def _transport(self, args: list[str], timeout: int) -> tuple[int, str, str]:
        if os.getenv("ARRAYBOARD_LCEDA_STDIO") == "1":
            request = {"cli": self.cli, "command_line": subprocess.list2cmdline(args), "timeout_s": timeout}
            print("\nARRAYBOARD_LCEDA " + json.dumps(request), flush=True)
            line = sys.stdin.readline()
            if not line:
                raise LcedaError("PowerShell CLI relay closed without a response")
            response = json.loads(line)
            if response.get("timed_out"):
                raise subprocess.TimeoutExpired(
                    [self.cli, *args], timeout, response["stdout"].encode("utf-8"), response["stderr"].encode("utf-8")
                )
            return response["returncode"], response["stdout"].strip(), response["stderr"].strip()

        # EDA writes large results to stdout. Disk handles bound the wait on
        # Windows even if a descendant keeps the inherited handles open.
        with TemporaryDirectory(prefix="arrayboard-cli-") as temp:
            out, err = Path(temp, "stdout"), Path(temp, "stderr")
            with out.open("wb") as stdout, err.open("wb") as stderr:
                proc = subprocess.run([self.cli, *args], stdin=subprocess.DEVNULL,
                                      stdout=stdout, stderr=stderr, timeout=timeout, check=False)
            return (proc.returncode, out.read_bytes().decode("utf-8-sig").strip(),
                    err.read_bytes().decode("utf-8-sig", errors="backslashreplace").strip())

    def _exec(
        self, args: list[str], log: list[dict], step: str, *, timeout: int = 60,
        externalized: dict[str, str] | None = None, value_type: type = dict,
    ) -> Any:
        start = perf_counter()
        entry = {"step": step, "command": [self.cli, *args]}
        log.append(entry)
        try:
            if not self.cli:
                raise LcedaError("找不到 EDA CLI，请设置 LCEDA_CLI 或使用 --cli。")
            returncode, stdout, stderr = self._transport(args, timeout)
            entry.update(exit_code=returncode, stderr=stderr)
            try:
                payload = json.loads(stdout)
            except json.JSONDecodeError as exc:
                entry["stdout"] = stdout
                raise LcedaError(f"{step} 的 CLI 返回不是 JSON（exit={returncode}）：{stderr[:300]}") from exc
            if not isinstance(payload, dict) or not isinstance(payload.get("ok"), bool):
                entry["response"] = payload
                raise LcedaError(f"{step} 的 CLI 返回缺少状态")
            entry["response"] = payload
            value = payload.get("value")
            if externalized and isinstance(value, dict):
                entry["response"] = {
                    **payload,
                    "value": {key: {"artifact": externalized[key]} if key in externalized and item else item
                              for key, item in value.items()},
                }
            if returncode or not payload["ok"]:
                error = payload.get("error") or {}
                raise LcedaError(f"{step} 失败（exit={returncode}）：{error.get('code', '')} {error.get('message') or stderr}")
            if not isinstance(value, value_type):
                raise LcedaError(f"{step} 的 CLI 返回结果类型错误")
            return value
        except subprocess.TimeoutExpired as exc:
            entry["stdout"] = (exc.stdout or b"").decode("utf-8-sig", errors="backslashreplace")
            entry["stderr"] = (exc.stderr or b"").decode("utf-8-sig", errors="backslashreplace")
            error = LcedaError(f"{step} 超过 {timeout} 秒")
            entry["error"] = str(error)
            raise error from exc
        except (OSError, UnicodeError, LcedaError) as exc:
            entry["error"] = str(exc)
            raise LcedaError(str(exc)) from exc
        finally:
            entry["duration_s"] = round(perf_counter() - start, 3)

    def doctor(self, log: list[dict] | None = None) -> dict:
        if log is None:
            log = []
        result = {"ok": False, "backend": self.name, "cli": self.cli, "connected": False}
        try:
            value = self._exec(["doctor"], log, "doctor")
            result.update(value)
            version = re.match(r"^(\d+)\.(\d+)\.(\d+)", str(value.get("bridgeVersion")))
            compatible = bool(version and tuple(map(int, version.groups())) >= (4, 1, 126))
            result["ok"] = value.get("connected") is True and value.get("versionMatch") is True and compatible
            if not result["ok"]:
                result["error"] = "需要已连接且版本匹配的嘉立创EDA专业版 4.1.126 或更新版。"
            result.update(self._exec(["mode", "query"], log, "mode"))
        except LcedaError as exc:
            result.update(ok=False, error=str(exc))
        return result

    def _invoke(
        self, session: str, temp: Path, script: str, request: dict, log: list[dict],
        *, timeout: int = 120, externalized: dict[str, str] | None = None,
    ) -> dict:
        # Serialize the whole request into a UTF-8 file to avoid Windows quoting and length limits.
        file = temp / f"{script}.js"
        js = (self.js_dir / file.name).read_text(encoding="utf-8")
        file.write_text("const request = " + json.dumps(request, ensure_ascii=True) + ";\n" + js, encoding="utf-8")
        return self._exec(
            ["invoke", "--session", session, "--code-file", str(file), "--timeout", str(timeout * 1000)],
            log, script, timeout=timeout + 20, externalized=externalized,
        )

    @staticmethod
    def _verify_parts(plan: DesignPlan, netlist: str, bom: str) -> dict:
        expected = {
            comp.ref: (comp.lcsc, comp.mpn, comp.footprint) for comp in plan.components
        }
        fields = ("Supplier Part", "Manufacturer Part", "Footprint")
        problems = []

        def compare(label: str, actual: dict) -> None:
            for ref in sorted(expected.keys() | actual.keys()):
                if expected.get(ref) != actual.get(ref):
                    problems.append(f"{label} {ref}：预期 {expected.get(ref)}，回读 {actual.get(ref)}")

        try:
            netlist_items = parse_protel2_parts(netlist)
        except ValueError as exc:
            problems.append(str(exc))
        else:
            compare("网表器件", {
                ref: (props.get(fields[0]), props.get(fields[1]), props.get("FOOTPRINT"))
                for ref, props in netlist_items.items()
            })

        bom_items = {}
        if bom.lstrip("\ufeff").strip():
            bom_lines = bom.lstrip("\ufeff").strip().splitlines()
            delimiter = "\t" if "\t" in bom_lines[0] else ","
            for row in csv.DictReader(bom_lines, delimiter=delimiter):
                refs = (row.get("Designator") or "").replace(" ", "").split(",")
                if str(len(refs)) != row.get("Quantity") or not all(refs):
                    problems.append(f"EDA BOM 数量或位号无效：{refs}")
                for ref in refs:
                    if ref in bom_items:
                        problems.append(f"EDA BOM 重复位号 {ref}")
                    bom_items[ref] = tuple(row.get(field) for field in fields)
        compare("EDA BOM", bom_items)
        return {"ok": not problems, "refs": len(bom_items), "errors": problems}

    def _format_checks(self, project: Path, name: str, target: dict, log: list[dict]) -> dict:
        manifest = project / (name + ".eprj3")
        if not manifest.is_file():
            raise LcedaError("未找到已落盘的 EPRJ3 工程清单")
        data = json.loads(manifest.read_text(encoding="utf-8-sig"))
        profile = data["profile"]
        page = profile["sheets"][target["pageId"]]
        schematic = profile["schematics"][page["schematic_uuid"]]
        if schematic["uuid"] != target["schematicId"]:
            raise LcedaError("工程清单中的图页归属与 EDA 不一致")
        page_path = project / "sch" / schematic["name"] / (page["title"] + ".esch2")
        if not page_path.is_file():
            raise LcedaError("未找到工程清单所指向的原理图源文件")

        checks = {}
        for path in sorted(project.rglob("*")):
            if not path.is_file() or path.suffix not in {".esch2", ".epcb2", ".epan2"}:
                continue
            relative = path.relative_to(project).as_posix()
            try:
                value = self._exec(["format", "validate", "--file", str(path)], log, "format " + relative)
            except LcedaError as exc:
                value = (log[-1].get("response") or {}).get("value")
                checks[relative] = {"ok": False, "error": str(exc), "details": value}
            else:
                checks[relative] = value
        generated_page = page_path.relative_to(project).as_posix()
        invalid = {file for file, value in checks.items()
                   if value.get("ok") is not True or value.get("summary", {}).get("error") != 0}
        return {
            "ok": not invalid, "strict_ok": not invalid, "generated_pcb": target.get("pcbSource"),
            "manifest": manifest.name, "generated_page": generated_page, "checks": checks,
            "explanations": FORMAT_EXPLANATIONS,
        }

    def _pcb_route(self, session, temp, plan, target, directory, artifacts, log):
        """Route the synced PCB, then prove the copper electrically and re-save it."""
        routing = route.routing_plan(plan)
        attempts = route.route_attempts(plan, routing)
        artifacts["route_plan"] = str(write_json(directory / "route_plan.json", {
            "classes": routing["classes"], "copperLayers": routing["copperLayers"],
            "attempts": [{"label": item["label"], "engine": item["engine"]} for item in attempts],
        }))
        data = self._invoke(session, temp, "route", {
            "phase": "route", "target": target, "attempts": attempts,
        }, log, timeout=1500, externalized={"png": "pcb_routed.png"})
        png = data.pop("png", None)
        if isinstance(png, dict) and png.get("artifact"):
            data["png"] = png["artifact"]
        errors = [f"PCB 布线 {data['stage']}：{error}" for error in data["errors"]]
        if png:
            image_path = directory / "pcb_routed.png"
            try:
                image = base64.b64decode(png, validate=True)
                if not image.startswith(b"\x89PNG\r\n\x1a\n"):
                    raise ValueError("缺少 PNG 文件头")
                image_path.write_bytes(image)
                artifacts["pcb_routed_png"] = str(image_path)
            except (binascii.Error, ValueError, TypeError) as exc:
                errors.append(f"布线后渲染图写入失败：{exc}")

        copper_layers = [layer["id"] for layer in data.get("copper", [])]
        verdict = route.evaluate(plan, data, copper_layers, data.get("attempts", []))
        artifacts["pcb_route_attempts"] = str(write_json(directory / "pcb_route_attempts.json", {
            "rules": data.get("rules"), "before": data.get("before"), "attempts": data.get("attempts", []),
        }))
        artifacts["pcb_route_copper"] = str(write_json(directory / "pcb_route_copper.json", {
            "components": data.get("components", []), "lines": data.get("lines", []),
            "vias": data.get("vias", []), "ratlines": data.get("ratlines", []),
        }))
        artifacts["pcb_route_connectivity"] = str(write_json(
            directory / "pcb_route_connectivity.json", verdict["connectivity"]))
        artifacts["pcb_route_drc"] = str(write_json(directory / "pcb_route_drc.json", {
            "ok": verdict["drc"]["ok"], "state": verdict["drc"]["state"],
            "total": verdict["drc"]["total"], "unexplained": verdict["drc"]["unexplained"],
            "expected_unrouted": verdict["drc"]["expected_unrouted"],
            "raw": verdict["drc"]["raw"],
        }))
        artifacts["pcb_route_verdict"] = str(write_json(directory / "pcb_route_verdict.json", {
            key: value for key, value in verdict.items() if key != "drc"
        }))
        if not verdict["ok"]:
            errors.extend(f"自动布线：{reason}" for reason in verdict["reasons"])
        return errors, data

    def _pcb_generate(self, session, temp, project, name, plan, target, directory, artifacts, log):
        if plan.spec.board.width_mm < pcb.NANO_ENVELOPE:
            raise LcedaError(f"板框过小：Nano 横向模块至少需要 {pcb.NANO_ENVELOPE:g} mm")
        link = self._invoke(session, temp, "pcb_link", target, log, timeout=60)
        request = {"target": {**target, **link}, "boardSpec": plan.to_dict()["spec"]["board"]}
        synced = self._invoke(session, temp, "pcb", {**request, "phase": "sync"}, log, timeout=90)
        artifacts["pcb_sync"] = str(write_json(directory / "pcb_sync.json", synced))
        comparison = pcb.synchronization(plan, synced)
        if synced["errors"] or not comparison["ok"]:
            write_json(directory / "pcb_sync_diff.json", comparison)
            raise LcedaError("PCB 同步失败：" + "；".join(synced["errors"] + comparison["errors"]))
        positions = pcb.initial_layout(plan, synced)
        layout = self._invoke(session, temp, "pcb", {
            **request, "phase": "layout", "positions": positions,
        }, log, timeout=120, externalized={"png": "pcb.png"})
        layout["geometries"] = synced["geometries"]
        if layout.get("identity", {}).get("boardId"):
            target["boardId"] = layout["identity"]["boardId"]
        errors = self._pcb_reports(plan, layout, directory, artifacts)
        if layout.get("saved") is True:
            link_on_disk = self._wait_pcb_source(project / (name + ".eprj3"), target, layout)
            artifacts["pcb_persist"] = str(write_json(directory / "pcb_persist.json", link_on_disk))
            if not link_on_disk["ok"]:
                errors.append("PCB 落盘失败，详见 pcb_persist.json")
            else:
                target["pcbSource"] = link_on_disk["pcbSource"]
                target["pcbId"] = link_on_disk["pcbId"]
        if self.with_route and not errors:
            route_errors, routed = self._pcb_route(session, temp, plan, target, directory, artifacts, log)
            errors.extend(route_errors)
            if routed.get("stage") != "complete" or not routed.get("identity"):
                errors.append("布线阶段未完成，跳过落盘核对")
                return errors
            counts = {"traces": len(routed.get("lines", [])), "vias": len(routed.get("vias", []))}
            persisted = self._wait_pcb_source(project / (name + ".eprj3"), target, routed, routing=counts)
            artifacts["pcb_route_persist"] = str(write_json(directory / "pcb_route_persist.json", persisted))
            if not persisted["ok"]:
                errors.append("布线落盘核对失败，详见 pcb_route_persist.json")
        return errors

    @staticmethod
    def _wait_pcb_source(manifest, target, layout, routing: dict | None = None):
        deadline = perf_counter() + 12
        report = {"ok": False}
        while perf_counter() < deadline:
            try:
                link = pcb.archive_pcb(manifest, target["schematicId"])
                source = manifest.parent / link["pcbSource"]
                identity = layout.get("identity") or {}
                compared = [key for key in ("boardId", "pcbId", "pcbName") if key in identity]
                if any(link[key] != identity[key] for key in compared):
                    raise ValueError("PCB 清单和编辑器的 Board 归属不一致")
                if not pcb.persisted_placement(source, link["pcbId"], layout.get("components", [])):
                    raise ValueError("磁盘源文件尚未反映编辑器内器件位置")
                if routing and not pcb.persisted_routing(source, routing["traces"], routing["vias"]):
                    raise ValueError("磁盘源文件尚未反映实际走线与过孔")
                return {"ok": True, **link, "bytes": source.stat().st_size,
                        **({"routing": routing} if routing else {})}
            except (ValueError, OSError) as exc:
                report["error"] = str(exc)
                sleep(0.25)
        return report

    @staticmethod
    def _pcb_reports(plan, data, directory, artifacts):
        errors = [f"PCB {data['stage']}：{error}" for error in data["errors"]]
        png = data.pop("png", None)
        if png:
            path = directory / "pcb.png"
            try:
                image = base64.b64decode(png, validate=True)
                if not image.startswith(b"\x89PNG\r\n\x1a\n"):
                    raise ValueError("缺少 PNG 文件头")
                path.write_bytes(image)
                artifacts["pcb_png"] = str(path)
            except (ValueError, OSError) as exc:
                errors.append(f"PCB 渲染图写入失败：{exc}")
        artifacts["pcb_actual"] = str(write_json(directory / "pcb_actual.json", data))
        comparison = pcb.synchronization(plan, data)
        parts = comparison.pop("parts")
        pads = comparison.pop("pad_map")
        artifacts["pcb_parts"] = str(write_json(directory / "pcb_parts.json", parts))
        artifacts["pcb_pad_map"] = str(write_json(directory / "pcb_pad_map.json", pads))
        artifacts["pcb_net_diff"] = str(write_json(directory / "pcb_net_diff.json", comparison))
        errors.extend(comparison["errors"])
        outline = pcb.board_checks(plan, data)
        artifacts["pcb_outline"] = str(write_json(directory / "pcb_outline.json", outline))
        if not outline["ok"]:
            errors.append("实际 PCB 板框或铜层与 YAML 不一致")
        drc = pcb.drc_checks(data)
        artifacts["pcb_drc"] = str(write_json(directory / "pcb_drc.json", drc))
        if not drc["ok"]:
            errors.append(f"PCB DRC 有 {len(drc['unexplained'])} 条未解释违规或结果不完整")
        if comparison["ok"]:
            try:
                models = pcb.footprint_models(plan, data)
                issues, nano, mechanical = pcb.layout_checks(plan, models, data["components"])
                errors.extend(issues)
                artifacts["pcb_nano"] = str(write_json(directory / "pcb_nano.json", nano))
                artifacts["pcb_layout"] = str(write_json(directory / "pcb_layout.json", {
                    "ok": not issues, "errors": issues, **mechanical,
                }))
            except ValueError as exc:
                errors.append(str(exc))
        return errors

    def run(self, plan: DesignPlan, project_dir: Path | None = None) -> RunResult:
        start = perf_counter()
        log: list[dict] = []
        errors: list[str] = []
        notes: list[str] = []
        artifacts: dict[str, str] = {}
        directory = new_run_dir(project_dir or self.root, plan.spec.name)
        name = directory.name
        expected = directory / "expected.net"
        expected.write_text(render_protel2(plan), encoding="utf-8")
        artifacts["expected_netlist"] = str(expected)
        artifacts["plan"] = str(write_json(directory / "plan.json", plan.to_dict()))
        netlist = ""
        drc: list[dict] | None = None
        format_report = {"ok": False, "status": "not_run"}
        session = None
        project = None
        target = None

        try:
            if plan.spec.source_path:
                retain_input(plan.spec.source_path, directory)
                artifacts["input"] = str(directory / "input.yaml")
            environment = self.doctor(log)
            artifacts["environment"] = str(write_json(directory / "environment.json", environment))
            if not environment["ok"]:
                raise LcedaError(environment["error"])
            if environment.get("mode") not in {"HALF_OFFLINE", "OFFLINE"}:
                raise LcedaError("EPRJ3 本地工程需要 EDA 半离线或全离线模式。")

            args = ["open", "--headless", "true"] if self.headless else ["open"]
            opened = self._exec(args, log, "open")
            session = opened.get("sessionId")
            if not session:
                raise LcedaError("open 未返回会话 ID")
            with TemporaryDirectory(prefix="arrayboard-eda-", ignore_cleanup_errors=True) as temp_dir:
                temp = Path(temp_dir)
                created = self._invoke(session, temp, "create", {
                    "name": name, "description": plan.spec.title + "\n" + plan.spec.description,
                }, log)
                manifests = [Path(root) for root in created["projectDirs"] if (Path(root) / (name + ".eprj3")).is_file()]
                if len(manifests) != 1:
                    raise LcedaError("EDA 工程清单未找到或冲突：" + str(created["projectDirs"]))
                project = manifests[0]
                target = self._invoke(session, temp, "open", created, log)

                pins: dict[str, dict[str, str]] = {comp.ref: {} for comp in plan.components}
                for conn in plan.connections:
                    pins[conn.ref][conn.pin] = conn.net
                placed = self._invoke(session, temp, "place", {
                    "target": target,
                    "components": plan.to_dict()["components"],
                    "pinsByRef": pins,
                }, log, timeout=300)
                if placed.get("wireCount") != len(plan.connections):
                    raise LcedaError("原理图导线数与规划连接数不一致")

                exported = self._invoke(session, temp, "export", target, log,
                                        externalized={"netlist": "netlist.net", "bom": "eda_BOM.csv", "png": "schematic.png"})
                errors.extend(exported.get("errors", []))
                netlist = exported.get("netlist") or ""
                drc = exported.get("drc")
                bom_text = exported.get("bom") or ""
                if bom_text:
                    bom = directory / "eda_BOM.csv"
                    bom.write_bytes(bom_text.encode("utf-8"))
                    artifacts["eda_bom"] = str(bom)
                if exported.get("png"):
                    png = directory / "schematic.png"
                    try:
                        data = base64.b64decode(exported["png"], validate=True)
                        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
                            raise ValueError("EDA 导出文件没有 PNG 文件头")
                        png.write_bytes(data)
                        artifacts["schematic_png"] = str(png)
                    except (binascii.Error, ValueError) as exc:
                        errors.append(f"原理图 PNG：{exc}")

                part_check = self._verify_parts(plan, netlist, bom_text)
                artifacts["bom_check"] = str(write_json(directory / "bom_check.json", part_check))
                errors.extend(part_check["errors"])

                if self.with_pcb and not errors:
                    if not netlist or verify_netlist(plan, netlist):
                        errors.append("原理图网表核对失败，无法进行 PCB 同步")
                    else:
                        errors.extend(self._pcb_generate(
                            session, temp, project, name, plan, target, directory, artifacts, log,
                        ))
        except (OSError, LcedaError, KeyError, ValueError) as exc:
            errors.append(str(exc))
        finally:
            if session and not self.keep_session:
                try:
                    self._exec(["session", "close", "--session", session, "--destroy"], log, "close")
                except LcedaError as exc:
                    errors.append(str(exc))
            if project is not None:
                # The editor keeps a handle on the live project after the session
                # closes. Repair and validate the archived snapshot instead: it is
                # the artifact we deliver, and a later editor save can never
                # overwrite the fix.
                snapshot = directory / "project"
                try:
                    shutil.copytree(project, snapshot)
                    artifacts["project"] = str(snapshot / (name + ".eprj3"))
                    if target and target.get("pcbSource"):
                        artifacts["pcb"] = str(snapshot / target["pcbSource"])
                except OSError as exc:
                    errors.append(f"工程归档失败：{exc}")
                    snapshot = None
                if snapshot is not None:
                    try:
                        pcb_source = (target or {}).get("pcbSource")
                        if pcb_source:
                            fixed = pcb.repair_editor_records(snapshot / pcb_source)
                            if fixed:
                                log.append({"step": "format repair", "file": pcb_source, "fixed": fixed})
                        format_report = self._format_checks(snapshot, name, target, log)
                    except (OSError, LcedaError, KeyError, ValueError) as exc:
                        errors.append("工程格式检查：" + str(exc))
                        format_report = {"ok": False, "status": "error", "error": str(exc)}
                    if format_report.get("generated_page"):
                        artifacts["schematic"] = str(snapshot / format_report["generated_page"])

        return self._finish(plan, directory, artifacts, netlist, drc, format_report, errors, notes, log, start)

    def manufacturing_export(
        self, manifest: Path, *, page_source: str | None = None,
        file_base: str = "ASDA_V050", timeout: int = 300,
        log: list[dict] | None = None,
    ) -> dict[str, Any]:
        """打开已归档工程，在真实 PCB 文档上调用制造导出脚本。

        只返回 EDA 客户端给出的原始字节（base64），不在 JS 内计算哈希；
        制造验收由 Python 侧对事实文件复算。
        """
        manifest = manifest.resolve()
        errors: list[str] = []
        session = None
        log = log if log is not None else []
        try:
            environment = self.doctor(log)
            if not environment["ok"]:
                raise LcedaError(environment["error"])
            opened = self._exec(
                ["open", "--path", str(manifest), "--headless", str(self.headless).lower()],
                log, "open_archive_mfg", timeout=30,
            )
            session = opened.get("sessionId")
            if not session:
                raise LcedaError("制造导出未取得 EDA 会话")
            request = archive_target(manifest, page_source)
            if self.with_pcb:
                request.update(pcb.archive_pcb(manifest, request["schematicId"]))
            with TemporaryDirectory(prefix="arrayboard-mfg-", ignore_cleanup_errors=True) as temp_dir:
                temp = Path(temp_dir)
                checkpoint = self._invoke(session, temp, "reopen", request, log, timeout=60)
                if checkpoint.get("ok") is not True:
                    raise LcedaError(f"制造导出前工程重开未就绪：{checkpoint.get('stage', 'unknown')}")
                request["projectId"] = checkpoint["projectId"]
                if self.with_pcb and request.get("pcbId"):
                    pcb_result = self._invoke(session, temp, "pcb", {
                        "target": request, "phase": "reopen",
                    }, log, timeout=90)
                    data = {
                        "_pcb_stage": pcb_result.get("stage"),
                        "_pcb_errors": list(pcb_result.get("errors") or []),
                    }
                else:
                    data = {}
                exported = self._invoke(
                    session, temp, "mfg_export_all", {"fileBase": file_base}, log,
                    timeout=timeout,
                )
                data = {**data, **dict(exported or {})}
        except (OSError, LcedaError, KeyError, ValueError) as exc:
            errors.append(str(exc))
            data = {}
        finally:
            if session:
                try:
                    self._exec(["session", "close", "--session", session, "--destroy"], log, "close_mfg")
                except LcedaError as exc:
                    errors.append(str(exc))
        data = dict(data or {})
        data["errors"] = [*errors, *list(data.get("errors") or [])]
        data["ok"] = not data["errors"]
        return data

    def reopen(
        self, plan: DesignPlan, manifest: Path, *,
        output_root: str | Path | None = None, page_source: str | None = None,
        expected_routing: dict | None = None,
    ) -> RunResult:
        """Open an archived project in a new session and verify fresh EDA output."""
        start = perf_counter()
        directory = new_run_dir(output_root or self.root, "reopen-" + plan.spec.name)
        manifest = manifest.resolve()
        expected = directory / "expected.net"
        expected.write_text(render_protel2(plan), encoding="utf-8")
        errors: list[str] = []
        log: list[dict] = []
        artifacts = {"project": str(manifest), "expected_netlist": str(expected)}
        session = None
        netlist = ""
        drc = None

        try:
            request = archive_target(manifest, page_source)
            if self.with_pcb:
                request.update(pcb.archive_pcb(manifest, request["schematicId"]))
            environment = self.doctor(log)
            if not environment["ok"]:
                raise LcedaError(environment["error"])
            sessions = self._exec(["session", "list"], log, "sessions_before", value_type=list)
            live = [item for item in sessions if item.get("status") != "closed"]
            # The observed session list includes closed historical entries. On
            # builds with no status, treat reported sessions as potentially live.
            path_key = os.path.normcase(str(manifest))
            if any(item.get("path") and os.path.normcase(str(Path(item["path"]).resolve())) == path_key
                   for item in live):
                raise LcedaError("目标归档已有打开的会话，请先关闭该会话以进行独立重开。")
            opened = self._exec(
                ["open", "--path", str(manifest), "--headless", str(self.headless).lower()],
                log, "open_archive", timeout=30,
            )
            session_id = opened.get("sessionId")
            if not session_id or any(item.get("sessionId") == session_id for item in live):
                raise LcedaError("EDA 没有返回可独立使用的新会话")
            session = session_id
            if not opened.get("path") or os.path.normcase(str(Path(opened["path"]).resolve())) != path_key:
                raise LcedaError("EDA 会话路径与目标归档不一致")
            with TemporaryDirectory(prefix="arrayboard-reopen-", ignore_cleanup_errors=True) as temp:
                checkpoint = self._invoke(
                    session, Path(temp), "reopen", request, log, timeout=60,
                    externalized={"netlist": "netlist.net"},
                )
                if self.with_pcb and checkpoint.get("ok") is True:
                    request["projectId"] = checkpoint["projectId"]
                    readback = self._invoke(session, Path(temp), "pcb", {
                        "target": request, "phase": "reopen",
                    }, log, timeout=90)
                    errors.extend(self._pcb_reports(plan, readback, directory, artifacts))
                    artifacts["pcb_reopen"] = str(write_json(directory / "pcb_reopen.json", {
                        "ok": not errors, "session": session, "manifest": str(manifest),
                        "checkpoint": {k: v for k, v in checkpoint.items() if k not in {"netlist", "drc"}},
                        "identity": readback.get("identity"), "errors": errors,
                    }))
                    if readback.get("lines"):
                        copper = [layer["id"] for layer in readback.get("copper", [])]
                        verdict = route.evaluate(plan, readback, copper, [])
                        counts = {"traces": len(readback["lines"]), "vias": len(readback.get("vias", [])),
                                  "ratlines": len(readback.get("ratlines", []))}
                        same = True
                        if expected_routing:
                            same = all(counts.get(key) == expected_routing.get(key)
                                       for key in ("traces", "vias") if key in expected_routing)
                        verdict["counts"] = counts
                        verdict["matches_original"] = same
                        artifacts["pcb_reopen_routing"] = str(write_json(
                            directory / "pcb_reopen_routing.json", verdict))
                        if not verdict["ok"]:
                            errors.extend(f"重开布线：{reason}" for reason in verdict["reasons"])
                        if not same:
                            errors.append(f"重开后的走线/过孔数量与布线后不一致：{counts} != {expected_routing}")
            if isinstance(checkpoint.get("netlist"), str):
                netlist = checkpoint["netlist"]
            drc = checkpoint.get("drc")
            if checkpoint.get("ok") is not True:
                errors.append(f"归档重开未就绪，阶段 {checkpoint.get('stage', 'unknown')}，详见 execution.json")
            errors.extend(checkpoint.get("errors", []))
        except (OSError, LcedaError, ValueError) as exc:
            errors.append(str(exc))
        finally:
            if session:
                try:
                    self._exec(["session", "close", "--session", session, "--destroy"], log, "close_archive")
                except LcedaError as exc:
                    errors.append(str(exc))

        net_errors = verify_netlist(plan, netlist) if netlist else []
        if netlist:
            actual_path = directory / "netlist.net"
            actual_path.write_bytes(netlist.encode("utf-8"))
            artifacts["netlist"] = str(actual_path)
        if not netlist or net_errors:
            errors.append("重开后未取得有效网表或网表比对有差异")
        actual = parse_protel2(netlist)
        artifacts["netlist_diff"] = str(write_json(directory / "netlist_diff.json", {
            "ok": bool(netlist) and not net_errors, "status": "checked" if netlist else "not_run",
            "expected_nets": len(plan.nets), "actual_nets": len(actual),
            "expected_pins": len(plan.connections), "actual_pins": sum(map(len, actual.values())),
            "errors": net_errors,
        }))
        valid_drc = isinstance(drc, list) and all(
            isinstance(issue, dict) and issue.get("type") in {"warn", "error", "fatalError"} for issue in drc
        )
        counts = Counter(issue["type"] for issue in drc) if valid_drc else Counter()
        unexplained = sorted({str(issue.get("rule")) for issue in (drc if valid_drc else [])
                              if issue["type"] == "warn" and issue.get("rule") not in DRC_EXPLANATIONS})
        drc_ok = valid_drc and not (counts["error"] or counts["fatalError"] or unexplained)
        if not drc_ok:
            errors.append(f"重开后的 DRC 未通过或未回读。未解释警告：{unexplained}")
        artifacts["drc"] = str(write_json(directory / "schematic_drc.json", {
            "ok": drc_ok, "counts": {key: counts[key] for key in ("error", "fatalError", "warn")},
            "violations": drc, "explanations": DRC_EXPLANATIONS, "unexplained": unexplained,
        }))
        artifacts["log"] = str(write_json(directory / "execution.json", {
            "ok": not errors, "duration_s": round(perf_counter() - start, 3),
            "archive": str(manifest), "session_id": session, "errors": errors, "steps": log,
        }))
        return RunResult(
            ok=not errors, backend="lceda-reopen", project_dir=str(directory), artifacts=artifacts,
            drc_passed=drc_ok if valid_drc else None, netlist_errors=net_errors,
            netlist_text=netlist, errors=errors, log=log,
        )

    def _finish(
        self, plan: DesignPlan, directory: Path, artifacts: dict[str, str], netlist: str,
        drc: list[dict] | None, format_report: dict, errors: list[str],
        notes: list[str], log: list[dict], start: float,
    ) -> RunResult:
        valid_drc = isinstance(drc, list) and all(
            isinstance(issue, dict) and issue.get("type") in {"warn", "error", "fatalError"}
            for issue in drc
        )
        counts = Counter(issue["type"] for issue in drc) if valid_drc else Counter()
        drc_ok = valid_drc and not (counts["error"] or counts["fatalError"])
        if not drc_ok:
            errors.append("原理图规则检查未通过或无有效回读")
        if not format_report["ok"]:
            errors.append("工程格式检查未通过或未执行")
        if netlist:
            actual = parse_protel2(netlist)
            actual_path = directory / "netlist.net"
            actual_path.write_bytes(netlist.encode("utf-8"))
            artifacts["netlist"] = str(actual_path)
        else:
            actual = {}
        net_errors = verify_netlist(plan, netlist) if netlist else []
        if not netlist:
            errors.append("没有取得真实网表")
        elif net_errors:
            errors.append("真实网表比对失败")
        artifacts["netlist_diff"] = str(write_json(directory / "netlist_diff.json", {
            "ok": bool(netlist) and not net_errors, "status": "checked" if netlist else "not_run", "expected_nets": len(plan.nets), "actual_nets": len(actual),
            "expected_pins": len(plan.connections), "actual_pins": sum(map(len, actual.values())),
            "errors": net_errors,
        }))
        artifacts["drc"] = str(write_json(directory / "schematic_drc.json", {
            "ok": drc_ok, "counts": dict(counts), "violations": drc, "explanations": DRC_EXPLANATIONS,
        }))
        artifacts["format"] = str(write_json(directory / "project_format.json", format_report))
        artifacts["log"] = str(directory / "execution.json")
        elapsed = round(perf_counter() - start, 3)
        write_json(directory / "execution.json", {"ok": not errors, "duration_s": elapsed, "errors": errors, "steps": log})

        for file, report in format_report.get("checks", {}).items():
            for problem in report.get("problems", []):
                code = problem["code"]
                explanation = FORMAT_EXPLANATIONS.get(code, problem.get("hint") or "")
                notes.append(f"格式 {file} {problem['severity']} {code} · {problem['message']}。{explanation}")
        repairs = [step for step in log if step.get("step") == "format repair"]
        for step in repairs:
            notes.append(f"格式修复：{step['file']} 补齐 " + "、".join(
                f"{item['field']}" for item in step["fixed"]) + "。")
        if self.with_pcb and (directory / "pcb_drc.json").is_file():
            pcb_rule = json.loads((directory / "pcb_drc.json").read_text(encoding="utf-8"))
            notes.append(f"PCB DRC 未布线提示 {pcb_rule['expected_unrouted']} 条，"
                         f"未解释违规 {len(pcb_rule['unexplained'])} 条。")
        format_status = "PASS" if format_report["ok"] else "FAIL"
        notes += [f"工程格式：{format_status}", f"运行时间：{elapsed:.3f} s", *errors]
        violations = []
        for issue in drc if valid_drc else []:
            rule = issue.get("rule", "")
            instances = ", ".join(primitive.get("name", "") for primitive in issue.get("primitives", []))
            explanation = DRC_EXPLANATIONS.get(rule, "")
            violations.append(f"{issue['type']} {rule} [{instances}] {explanation}".rstrip())
        return finalize_run(
            plan, directory, backend=self.name, netlist_text=netlist, drc_passed=drc_ok if valid_drc else None,
            drc_violations=violations, log=log, notes=notes, run_errors=errors,
            artifacts=artifacts, netlist_errors=net_errors,
        )

