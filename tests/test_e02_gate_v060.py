"""V0.6.0-B E02 只读门禁测试；不启动 E02，不发请求。"""

from __future__ import annotations

from arrayboard.e02_gate import audit


def test_e02_gate_is_no_go_without_user_budget_approval():
    result = audit(budget_approved=False)
    assert result["e02_started"] is False
    assert result["paid_calls"] == 0
    assert result["task_book"]["match"] is True
    assert result["e02_trial_dir"]["exists"] is False
    assert result["key_isolation"]["value_read"] is False
    assert result["key_isolation"]["inside_project"] is False
    assert result["technical_ready"] is True
    assert result["decision"] == "NO_GO"
    assert result["blocking_reasons"] == ["budget_not_approved"]


def test_e02_gate_can_only_go_with_explicit_budget_flag():
    result = audit(budget_approved=True)
    assert result["decision"] == "GO"
    assert result["technical_ready"] is True
