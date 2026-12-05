from pathlib import Path

import pytest

from arrayboard.agent import parse_text_rules, spec_from_text
from arrayboard.planner import build_plan
from arrayboard.spec import SpecError, load_spec

ROOT = Path(__file__).resolve().parents[1]
SPECS = ROOT / "specs"


@pytest.mark.parametrize(
    "text,rows,cols",
    [
        ("帮我做一块 8×8 的触觉阵列读出板，板框 50×35mm", 8, 8),
        ("16 行 16 列的阵列，用 Nano 采集", 16, 16),
        ("4x4 阵列，电极间距 10mm", 4, 4),
    ],
)
def test_parse_rules(text, rows, cols):
    data = parse_text_rules(text)
    assert data["array"]["rows"] == rows
    assert data["array"]["cols"] == cols


def test_parse_to_spec(tmp_path):
    out = tmp_path / "spec.yaml"
    spec = spec_from_text("做一块 8×8 的阵列读出板，板框 55×40mm", out)
    assert out.exists()
    assert spec.rows == 8
    assert spec.cols == 8
    assert spec.board.width_mm == 55
    plan = build_plan(spec)
    assert plan.meta["mux_count"] == 2


def test_parse_rejects_unsupported():
    with pytest.raises(SpecError):
        parse_text_rules("做一块 32×32 的阵列")
    with pytest.raises(SpecError):
        parse_text_rules("用 ESP32 做 8×8 阵列")
