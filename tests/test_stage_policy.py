from auto_research.stage_policy import (
    ANALYSIS_IDLE_TIMEOUT_S,
    CLAUDE_IDLE_TIMEOUT_S,
    DEFAULT_CLAUDE_WALL_TIMEOUT_S,
    output_budget_text,
    runner_kwargs,
)


def test_lit_review_budget_keeps_bounded_search_language():
    text = output_budget_text("lit_review")

    assert "5000 words" in text
    assert "Do not discard relevant papers found within the bounded search" in text
    assert "Do not cap the number of relevant papers or claims" not in text
    assert runner_kwargs("lit_review") == {
        "timeout_s": None,
        "idle_timeout_s": CLAUDE_IDLE_TIMEOUT_S,
        "max_retries": 0,
    }


def test_data_finder_budget_caps_candidate_datasets():
    text = output_budget_text("data_finder_backtrack")

    assert "5000 words" in text
    assert "Candidate datasets maximum: 10" in text
    assert runner_kwargs("data_finder_backtrack") == {
        "timeout_s": DEFAULT_CLAUDE_WALL_TIMEOUT_S,
        "idle_timeout_s": CLAUDE_IDLE_TIMEOUT_S,
        "max_retries": 1,
    }
    assert runner_kwargs("data_finder") == {
        "timeout_s": None,
        "idle_timeout_s": CLAUDE_IDLE_TIMEOUT_S,
        "max_retries": 0,
    }


def test_review_and_revise_budgets_use_stage_specific_limits():
    assert "Findings maximum: 30" in output_budget_text("review_py_r1")
    assert "Findings maximum: 20" in output_budget_text("review_paper_r2")
    assert "5000 words" in output_budget_text("review_paper_r2")
    assert "Revision summary maximum: 1000 words" in output_budget_text("revise_paper_r1")


def test_non_analysis_claude_stage_policies_use_thirty_minute_idle_timeout():
    stages = [
        "lit_review",
        "data_finder",
        "data_finder_backtrack",
        "provider_docs_ipums",
        "draft",
        "review_r_r1",
        "review_py_r1",
        "analysis_review_summary",
        "quality_gate_r1",
        "review_paper_r1",
        "revise_paper_r1",
        "proofread_initial",
        "validate_bib",
    ]
    for stage in stages:
        assert runner_kwargs(stage)["idle_timeout_s"] == CLAUDE_IDLE_TIMEOUT_S


def test_analysis_stage_policy_uses_longer_activity_aware_idle_timeout():
    assert runner_kwargs("analysis_r1")["idle_timeout_s"] == ANALYSIS_IDLE_TIMEOUT_S
    assert runner_kwargs("analysis_py1")["idle_timeout_s"] == ANALYSIS_IDLE_TIMEOUT_S
    assert runner_kwargs("analysis_backtrack_r1")["idle_timeout_s"] == ANALYSIS_IDLE_TIMEOUT_S
    assert runner_kwargs("analysis_backtrack_py1")["idle_timeout_s"] == ANALYSIS_IDLE_TIMEOUT_S
