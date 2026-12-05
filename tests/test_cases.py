from pathlib import Path

import pytest

from arrayboard.mock import MockBackend
from arrayboard.planner import build_plan
from arrayboard.spec import load_spec

ROOT = Path(__file__).resolve().parents[1]
SPECS = ROOT / "specs"


@pytest.mark.parametrize("filename", ["04x04_nano.yaml", "08x08_nano.yaml", "16x16_nano.yaml"])
def test_mock_case_end_to_end(tmp_path, filename):
    spec = load_spec(SPECS / filename)
    plan = build_plan(spec)
    backend = MockBackend(root=tmp_path)
    result = backend.run(plan)

    assert result.ok, result.errors
    assert result.drc_passed is True
    assert result.netlist_errors == []
    for key in ("bom", "pinmap", "host_pins", "netlist", "report", "plan"):
        assert key in result.artifacts, key
        assert Path(result.artifacts[key]).exists(), key

    report = Path(result.artifacts["report"]).read_text(encoding="utf-8")
    assert "**PASS**" in report
    assert "网表比对：PASS" in report
    assert "原理图 DRC：PASS" in report

    netlist = Path(result.artifacts["netlist"]).read_text(encoding="utf-8")
    assert "ROW_0" in netlist
    assert "COL_0" in netlist


def test_mock_is_reproducible(tmp_path):
    spec = load_spec(SPECS / "08x08_nano.yaml")
    plan = build_plan(spec)
    backend = MockBackend(root=tmp_path)
    a = backend.run(plan, tmp_path / "a")
    b = backend.run(plan, tmp_path / "b")
    assert a.ok and b.ok
    assert Path(a.artifacts["netlist"]).read_text(encoding="utf-8") == Path(
        b.artifacts["netlist"]
    ).read_text(encoding="utf-8")
