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
    LLMConnectionError,
    LLMError,
    LLMGate,
    LLMPaidCallNotAuthorized,
    LLMProtocolError,
    ScriptedTransport,
    redact,
)
from arrayboard.llm_eval import (
    CASES_PATH,
    EXPERIMENT_PROMPT_SUFFIX,
    OUTCOME_BUDGET_ERROR,
    OUTCOME_NETWORK_ERROR,
    run_experiment,
)
from arrayboard.source_guard import preflight


ROOT = Path(__file__).resolve().parents[1]
MOCK_CONFIG = ROOT / "experiments" / "llm_v060" / "llm_mock_v060.yaml"


def _network_cases() -> int:
    """经过确定性 preflight、真正会发请求的案例数。"""
    import yaml

    cases = yaml.safe_load(CASES_PATH.read_text(encoding="utf-8"))["cases"]
    return sum(1 for case in cases if not preflight(case["text"]))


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
        "model": "gpt-4o-mini",
        "base_url": "https://api.openai.com/v1",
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


def _stepped_clock(step_s: float):
    """步进时钟：每次读取前进固定秒数，让耗时统计可复现，不依赖真实墙钟。"""
    state = {"t": 0.0}

    def tick() -> float:
        state["t"] += step_s
        return state["t"]

    return tick


def test_mock_experiment_is_offline_and_reports_gap(tmp_path):
    raw = MOCK_CONFIG.read_text(encoding="utf-8")
    assert "sk-" not in raw
    result = run_experiment(
        CASES_PATH,
        tmp_path,
        config=LLMConfig.from_mapping({"provider": "mock", "model": "mock-requirement-v1"}),
        mode="mock",
        # 规则组注入 1 ms/次、模型组注入 4 ms/次的步进时钟，替代易抖动的墙钟排序断言。
        rules_timer=_stepped_clock(0.001),
        llm_timer=_stepped_clock(0.004),
    )
    assert result["meta"]["mode"] == "mock"
    assert result["meta"]["real_calls"] == 0
    assert result["meta"]["mock_is_oracle"] is True
    a = result["groups"]["A_rules"]["metrics"]
    b = result["groups"]["B_llm"]["metrics"]
    # V0.7.0 起规则组也接入文本层冲突检测与 CD4067 门禁，11 例冻结集上
    # A/B 的字段准确率已经相等（1.0）；Mock 响应本就按规则输出编写，
    # 所以这组数据已不能证明“LLM 比规则准”，只能证明两条通路的判定一致。
    # 组间差异改在延迟上验证，避免用一个不成立的断言继续假装有增益。
    assert a["field_accuracy"] == 1.0
    assert a["field_accuracy"] == b["field_accuracy"]
    assert a["avg_latency_ms"] == pytest.approx(1.0)
    assert b["avg_latency_ms"] == pytest.approx(4.0)
    assert b["avg_latency_ms"] > a["avg_latency_ms"]
    # V0.6.1 起规则解析也先过确定性 preflight：C07 矛盾阵列、C09 不支持架构
    # 不再被规则硬选一个数字；V0.7.0 又把文本层冲突检测接进规则组，因此 A 的
    # 错误放行应为 0。注意 V0.6.1 起“待确认”不再算进 blocked_correct，
    # 所以 11 例里是 3 例硬阻断 + 3 例待确认，而不是旧的 7 例合计。
    assert a["false_select"] == 0
    assert a["blocked_correct"] == 3
    assert a["confirmation_correct"] == 3
    assert b["false_select"] == 0
    assert b["blocked_correct"] == 3
    assert b["confirmation_correct"] == 3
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
            budget_ledger=str(tmp_path / "budget.json"),
            price={"input_per_million_cny": 1000000, "output_per_million_cny": 1000000},
        ),
        tmp_path,
        transport=transport,
    )
    with pytest.raises(LLMBudgetError):
        gate.complete("test", "system")
    assert transport.calls == []
    ledger = json.loads((tmp_path / "budget.json").read_text(encoding="utf-8"))
    assert ledger["spent_yuan"] == 0
    assert ledger["reserved_yuan"] == 0


