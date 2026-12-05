"""真实 CLI 集成测试：没有安装/启动专业版时自动跳过。"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from arrayboard.lceda import LcedaBackend
from arrayboard.planner import build_plan
from arrayboard.spec import load_spec

ROOT = Path(__file__).resolve().parents[1]
SPECS = ROOT / "specs"


def _cli_available() -> bool:
    if shutil.which("lceda-pro") or shutil.which("easyeda-pro"):
        return True
    return any(
        Path(p).exists()
        for p in (
            r"C:\Program Files\lceda-pro\lceda-pro.exe",
            r"C:\Program Files\EasyEDA-Pro\easyeda-pro.exe",
        )
    )


pytestmark = pytest.mark.skipif(
    not _cli_available(),
    reason="未安装嘉立创EDA专业版 CLI，跳过真实集成测试",
)


def test_real_4x4_schematic(tmp_path):
    backend = LcedaBackend(with_pcb=False)
    doctor = backend.doctor()
    if not doctor.get("ok") or not doctor.get("connected"):
        pytest.skip(f"lceda-pro 未连接：{doctor}")

    spec = load_spec(SPECS / "04x04_nano.yaml")
    plan = build_plan(spec)
    result = backend.run(plan, tmp_path)
    assert result.ok, result.errors
    assert result.drc_passed is True
    assert result.netlist_errors == []
    report = Path(result.artifacts["report"])
    assert report.exists()
    assert "**PASS**" in report.read_text(encoding="utf-8")
