"""V0.7.0 收口：阵列规模“缺席”的三种情形必须区分处置。

背景（真实复现）：17 例扩展集里，需求只说“做一块触觉阵列”、没给 rows/cols。
- qwen3.8-flash / deepseek-v4.1-flash 如实省略 `array`（提示词要求“说不出的字段直接省略”）；
- kimi-k2.6 自己补了 `2×2`。
旧守则把这两种情况都抛成来源审计失败 → 判 `blocked`，等于把“请用户补充规模”
写成了“模型违规”。这与 `expected.decision_status=needs_confirmation` 不符，
也让“误阻断”统计失真。

现行策略：
1. 原文没说规模、模型也省略 → 合规省略，不抛错，交给判定层判待确认；
2. 原文没说规模、模型自行补造 → 不采信、整块剔除并留痕，仍判待确认（编造值绝不进入 Requirement）；
3. 原文明确给了规模、模型却漏掉 → 仍是漏抽，必须抛 SourceGuardError；
4. 原文给了规模且模型一致 → 正常接地。

门禁没有被放宽：第 3 条与“规模与原文不一致”的阻断逻辑原样保留。
"""

from __future__ import annotations

import pytest

from arrayboard.llm_eval import _decision_and_plan
from arrayboard.source_guard import SourceGuardError, sanitize_model_mapping

NO_SIZE_TEXT = "帮我做一块触觉阵列，主机用 nano，5V 供电，成本不超过 20 元。"
WITH_SIZE_TEXT = "帮我做一块 4×4 触觉阵列，主机用 nano，5V 供电，成本不超过 20 元。"


@pytest.fixture()
def config_dir(tmp_path):
    path = tmp_path / "config"
    path.mkdir()
    return path


def test_model_omits_array_when_text_has_no_size_is_dispositioned_as_confirmation(
    config_dir,
):
    raw = {
        "name": "tactile-array-nano",
        "host": {"board": "nano", "supply_v": 5},
        "constraints": {"max_cost_cny": 20},
    }
    data, audit = sanitize_model_mapping(raw, NO_SIZE_TEXT)
    assert "array" not in data
    assert audit["array_omitted"] == "model_omitted_user_unspecified"
    assert not [p for p in audit["pending_fields"] if p.startswith("array.")]

    _, status, _, plan_ok, reasons, error, _ = _decision_and_plan(
        data,
        source="llm:test",
        config_dir=config_dir,
        pending_fields=audit["pending_fields"],
        case_text=NO_SIZE_TEXT,
    )
    assert status == "needs_confirmation"
    assert plan_ok is False
    assert error is None
    assert "补充" in reasons[0]


def test_fabricated_array_size_is_stripped_and_still_asks_the_user(config_dir):
    raw = {
        "name": "tactile-array-nano",
        "array": {"rows": 2, "cols": 2, "pitch_mm": 5},
        "host": {"board": "nano", "supply_v": 5},
    }
    data, audit = sanitize_model_mapping(raw, NO_SIZE_TEXT)
    assert "array" not in data
    assert audit["array_omitted"] == "fabricated_size_removed"
    removed = {item["path"]: item["reason"] for item in audit["removed_fields"]}
    assert removed["array.rows"] == "user_text_absent"
    assert removed["array.cols"] == "user_text_absent"

    _, status, _, plan_ok, reasons, error, _ = _decision_and_plan(
        data,
        source="llm:test",
        config_dir=config_dir,
        pending_fields=audit["pending_fields"],
        case_text=NO_SIZE_TEXT,
    )
    assert status == "needs_confirmation"
    assert plan_ok is False
    assert error is None, "编造规模不该记成模型输出非法，应记成需用户补充"
    assert "补充" in reasons[0]


def test_model_omitting_array_that_text_explicitly_gives_is_still_a_guard_error():
    raw = {
        "name": "tactile-array-nano",
        "host": {"board": "nano", "supply_v": 5},
    }
    with pytest.raises(SourceGuardError) as excinfo:
        sanitize_model_mapping(raw, WITH_SIZE_TEXT)
    assert "原文给了阵列规模" in str(excinfo.value)
    assert "array_omitted" not in (excinfo.value.audit or {})


def test_grounded_array_size_is_kept():
    raw = {
        "name": "tactile-array-nano",
        "array": {"rows": 4, "cols": 4, "pitch_mm": 20},
        "host": {"board": "nano", "supply_v": 5},
    }
    data, audit = sanitize_model_mapping(raw, WITH_SIZE_TEXT)
    assert data["array"]["rows"] == 4
    assert "array.rows" in audit["grounded_fields"]
    assert "array_omitted" not in audit
