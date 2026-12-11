"""官方 easyeda-schematic-review 的最小只读接入（离线 .enet 路径）。

只使用 `--source file --mode quick --no-ai`：不连 EDA、不联网、不调用大模型、
不修改工程。Python 侧只负责固定命令、路径约束、超时和结构化读取；规则与
发现项由官方 skill 生成。

该 skill 是外部可选依赖。找不到 Node 或 skill 时返回 blocked，不拖垮制造
交付主链路。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

_ALLOWED_SUFFIX = ".enet"
_ENV_DROP = (
    "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY",
    "SCHEMATIC_REVIEW_MODEL", "SCHEMATIC_REVIEW_TOKENS_IN", "SCHEMATIC_REVIEW_TOKENS_OUT",
)
_SEVERITIES = ("P0", "P1", "P2", "P3")


@dataclass(frozen=True)
class ReviewFinding:
    id: str
    rule_id: str
    severity: str
    confidence: str
    category: str
    message: str
    evidence: Sequence[Mapping[str, Any]] = ()
    location: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "rule_id": self.rule_id,
            "severity": self.severity,
            "confidence": self.confidence,
            "category": self.category,
            "message": self.message,
            "evidence": [dict(item) for item in self.evidence],
            "location": dict(self.location),
        }


@dataclass
class ReviewResult:
    status: str
    findings: tuple[ReviewFinding, ...] = ()
    counts: Mapping[str, int] = field(default_factory=dict)
    report_json: str | None = None
    report_html: str | None = None
    output_dir: str | None = None
    skill_version: str | None = None
    netlist_version: str | None = None
    exit_code: int | None = None
    elapsed_s: float = 0.0
    blockers: tuple[str, ...] = ()
    stderr: str = ""

    @property
    def ok(self) -> bool:
        return self.status in {"ok", "partial"}

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "ok": self.ok,
            "counts": dict(self.counts),
            "findings": [item.to_dict() for item in self.findings],
            "report_json": self.report_json,
            "report_html": self.report_html,
            "output_dir": self.output_dir,
            "skill_version": self.skill_version,
            "netlist_version": self.netlist_version,
            "exit_code": self.exit_code,
            "elapsed_s": self.elapsed_s,
            "blockers": list(self.blockers),
            "stderr": self.stderr[-2000:],
        }


class SchematicReviewAdapter:
    def __init__(
        self,
        skill_dir: str | Path,
        *,
        allowed_input_roots: Sequence[str | Path],
        output_root: str | Path,
        node: str | None = None,
        timeout: int = 180,
        env: Mapping[str, str] | None = None,
    ):
        self.skill_dir = Path(skill_dir).resolve()
        self.output_root = Path(output_root).resolve()
        self.allowed_input_roots = tuple(Path(root).resolve() for root in allowed_input_roots)
        self.node = node or os.getenv("ASDA_NODE") or shutil.which("node")
        self.timeout = timeout
        self.env = dict(env) if env is not None else None

    def available(self) -> tuple[bool, str]:
        script = self.skill_dir / "scripts" / "review.mjs"
        if not script.is_file():
            return False, f"未找到 schematic-review：{script}"
        if not self.node:
            return False, "未找到 Node.js（需要 18+）"
        try:
            version = subprocess.run(
                [self.node, "--version"], capture_output=True, text=True, timeout=10, check=False,
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError) as exc:
            return False, f"Node.js 不可用：{exc}"
        match = re.match(r"v(\d+)", version)
        if not match or int(match.group(1)) < 18:
            return False, f"Node.js 版本过低：{version or '未知'}"
        return True, version

    def review(self, netlist: str | Path, *, out_dir: str | Path | None = None) -> ReviewResult:
        started = time.perf_counter()
        ready, detail = self.available()
        if not ready:
            return ReviewResult(status="blocked", blockers=(detail,), elapsed_s=round(time.perf_counter() - started, 3))
        netlist_path = Path(netlist)
        if not netlist_path.is_absolute():
            return ReviewResult(status="blocked", blockers=("网表路径必须是绝对路径",))
        netlist_path = netlist_path.resolve()
        if netlist_path.suffix.lower() != _ALLOWED_SUFFIX:
            return ReviewResult(status="blocked", blockers=(f"仅支持 .enet：{netlist_path.name}",))
        if not netlist_path.is_file():
            return ReviewResult(status="blocked", blockers=(f"网表不存在：{netlist_path}",))
        if not any(_inside(netlist_path, root) for root in self.allowed_input_roots):
            return ReviewResult(status="blocked", blockers=("网表不在受控输入目录内",))

        if out_dir is None:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            output = self.output_root / f"{netlist_path.stem}-review-{stamp}"
        else:
            output = Path(out_dir).resolve()
        if not _inside(output, self.output_root):
            return ReviewResult(status="blocked", blockers=("审查输出目录越出受控根",))
        output.mkdir(parents=True, exist_ok=True)

        command = [
            self.node or "node",
            str(self.skill_dir / "scripts" / "review.mjs"),
            "run",
            "--source", "file",
            "--netlist", str(netlist_path),
            "--mode", "quick",
            "--no-ai",
            "--no-screenshots",
            "--lang", "zh",
            "--out", str(output),
        ]
        env = self._environment()
        try:
            proc = subprocess.run(
                command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=self.timeout, check=False, env=env, cwd=str(self.output_root),
            )
        except subprocess.TimeoutExpired as exc:
            return ReviewResult(
                status="failed", output_dir=str(output), exit_code=None,
                elapsed_s=round(time.perf_counter() - started, 3),
                blockers=(f"原理图审查超过 {self.timeout} 秒",),
                stderr=str(exc.stderr or "")[-2000:],
            )
        except OSError as exc:
            return ReviewResult(
                status="failed", output_dir=str(output),
                elapsed_s=round(time.perf_counter() - started, 3),
                blockers=(f"无法启动原理图审查：{exc}",),
            )

        report = _read_json(output / "report.json") or _read_json(output / "findings.final.json")
        findings: tuple[ReviewFinding, ...] = ()
        counts = {severity: 0 for severity in _SEVERITIES}
        skill_version = None
        netlist_version = None
        if isinstance(report, dict):
            skill_version = report.get("skillVersion")
            source = report.get("source") or {}
            netlist_version = source.get("netlistVersion")
            findings = tuple(_finding(item) for item in report.get("findings") or [])
            for finding in findings:
                if finding.severity in counts:
                    counts[finding.severity] += 1
        counts["total"] = len(findings)
        blockers: list[str] = []
        if proc.returncode == 0:
            status = "ok"
        elif proc.returncode == 10:
            status = "ok"
            blockers.append("P0/P1 数量超过审查阈值")
        elif findings:
            status = "partial"
            blockers.append(f"review.mjs 退出码 {proc.returncode}")
        elif proc.returncode in {2, 3}:
            status = "blocked"
            blockers.append(f"环境或输入不支持（退出码 {proc.returncode}）")
        else:
            status = "failed"
            blockers.append(f"review.mjs 退出码 {proc.returncode}")
        if proc.returncode == 0 and not isinstance(report, dict):
            status = "failed"
            blockers.append("审查结束但没有 report.json")
        return ReviewResult(
            status=status,
            findings=findings,
            counts=counts,
            report_json=str(output / "report.json") if (output / "report.json").is_file() else None,
            report_html=str(output / "report.html") if (output / "report.html").is_file() else None,
            output_dir=str(output),
            skill_version=str(skill_version) if skill_version else None,
            netlist_version=str(netlist_version) if netlist_version else None,
            exit_code=proc.returncode,
            elapsed_s=round(time.perf_counter() - started, 3),
            blockers=tuple(blockers),
            stderr=(proc.stderr or "")[-2000:],
        )

    def _environment(self) -> dict[str, str]:
        if self.env is not None:
            return dict(self.env)
        env = {key: value for key, value in os.environ.items() if key not in _ENV_DROP}
        env["NO_COLOR"] = "1"
        env.setdefault("PYTHONIOENCODING", "utf-8")
        return env


def blocking_findings(result: ReviewResult, waivers: Sequence[str] = ()) -> tuple[ReviewFinding, ...]:
    """按 M5 口径返回需要阻断的 P0/P1；waivers 为已书面豁免的 ruleId。"""
    waived = set(waivers)
    return tuple(
        finding for finding in result.findings
        if finding.severity in {"P0", "P1"} and finding.rule_id not in waived
    )


def _finding(item: Mapping[str, Any]) -> ReviewFinding:
    params = item.get("params") or {}
    message = str(item.get("title") or item.get("message") or item.get("messageKey") or "")
    if params:
        suffix = ", ".join(f"{key}={value}" for key, value in sorted(params.items()))
        message = f"{message}（{suffix}）"
    return ReviewFinding(
        id=str(item.get("id") or item.get("findingKey") or ""),
        rule_id=str(item.get("ruleId") or ""),
        severity=str(item.get("severity") or "P3"),
        confidence=str(item.get("confidence") or ""),
        category=str(item.get("category") or ""),
        message=message,
        evidence=tuple(item.get("evidence") or ()),
        location=dict(item.get("location") or {}),
    )


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
    except ValueError:
        return False
    return True
