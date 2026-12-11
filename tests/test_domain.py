import json
from pathlib import Path

import pytest

from arrayboard.cli import main
from arrayboard.domain.decision import DecisionEngine
from arrayboard.domain.knowledge import KnowledgeBase
from arrayboard.domain.requirements import load_requirement


ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "requirements" / "decisions"


@pytest.fixture(scope="module")
def engine():
    return DecisionEngine(KnowledgeBase.load())


def _case(name):
    return load_requirement(CASES / name)


def test_knowledge_layers_and_sources():
    kb = KnowledgeBase.load()
    assert kb.summary()["source_count"] == 6
    assert kb.summary()["knowledge_count"] == 8
    assert kb.summary()["by_category"] == {
        "candidate": 2,
        "design_assumption": 5,
        "eda_validated": 1,
        "hardware_validated": 0,
    }
    assert kb.topology("cd4051_single").status == "supported"
    assert kb.topology("cd4051_banked").status == "supported"
    assert kb.topology("cd4067_divider").status == "candidate_only"
    assert kb.topology("advanced_tia").status == "candidate_only"
    for entry in kb.entries:
        assert entry.sources, entry.id
        for source in entry.sources:
            assert source in kb.sources
    for source in kb.sources.values():
        assert "01_第三代全织物传感器" not in source.path


def test_4x4_low_cost_selects_single(engine):
    result = engine.evaluate(_case("01_4x4_low_cost.yaml"))
    assert result.status == "selected"
    assert result.selected_topology == "cd4051_single"
    calc = result.selected.calculations
    assert calc.mux_count == 2
    assert calc.gpio_needed == 7
    assert calc.connector_count == 1
    assert calc.frame_time_ms == pytest.approx(16 * 372 / 1000)
    assert calc.adc_low_v == pytest.approx(1.7699, abs=0.002)
    assert calc.adc_high_v < 5.0
    assert calc.board_area_mm2 == 45 * 30
    assert calc.mechanical_utilization is not None
    assert calc.checks["mechanical"]["hard"] is False
    assert calc.checks["mechanical"]["ok"] is True


def test_8x8_basic_selects_single(engine):
    result = engine.evaluate(_case("02_8x8_basic.yaml"))
    assert result.status == "selected"
    assert result.selected_topology == "cd4051_single"
    assert result.selected.calculations.mux_count == 2
    assert result.selected.calculations.connector_count == 2
    assert result.selected.calculations.max_fps > 30


def test_16x16_expand_selects_banked(engine):
    result = engine.evaluate(_case("03_16x16_expand.yaml"))
    assert result.status == "selected"
    assert result.selected_topology == "cd4051_banked"
    calc = result.selected.calculations
    assert calc.row_banks == 2 and calc.col_banks == 2
    assert calc.mux_count == 4
    assert calc.gpio_needed == 11
    assert calc.digital_gpio_needed == 10
    assert calc.adc_needed == 1
    assert calc.gpio_breakdown["address"] == 6
    assert calc.gpio_breakdown["inh"] == 4
    assert calc.connector_count == 4
    assert calc.levels == 1
    assert 10.0 < calc.max_fps < 11.0


def test_gpio_short_blocks_with_reason(engine):
    result = engine.evaluate(_case("04_gpio_short.yaml"))
    assert result.status == "blocked"
    assert result.selected_topology is None
    text = " ".join(result.blocking_reasons)
    assert "GPIO" in text
    assert "可用 6" in text
    assert "cd4051_banked" in text


def test_voltage_incompatible_blocks_with_reason(engine):
    result = engine.evaluate(_case("05_voltage_incompatible.yaml"))
    assert result.status == "blocked"
    text = " ".join(result.blocking_reasons)
    assert "逻辑电平 5 V" in text
    assert "ADC 量程 0–3.3 V" in text
    assert "cd4067_divider" in text


def test_performance_insufficient_blocks(engine):
    result = engine.evaluate(_case("06_performance_insufficient.yaml"))
    assert result.status == "blocked"
    text = " ".join(result.blocking_reasons)
    assert "10.50 FPS" in text
    assert "≥60 FPS" in text


def test_decide_cli_writes_plan_and_consistency(tmp_path):
    out = tmp_path / "case"
    code = main([
        "decide",
        "--requirements", str(CASES / "01_4x4_low_cost.yaml"),
        "--spec", str(ROOT / "specs" / "04x04_nano.yaml"),
        "--out", str(out),
    ])
    assert code == 0
    data = json.loads((out / "decision.json").read_text(encoding="utf-8"))
    assert data["selected_topology"] == "cd4051_single"
    assert data["plan_consistency"]["ok"] is True
    assert (out / "plan.json").is_file()
