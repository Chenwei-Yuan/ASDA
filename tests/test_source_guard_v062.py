"""V0.6.2 硬约束完整性定向整改的独立反例。

覆盖六类缺陷：显式预算/GPIO 遗漏、板框误判阵列、否定架构、供电与
Vref 语义串位、预算冲突、整个 constraints 缺失时的扫描验收口径。
同时覆盖 min_fps/board/supply 等相关字段遗漏。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from arrayboard.agent import evaluate_text
from arrayboard.domain.decision import DecisionEngine
from arrayboard.domain.knowledge import KnowledgeBase
from arrayboard.domain.requirements import requirement_from_mapping
from arrayboard.llm import LLMConfig, LLMGate, ScriptedTransport
from arrayboard.source_guard import (
    SourceGuardError,
    explicit_text_claims,
    preflight,
    sanitize_model_mapping,
)


TEXT_BUDGET_GPIO = (
    "做一块4×4触觉阵列，Nano，5V供电，预算1元，GPIO仅2个，8路ADC，"
    "至少20FPS，建立250us，输出开销4ms，静息18k，按压2k，参考10k，板框45×30mm"
)


def _engine() -> DecisionEngine:
    return DecisionEngine(KnowledgeBase.load())


def _base_raw(**constraint_overrides):
    constraints = {
        "min_fps": 20,
        "settle_us": 250,
        "output_overhead_ms": 4,
        "r_rest_kohm": 18,
        "r_press_kohm": 2,
        "r_ref_kohm": 10,
        "board_max_mm": [45, 30],
    }
    constraints.update(constraint_overrides)
    return {
        "array": {"rows": 4, "cols": 4},
        "host": {"board": "nano", "supply_v": 5, "adc_channels": 8},
        "constraints": constraints,
    }


def _decide(raw, text):
    data, audit = sanitize_model_mapping(raw, text)
    requirement = requirement_from_mapping(
        data, source="v062-test", pending_fields=audit["pending_fields"]
    )
    return requirement, _engine().evaluate(requirement), audit


def test_omitted_budget_and_gpio_do_not_fall_back_to_unbounded_and_12():
    raw = _base_raw()
    requirement, result, audit = _decide(raw, TEXT_BUDGET_GPIO)
    assert {"constraints.max_cost_cny", "host.gpio_available"} <= set(audit["pending_fields"])
    assert "constraints.max_cost_cny" in requirement.unconfirmed
    assert "host.gpio_available" in requirement.unconfirmed
    assert result.status != "selected"
    assert result.status == "needs_confirmation"
    assert result.selected_topology is None


def test_board_dimensions_are_not_mistaken_for_array_conflict():
    text = "做一块4×4触觉阵列，Nano，5V供电，板框30×25mm"
    reasons = preflight(text)
    assert not any("阵列规模矛盾" in reason for reason in reasons)
    claims = explicit_text_claims(text)["values"]
    assert claims["array.rows"] == 4 and claims["array.cols"] == 4
    assert claims["constraints.board_max_mm"] == [30.0, 25.0]


def test_negated_cd4067_is_not_an_unsupported_architecture_request():
    for text in (
        "做一块4×4触觉阵列，Nano，5V供电，不使用CD4067",
        "做一块4×4触觉阵列，Nano，5V供电，not CD4067",
        "做一块4×4触觉阵列，Nano，5V供电，禁止使用CD4067",
    ):
        assert not any("不支持的架构" in reason for reason in preflight(text))
    positive = "做一块4×4触觉阵列，Nano，5V供电，用 CD4067 扫描架构"
    assert any("不支持的架构" in reason for reason in preflight(positive))


def test_supply_and_adc_vref_roles_do_not_cross_ground():
    text = "做一块4×4触觉阵列，Nano，5V供电，ADC Vref 3.3V"
    valid = {
        "array": {"rows": 4, "cols": 4},
        "host": {"board": "nano", "supply_v": 5, "adc_vref": 3.3},
        "constraints": {},
    }
    data, audit = sanitize_model_mapping(valid, text)
    assert data["host"]["supply_v"] == 5
    assert data["host"]["adc_vref"] == 3.3
    assert {"host.supply_v", "host.adc_vref"} <= set(audit["grounded_fields"])

    wrong = {
        "array": {"rows": 4, "cols": 4},
        "host": {"board": "nano", "supply_v": 3.3, "adc_vref": 3.3},
        "constraints": {},
    }
    with pytest.raises(SourceGuardError, match="宿主供电"):
        sanitize_model_mapping(wrong, text)


def test_conflicting_budget_values_fail_closed():
    text = "做一块4×4触觉阵列，Nano，5V供电，预算10元，预算60元"
    reasons = preflight(text)
    assert any("预算矛盾" in reason for reason in reasons)
    for range_text in (
        "做一块4×4触觉阵列，Nano，5V供电，预算10到60元",
        "做一块4×4触觉阵列，Nano，5V供电，预算10-60元",
        "做一块4×4触觉阵列，Nano，5V供电，预算10元至60元",
    ):
        claim = explicit_text_claims(range_text)["values"]["constraints.max_cost_cny"]
        assert claim == 60
    raw = {
        "array": {"rows": 4, "cols": 4},
        "host": {"board": "nano", "supply_v": 5},
        "constraints": {"max_cost_cny": 60},
    }
    with pytest.raises(SourceGuardError, match="预算矛盾"):
        sanitize_model_mapping(raw, text)


def test_missing_entire_constraints_with_scan_basis_becomes_pending(tmp_path):
    text = (
        "做一块4×4触觉阵列，Nano，5V供电，8路ADC，至少20FPS，"
        "建立250us，输出开销4ms，静息18k，按压2k，参考10k，"
        "板框45×30mm，按扫描FPS验收"
    )
    raw = {
        "array": {"rows": 4, "cols": 4},
        "host": {"board": "nano", "supply_v": 5, "adc_channels": 8},
    }
    gate = LLMGate(
        LLMConfig.from_mapping({
            "provider": "mock",
            "model": "mock-requirement-v1",
            "budget_yuan": 1.0,
            "budget_ledger": str(tmp_path / "ledger.json"),
        }),
        tmp_path / "llm",
        transport=ScriptedTransport({"requirement": raw}),
    )
    try:
        outcome = evaluate_text(
            text,
            tmp_path / "requirement.yaml",
            use_llm=True,
            llm_gate=gate,
        )
    finally:
        gate.close()
    assert outcome.decision.status == "needs_confirmation"
    assert outcome.plan is None
    assert "constraints.fps_basis" in outcome.requirement.pending_fields
    assert outcome.llm is not None
    assert outcome.llm["source_audit"]["pending_fields"]


def test_omitted_explicit_min_fps_and_board_become_pending():
    text = (
        "做一块4×4触觉阵列，Nano，5V供电，8路ADC，至少20FPS，"
        "静息18k，按压2k，参考10k，板框45×30mm"
    )
    raw = {
        "array": {"rows": 4, "cols": 4},
        "host": {"board": "nano", "supply_v": 5, "adc_channels": 8},
        "constraints": {"r_rest_kohm": 18, "r_press_kohm": 2, "r_ref_kohm": 10},
    }
    requirement, result, audit = _decide(raw, text)
    assert {"constraints.min_fps", "constraints.board_max_mm"} <= set(audit["pending_fields"])
    assert result.status == "needs_confirmation"


def test_omitted_explicit_supply_becomes_pending_not_host_default():
    text = (
        "做一块4×4触觉阵列，Nano，5V供电，8路ADC，预算20元，至少20FPS，"
        "建立250us，输出开销4ms，静息18k，按压2k，参考10k，板框45×30mm"
    )
    raw = _base_raw(max_cost_cny=20, fps_basis="scan")
    raw["host"].pop("supply_v")
    requirement, result, audit = _decide(raw, text)
    assert "host.supply_v" in audit["pending_fields"]
    assert "host.supply_v" in requirement.unconfirmed
    assert result.status == "needs_confirmation"


def test_automatic_completion_pending_and_false_pass_are_separate():
    selected_text = (
        "做一块4×4触觉阵列，Nano，5V供电，8路ADC，预算20元，至少20FPS，"
        "建立250us，输出开销4ms，静息18k，按压2k，参考10k，板框45×30mm"
    )
    selected_raw = _base_raw(max_cost_cny=20)
    requirement, result, _ = _decide(selected_raw, selected_text)
    assert result.status == "selected"

    pending_raw = _base_raw()
    requirement2, result2, audit2 = _decide(pending_raw, selected_text)
    assert result2.status == "needs_confirmation"
    assert "constraints.max_cost_cny" in audit2["pending_fields"]

    blocked_text = "做一块4×4触觉阵列，Nano，5V供电，预算20元，用 CD4067 扫描架构"
    assert any("不支持的架构" in reason for reason in preflight(blocked_text))
