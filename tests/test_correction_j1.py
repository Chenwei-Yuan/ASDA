from __future__ import annotations

import pytest

from arrayboard.domain.decision import DecisionEngine
from arrayboard.domain.feedback import CorrectionLoop
from arrayboard.domain.knowledge import KnowledgeBase
from arrayboard.domain.requirements import requirement_from_mapping


def base_mapping(**constraints):
    return {
        "name": "correction-test",
        "title": "correction-test",
        "array": {"rows": 4, "cols": 4, "pitch_mm": 20},
        "host": {"board": "nano"},
        "constraints": dict(constraints),
    }


def engine():
    return DecisionEngine(KnowledgeBase.load())


def test_retry_revalidates_overrides_and_accumulates():
    req = requirement_from_mapping(base_mapping())
    assert req.unconfirmed
    loop = CorrectionLoop(req, engine())

    updated, result, feedback = loop.retry(
        r_rest_kohm=18,
        r_press_kohm=2,
        r_ref_kohm=10,
        board_max_mm=[45, 30],
    )
    assert result.status == "selected"
    assert updated.parameter_sources["constraints.r_rest_kohm"] == "explicit"
    assert updated.parameter_sources["constraints.board_max_mm"] == "explicit"
    assert len(loop.history) == 1

    updated2, result2, _ = loop.retry(max_cost_cny=25)
    assert result2.status == "selected"
    assert updated2.r_rest_kohm == 18
    assert updated2.r_press_kohm == 2
    assert updated2.max_cost_cny == 25
    assert updated2.parameter_sources["constraints.r_rest_kohm"] == "explicit"
    assert updated2.parameter_sources["constraints.max_cost_cny"] == "explicit"
    assert len(loop.history) == 2
    assert loop.to_dict()["attempts"][1]["overrides"] == {"max_cost_cny": 25}


def test_retry_rejects_invalid_or_derived_overrides_without_history():
    loop = CorrectionLoop(requirement_from_mapping(base_mapping()), engine())
    with pytest.raises(ValueError, match="未通过需求校验"):
        loop.retry(r_press_kohm=0)
    with pytest.raises(ValueError, match="派生字段"):
        loop.retry(host_valid=False)
    assert loop.history == []


def test_retry_recomputes_host_capability():
    loop = CorrectionLoop(requirement_from_mapping(base_mapping()), engine())
    updated, result, _ = loop.retry(host_board="esp32")
    assert updated.host_valid is False
    assert updated.host_issues
    assert result.status == "blocked"
    assert loop.history[0].status == "blocked"


def test_retry_default_board_and_explicit_board_are_not_stale():
    req = requirement_from_mapping(base_mapping(
        r_rest_kohm=18, r_press_kohm=2, r_ref_kohm=10,
    ))
    loop = CorrectionLoop(req, engine())
    accepted, result, _ = loop.retry(board_default_accepted=True)
    assert result.status == "selected"
    assert accepted.board_default_accepted is True
    assert accepted.board_max_mm == (50.0, 35.0)

    explicit, result2, _ = loop.retry(board_max_mm=[40, 30])
    assert result2.status == "selected"
    assert explicit.board_default_accepted is False
    assert explicit.board_max_mm == (40.0, 30.0)
    assert explicit.parameter_sources["constraints.board_max_mm"] == "explicit"
