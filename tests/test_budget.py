import pytest

from auto_research.budget import BUDGETS, OPUS_47, SONNET_46, get


def test_all_budgets_have_required_fields():
    for key, cfg in BUDGETS.items():
        assert cfg.key == key
        assert cfg.name
        assert cfg.lit_review_fanout >= 1
        assert cfg.qa_max_attempts >= 1
        assert cfg.qa_rounds == cfg.qa_max_attempts  # back-compat alias
        assert 0 < cfg.qa_score_threshold <= 100
        assert cfg.analysis_rounds >= 1
        assert cfg.data_backtracks >= 0
        assert cfg.data_search_redos >= 0
        assert cfg.ingest_model
        assert cfg.reasoning_model
        assert cfg.plugin_model
        assert cfg.librarian_model
        assert cfg.analysis_model
        assert cfg.writing_model
        assert cfg.lit_review_plan.total_librarian_agents == cfg.lit_review_fanout
        assert cfg.lit_review_plan.anchor_papers >= 1
        assert cfg.lit_review_plan.discovery_summary
        assert cfg.lit_review_plan.prompt_instruction
        assert cfg.rigor_hint
        assert cfg.description
        assert "citation chain" not in cfg.description.lower()
        assert "citation chain" not in cfg.rigor_hint.lower()
        assert "follow citation chains" not in cfg.rigor_hint.lower()


def test_get_known_mode():
    cfg = get("fast-and-dirty")
    assert cfg.lit_review_fanout == 3
    assert cfg.lit_review_plan.total_librarian_agents == 3
    assert cfg.lit_review_plan.anchor_papers == 3
    assert "lit-review librarian" in cfg.description
    assert cfg.qa_max_attempts == 3
    assert cfg.qa_score_threshold == 90
    assert cfg.analysis_rounds == 1
    assert cfg.data_backtracks == 1
    assert cfg.data_search_redos == 1
    assert cfg.ingest_model == SONNET_46
    assert cfg.reasoning_model == SONNET_46
    assert cfg.plugin_model == SONNET_46
    assert cfg.librarian_model == SONNET_46
    assert cfg.analysis_model == SONNET_46
    assert cfg.writing_model == SONNET_46


def test_medium_uses_opus_for_analysis_and_drafting_only():
    cfg = get("caffeinated-post-doc")
    assert cfg.lit_review_fanout == 4
    assert cfg.lit_review_plan.total_librarian_agents == 4
    assert cfg.lit_review_plan.anchor_papers == 5
    assert "In total, you should deploy 4 librarian agents." in cfg.lit_review_plan.prompt_instruction
    assert cfg.qa_max_attempts == 5
    assert cfg.analysis_rounds == 2
    assert cfg.ingest_model == SONNET_46
    assert cfg.librarian_model == SONNET_46
    assert cfg.reasoning_model == SONNET_46
    assert cfg.plugin_model == SONNET_46
    assert cfg.analysis_model == OPUS_47
    assert cfg.writing_model == OPUS_47


def test_high_uses_opus_for_everything():
    cfg = get("tenure-track-professor")
    assert cfg.lit_review_fanout == 5
    assert cfg.lit_review_plan.total_librarian_agents == 5
    assert cfg.lit_review_plan.anchor_papers == 7
    assert cfg.qa_max_attempts == 8
    assert cfg.analysis_rounds == 3
    assert cfg.ingest_model == OPUS_47
    assert cfg.reasoning_model == OPUS_47
    assert cfg.plugin_model == OPUS_47
    assert cfg.librarian_model == OPUS_47
    assert cfg.analysis_model == OPUS_47
    assert cfg.writing_model == OPUS_47


def test_get_unknown_mode():
    with pytest.raises(ValueError):
        get("nonsense")


def test_budget_modes_are_distinct():
    fanouts = {cfg.lit_review_fanout for cfg in BUDGETS.values()}
    attempts = {cfg.qa_max_attempts for cfg in BUDGETS.values()}
    analysis_repairs = {cfg.analysis_rounds for cfg in BUDGETS.values()}
    data_backtracks = {cfg.data_backtracks for cfg in BUDGETS.values()}
    assert len(fanouts) == 3, "fanouts should differ across modes"
    assert len(attempts) == 3, "qa_max_attempts should differ across modes"
    assert len(analysis_repairs) == 3, "analysis repair attempts should scale with mode"
    assert len(data_backtracks) == 1, "data backtracks should not vary by mode"
