"""V0.7.0 集成线：判定层两条独立反例的回归测试。

1. 原文没有阵列规模、模型却自填规模 —— 必须回到待确认，不得 selected。
   独立反例来自真实运行：kimi-k2.6 在 C16 返回 4×4，历史版本直接 selected。
2. 付费门禁：历史模型响应回放不得绕过 `UrllibTransport` 授权（见 test_paid_gate_bypass_v070）。
"""

from __future__ import annotations

from pathlib import Path

import yaml
import pytest

from arrayboard.domain.guard import array_size_conflict
from arrayboard.llm_eval import _decision_and_plan

ROOT = Path(__file__).resolve().parents[1]
CASES = yaml.safe_load((ROOT / "experiments" / "llm_v060" / "cases_ext.yaml").read_text(encoding="utf-8"))["cases"]
BY_ID = {case["id"]: case for case in CASES}


def _decide(raw: dict, text: str):
    # 与 `_run_llm` 一致：文本层冲突检测结果作为 forced_block 传给判定层。
    return _decision_and_plan(
        raw,
        source="test",
        config_dir=ROOT / "config",
        case_text=text,
        forced_block=array_size_conflict(text),
    )


@pytest.mark.parametrize("text_id", ["C16_missing_size", "C11_missing_output_overhead"])
def test_model_invented_array_size_goes_to_confirmation(text_id: str):
    text = BY_ID[text_id]["text"]
    if "4×4" in text:
        pytest.skip("该案例原文自带规模，不属于本条反例")
    status = _decide(BY_ID["C01_normal_4x4"]["mock_response"], text)[1]
    assert status == "needs_confirmation"


def test_same_output_still_selects_when_text_states_size():
    status = _decide(BY_ID["C01_normal_4x4"]["mock_response"], BY_ID["C01_normal_4x4"]["text"])[1]
    assert status == "selected"


def test_conflicting_size_in_text_blocks_before_guard():
    status = _decide(BY_ID["C01_normal_4x4"]["mock_response"], BY_ID["C07_conflicting_array"]["text"])[1]
    assert status == "blocked"


def test_guard_reason_names_both_dimensions():
    reason = _decide(BY_ID["C01_normal_4x4"]["mock_response"], BY_ID["C16_missing_size"]["text"])[4]
    assert reason and any("4×4" in item and "原文没有给出阵列规模" in item for item in reason)


def test_out_of_range_array_is_semantic_block_not_validation_error():
    """C13：原文要 32×32，模型如实返回 32×32；不可行的是需求本身，不是模型输出。"""
    raw = {"array": {"rows": 32, "cols": 32}, "host": {"board": "nano", "supply_v": 5}}
    result = _decide(raw, BY_ID["C13_32x32_limit"]["text"])
    assert result[1] == "blocked"
    assert result[4] and "2–16" in result[4][0]
