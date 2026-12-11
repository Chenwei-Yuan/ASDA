"""V0.4.1 反例与边界测试：GPIO、单位、硬约束、闭环和拓扑隔离。"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from arrayboard.cli import main
from arrayboard.domain.decision import DecisionEngine
from arrayboard.domain.knowledge import DomainError, KnowledgeBase
from arrayboard.domain.pipeline import build_plan_from_decision, spec_from_decision
from arrayboard.domain.requirements import load_requirement


ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "requirements" / "decisions"


@pytest.fixture(scope="module")
def engine():
    return DecisionEngine(KnowledgeBase.load())


def _case(name):
    return load_requirement(CASES / name)


def _write_requirement(tmp_path: Path, text: str) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "requirement.yaml"
    path.write_text(text, encoding="utf-8")
    return path


BASE = """
name: test-{name}
title: test
array: {{rows: {rows}, cols: {cols}, pitch_mm: 20}}
host: {{board: nano, gpio_available: 12, adc_channels: 8}}
constraints:
  max_cost_cny: {cost}
  min_fps: 10
  settle_us: {settle}
  output_overhead_ms: 4
  max_supply_ma: 100
  board_max_mm: [65, 45]
  r_rest_kohm: 18
  r_press_kohm: 2
  r_ref_kohm: 10
  require_evidence: eda_validated
