"""Exercise the installed editor when its CLI is discoverable."""

from pathlib import Path

import pytest

from arrayboard.lceda import LcedaBackend
from arrayboard.planner import build_plan
from arrayboard.spec import load_spec

SPECS = Path(__file__).resolve().parents[1] / "specs"


@pytest.fixture(scope="module")
def connected_backend():
    backend = LcedaBackend(headless=True)
    if not backend.cli:
        pytest.skip("未安装或未指定嘉立创EDA专业版 CLI")
    doctor = backend.doctor()
    assert doctor["ok"], doctor
    return backend


@pytest.mark.parametrize("filename", ["04x04_nano.yaml", "08x08_nano.yaml", "16x16_nano.yaml"])
def test_real_schematic(tmp_path, connected_backend, filename):
    plan = build_plan(load_spec(SPECS / filename))
    result = connected_backend.run(plan, tmp_path)
    assert result.ok, result.errors + result.netlist_errors + result.drc_violations
    assert result.drc_passed is True
    assert result.netlist_errors == []
    for artifact in ("project", "schematic", "input", "plan", "expected_netlist", "netlist", "netlist_diff",
                     "drc", "format", "bom", "eda_bom", "pinmap", "host_pins", "log", "schematic_png"):
        assert Path(result.artifacts[artifact]).stat().st_size > 0, artifact
    assert "**PASS**" in Path(result.artifacts["report"]).read_text(encoding="utf-8")
