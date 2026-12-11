"""V0.6.3 需求草案持久化与待确认边界。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from arrayboard.agent import requirement_from_text
from arrayboard.cli import main
from arrayboard.domain.decision import DecisionEngine
from arrayboard.domain.feedback import CorrectionLoop
from arrayboard.domain.knowledge import KnowledgeBase
from arrayboard.domain.requirements import (
    DomainError,
    load_requirement,
    text_sha256,
)
from arrayboard.llm import LLMConfig, LLMGate, ScriptedTransport


TEXT = (
    "做一块4×4触觉阵列，Nano，5V供电，12个数字GPIO，8路ADC，"
    "预算20元，至少20FPS，建立250us，输出开销4ms，"
    "静息18k，按压2k，参考10k，板框45×30mm，按扫描FPS验收"
)


def _raw_missing_budget_and_gpio():
    return {
        "array": {"rows": 4, "cols": 4},
        "host": {"board": "nano", "supply_v": 5, "adc_channels": 8},
        "constraints": {
            "min_fps": 20,
            "settle_us": 250,
            "output_overhead_ms": 4,
            "r_rest_kohm": 18,
            "r_press_kohm": 2,
            "r_ref_kohm": 10,
            "board_max_mm": [45, 30],
            "fps_basis": "scan",
        },
    }


def _write_draft(tmp_path: Path):
    gate = LLMGate(
        LLMConfig.from_mapping({
            "provider": "mock",
            "model": "mock-requirement-v1",
            "budget_yuan": 1.0,
            "budget_ledger": str(tmp_path / "ledger.json"),
        }),
        tmp_path / "llm",
        transport=ScriptedTransport({"requirement": _raw_missing_budget_and_gpio()}),
    )
    try:
        requirement = requirement_from_text(
            TEXT, tmp_path / "requirement.yaml", use_llm=True, llm_gate=gate
        )
    finally:
        gate.close()
    return requirement


def _engine() -> DecisionEngine:
    return DecisionEngine(KnowledgeBase.load())


def test_draft_persists_status_fingerprint_and_pending_then_reload_blocks(tmp_path):
    requirement = _write_draft(tmp_path)
    expected_pending = {"constraints.max_cost_cny", "host.gpio_available"}
    assert set(requirement.pending_fields) == expected_pending
    assert requirement.draft_status == "needs_confirmation"
    assert requirement.source_sha256 == text_sha256(TEXT)
    assert _engine().evaluate(requirement).status == "needs_confirmation"

    payload = yaml.safe_load((tmp_path / "requirement.yaml").read_text(encoding="utf-8"))
    assert payload["draft"]["schema"] == "asda-requirement-draft-v1"
    assert payload["draft"]["status"] == "needs_confirmation"
    assert set(payload["draft"]["pending_fields"]) == expected_pending
    assert payload["draft"]["source_sha256"] == text_sha256(TEXT)
    assert payload["draft"]["source_chars"] == len(TEXT)

    reloaded = load_requirement(tmp_path / "requirement.yaml")
    assert set(reloaded.pending_fields) == expected_pending
    assert reloaded.draft_status == "needs_confirmation"
    assert reloaded.source_sha256 == requirement.source_sha256
    assert _engine().evaluate(reloaded).status == "needs_confirmation"


def test_cli_decide_refuses_persisted_pending_draft(tmp_path):
    _write_draft(tmp_path)
    out = tmp_path / "decision"
    code = main([
        "decide",
        "--requirements", str(tmp_path / "requirement.yaml"),
        "--out", str(out),
    ])
    assert code == 1
    payload = json.loads((out / "decision.json").read_text(encoding="utf-8"))
    assert payload["status"] == "needs_confirmation"
    assert not (out / "plan.json").exists()


def test_correction_loop_keeps_unconfirmed_until_all_fields_are_confirmed(tmp_path):
    _write_draft(tmp_path)
    requirement = load_requirement(tmp_path / "requirement.yaml")
    loop = CorrectionLoop(requirement, _engine())

    partial, partial_result, _ = loop.retry(max_cost_cny=20)
    assert partial_result.status == "needs_confirmation"
    assert partial.pending_fields == ("host.gpio_available",)
    assert "constraints.max_cost_cny" in partial.confirmed_fields

    complete, complete_result, _ = loop.retry(gpio_available=12)
    assert complete_result.status == "selected"
    assert complete.pending_fields == ()
    assert complete.draft_status == "confirmed"
    assert complete.confirmed_fields == ("constraints.max_cost_cny", "host.gpio_available")


def test_legacy_structured_requirement_without_draft_still_loads():
    path = Path(__file__).resolve().parents[1] / "requirements" / "decisions" / "01_4x4_low_cost.yaml"
    requirement = load_requirement(path)
    assert requirement.draft_status == "structured"
    assert requirement.pending_fields == ()
    assert requirement.source_sha256 is None


def test_inconsistent_draft_metadata_is_rejected(tmp_path):
    _write_draft(tmp_path)
    path = tmp_path / "requirement.yaml"
    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    payload["draft"]["status"] = "confirmed"
    path.write_text(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding="utf-8")
    with pytest.raises(DomainError, match="pending_fields"):
        load_requirement(path)

    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    payload["draft"]["status"] = "needs_confirmation"
    payload["draft"]["source_sha256"] = "not-a-sha256"
    path.write_text(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding="utf-8")
    with pytest.raises(DomainError, match="指纹"):
        load_requirement(path)
