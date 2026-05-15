import pytest

from auto_research.budget import BUDGETS, OPUS_47, SONNET_46, get


def test_all_budgets_have_required_fields():
    for key, cfg in BUDGETS.items():
        assert cfg.key == key
        assert cfg.name
        assert cfg.lit_review_fanout >= 1
        assert cfg.qa_rounds >= 1
        assert cfg.analysis_rounds >= 1
        assert cfg.data_backtracks >= 0
        assert cfg.ingest_model
        assert cfg.reasoning_model
        assert cfg.plugin_model
        assert cfg.librarian_model
        assert cfg.rigor_hint
        assert cfg.description


def test_get_known_mode():
    cfg = get("fast-and-dirty")
    assert cfg.lit_review_fanout == 2
    assert cfg.qa_rounds == 2
    assert cfg.analysis_rounds == 1
    assert cfg.data_backtracks == 1
    assert cfg.ingest_model == SONNET_46
    assert cfg.reasoning_model == SONNET_46
    assert cfg.plugin_model == SONNET_46
    assert cfg.librarian_model == SONNET_46


def test_medium_uses_sonnet_for_ingest_and_librarians_opus_elsewhere():
    cfg = get("caffeinated-post-doc")
    assert cfg.lit_review_fanout == 4
    assert cfg.qa_rounds == 3
    assert cfg.ingest_model == SONNET_46
    assert cfg.librarian_model == SONNET_46
    assert cfg.reasoning_model == OPUS_47
    assert cfg.plugin_model == OPUS_47


def test_high_uses_opus_for_everything():
    cfg = get("tenure-track-professor")
    assert cfg.lit_review_fanout == 5
    assert cfg.qa_rounds == 4
    assert cfg.ingest_model == OPUS_47
    assert cfg.reasoning_model == OPUS_47
    assert cfg.plugin_model == OPUS_47
    assert cfg.librarian_model == OPUS_47


def test_get_unknown_mode():
    with pytest.raises(ValueError):
        get("nonsense")


def test_budget_modes_are_distinct():
    fanouts = {cfg.lit_review_fanout for cfg in BUDGETS.values()}
    rounds = {cfg.qa_rounds for cfg in BUDGETS.values()}
    analysis_repairs = {cfg.analysis_rounds for cfg in BUDGETS.values()}
    data_backtracks = {cfg.data_backtracks for cfg in BUDGETS.values()}
    assert len(fanouts) == 3, "fanouts should differ across modes"
    assert len(rounds) == 3, "qa_rounds should differ across modes"
    assert len(analysis_repairs) == 1, "analysis repair attempts should not vary by mode"
    assert len(data_backtracks) == 1, "data backtracks should not vary by mode"
