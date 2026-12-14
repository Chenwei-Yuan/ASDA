"""规则解析器的两条独立反例：板框被当成阵列、失败分类被压成 parse_error。"""

from __future__ import annotations

import pytest

from arrayboard.agent import parse_requirement_rules
from arrayboard.spec import SpecError
from arrayboard.llm_eval import _classify_rule_error


def test_board_outline_is_not_taken_as_array_size():
    text = "做一块触觉阵列，Nano，5V，板框45×30mm"
    with pytest.raises(SpecError) as exc:
        parse_requirement_rules(text)
    assert "没识别出阵列规模" in str(exc.value)


def test_array_size_still_wins_over_board_outline():
    raw = parse_requirement_rules("做一块4×4触觉阵列，Nano，5V，板框45×30mm")
    assert raw["array"]["rows"] == 4 and raw["array"]["cols"] == 4
    assert raw["constraints"]["board_max_mm"] == [45.0, 30.0]


def test_missing_size_maps_to_needs_confirmation():
    assert _classify_rule_error("没识别出阵列规模。请写成“8×8”“8 行 8 列”这样的形式。") == (
        "needs_confirmation",
        "RULES_MISSING_SIZE",
    )


def test_oversize_array_maps_to_blocked():
    assert _classify_rule_error("阵列规模必须在 2–16 之间，当前为 32×32") == (
        "blocked",
        "RULES_SCALE_LIMIT",
    )


def test_unsupported_host_maps_to_blocked():
    assert _classify_rule_error("v1 只支持 Arduino Nano 宿主，ESP32 宿主在路线图中。") == (
        "blocked",
        "RULES_UNSUPPORTED",
    )


def test_unknown_error_is_not_reclassified():
    assert _classify_rule_error("输入为空") is None


def test_cd4067_is_rejected_by_requirement_rules():
    """文本要求 CD4067 时，Requirement 接口必须明确拒绝，而不是选 cd4051。"""
    with pytest.raises(SpecError) as exc:
        parse_requirement_rules("做一块4×4触觉阵列，Nano，5V，用 CD4067 扫描架")
    assert "CD4067" in str(exc.value)
    assert _classify_rule_error(str(exc.value)) == ("blocked", "RULES_UNSUPPORTED")