def test_paid_call_records_usage_and_cost_without_key(tmp_path, monkeypatch):
    secret = "sk-this-must-never-appear-in-logs-123456"
    monkeypatch.setenv("V060_TEST_KEY", secret)
    transport = FakeTransport(payload=_response('{"array": {"rows": 4, "cols": 4}}'))
    gate = LLMGate(
        _config(allow_paid=True, budget_yuan=1.0, budget_ledger=str(tmp_path / "budget.json")),
        tmp_path,
        transport=transport,
    )
    result = gate.complete("需求", "system", case_id="T01")
    assert result.cost_yuan == pytest.approx(100 / 1e6 * 2 + 50 / 1e6 * 8)
    assert result.usage.source == "api"
    assert transport.calls[0]["headers"]["Authorization"].startswith("Bearer ")
    log_text = (tmp_path / "calls.jsonl").read_text(encoding="utf-8")
    assert secret not in log_text
    assert "Authorization" not in log_text
    assert json.loads(log_text.strip())["case_id"] == "T01"
    ledger = json.loads((tmp_path / "budget.json").read_text(encoding="utf-8"))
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
    ledger.close()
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


def test_extra_body_cannot_override_controlled_request_fields():
    for key in ("model", "max_tokens", "messages", "stream", "temperature", "response_format"):
        with pytest.raises(LLMConfigError):
            _config(extra_body={key: "tampered"})


def test_extra_body_mutation_is_rejected_at_gate_boundary(tmp_path):
    config = _config()
    config.extra_body["max_tokens"] = 1
    with pytest.raises(LLMConfigError):
        LLMGate(config, tmp_path)


def test_boolean_and_numeric_config_are_strict():
    bad = [
        {"allow_paid": "false"},
        {"allow_paid": 1},
        {"max_retries": True},
        {"timeout_s": "5"},
        {"budget_yuan": float("nan")},
        {"budget_yuan": float("inf")},
        {"temperature": float("nan")},
        {"max_output_tokens": 1.5},
        {"model": 123},
        {"base_url": None},
        {"api_key_env": ""},
        {"price": {"input_per_million_cny": "2", "output_per_million_cny": 8}},
    ]
    for override in bad:
        with pytest.raises(LLMConfigError):
            _config(**override)


def test_real_provider_rejects_zero_price_and_zero_budget():
    with pytest.raises(LLMConfigError):
        _config(budget_yuan=0)
    with pytest.raises(LLMConfigError):
        _config(price={"input_per_million_cny": 0, "output_per_million_cny": 0})
    with pytest.raises(LLMConfigError):
        _config(price={"input_per_million_cny": 0, "output_per_million_cny": 8})
    with pytest.raises(LLMConfigError):
        _config(price={"input_per_million_cny": 2, "output_per_million_cny": 0})


def test_budget_ledger_rejects_single_instance_concurrency(tmp_path):
    path = tmp_path / "ledger.json"
    first = BudgetLedger(path, 1.0)
    with pytest.raises(LLMBudgetError):
        BudgetLedger(path, 1.0)
    first.close()
    second = BudgetLedger(path, 1.0)
    second.close()


