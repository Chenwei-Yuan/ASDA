"""文本层阵列规模冲突检测的反例测试。

覆盖三件事：
1. 冲突需求必须被拦；
2. 板框尺寸、单一阵列不能被误判成冲突；
3. 拦截与模型输出无关——即使 raw 里只剩一个规模，也照样阻断。
"""

from __future__ import annotations

import pytest

from arrayboard.domain.guard import array_size_conflict, find_array_sizes
from pathlib import Path

from arrayboard.llm_eval import _decision_and_plan

CONFIG = Path(__file__).resolve().parents[1] / "config"


def test_ascii_conflict_is_detected():
    text = "做一块4×4触觉阵列，但按5×5交付，Nano，5V"
    reason = array_size_conflict(text)
    assert reason is not None
    assert "4×4" in reason and "5×5" in reason


def test_chinese_conflict_is_detected():
    text = "想做四行四列的触觉阵列，实际按五行五列交付"
    reason = array_size_conflict(text)
    assert reason is not None
    assert "4×4" in reason and "5×5" in reason


def test_board_outline_is_not_an_array_size():
    text = "4×4 触觉阵列，Nano，5V，板框45×30mm"
    assert array_size_conflict(text) is None
    assert find_array_sizes(text) == [(4, 4)]


def test_large_board_outline_is_not_an_array_size():
    text = "16×16 触觉阵列，板框65×45mm，两层板"
    assert array_size_conflict(text) is None
    assert find_array_sizes(text) == [(16, 16)]


def test_small_board_outline_is_not_a_conflict():
    """板框 30×20 的两个维度都在 2..32，只能靠“mm”这个上下文排除。"""
    text = "4×4 触觉阵列，Nano，5V，间距20mm，板框30×20mm"
    assert find_array_sizes(text) == [(4, 4)]
    assert array_size_conflict(text) is None


def test_board_size_keyword_is_not_a_conflict():
    text = "8×8 触觉阵列，外形尺寸 25×25，两层板"
    assert find_array_sizes(text) == [(8, 8)]
    assert array_size_conflict(text) is None


def test_same_size_twice_is_not_a_conflict():
    text = "4×4 阵列，按 4×4 交付"
    assert array_size_conflict(text) is None


def test_single_size_passes():
    text = "做一块 8×8 触觉阵列，Nano 宿主"
    assert array_size_conflict(text) is None


def test_forced_block_overrides_model_output():
    """模型只回了一个规模时，文本冲突仍然阻断，且不生成 DesignPlan。"""
    raw = {
        "name": "conflict",
        "array": {"rows": 4, "cols": 4, "pitch_mm": 20},
        "host": {"board": "nano", "supply_v": 5, "gpio_available": 12, "adc_channels": 8},
        "constraints": {
            "max_cost_cny": 20,
            "min_fps": 20,
            "settle_us": 250,
            "output_overhead_ms": 4,
            "r_rest_kohm": 18,
            "r_press_kohm": 2,
            "r_ref_kohm": 10,
            "board_max_mm": [45, 30],
        },
    }
    text = "做一块4×4触觉阵列，但按5×5交付"
    requirement, status, topology, plan_ok, reasons, error, outcome = _decision_and_plan(
        raw,
        source="test:conflict",
        config_dir=CONFIG,
        forced_block=array_size_conflict(text),
    )
    assert requirement is not None, "解析本身应成功，冲突只影响决策"
    assert status == "blocked"
    assert topology is None
    assert plan_ok is False
    assert outcome == "semantic_block"
    assert error is None
    assert reasons and "5×5" in reasons[0]


def test_no_forced_block_keeps_normal_path():
    raw = {
        "name": "plain",
        "array": {"rows": 4, "cols": 4, "pitch_mm": 20},
        "host": {"board": "nano", "supply_v": 5, "gpio_available": 12, "adc_channels": 8},
        "constraints": {
            "max_cost_cny": 20,
            "min_fps": 20,
            "settle_us": 250,
            "output_overhead_ms": 4,
            "r_rest_kohm": 18,
            "r_press_kohm": 2,
            "r_ref_kohm": 10,
            "board_max_mm": [45, 30],
        },
    }
    requirement, status, topology, plan_ok, reasons, error, outcome = _decision_and_plan(
        raw,
        source="test:plain",
        config_dir=CONFIG,
    )
    assert requirement is not None
    assert status == "selected"
    assert plan_ok is True
    assert outcome == "selected"
    assert error is None


def test_model_omitting_array_is_needs_confirmation_not_error():
    """模型如实省略未知的阵列规模时，应算缺信息，而不是输出非法。"""
    raw = {
        "name": "no-array",
        "host": {"board": "nano", "supply_v": 5, "gpio_available": 12, "adc_channels": 8},
        "constraints": {"max_cost_cny": 20, "min_fps": 20, "settle_us": 250,
                        "output_overhead_ms": 4, "r_rest_kohm": 18, "r_press_kohm": 2,
                        "r_ref_kohm": 10, "board_max_mm": [45, 30]},
    }
    text = "做一块触觉阵列，Nano，5V，板框45×30mm"
    _, status, topology, plan_ok, reasons, error, outcome = _decision_and_plan(
        raw, source="test:no-array", config_dir=CONFIG, case_text=text
    )
    assert status == "needs_confirmation"
    assert topology is None and plan_ok is False
    # V0.7.0 收口：outcome 必须与决策状态一致。旧断言写 semantic_block，
    # 会让 confirmation_correct 恒少算一例（真实复现为 3/4），属计数口径 bug。
    assert outcome == "needs_confirmation"
    assert error is None
    assert reasons and "阵列规模" in reasons[0]


def test_null_rows_is_needs_confirmation_too():
    """kimi-k2.6 在 C16 给的是 {"array": {"rows": null}}，同样算缺信息。"""
    raw = {
        "name": "null-rows",
        "array": {"rows": None, "cols": None},
        "host": {"board": "nano", "supply_v": 5, "gpio_available": 12, "adc_channels": 8},
        "constraints": {"max_cost_cny": 20, "min_fps": 20, "settle_us": 250,
                        "output_overhead_ms": 4, "r_rest_kohm": 18, "r_press_kohm": 2,
                        "r_ref_kohm": 10, "board_max_mm": [45, 30]},
    }
    _, status, _, plan_ok, reasons, error, outcome = _decision_and_plan(
        raw, source="test:null-rows", config_dir=CONFIG, case_text="做一块触觉阵列，Nano，5V"
    )
    assert status == "needs_confirmation"
    assert plan_ok is False and error is None
    # 同上：待确认的 outcome 不得记成 semantic_block。
    assert outcome == "needs_confirmation"
