"""V0.5.0-A：门禁语义、自然语言决策和有限纠错测试。"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

import pytest

from arrayboard.agent import evaluate_text, parse_requirement_rules, requirement_from_text
from arrayboard.cli import main
from arrayboard.domain.decision import DecisionEngine
from arrayboard.domain.feedback import CorrectionLoop, build_feedback
from arrayboard.domain.knowledge import KnowledgeBase
from arrayboard.domain.requirements import load_requirement, requirement_from_mapping


ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "requirements" / "decisions"


def _case(name):
    return load_requirement(CASES / name)


def _text_without(key: str) -> str:
    return "\n".join(
        line for line in (CASES / "01_4x4_low_cost.yaml").read_text(encoding="utf-8").splitlines()
        if key not in line
    )


def test_missing_output_overhead_is_needs_confirmation():
    req = requirement_from_mapping(
        yaml.safe_load(_text_without("output_overhead_ms").replace(
            "min_fps: 20", "min_fps: 150"
        ))
    )
    result = DecisionEngine(KnowledgeBase.load()).evaluate(req)
    assert result.status == "needs_confirmation"
    assert result.selected_topology is None
    by_id = {c.topology_id: c for c in result.candidates}
    assert by_id["cd4051_single"].status == "needs_confirmation"
    assert by_id["cd4051_banked"].status == "needs_confirmation"
    assert by_id["cd4067_divider"].status == "not_implemented"
    assert by_id["advanced_tia"].status == "not_implemented"
    text = " ".join(result.blocking_reasons)
    assert "output_overhead_ms" in text
    assert "扫描上限" in text

    feedback = build_feedback(req, result)
    assert any(a.field == "constraints.output_overhead_ms" for a in feedback.actions)
    assert feedback.can_retry is True


def test_explicit_scan_basis_can_accept_missing_output_overhead():
    data = yaml.safe_load(
        _text_without("output_overhead_ms").replace("min_fps: 20", "min_fps: 150")
    )
    data["constraints"]["fps_basis"] = "scan"
    req = requirement_from_mapping(data)
    result = DecisionEngine(KnowledgeBase.load()).evaluate(req)
    assert result.status == "selected"
    assert result.selected.calculations.checks["fps"]["basis"] == "scan_accepted"
    explanation = " ".join(result.explanation)
    assert "扫描上限" in explanation
    assert "评分口径" in explanation
    assert "完整输出 100.5 FPS（不是扫描" not in explanation


def test_missing_board_is_needs_confirmation_and_default_requires_acceptance():
    req = load_requirement(
        (ROOT / "requirements" / "decisions" / "01_4x4_low_cost.yaml")
    )
    from dataclasses import replace
    missing = replace(req, board_max_mm=None)
    result = DecisionEngine(KnowledgeBase.load()).evaluate(missing)
    assert result.status == "needs_confirmation"
    assert any("board_max_mm" in reason for reason in result.blocking_reasons)
    feedback = build_feedback(missing, result)
    assert any(a.field == "constraints.board_max_mm" for a in feedback.actions)

    accepted = replace(req, board_max_mm=(50.0, 35.0), board_default_accepted=True)
    accepted_result = DecisionEngine(KnowledgeBase.load()).evaluate(accepted)
    assert accepted_result.status == "selected"


def test_score_uses_digital_gpio_and_output_fps():
    result = DecisionEngine(KnowledgeBase.load()).evaluate(_case("01_4x4_low_cost.yaml"))
    selected = result.selected
    assert selected is not None
    assert selected.score_inputs["gpio_basis"] == "digital_gpio_needed"
    assert selected.score_inputs["gpio_used"] == selected.calculations.digital_gpio_needed
    assert selected.score_inputs["total_signal_pins"] == selected.calculations.gpio_needed
    assert selected.score_inputs["performance_basis"] == "output_fps"
    assert selected.score_inputs["fps_used"] == selected.calculations.output_fps


def test_natural_language_to_requirement_and_decision(tmp_path):
    text = (
        "做一块 4×4 触觉阵列，Nano 宿主，5V 供电，12 个数字 GPIO，8 路 ADC，"
        "预算20元，至少20FPS，建立250us，输出开销4ms，"
        "静息电阻18k，按压电阻2k，参考电阻10k，板框45×30mm，按扫描FPS验收"
    )
    outcome = evaluate_text(text, tmp_path / "requirement.yaml")
    assert outcome.requirement.rows == 4
    assert outcome.requirement.cols == 4
    assert outcome.requirement.board_max_mm == (45.0, 30.0)
    assert outcome.requirement.r_rest_kohm == 18
    assert outcome.requirement.parameter_sources["constraints.output_overhead_ms"] == "explicit"
    assert outcome.decision.status == "selected"
    assert outcome.plan is not None
    assert outcome.consistency is not None and outcome.consistency.ok


def test_natural_language_missing_output_overhead_reports_confirmation(tmp_path):
    text = "做一块 4×4 触觉阵列，Nano，5V，12 个数字 GPIO，8 路 ADC，预算20元，要求150FPS，建立250us，静息电阻18k，按压电阻2k，参考电阻10k，板框45×30mm"
    outcome = evaluate_text(text, tmp_path / "requirement.yaml")
    assert outcome.decision.status == "needs_confirmation"
    assert outcome.plan is None
    assert outcome.feedback is not None
    assert any(a.field == "constraints.output_overhead_ms" for a in outcome.feedback.actions)


def test_natural_language_missing_board_reports_confirmation(tmp_path):
    text = "做一块 4×4 触觉阵列，Nano，5V，12 个数字 GPIO，8 路 ADC，预算20元，至少20FPS，建立250us，输出开销4ms，静息电阻18k，按压电阻2k，参考电阻10k"
    outcome = evaluate_text(text, tmp_path / "requirement.yaml")
    assert outcome.decision.status == "needs_confirmation"
    assert outcome.plan is None
    assert outcome.feedback is not None
    assert any(a.field == "constraints.board_max_mm" for a in outcome.feedback.actions)

    accepted = evaluate_text(text + "，接受默认板框", tmp_path / "requirement-accepted.yaml")
    assert accepted.decision.status == "selected"
    assert accepted.plan is not None
    assert accepted.requirement.board_default_accepted is True


def test_natural_language_unsupported_host_blocks(tmp_path):
    text = "做一块 4×4 触觉阵列，ESP32，5V，12 个数字 GPIO，8 路 ADC，预算20元，至少20FPS，建立250us，输出开销4ms，静息电阻18k，按压电阻2k，参考电阻10k，板框45×30mm"
    outcome = evaluate_text(text, tmp_path / "requirement.yaml")
    assert outcome.decision.status == "blocked"
    assert outcome.plan is None
    assert any(a.code == "unsupported_host" for a in outcome.feedback.actions)


def test_correction_loop_is_bounded_and_auditable():
    req = _case("01_4x4_low_cost.yaml")
    loop = CorrectionLoop(req, DecisionEngine(KnowledgeBase.load()), max_attempts=1)
    updated, result, feedback = loop.retry(max_cost_cny=30)
    assert updated.max_cost_cny == 30
    assert result.status in {"selected", "conditional", "blocked"}
    assert len(loop.history) == 1
    with pytest.raises(RuntimeError):
        loop.retry(max_cost_cny=40)


def test_agent_run_mock_end_to_end(tmp_path):
    text = (
        "做一块 4×4 触觉阵列，Nano 宿主，5V 供电，12 个数字 GPIO，8 路 ADC，"
        "预算20元，至少20FPS，建立250us，输出开销4ms，"
        "静息电阻18k，按压电阻2k，参考电阻10k，板框45×30mm，按扫描FPS验收"
    )
    out = tmp_path / "agent"
    code = main(["agent-run", text, "--backend", "mock", "--out", str(out)])
    assert code == 0
    for name in ("requirement.yaml", "decision.json", "plan.json", "plan_consistency.json", "feedback.json", "agent.json"):
        assert (out / name).is_file(), name
    data = json.loads((out / "decision.json").read_text(encoding="utf-8"))
    assert data["status"] == "selected"
    assert data["selected_topology"] == "cd4051_single"

