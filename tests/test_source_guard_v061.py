"""V0.6.1 定向整改的独立反例测试。

这些案例不复用 experiments/llm_v060/cases.yaml 的期望答案，只验证：
原文来源校验、失败关闭、固定分母、finish_reason 与请求配置留档。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from arrayboard.domain.knowledge import DomainError
from arrayboard.domain.requirements import requirement_from_mapping
from arrayboard.llm import LLMConfig, LLMGate, ScriptedTransport
from arrayboard.llm_eval import CASES_PATH, OUTCOME_NETWORK_ERROR, run_experiment
from arrayboard.source_guard import (
    SourceGuardError,
    preflight,
    sanitize_model_mapping,
)


TEXT = (
    "做一块 4×4 触觉阵列，Nano，5V 供电，12 个数字 GPIO，8 路 ADC，"
    "预算20元，至少20FPS，建立250us，输出开销4ms，静息18k，按压2k，"
    "参考10k，板框45×30mm，按扫描FPS验收"
)


def _raw(**constraint_overrides):
    constraints = {
        "max_cost_cny": 20,
        "min_fps": 20,
        "settle_us": 250,
        "output_overhead_ms": 4,
        "r_rest_kohm": 18,
        "r_press_kohm": 2,
        "r_ref_kohm": 10,
        "board_max_mm": [45, 30],
        "fps_basis": "scan",
    }
    constraints.update(constraint_overrides)
    return {
        "name": "guard-test",
        "array": {"rows": 4, "cols": 4},
        "host": {"board": "nano", "supply_v": 5, "gpio_available": 12, "adc_channels": 8},
        "constraints": constraints,
    }


def test_host_capabilities_not_in_text_are_removed_and_keep_default_source():
    raw = _raw()
    raw["host"].update({
        "logic_v": 5,
        "adc_bits": 10,
        "adc_vref": 5,
        "adc_pin": "A0",
    })
    data, audit = sanitize_model_mapping(raw, TEXT)
    removed = {item["path"] for item in audit["removed_fields"]}
    assert {"host.logic_v", "host.adc_bits", "host.adc_vref"} <= removed
    assert "adc_pin" not in data["host"]
    requirement = requirement_from_mapping(data, source="guard-test")
    assert requirement.parameter_sources["host.logic_v"] == "host_default"
    assert requirement.parameter_sources["host.adc_bits"] == "host_default"


def test_pitch_mm_not_in_text_is_removed_and_default_is_not_explicit():
    raw = _raw()
    raw["array"]["pitch_mm"] = 5
    data, audit = sanitize_model_mapping(raw, TEXT)
    assert "pitch_mm" not in data["array"]
    assert any(item["path"] == "array.pitch_mm" for item in audit["removed_fields"])
    requirement = requirement_from_mapping(data, source="guard-test")
    assert requirement.pitch_mm == 20
    assert requirement.parameter_sources["array.pitch_mm"] == "assumption"


def test_explicit_pitch_mismatch_fails_closed():
    raw = _raw()
    raw["array"]["pitch_mm"] = 5
    with pytest.raises(SourceGuardError, match="阵列间距"):
        sanitize_model_mapping(raw, TEXT + "，间距12mm")


def test_model_cannot_override_explicit_host_capability():
    raw = _raw()
    raw["host"]["gpio_available"] = 20
    with pytest.raises(SourceGuardError, match="数字 GPIO"):
        sanitize_model_mapping(raw, TEXT)


def test_explicit_scan_basis_missing_from_model_becomes_pending():
    raw = _raw()
    raw["constraints"].pop("fps_basis")
    data, audit = sanitize_model_mapping(raw, TEXT)
    assert "constraints.fps_basis" in audit["pending_fields"]
    requirement = requirement_from_mapping(
        data, source="guard-test", pending_fields=audit["pending_fields"]
    )
    assert "constraints.fps_basis" in requirement.unconfirmed


def test_unknown_model_fields_are_recorded_as_fabricated():
    raw = _raw()
    raw["constraints"]["fanout"] = 3
    raw["host"]["unused_pin"] = "D9"
    data, audit = sanitize_model_mapping(raw, TEXT)
    assert "fanout" not in data["constraints"]
    assert "unused_pin" not in data["host"]
    removed = {item["path"] for item in audit["removed_fields"]}
    assert {"constraints.fanout", "host.unused_pin"} <= removed


def test_contradictory_array_preflight_blocks_without_guessing():
    reasons = preflight("做一块4×4触觉阵列，但按5×5交付，Nano，5V")
    assert any("阵列规模矛盾" in reason for reason in reasons)


def test_unsupported_architecture_preflight_blocks():
    reasons = preflight("做一块4×4触觉阵列，Nano，5V，用 CD4067 扫描架构")
    assert any("不支持的架构" in reason for reason in reasons)


def test_unsupported_host_preflight_blocks():
    reasons = preflight("做一块4×4触觉阵列，ESP32-S3 宿主，3.3V")
    assert any("不支持的宿主" in reason for reason in reasons)


def test_llm_call_log_records_finish_reason_and_request_config(tmp_path):
    payload = {
        "choices": [{
            "message": {"role": "assistant", "content": json.dumps({
                "name": "x",
                "array": {"rows": 4, "cols": 4},
                "host": {"board": "nano"},
                "constraints": {},
            })},
            "finish_reason": "stop",
        }],
        "usage": {
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "total_tokens": 15,
            "completion_tokens_details": {"reasoning_tokens": 0},
        },
    }
    gate = LLMGate(
        LLMConfig.from_mapping({
            "provider": "mock",
            "model": "mock-requirement-v1",
            "budget_yuan": 1.0,
            "budget_ledger": str(tmp_path / "ledger.json"),
        }),
        tmp_path,
        transport=ScriptedTransport({"c1": payload}),
    )
    result = gate.complete("需求", "system", case_id="c1")
    assert result.finish_reason == "stop"
    assert result.reasoning_tokens == 0
    record = json.loads((tmp_path / "calls.jsonl").read_text(encoding="utf-8").strip())
    assert record["finish_reason"] == "stop"
    assert record["reasoning_tokens"] == 0
    assert record["request_config_sha256"]
    snapshot = json.loads((tmp_path / "llm_request_config.json").read_text(encoding="utf-8"))
    assert snapshot["request_config_sha256"] == record["request_config_sha256"]
    assert snapshot["config"]["api_key_present"] is False
    assert "sk-" not in json.dumps(snapshot)


def test_fixed_denominator_does_not_shrink_when_run_stops_early(tmp_path, monkeypatch):
    monkeypatch.setenv("V060_TEST_KEY", "not-a-real-key")

    class BrokenTransport(ScriptedTransport):
        def __init__(self):
            super().__init__({})

        def post(self, url, headers, body, timeout, *, case_id=None):
            from arrayboard.llm import LLMConnectionError

            raise LLMConnectionError("offline")

    result = run_experiment(
        CASES_PATH,
        tmp_path,
        config=LLMConfig.from_mapping({
            "provider": "openai",
            "model": "gpt-4o-mini",
            "base_url": "https://api.openai.com/v1",
            "api_key_env": "V060_TEST_KEY",
            "timeout_s": 5,
            "max_output_tokens": 64,
            "budget_yuan": 1.0,
            "allow_paid": True,
            "max_retries": 0,
            "price": {"input_per_million_cny": 2, "output_per_million_cny": 8},
            "budget_ledger": str(tmp_path / "authorized_budget.json"),
        }),
        mode="real",
        paid_authorized=True,
        transport=BrokenTransport(),
    )
    b = result["groups"]["B_llm"]["metrics"]
    assert result["meta"]["stopped_early"] is True
    assert b["field_total"] == 52
    assert b["missing_cases"] > 0
    assert b["field_accuracy"] == 0.0
    assert b["outcomes"].get(OUTCOME_NETWORK_ERROR) == 1


def test_run_experiment_records_fabricated_fields_from_source_audit(tmp_path):
    import yaml

    cases = yaml.safe_load(CASES_PATH.read_text(encoding="utf-8"))["cases"]
    responses = {case["id"]: case["mock_response"] for case in cases}
    c01 = next(case for case in cases if case["id"] == "C01_normal_4x4")
    extra = dict(c01["mock_response"])
    extra_host = dict(extra["host"])
    extra_host.update({"logic_v": 5, "adc_bits": 10, "adc_vref": 5, "adc_pin": "A0"})
    extra["host"] = extra_host
    responses[c01["id"]] = extra

    result = run_experiment(
        CASES_PATH,
        tmp_path,
        config=LLMConfig.from_mapping({"provider": "mock", "model": "mock-requirement-v1"}),
        mode="mock",
        transport=ScriptedTransport(responses),
    )
    row = next(item for item in result["groups"]["B_llm"]["cases"] if item["case_id"] == c01["id"])
    assert {"host.logic_v", "host.adc_bits", "host.adc_vref"} <= set(row["fabricated_fields"])
    assert row["source_audit"]["removed_fields"]
    assert result["groups"]["B_llm"]["metrics"]["fabricated_fields"] >= 3


def test_requirement_from_text_llm_path_applies_source_guard(tmp_path):
    from arrayboard.agent import requirement_from_text

    raw = _raw()
    raw["host"]["logic_v"] = 5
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
    sink: dict = {}
    requirement = requirement_from_text(
        TEXT, tmp_path / "requirement.yaml",
        use_llm=True, llm_gate=gate, llm_sink=sink,
    )
    assert requirement.parameter_sources["host.logic_v"] == "host_default"
    assert "request_config_sha256" in sink


def test_source_guard_does_not_hardcode_frozen_case_ids():
    root = Path(__file__).resolve().parents[1]
    source = (
        (root / "src/arrayboard/source_guard.py").read_text(encoding="utf-8")
        + (root / "src/arrayboard/llm_eval.py").read_text(encoding="utf-8")
    )
    assert not re.search(r"\bC0[1-9]\b|\bC1[01]\b", source)
