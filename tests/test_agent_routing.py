import pytest

from auto_research.agent_routing import (
    CODEX_54,
    CODEX_54_MINI,
    CODEX_55,
    AgentRoute,
    route_for,
    route_key_for_call,
    validate_route,
)
from auto_research.budget import OPUS_48, SONNET_46
from auto_research.runners.base import ProviderMode


@pytest.mark.parametrize(
    ("stage", "profile", "expected"),
    [
        ("plugin_health", None, "plugin_health"),
        ("ingest:batch_1", None, "structured_ingest"),
        (None, "structured_ingest", "structured_ingest"),
        ("gap_finder", None, "topic_seed"),
        ("research_design", None, "research_design"),
        ("lit_review", None, "lit_review"),
        ("data_finder", None, "data_finder"),
        ("data_finder_backtrack_r1", None, "data_finder_backtrack"),
        ("data_selection", None, "data_selection"),
        ("provider_docs_ipums", None, "provider_docs"),
        ("analysis_r1", None, "analysis"),
        ("analysis_py1", None, "analysis"),
        ("analysis_backtrack_r2", None, "analysis_backtrack"),
        ("analysis_backtrack_py2", None, "analysis_backtrack"),
        ("review_r_r1", None, "review_r"),
        ("review_py_r1", None, "review_py"),
        ("r_review_summary", None, "r_review_summary"),
        ("analysis_review_summary", None, "analysis_review_summary"),
        ("draft", None, "draft"),
        ("proofread_initial", None, "proofread"),
        ("revise_proofread", None, "revise_paper"),
        ("revise_paper_r1", None, "revise_paper"),
        ("quality_gate_r1", None, "quality_gate"),
        ("review_paper_r1", None, "review_paper"),
        ("review_triage", None, "review_triage"),
        ("validate_bib", None, "validate_bib"),
        ("final_polish_latex_repair_r1", None, "revise_paper"),
        (None, "plugin_analysis", "analysis"),
        (None, "plugin_writing", "draft"),
        (None, "structured_reasoning", "structured_reasoning"),
    ],
)
def test_route_key_for_observed_stage_names(stage, profile, expected):
    assert route_key_for_call(stage, profile) == expected


@pytest.mark.parametrize(
    ("stage", "expected_claude", "expected_codex"),
    [
        ("lit_review", (SONNET_46, "medium"), (CODEX_54, "medium")),
        ("data_finder", (SONNET_46, "medium"), (CODEX_54, "medium")),
        ("data_selection", (SONNET_46, "medium"), (CODEX_54, "medium")),
        ("analysis_r1", (SONNET_46, "max"), (CODEX_54, "xhigh")),
        ("analysis_py1", (SONNET_46, "max"), (CODEX_54, "xhigh")),
        ("review_py_r1", (SONNET_46, "high"), (CODEX_54, "high")),
        ("draft", (SONNET_46, "max"), (CODEX_54, "xhigh")),
        ("quality_gate_r1", (SONNET_46, "high"), (CODEX_54, "high")),
        ("review_paper_r1", (SONNET_46, "high"), (CODEX_54, "high")),
        ("review_triage", (SONNET_46, "high"), (CODEX_54, "high")),
    ],
)
def test_low_routes_match_requested_model_and_effort(stage, expected_claude, expected_codex):
    claude = route_for(ProviderMode.CLAUDE_CODE_CLI, "fast-and-dirty", stage)
    codex = route_for(ProviderMode.CODEX_CLI, "fast-and-dirty", stage)

    assert (claude.model, claude.reasoning_effort) == expected_claude
    assert (codex.model, codex.reasoning_effort) == expected_codex


@pytest.mark.parametrize(
    ("stage", "expected_effort"),
    [
        ("lit_review", "medium"),
        ("data_finder", "medium"),
        ("data_selection", "medium"),
        ("analysis_r1", "max"),
        ("review_py_r1", "high"),
        ("draft", "max"),
        ("quality_gate_r1", "high"),
        ("review_paper_r1", "high"),
        ("review_triage", "high"),
    ],
)
def test_medium_routes_use_opus_and_gpt55(stage, expected_effort):
    claude = route_for(ProviderMode.CLAUDE_CODE_CLI, "caffeinated-post-doc", stage)
    codex = route_for(ProviderMode.CODEX_CLI, "caffeinated-post-doc", stage)

    assert (claude.model, claude.reasoning_effort) == (OPUS_48, expected_effort)
    assert codex.model == CODEX_55
    assert codex.reasoning_effort == ("xhigh" if expected_effort == "max" else expected_effort)


@pytest.mark.parametrize(
    "stage",
    [
        "lit_review",
        "data_finder",
        "data_selection",
        "analysis_r1",
        "review_py_r1",
        "draft",
        "revise_paper_r1",
        "quality_gate_r1",
        "review_paper_r1",
        "review_triage",
    ],
)
def test_high_routes_use_max_opus_and_xhigh_gpt55(stage):
    claude = route_for(ProviderMode.CLAUDE_CODE_CLI, "tenure-track-professor", stage)
    codex = route_for(ProviderMode.CODEX_CLI, "tenure-track-professor", stage)

    assert (claude.model, claude.reasoning_effort) == (OPUS_48, "max")
    assert (codex.model, codex.reasoning_effort) == (CODEX_55, "xhigh")


def test_haiku_routes_have_no_effort():
    claude_health = route_for(ProviderMode.CLAUDE_CODE_CLI, "fast-and-dirty", "plugin_health")
    claude_summary = route_for(ProviderMode.CLAUDE_CODE_CLI, "fast-and-dirty", "r_review_summary")
    claude_analysis_summary = route_for(ProviderMode.CLAUDE_CODE_CLI, "fast-and-dirty", "analysis_review_summary")
    codex_health = route_for(ProviderMode.CODEX_CLI, "fast-and-dirty", "plugin_health")

    assert claude_health.model == "haiku"
    assert claude_health.reasoning_effort is None
    assert claude_summary.model == "haiku"
    assert claude_summary.reasoning_effort is None
    assert claude_analysis_summary.model == "haiku"
    assert claude_analysis_summary.reasoning_effort is None
    assert codex_health.model == CODEX_54_MINI
    assert codex_health.reasoning_effort == "minimal"


def test_invalid_route_combinations_fail_validation():
    with pytest.raises(ValueError):
        validate_route(ProviderMode.CLAUDE_CODE_CLI, AgentRoute("bad", "haiku", "low"))
    with pytest.raises(ValueError):
        validate_route(ProviderMode.CLAUDE_CODE_CLI, AgentRoute("bad", SONNET_46, "xhigh"))
    with pytest.raises(ValueError):
        validate_route(ProviderMode.CODEX_CLI, AgentRoute("bad", CODEX_54, None))


def test_model_overrides_keep_route_specific_effort():
    claude = route_for(
        ProviderMode.CLAUDE_CODE_CLI,
        "tenure-track-professor",
        "analysis_r1",
        overrides={"analysis_model": SONNET_46},
    )
    codex = route_for(
        ProviderMode.CODEX_CLI,
        "fast-and-dirty",
        "analysis_r1",
        overrides={"codex_model": "custom-codex"},
    )

    assert claude.model == SONNET_46
    assert claude.reasoning_effort == "max"
    assert codex.model == "custom-codex"
    assert codex.reasoning_effort == "xhigh"
