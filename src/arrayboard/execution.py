"""统一执行后端接口与工具链指纹。

本模块刻意保持轻量：V0.3.0 只增加接口、版本记录和 native_cli 适配层，
不重写 LcedaBackend。后续 eprj3 等后端实现同一协议，即可在 CLI、
Benchmark 和验收报告之间交换，而不改变已有的 RunResult 产物约定。
"""

from __future__ import annotations

import json
import platform
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter
from typing import Any, Protocol

from . import __version__
from .backend import RunResult
from .lceda import LcedaBackend
from .planner import DesignPlan


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _git_commit(path: Path) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=10, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    value = proc.stdout.strip()
    return value or None


def _tool_version(command: list[str]) -> str | None:
    try:
        proc = subprocess.run(command, capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    text = (proc.stdout or proc.stderr).strip().splitlines()
    return text[0].strip() if text else None


@dataclass(frozen=True)
class BackendFingerprint:
    """一次执行所依赖的工具链快照。

    该结构只记录事实，不推断兼容性。EDA 版本来自真实 CLI 的 doctor；
    第三方 Skill 版本来自其 package.json + Git commit；超时值来自后端配置。
    """

    backend: str
    asda_version: str
    asda_commit: str | None
    toolchain: dict[str, Any] = field(default_factory=dict)
    eda_version: str | None = None
    timeouts: dict[str, int] = field(default_factory=dict)
    capabilities: dict[str, bool] = field(default_factory=dict)
    source: dict[str, Any] = field(default_factory=dict)
    captured_at: str = field(default_factory=_now)

    def to_dict(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "asda_version": self.asda_version,
            "asda_commit": self.asda_commit,
            "toolchain": self.toolchain,
            "eda_version": self.eda_version,
            "timeouts": self.timeouts,
            "capabilities": self.capabilities,
            "source": self.source,
            "captured_at": self.captured_at,
        }


class ExecutionBackend(Protocol):
    """V0.3.0 的最小后端协议。

    现有 native_cli 只需包装 LcedaBackend；eprj3 后端独立实现。协议不要求
    后端自行生成 BOM/报告，统一收尾仍由 backend.finalize_run 完成。
    """

    name: str

    def fingerprint(self) -> BackendFingerprint:
        ...

    def doctor(self) -> dict:
        ...

    def run(self, plan: DesignPlan, project_dir: Path | None = None) -> RunResult:
        ...

    def reopen(
        self, plan: DesignPlan, manifest: Path, *,
        output_root: str | Path | None = None,
        page_source: str | None = None,
        expected_routing: dict | None = None,
    ) -> RunResult:
        ...


NATIVE_TIMEOUTS = {
    "open": 60,
    "create": 120,
    "place": 300,
    "export": 300,
    "pcb": 300,
    "route": 1500,
    "reopen": 90,
}


class NativeCliBackend:
    """native_cli 的协议适配器，不改变 LcedaBackend 的既有行为。"""

    name = "native_cli"

    def __init__(self, inner: LcedaBackend | None = None, **kwargs: Any):
        self.inner = inner or LcedaBackend(**kwargs)
        # 让既有 finalize_run/报告使用统一后端名，而不是内部实现的 lceda。
        self.inner.name = self.name

    def fingerprint(self) -> BackendFingerprint:
        doctor = self.inner.doctor()
        eda_version = (
            doctor.get("version")
            or doctor.get("appVersion")
            or doctor.get("bridgeVersion")
            or (_tool_version([self.inner.cli, "--version"]) if self.inner.cli else None)
        )
        return BackendFingerprint(
            backend=self.name,
            asda_version=__version__,
            asda_commit=_git_commit(_repo_root()),
            toolchain={
                "python": platform.python_version(),
                "node": _tool_version(["node", "--version"]),
                "cli": self.inner.cli,
                "bridge_version": doctor.get("bridgeVersion"),
                "mode": doctor.get("mode"),
            },
            eda_version=str(eda_version) if eda_version else None,
            timeouts=dict(NATIVE_TIMEOUTS),
            capabilities={
                "project_create": True,
                "schematic": True,
                "pcb": self.inner.with_pcb,
                "route": self.inner.with_route,
                "reopen": True,
                "gerber": False,
                "pnp": False,
            },
            source={"kind": "in-process", "module": "arrayboard.lceda.LcedaBackend"},
        )

    def doctor(self) -> dict:
        return self.inner.doctor()

    def run(self, plan: DesignPlan, project_dir: Path | None = None) -> RunResult:
        started = perf_counter()
        # 先采集指纹，再执行；即使 run 中途失败，也能追溯本次使用的 CLI/EDA 版本。
        before = self.fingerprint().to_dict()
        result = self.inner.run(plan, project_dir)
        fingerprint = {**before, "elapsed_s": round(perf_counter() - started, 3)}
        path = Path(result.project_dir) / "backend_fingerprint.json"
        path.write_text(json.dumps(fingerprint, ensure_ascii=False, indent=2), encoding="utf-8")
        result.artifacts["backend_fingerprint"] = str(path)
        return result

    def reopen(
        self, plan: DesignPlan, manifest: Path, *,
        output_root: str | Path | None = None,
        page_source: str | None = None,
        expected_routing: dict | None = None,
    ) -> RunResult:
        return self.inner.reopen(
            plan, manifest, output_root=output_root, page_source=page_source,
            expected_routing=expected_routing,
        )


def write_fingerprint(directory: str | Path, fingerprint: BackendFingerprint) -> Path:
    path = Path(directory) / "backend_fingerprint.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(fingerprint.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def package_version(package_json: Path) -> str | None:
    try:
        data = json.loads(package_json.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return None
    value = data.get("version")
    return str(value) if value else None
