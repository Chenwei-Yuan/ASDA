"""V0.7.0 付费门禁负例：直接 HTTP 入口不得绕过 LLMGate。

背景：V0.4.x 分支上 `UrllibTransport()` 可以裸构造并直接 POST，独立反例已证实
能在不写账本、不查授权的情况下把请求发出去。这里用离线假 transport 复现该路径，
要求新集成线在发请求之前就拒绝。
"""

from __future__ import annotations

import pytest

from arrayboard.llm import (
    LLMConfig,
    LLMConfigError,
    LLMGate,
    LLMPaidCallNotAuthorized,
    ScriptedTransport,
    UrllibTransport,
)


def _config(**overrides):
    base = {
        "provider": "openai",
        "model": "gpt-4o-mini",
        "base_url": "https://api.openai.com/v1",
        "api_key_env": "V070_TEST_KEY",
        "timeout_s": 5,
        "max_output_tokens": 64,
        "budget_yuan": 1.0,
        "allow_paid": True,
        "max_retries": 0,
        "budget_ledger": "budget.json",
        "price": {"input_per_million_cny": 2, "output_per_million_cny": 8},
    }
    base.update(overrides)
    return LLMConfig.from_mapping(base)


def test_raw_transport_construction_is_rejected():
    # 旧入口：UrllibTransport() 裸构造后可直接 post。
    with pytest.raises(TypeError):
        UrllibTransport()  # type: ignore[call-arg]


def test_transport_requires_a_real_gate_instance():
    with pytest.raises(LLMPaidCallNotAuthorized, match="LLMGate"):
        UrllibTransport(object())  # type: ignore[arg-type]


def test_transport_refuses_call_outside_gate_window(tmp_path, monkeypatch):
    monkeypatch.setenv("V070_TEST_KEY", "not-a-real-key")
    gate = LLMGate(_config(budget_ledger=str(tmp_path / "budget.json")), tmp_path)
    transport = gate.transport
    assert isinstance(transport, UrllibTransport)
    with pytest.raises(LLMPaidCallNotAuthorized, match="未受控"):
        transport.post("https://api.openai.com/v1/chat/completions", {}, b"{}", 5.0)


def test_transport_refuses_when_paid_call_not_authorized(tmp_path, monkeypatch):
    monkeypatch.setenv("V070_TEST_KEY", "not-a-real-key")
    gate = LLMGate(
        _config(allow_paid=False, budget_ledger=str(tmp_path / "budget.json")), tmp_path
    )
    transport = UrllibTransport(gate)
    with pytest.raises(LLMPaidCallNotAuthorized, match="allow_paid"):
        transport.post("https://api.openai.com/v1/chat/completions", {}, b"{}", 5.0)


def test_transport_refuses_without_stable_ledger(tmp_path):
    # 即使 allow_paid=True，只要没有稳定账本，也必须拒发。
    gate = LLMGate(_config(budget_ledger=None), tmp_path)
    transport = UrllibTransport(gate)
    with pytest.raises(LLMConfigError, match="budget_ledger"):
        transport.post("https://api.openai.com/v1/chat/completions", {}, b"{}", 5.0)


def test_mock_gate_never_exposes_http_transport(tmp_path):
    gate = LLMGate(
        LLMConfig.from_mapping({"provider": "mock", "model": "mock-requirement-v1"}), tmp_path
    )
    assert isinstance(gate.transport, ScriptedTransport)
    assert not isinstance(gate.transport, UrllibTransport)
