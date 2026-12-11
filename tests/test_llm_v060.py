"""V0.6.0-B LLM 门禁与对照实验测试（全部离线）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from arrayboard.llm import (
    BudgetLedger,
    CallLogger,
    LLMBudgetError,
    LLMConfig,
    LLMConfigError,
    LLMGate,
    LLMPaidCallNotAuthorized,
    LLMProtocolError,
    ScriptedTransport,
    redact,
)
from arrayboard.llm_eval import CASES_PATH, EXPERIMENT_PROMPT_SUFFIX, run_experiment


ROOT = Path(__file__).resolve().parents[1]
MOCK_CONFIG = ROOT / "experiments" / "llm_v060" / "llm_mock_v060.yaml"


class FakeTransport:
    def __init__(self, status: int = 200, payload: dict | None = None, body: bytes | None = None):
        self.status = status
        self.payload = payload or {}
        self.body = body
        self.calls: list[dict] = []

    def post(self, url, headers, body, timeout, *, case_id=None):
        self.calls.append({"url": url, "body": body, "headers": dict(headers), "case_id": case_id})
        raw = self.body if self.body is not None else json.dumps(self.payload, ensure_ascii=False).encode("utf-8")
        return self.status, raw


def _config(**overrides):
    base = {
        "provider": "openai",
        "model": "test-model",
        "base_url": "https://example.invalid/v1",
        "api_key_env": "V060_TEST_KEY",
        "timeout_s": 5,
        "max_output_tokens": 64,
        "budget_yuan": 1.0,
        "allow_paid": False,
        "max_retries": 0,
        "price": {"input_per_million_cny": 2, "output_per_million_cny": 8},
    }
    base.update(overrides)
    return LLMConfig.from_mapping(base)


def _response(content: str, prompt_tokens: int = 100, completion_tokens: int = 50):
    return {
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens},
    }


def test_mock_experiment_is_offline_and_reports_gap(tmp_path):
    raw = MOCK_CONFIG.read_text(encoding="utf-8")
    assert "sk-" not in raw
    result = run_experiment(
        CASES_PATH,
        tmp_path,
        config=LLMConfig.from_mapping({"provider": "mock", "model": "mock-requirement-v1"}),
        mode="mock",
    )
    assert result["meta"]["mode"] == "mock"
    assert result["meta"]["real_calls"] == 0
    assert result["meta"]["mock_is_oracle"] is True
    a = result["groups"]["A_rules"]["metrics"]
    b = result["groups"]["B_llm_mock"]["metrics"]
    assert a["field_accuracy"] < b["field_accuracy"]
    assert a["false_select"] == 2
    assert b["false_select"] == 0
    assert b["plan_completion_rate"] == 1.0
    assert (tmp_path / "result.json").is_file()
    assert (tmp_path / "summary.md").is_file()
    assert (tmp_path / "llm" / "calls.jsonl").is_file()


def test_paid_call_rejected_without_explicit_authorization(tmp_path, monkeypatch):
    monkeypatch.setenv("V060_TEST_KEY", "not-a-real-key")
    transport = FakeTransport(payload=_response('{"array": {"rows": 4, "cols": 4}}'))
    gate = LLMGate(_config(allow_paid=False), tmp_path, transport=transport)
    preflight = gate.preflight()
    assert preflight["ok"] is False
    with pytest.raises(LLMPaidCallNotAuthorized):
        gate.complete("test", "system")
    assert transport.calls == []


def test_paid_call_reserves_budget_before_request(tmp_path, monkeypatch):
    monkeypatch.setenv("V060_TEST_KEY", "not-a-real-key")
    transport = FakeTransport(payload=_response('{"ok": true}'))
    gate = LLMGate(
        _config(
            allow_paid=True,
            budget_yuan=0.0001,
            price={"input_per_million_cny": 1000000, "output_per_million_cny": 1000000},
        ),
        tmp_path,
        transport=transport,
    )
    with pytest.raises(LLMBudgetError):
        gate.complete("test", "system")
    assert transport.calls == []
    ledger = json.loads((tmp_path / "budget_ledger.json").read_text(encoding="utf-8"))
    assert ledger["spent_yuan"] == 0
    assert ledger["reserved_yuan"] == 0


def test_paid_call_records_usage_and_cost_without_key(tmp_path, monkeypatch):
    secret = "sk-this-must-never-appear-in-logs-123456"
    monkeypatch.setenv("V060_TEST_KEY", secret)
    transport = FakeTransport(payload=_response('{"array": {"rows": 4, "cols": 4}}'))
    gate = LLMGate(_config(allow_paid=True, budget_yuan=1.0), tmp_path, transport=transport)
    result = gate.complete("需求", "system", case_id="T01")
    assert result.cost_yuan == pytest.approx(100 / 1e6 * 2 + 50 / 1e6 * 8)
    assert result.usage.source == "api"
    assert transport.calls[0]["headers"]["Authorization"].startswith("Bearer ")
    log_text = (tmp_path / "calls.jsonl").read_text(encoding="utf-8")
    assert secret not in log_text
    assert "Authorization" not in log_text
    assert json.loads(log_text.strip())["case_id"] == "T01"
    ledger = json.loads((tmp_path / "budget_ledger.json").read_text(encoding="utf-8"))
    assert ledger["spent_yuan"] == pytest.approx(result.cost_yuan)
    assert ledger["reserved_yuan"] == 0


def test_markdown_fence_is_accepted_but_free_text_is_rejected(tmp_path):
    config = LLMConfig.from_mapping({"provider": "mock", "model": "m"})
    good = FakeTransport(payload=_response("```json\n{\"array\": {\"rows\": 4, \"cols\": 4}}\n```"))
    gate = LLMGate(config, tmp_path / "good", transport=good)
    assert gate.complete("x", "y").data["array"]["rows"] == 4

    bad = FakeTransport(payload=_response("好的，我建议 4×4"))
    gate2 = LLMGate(config, tmp_path / "bad", transport=bad)
    with pytest.raises(LLMProtocolError):
        gate2.complete("x", "y")


def test_redact_removes_bearer_and_key_shapes():
    text = "Authorization: Bearer sk-abcdefghijklmnop API_KEY=supersecret"
    cleaned = redact(text)
    assert "sk-abcdefghijklmnop" not in cleaned
    assert "supersecret" not in cleaned


def test_budget_ledger_persists_and_detects_mismatch(tmp_path):
    path = tmp_path / "ledger.json"
    ledger = BudgetLedger(path, 1.0)
    rid = ledger.reserve(0.2, {"case": "x"})
    ledger.commit(rid, 0.1, "test")
    assert ledger.snapshot()["spent_yuan"] == 0.1
    with pytest.raises(LLMBudgetError):
        BudgetLedger(path, 2.0)


def test_real_mode_requires_explicit_flag(tmp_path):
    with pytest.raises(Exception) as exc:
        run_experiment(
            CASES_PATH,
            tmp_path,
            config=_config(allow_paid=True),
            mode="real",
            paid_authorized=False,
        )
    assert "授权" in str(exc.value)


def test_cases_are_frozen_and_prompt_covers_boundary():
    assert CASES_PATH.is_file()
    text = CASES_PATH.read_text(encoding="utf-8")
    assert "C01_normal_4x4" in text
    assert "C11_missing_output_overhead" in text
    assert "error" in EXPERIMENT_PROMPT_SUFFIX
    assert "不从零" not in EXPERIMENT_PROMPT_SUFFIX  # 边界写在文档，不靠 prompt 假装


def test_nonzero_retries_are_rejected_to_avoid_double_billing():
    with pytest.raises(LLMConfigError):
        _config(max_retries=1)
