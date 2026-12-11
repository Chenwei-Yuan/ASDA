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
    assert "budget_not_approved" in result["blocking_reasons"]


def test_e02_gate_does_not_fake_go_without_credentials():
    result = audit(budget_approved=True)
    assert result["technical_ready"] is True
    # 密钥环境属于运行凭据，不是技术门禁；没有凭据时不得伪造 GO。
    if result["credential_ready"]:
        assert result["decision"] == "GO"
    else:
        assert result["decision"] == "NO_GO"
        assert "credential_not_ready" in result["blocking_reasons"]
