"""V0.6.0-J1：Mock LLM → Requirement → 决策 → DesignPlan 的接入测试。"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from arrayboard import cli
from arrayboard.agent import (
    _llm_json,
    evaluate_text,
    parse_text_rules,
    requirement_from_text,
    spec_from_text,
)
from arrayboard.domain.knowledge import DomainError
from arrayboard.llm import (
    LLMBudgetError,
    LLMConfig,
    LLMGate,
    LLMPaidCallNotAuthorized,
    LLMProtocolError,
    ScriptedTransport,
)


ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "experiments" / "llm_v060" / "cases.yaml"


def _case(case_id: str = "C01_normal_4x4") -> dict:
    payload = yaml.safe_load(CASES.read_text(encoding="utf-8"))
    return next(case for case in payload["cases"] if case["id"] == case_id)


def _mock_config(**overrides) -> LLMConfig:
    base = {
        "provider": "mock",
        "model": "mock-requirement-v1",
        "timeout_s": 5,
        "max_output_tokens": 256,
        "temperature": 0,
        "budget_yuan": 0,
        "allow_paid": False,
        "max_retries": 0,
        "price": {"input_per_million_cny": 0, "output_per_million_cny": 0},
    }
    base.update(overrides)
    return LLMConfig.from_mapping(base)


def _gate(tmp_path: Path, responses: dict, **config) -> LLMGate:
    return LLMGate(
        _mock_config(**config),
        tmp_path / "llm",
        transport=ScriptedTransport(responses),
    )


def test_mock_llm_reaches_requirement_decision_and_plan(tmp_path):
    case = _case()
    gate = _gate(tmp_path, {"requirement": case["mock_response"]})
    try:
        outcome = evaluate_text(
            case["text"],
            tmp_path / "requirement.yaml",
            use_llm=True,
            llm_gate=gate,
        )
    finally:
        gate.close()
    assert outcome.requirement.rows == 4
    assert outcome.requirement.cols == 4
    assert outcome.decision.status == "selected"
    assert outcome.decision.selected_topology == "cd4051_single"
    assert outcome.plan is not None
    assert outcome.consistency is not None and outcome.consistency.ok
    assert outcome.llm is not None and outcome.llm["mock"] is True
    assert outcome.llm["cost_yuan"] == 0
    assert (tmp_path / "llm" / "calls.jsonl").is_file()
    assert "llm" in outcome.to_dict()


def test_python_interface_rejects_use_llm_without_gate(tmp_path):
    with pytest.raises(LLMPaidCallNotAuthorized):
        requirement_from_text("做一块 4×4 阵列", tmp_path / "requirement.yaml", use_llm=True)
    assert not (tmp_path / "requirement.yaml").exists()
    with pytest.raises(LLMPaidCallNotAuthorized):
        _llm_json("x", "y")


def test_budget_exhaustion_blocks_before_plan(tmp_path):
    gate = _gate(
        tmp_path,
        {"requirement": _case()["mock_response"]},
        budget_yuan=0.000001,
        price={"input_per_million_cny": 1000000, "output_per_million_cny": 1000000},
    )
    try:
        with pytest.raises(LLMBudgetError):
            evaluate_text(
                _case()["text"],
                tmp_path / "requirement.yaml",
                use_llm=True,
                llm_gate=gate,
            )
    finally:
        gate.close()
    assert not (tmp_path / "plan.json").exists()


def test_protocol_error_blocks_before_plan(tmp_path):
    gate = _gate(tmp_path, {"requirement": "not-json"})
    try:
        with pytest.raises(LLMProtocolError):
            evaluate_text(
                _case()["text"],
                tmp_path / "requirement.yaml",
                use_llm=True,
                llm_gate=gate,
            )
    finally:
        gate.close()


def test_unsupported_requirement_does_not_become_selected(tmp_path):
    gate = _gate(tmp_path, {"requirement": {"error": "CD4067 当前未实现专用计算模型"}})
    try:
        with pytest.raises(DomainError):
            evaluate_text(
                _case("C09_unsupported_arch")["text"],
                tmp_path / "requirement.yaml",
                use_llm=True,
                llm_gate=gate,
            )
    finally:
        gate.close()


def test_legacy_parse_uses_gate(tmp_path):
    data = parse_text_rules("做一块 4×4 触觉阵列，板框 45×30mm")
    gate = _gate(tmp_path, {"parse": data})
    try:
        spec = spec_from_text(
            "做一块 4×4 触觉阵列",
            tmp_path / "spec.yaml",
            use_llm=True,
            llm_gate=gate,
        )
    finally:
        gate.close()
    assert spec.rows == 4 and spec.cols == 4
    assert (tmp_path / "llm" / "calls.jsonl").is_file()


def test_cli_llm_without_config_is_rejected(tmp_path):
    rc = cli.main([
        "parse",
        _case()["text"],
        "--out", str(tmp_path / "spec.yaml"),
        "--llm",
    ])
    assert rc == 5
    assert not (tmp_path / "spec.yaml").exists()


def test_cli_agent_run_llm_without_config_is_rejected(tmp_path):
    rc = cli.main([
        "agent-run",
        _case()["text"],
        "--out", str(tmp_path / "agent"),
        "--llm",
    ])
    assert rc == 5
    assert not (tmp_path / "agent" / "plan.json").exists()


def test_cli_real_mode_requires_explicit_paid_flag(tmp_path):
    config = {
        "provider": "openai",
        "model": "gpt-4o-mini",
        "base_url": "https://api.openai.com/v1",
        "api_key_env": "V060_TEST_KEY",
        "timeout_s": 5,
        "max_output_tokens": 64,
        "budget_yuan": 1.0,
        "budget_ledger": str(tmp_path / "budget.json"),
        "allow_paid": True,
        "max_retries": 0,
        "price": {"input_per_million_cny": 2, "output_per_million_cny": 8},
    }
    config_path = tmp_path / "real.yaml"
    config_path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    rc = cli.main([
        "parse",
        _case()["text"],
        "--out", str(tmp_path / "spec.yaml"),
        "--llm",
        "--llm-config", str(config_path),
        "--llm-mode", "real",
    ])
    assert rc == 5


def test_cli_mock_config_reaches_gate_and_fails_closed_without_response(tmp_path):
    config_path = tmp_path / "mock.yaml"
    config_path.write_text(
        yaml.safe_dump({
            "provider": "mock",
            "model": "mock-requirement-v1",
            "budget_yuan": 0,
            "max_retries": 0,
        }, allow_unicode=True),
        encoding="utf-8",
    )
    rc = cli.main([
        "parse",
        _case()["text"],
        "--out", str(tmp_path / "spec.yaml"),
        "--llm",
        "--llm-config", str(config_path),
        "--llm-out", str(tmp_path / "llm"),
    ])
    assert rc == 5
    assert not (tmp_path / "spec.yaml").exists()
    assert (tmp_path / "llm" / "calls.jsonl").is_file()