priorities: {{cost: 0.3, performance: 0.25, gpio: 0.15, simplicity: 0.15, evidence: 0.15}}
"""


@pytest.mark.parametrize(
    "rows,cols,address,inh,total",
    [(16, 16, 6, 4, 11), (4, 16, 6, 2, 9), (16, 8, 6, 2, 9)],
)
def test_gpio_breakdown_matches_topology(tmp_path, rows, cols, address, inh, total):
    path = _write_requirement(
        tmp_path,
        BASE.format(name=f"{rows}x{cols}", rows=rows, cols=cols, cost=80, settle=250),
    )
    req = load_requirement(path)
    result = DecisionEngine(KnowledgeBase.load()).evaluate(req)
    assert result.status == "selected"
    calc = result.selected.calculations
    assert calc.digital_gpio_needed == address + inh
    assert calc.adc_needed == 1
    assert calc.gpio_needed == total
    assert calc.gpio_breakdown == {
        "address": address,
        "inh": inh,
        "digital": address + inh,
        "adc": 1,
        "total_signal_pins": total,
    }


def test_gpio_boundary_8_11_and_asymmetric(engine):
    # 直接用需求文件覆盖可用数字 GPIO，验证 8/9/10/11 的边界语义。
    base = _case("03_16x16_expand.yaml")
    # gpio_available 统计的是数字 GPIO；ADC 单独计 1 路。
    for available, expected in [(8, "blocked"), (9, "blocked"), (10, "selected"), (11, "selected")]:
        req = replace(base, gpio_available=available)
        result = engine.evaluate(req)
        assert result.status == expected, (available, result.status, result.blocking_reasons)
        if available in (10, 11):
            assert result.selected.calculations.gpio_needed == 11
            assert result.selected.calculations.digital_gpio_needed == 10


def test_sensitivity_matches_analytic_and_numeric(engine):
    calc = engine.evaluate(_case("01_4x4_low_cost.yaml")).selected.calculations
    assert calc.sensitivity_mv_per_kohm_rest == pytest.approx(62.65173467, rel=1e-9)
    assert calc.sensitivity_codes_per_kohm_rest == pytest.approx(12.8311, abs=1e-4)

    v_exc, r_ref, r_on = 5.0, 10.0, 0.25
    def voltage(r_kohm: float) -> float:
        return v_exc * r_ref / (r_kohm + r_ref + r_on)

    step = 1e-5
    numeric_mv_per_kohm = abs(
        (voltage(18.0 + step) - voltage(18.0 - step)) / (2 * step)
    ) * 1000.0
    assert numeric_mv_per_kohm == pytest.approx(calc.sensitivity_mv_per_kohm_rest, rel=1e-5)
    assert calc.sensitivity_mv_per_kohm_rest == pytest.approx(62.65173467, abs=0.001)


def test_invalid_physical_inputs_rejected(tmp_path):
    invalid = [
        ("nan", BASE.format(name="nan", rows=8, cols=8, cost=20, settle=250).replace(
            "r_rest_kohm: 18", "r_rest_kohm: .nan")),
        ("negative-settle", BASE.format(name="neg", rows=8, cols=8, cost=20, settle=-1)),
        ("zero-cost", BASE.format(name="zero", rows=8, cols=8, cost=0, settle=250)),
        ("zero-ref", BASE.format(name="ref", rows=8, cols=8, cost=20, settle=250).replace(
            "r_ref_kohm: 10", "r_ref_kohm: 0")),
    ]
    for name, text in invalid:
        with pytest.raises(DomainError):
            load_requirement(_write_requirement(tmp_path / name, text))


def test_budget_crossing_limit_is_conditional(engine):
    result = engine.evaluate(_case("08_budget_marginal.yaml"))
    assert result.status == "conditional"
    assert result.selected_topology is None
    assert any("跨越上限" in reason for reason in result.blocking_reasons)
    with pytest.raises(DomainError):
        spec_from_decision(result, _case("08_budget_marginal.yaml"))


def test_unsupported_host_blocks(engine):
    result = engine.evaluate(_case("09_unsupported_host.yaml"))
    assert result.status == "blocked"
    assert result.selected_topology is None
    assert all(c.status == "excluded" for c in result.candidates)
    assert any("不在 config/hosts.yaml" in reason for reason in result.blocking_reasons)


def test_missing_parameters_needs_confirmation(engine):
    result = engine.evaluate(_case("07_missing_parameters.yaml"))
    assert result.status == "needs_confirmation"
    assert result.selected_topology is None
    assert any("r_rest_kohm" in reason for reason in result.blocking_reasons)
    assert all(c.calculations is None for c in result.candidates)
    with pytest.raises(DomainError):
        spec_from_decision(result, _case("07_missing_parameters.yaml"))


def test_unimplemented_topologies_have_no_numbers(engine):
    result = engine.evaluate(_case("01_4x4_low_cost.yaml"))
    by_id = {c.topology_id: c for c in result.candidates}
    assert by_id["cd4067_divider"].status == "not_implemented"
    assert by_id["advanced_tia"].status == "not_implemented"
    assert by_id["cd4067_divider"].calculations is None
    assert by_id["advanced_tia"].calculations is None


def test_decision_plan_single_source(engine):
    req = _case("01_4x4_low_cost.yaml")
    result = engine.evaluate(req)
    plan, consistency = build_plan_from_decision(result, req)
    assert consistency.ok, [c for c in consistency.checks if not c["ok"]]
    assert plan.spec.array.r_ref_kohm == req.r_ref_kohm
    assert plan.meta["r_ref_kohm"] == req.r_ref_kohm
    assert plan.meta["topology_id"] == "cd4051_single"
    assert plan.spec.host.supply_v == req.supply_v
    assert plan.spec.host.adc_pin == req.adc_pin


def test_mismatched_spec_fails_closed(tmp_path):
    out = tmp_path / "mismatch"
    code = main([
        "decide",
        "--requirements", str(CASES / "01_4x4_low_cost.yaml"),
        "--spec", str(ROOT / "specs" / "08x08_nano.yaml"),
        "--out", str(out),
    ])
    assert code == 1
    data = json.loads((out / "decision.json").read_text(encoding="utf-8"))
    assert data["plan_consistency"]["ok"] is False
    assert data["plan_consistency"]["decision_plan_ok"] is True
    assert data["spec_cross_check"]["ok"] is False
    assert (out / "plan.json").is_file()


def test_conditional_decide_run_does_not_start_backend(tmp_path):
    out = tmp_path / "conditional"
    code = main([
        "decide-run",
        "--requirements", str(CASES / "08_budget_marginal.yaml"),
        "--backend", "mock",
        "--out", str(out),
    ])
    assert code == 3
    assert not (out / "plan.json").exists()