def test_budget_ledger_rejects_cross_process_concurrency(tmp_path):
    import os
    import subprocess
    import sys

    path = tmp_path / "ledger.json"
    first = BudgetLedger(path, 1.0)
    script = (
        "from arrayboard.llm import BudgetLedger\n"
        f"BudgetLedger({str(path)!r}, 1.0)\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    proc = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    first.close()
    assert proc.returncode != 0
    assert "预算账本" in (proc.stdout + proc.stderr) or "独占锁" in (proc.stdout + proc.stderr)


def test_missing_key_blocks_real_call_before_transport(tmp_path, monkeypatch):
    monkeypatch.delenv("V060_TEST_KEY", raising=False)
    transport = FakeTransport(payload=_response('{"ok": true}'))
    gate = LLMGate(
        _config(allow_paid=True, budget_yuan=1.0, budget_ledger=str(tmp_path / "budget.json")),
        tmp_path,
        transport=transport,
    )
    assert gate.preflight()["ok"] is False
    with pytest.raises(LLMConfigError):
        gate.complete("test", "system")
    assert transport.calls == []
    gate.close()


def test_real_mode_marks_real_calls_and_summary(tmp_path, monkeypatch):
    import yaml

    monkeypatch.setenv("V060_TEST_KEY", "not-a-real-key")
    cases = yaml.safe_load(CASES_PATH.read_text(encoding="utf-8"))["cases"]
    responses = {case["id"]: case["mock_response"] for case in cases}
    transport = ScriptedTransport(responses, usage={"prompt_tokens": 10, "completion_tokens": 5})
    result = run_experiment(
        CASES_PATH,
        tmp_path,
        config=_config(
            allow_paid=True,
            budget_yuan=1.0,
            budget_ledger=str(tmp_path / "authorized_budget.json"),
        ),
        mode="real",
        paid_authorized=True,
        transport=transport,
    )
    assert result["meta"]["mode"] == "real"
    assert result["meta"]["b_mode"] == "real"
    assert result["meta"]["b_is_mock"] is False
    assert result["meta"]["real_calls"] == _network_cases()
    assert result["meta"]["real_calls"] < len(cases)
    assert result["meta"]["mock_is_oracle"] is False
    assert result["groups"]["B_llm"]["mode"] == "real"
    assert result["groups"]["B_llm"]["metrics"]["total_cost_yuan"] > 0
    summary = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert "真实调用" in summary and "Mock" not in summary.splitlines()[0]
    assert "真实付费实验" in summary


def test_real_budget_ledger_survives_output_directory_change(tmp_path, monkeypatch):
    import yaml

    monkeypatch.setenv("V060_TEST_KEY", "not-a-real-key")
    cases = yaml.safe_load(CASES_PATH.read_text(encoding="utf-8"))["cases"]
    responses = {case["id"]: case["mock_response"] for case in cases}
    ledger = tmp_path / "authorized_budget.json"
    config = _config(
        allow_paid=True,
        budget_yuan=1.0,
        budget_ledger=str(ledger),
    )
    transport1 = ScriptedTransport(responses, usage={"prompt_tokens": 10, "completion_tokens": 5})
    transport2 = ScriptedTransport(responses, usage={"prompt_tokens": 10, "completion_tokens": 5})
    run_experiment(
        CASES_PATH, tmp_path / "out1",
        config=config, mode="real", paid_authorized=True, transport=transport1,
    )
    spent1 = json.loads(ledger.read_text(encoding="utf-8"))["spent_yuan"]
    run_experiment(
        CASES_PATH, tmp_path / "out2",
        config=config, mode="real", paid_authorized=True, transport=transport2,
    )
    spent2 = json.loads(ledger.read_text(encoding="utf-8"))["spent_yuan"]
    assert spent1 > 0
    assert spent2 > spent1
    assert (tmp_path / "out1" / "llm" / "calls.jsonl").is_file()
    assert (tmp_path / "out2" / "llm" / "calls.jsonl").is_file()


def test_real_mode_without_stable_budget_ledger_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("V060_TEST_KEY", "not-a-real-key")
    with pytest.raises(LLMError, match="budget_ledger"):
        run_experiment(
            CASES_PATH,
            tmp_path,
            config=_config(allow_paid=True, budget_yuan=1.0),
            mode="real",
            paid_authorized=True,
            transport=ScriptedTransport({}),
        )


def test_real_provider_rejects_unconfirmed_endpoint():
    with pytest.raises(LLMConfigError, match="已确认的 HTTPS 接口"):
        _config(base_url="https://api.openai.com.evil/v1")


def test_real_provider_rejects_unconfirmed_model():
    with pytest.raises(LLMConfigError, match="已确认的模型前缀"):
        _config(model="arbitrary-model")


def test_bailian_deepseek_v41_flash_public_endpoint_is_confirmed():
    config = _config(
        provider="bailian",
        model="deepseek-v4.1-flash",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        api_key_env="DASHSCOPE_API_KEY",
    )
    assert config.model == "deepseek-v4.1-flash"
    assert config.base_url.endswith("/compatible-mode/v1")


def test_bailian_rejects_unconfirmed_workspace_endpoint_or_model():
    with pytest.raises(LLMConfigError, match="已确认的 HTTPS 接口"):
        _config(
            provider="bailian",
            model="deepseek-v4.1-flash",
            base_url=(
                "https://ws-other.cn-beijing.maas.aliyuncs.com/"
                "compatible-mode/v1"
            ),
        )
    with pytest.raises(LLMConfigError, match="已确认的模型前缀"):
        _config(
            provider="bailian",
            model="deepseek-v4.1-pro",
            base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        )


def test_extra_body_can_disable_thinking_without_overriding_controlled_fields(tmp_path):
    config = _config(
        provider="bailian",
        model="deepseek-v4.1-flash",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        api_key_env="DASHSCOPE_API_KEY",
        extra_body={"enable_thinking": False},
    )
    gate = LLMGate(config, tmp_path, transport=ScriptedTransport({}))
    try:
        body = json.loads(gate._request_body("需求", "输出 JSON"))
        assert body["enable_thinking"] is False
        assert body["response_format"] == {"type": "json_object"}
        assert body["model"] == "deepseek-v4.1-flash"
    finally:
        gate.close()


def test_real_experiment_stops_on_first_protocol_error(tmp_path, monkeypatch):
    import yaml

    monkeypatch.setenv("V060_TEST_KEY", "not-a-real-key")
    cases = yaml.safe_load(CASES_PATH.read_text(encoding="utf-8"))["cases"]
    first = cases[0]
    transport = ScriptedTransport({first["id"]: first["mock_response"]})
    result = run_experiment(
        CASES_PATH,
        tmp_path,
        config=_config(
            allow_paid=True,
            budget_yuan=1.0,
            budget_ledger=str(tmp_path / "budget.json"),
        ),
        mode="real",
        paid_authorized=True,
        transport=transport,
        case_ids=[first["id"], cases[1]["id"]],
    )
    assert result["meta"]["stopped_early"] is True
    assert result["meta"]["stop"]["case_id"] == cases[1]["id"]
    assert result["meta"]["completed_cases"] == 2
    assert result["meta"]["successful_cases"] == 1
    assert len(transport.calls) == 2


def test_case_ids_selects_only_requested_case(tmp_path, monkeypatch):
    import yaml

    monkeypatch.setenv("V060_TEST_KEY", "not-a-real-key")
    cases = yaml.safe_load(CASES_PATH.read_text(encoding="utf-8"))["cases"]
    first = cases[0]
    transport = ScriptedTransport({first["id"]: first["mock_response"]})
    result = run_experiment(
        CASES_PATH,
        tmp_path,
        config=_config(
            allow_paid=True,
            budget_yuan=1.0,
            budget_ledger=str(tmp_path / "budget.json"),
        ),
        mode="real",
        paid_authorized=True,
        transport=transport,
        case_ids=[first["id"]],
    )
    assert result["meta"]["planned_cases"] == 1
    assert result["meta"]["real_calls"] == 1
    assert len(transport.calls) == 1


def test_real_request_does_not_contain_expected_or_mock_answer(tmp_path, monkeypatch):
    import yaml

    monkeypatch.setenv("V060_TEST_KEY", "not-a-real-key")
    cases = yaml.safe_load(CASES_PATH.read_text(encoding="utf-8"))["cases"]
    first = cases[0]
    transport = FakeTransport(payload={
        "choices": [{"message": {
            "role": "assistant",
            "content": json.dumps(first["mock_response"], ensure_ascii=False),
        }}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    })
    run_experiment(
        CASES_PATH,
        tmp_path,
        config=_config(
            allow_paid=True,
            budget_yuan=1.0,
            budget_ledger=str(tmp_path / "budget.json"),
        ),
        mode="real",
        paid_authorized=True,
        transport=transport,
        case_ids=[first["id"]],
    )
    request_text = transport.calls[0]["body"].decode("utf-8")
    assert first["text"] in request_text
    assert "expected" not in request_text
    assert "mock_response" not in request_text
    assert "eval-4x4-normal" not in request_text


def test_network_failure_is_not_counted_as_semantic_block(tmp_path):
    class BrokenTransport(ScriptedTransport):
        def __init__(self):
            super().__init__({})

        def post(self, url, headers, body, timeout, *, case_id=None):
            raise LLMConnectionError("offline")

    result = run_experiment(
        CASES_PATH,
        tmp_path,
        config=LLMConfig.from_mapping({"provider": "mock", "model": "m"}),
        mode="mock",
        transport=BrokenTransport(),
    )
    b = result["groups"]["B_llm"]["metrics"]
    expected_calls = _network_cases()
    assert b["network_errors"] == expected_calls
    assert b["error_cases"] == expected_calls
    assert b["outcomes"].get(OUTCOME_NETWORK_ERROR) == expected_calls
    assert b["error_cases"] == expected_calls
    assert b["outcomes"].get("semantic_block") == 3
    assert b["blocking_cases"] == 3
    assert b["blocked_correct"] == 3
    assert b["confirmation_cases"] == 3
    assert b["confirmation_correct"] == 0
    assert b["pending_cases"] == 0


def test_model_parse_error_is_not_counted_as_semantic_block(tmp_path):
    class BadJSONTransport(ScriptedTransport):
        def __init__(self):
            super().__init__({})

        def post(self, url, headers, body, timeout, *, case_id=None):
            return 200, b"{not-json"

    result = run_experiment(
        CASES_PATH,
        tmp_path,
        config=LLMConfig.from_mapping({"provider": "mock", "model": "m"}),
        mode="mock",
        transport=BadJSONTransport(),
    )
    b = result["groups"]["B_llm"]["metrics"]
    expected_calls = _network_cases()
    assert b["model_errors"] == expected_calls
    assert b["error_cases"] == expected_calls
    assert b["outcomes"].get("model_error") == expected_calls
    assert b["outcomes"].get("semantic_block") == 3
    assert b["blocking_cases"] == 3
    assert b["blocked_correct"] == 3
    assert b["confirmation_cases"] == 3
    assert b["confirmation_correct"] == 0
    assert b["pending_cases"] == 0


def test_budget_exhaustion_is_not_counted_as_semantic_block(tmp_path):
    result = run_experiment(
        CASES_PATH,
        tmp_path,
        config=LLMConfig.from_mapping({
            "provider": "mock",
            "model": "m",
            "budget_yuan": 0.000001,
            "price": {"input_per_million_cny": 1000000, "output_per_million_cny": 1000000},
        }),
        mode="mock",
    )
    b = result["groups"]["B_llm"]["metrics"]
    expected_calls = _network_cases()
    assert b["budget_errors"] == expected_calls
    assert b["error_cases"] == expected_calls
    assert b["outcomes"].get(OUTCOME_BUDGET_ERROR) == expected_calls
    assert b["outcomes"].get("semantic_block") == 3
    assert b["blocking_cases"] == 3
    assert b["blocked_correct"] == 3
    assert b["confirmation_cases"] == 3
    assert b["confirmation_correct"] == 0
    assert b["pending_cases"] == 0
