import pytest

from auto_research.budget import BUDGETS, get


def test_all_budgets_have_required_fields():
    for key, cfg in BUDGETS.items():
        assert cfg.key == key
        assert cfg.name
        assert cfg.lit_review_fanout >= 1
        assert cfg.qa_rounds >= 1
        assert cfg.analysis_rounds >= 1
        assert cfg.data_backtracks >= 0
        assert cfg.rigor_hint
        assert cfg.description


def test_get_known_mode():
    cfg = get("fast-and-dirty")
    assert cfg.lit_review_fanout == 2
    assert cfg.qa_rounds == 1
    assert cfg.analysis_rounds == 1
    assert cfg.data_backtracks == 0


def test_get_unknown_mode():
    with pytest.raises(ValueError):
        get("nonsense")


def test_budget_modes_are_distinct():
    fanouts = {cfg.lit_review_fanout for cfg in BUDGETS.values()}
    rounds = {cfg.qa_rounds for cfg in BUDGETS.values()}
    assert len(fanouts) == 3, "fanouts should differ across modes"
    assert len(rounds) == 3, "qa_rounds should differ across modes"
