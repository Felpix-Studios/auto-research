import json
import os
from pathlib import Path

import pytest

from auto_research.agent_routing import CODEX_54
from auto_research.budget import OPUS_48, SONNET_46
from auto_research.budget import get as get_budget
from auto_research.costing import (
    ActiveCallEstimate,
    ModelRoles,
    append_cost_history,
    budget_estimates,
    build_forecast,
    calculate_usage_cost,
    canonical_stage_for_cost,
    effective_model_roles,
    load_pricing_catalog,
    load_rates,
    write_cost_forecast,
)
from auto_research.events import EventEmitter
from auto_research.state import RunState


def _write_event(path: Path, payload: dict) -> None:
    with path.open("a") as f:
        f.write(json.dumps(payload) + "\n")


@pytest.fixture(autouse=True)
def isolate_cost_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTO_RESEARCH_COST_HISTORY_PATH", str(tmp_path / "cost-history.jsonl"))


def test_pricing_lookup_supports_aliases_and_unknown_model():
    rates = load_rates()

    sonnet = calculate_usage_cost(
        "claude-sonnet-4-6",
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        rates=rates,
    )
    opus_alias = calculate_usage_cost(
        "some-opus-alias",
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        rates=rates,
    )
    unknown = calculate_usage_cost(
        "unknown-model",
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        rates=rates,
    )

    assert sonnet == pytest.approx(18.0)
    assert opus_alias == pytest.approx(30.0)
    assert unknown == pytest.approx(0.0)


def test_pricing_catalog_supports_v2_override_and_staleness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    pricing = tmp_path / "pricing.json"
    pricing.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "source": "test source",
                "source_url": "https://example.test/pricing",
                "source_checked_at": "2026-01-01",
                "models": {
                    "custom-model": {
                        "input_per_mtok": 1,
                        "output_per_mtok": 2,
                        "cache_write_5m_per_mtok": 1.25,
                        "cache_write_1h_per_mtok": 2,
                        "cache_hit_per_mtok": 0.1,
                    }
                },
            }
        )
    )
    monkeypatch.setenv("AUTO_RESEARCH_PRICING_PATH", str(pricing))

    catalog = load_pricing_catalog()

    assert catalog.source == "test source"
    assert catalog.source_url == "https://example.test/pricing"
    assert "custom-model" in catalog.rates
    assert catalog.stale is True


def test_usage_cost_includes_tokens_cache_and_web_search():
    cost = calculate_usage_cost(
        SONNET_46,
        input_tokens=1_200_000,
        output_tokens=2_000_000,
        cache_read_tokens=100_000,
        cache_creation_tokens=100_000,
        web_search_requests=3,
    )

    assert cost == pytest.approx(1_000_000 * 3 / 1_000_000 + 2_000_000 * 15 / 1_000_000 + 0.03 + 0.375 + 0.03)


def test_openai_usage_cost_uses_current_api_rates_and_long_context():
    short = calculate_usage_cost(
        CODEX_54,
        input_tokens=100_000,
        output_tokens=10_000,
        cache_read_tokens=20_000,
        web_search_requests=2,
    )
    long = calculate_usage_cost(
        CODEX_54,
        input_tokens=300_000,
        output_tokens=10_000,
        cache_read_tokens=20_000,
    )

    assert short == pytest.approx(80_000 * 2.5 / 1_000_000 + 20_000 * 0.25 / 1_000_000 + 10_000 * 15 / 1_000_000 + 0.02)
    assert long == pytest.approx(280_000 * 5.0 / 1_000_000 + 20_000 * 0.50 / 1_000_000 + 10_000 * 22.5 / 1_000_000)


def test_canonical_stage_rollup_names():
    assert canonical_stage_for_cost("ingest:batch_1") == "ingest"
    assert canonical_stage_for_cost("gap_finder") == "topic_seed"
    assert canonical_stage_for_cost("data_selection") == "data_finder"
    assert canonical_stage_for_cost("provider_docs_ipums") == "data_resolver"
    assert canonical_stage_for_cost("analysis_r1") == "analysis_loop"
    assert canonical_stage_for_cost("analysis_py1") == "analysis_loop"
    assert canonical_stage_for_cost("analysis_backtrack_r2") == "analysis_loop"
    assert canonical_stage_for_cost("analysis_backtrack_py2") == "analysis_loop"
    assert canonical_stage_for_cost("review_r_r1") == "analysis_loop"
    assert canonical_stage_for_cost("review_py_r1") == "analysis_loop"
    assert canonical_stage_for_cost("r_review_summary") == "analysis_loop"
    assert canonical_stage_for_cost("analysis_review_summary") == "analysis_loop"
    assert canonical_stage_for_cost("proofread_initial") == "proofread_revise"
    assert canonical_stage_for_cost("revise_proofread") == "proofread_revise"
    assert canonical_stage_for_cost("quality_gate_r1") == "manuscript_review_loop"
    assert canonical_stage_for_cost("review_paper_r1") == "manuscript_review_loop"
    assert canonical_stage_for_cost("revise_paper_r1") == "manuscript_review_loop"
    assert canonical_stage_for_cost("proofread_final") == "final_polish"
    assert canonical_stage_for_cost("validate_bib") == "final_polish"


def test_forecast_combines_actuals_remaining_stages_and_mode_routing(tmp_path: Path):
    events = tmp_path / "events.jsonl"
    _write_event(
        events,
        {
            "type": "claude_call_finished",
            "stage": "lit_review",
            "cost_usd": 4.0,
            "model": SONNET_46,
            "run_id": "run-1",
        },
    )
    state = RunState(
        workspace_path=str(tmp_path),
        budget_mode="caffeinated-post-doc",
        run_id="run-1",
        stages_completed=["ingest", "topic_seed", "spec_seed", "lit_review"],
        research_track="empirical",
        used_theoretical_fallback=False,
    )

    forecast = build_forecast(tmp_path, state, get_budget("caffeinated-post-doc"))

    assert forecast.actual_cost_usd == pytest.approx(4.0)
    assert forecast.projected_remaining_usd_mid > 0
    stages = {stage.stage: stage for stage in forecast.stages}
    assert stages["data_finder"].model == OPUS_48
    assert stages["analysis_loop"].model == OPUS_48
    assert stages["draft"].model == OPUS_48
    assert stages["manuscript_review_loop"].model == OPUS_48
    assert forecast.model_mix[SONNET_46] == pytest.approx(1.0)


def test_forecast_rolls_substage_actuals_into_parent_remaining(tmp_path: Path):
    events = tmp_path / "events.jsonl"
    _write_event(
        events,
        {
            "type": "claude_call_finished",
            "stage": "analysis_r1",
            "cost_usd": 2.5,
            "model": OPUS_48,
            "run_id": "run-1",
        },
    )
    state = RunState(
        workspace_path=str(tmp_path),
        budget_mode="caffeinated-post-doc",
        run_id="run-1",
        stages_completed=[
            "ingest",
            "topic_seed",
            "spec_seed",
            "lit_review",
            "research_design",
            "data_finder",
            "data_resolver",
        ],
        research_track="empirical",
    )

    forecast = build_forecast(tmp_path, state, get_budget("caffeinated-post-doc"))
    analysis_stage = {stage.stage: stage for stage in forecast.stages}["analysis_loop"]

    assert forecast.actual_cost_usd == pytest.approx(2.5)
    assert analysis_stage.actual_cost_usd == pytest.approx(2.5)
    assert analysis_stage.projected_remaining_usd_mid < analysis_stage.projected_total_usd


def test_effective_model_roles_drive_forecast_models(tmp_path: Path):
    budget = get_budget("caffeinated-post-doc")
    roles = effective_model_roles(
        budget,
        {
            "plugin_model": SONNET_46,
            "analysis_model": SONNET_46,
            "writing_model": SONNET_46,
        },
    )
    state = RunState(workspace_path=str(tmp_path), budget_mode=budget.key)

    forecast = build_forecast(tmp_path, state, budget, model_roles=roles)
    stages = {stage.stage: stage for stage in forecast.stages}

    assert stages["analysis_loop"].model == SONNET_46
    assert stages["draft"].model == SONNET_46


def test_codex_forecast_uses_route_models_and_nonzero_rates(tmp_path: Path):
    state = RunState(
        workspace_path=str(tmp_path),
        budget_mode="fast-and-dirty",
        provider_mode="codex_cli",
        research_track="empirical",
    )

    forecast = build_forecast(tmp_path, state, get_budget("fast-and-dirty"))
    stages = {stage.stage: stage for stage in forecast.stages}

    assert stages["data_finder"].model == CODEX_54
    assert stages["analysis_loop"].model == CODEX_54
    assert stages["analysis_loop"].projected_remaining_usd_mid > 0
    assert forecast.projected_total_usd_mid > 0


def test_forecast_calculates_actual_from_codex_usage_event(tmp_path: Path):
    events = tmp_path / "events.jsonl"
    _write_event(
        events,
        {
            "type": "claude_call_finished",
            "stage": "analysis_backtrack_r1",
            "provider": "codex_cli",
            "model": CODEX_54,
            "cost_usd": 0.0,
            "tokens_in": 0,
            "tokens_out": 0,
            "model_usage": {
                "input_tokens": 300_000,
                "cached_input_tokens": 100_000,
                "output_tokens": 10_000,
                "reasoning_output_tokens": 4_000,
            },
            "run_id": "run-1",
        },
    )
    state = RunState(
        workspace_path=str(tmp_path),
        budget_mode="fast-and-dirty",
        provider_mode="codex_cli",
        run_id="run-1",
        research_track="empirical",
    )

    forecast = build_forecast(tmp_path, state, get_budget("fast-and-dirty"))

    assert forecast.actual_cost_usd > 0
    assert forecast.cost_kind == "api_rate_estimate"
    assert forecast.api_rate_estimate_usd == pytest.approx(forecast.actual_cost_usd)


def test_active_call_estimate_is_separate_from_actual(tmp_path: Path):
    state = RunState(
        workspace_path=str(tmp_path),
        budget_mode="fast-and-dirty",
        run_id="run-1",
        current_stage="lit_review",
    )

    forecast = build_forecast(
        tmp_path,
        state,
        get_budget("fast-and-dirty"),
        active_call=ActiveCallEstimate(
            stage="lit_review",
            model=SONNET_46,
            prompt_chars=20_000,
            elapsed_s=60,
            tool_calls=3,
            text_chars=2_000,
        ),
    )

    assert forecast.actual_cost_usd == 0
    assert forecast.estimated_inflight_usd_mid > 0
    assert forecast.display_spend_usd_mid == pytest.approx(forecast.estimated_inflight_usd_mid)
    assert forecast.active_call_stage == "lit_review"
    assert forecast.confidence == "low"


def test_theoretical_forecast_skips_data_and_analysis(tmp_path: Path):
    state = RunState(
        workspace_path=str(tmp_path),
        budget_mode="fast-and-dirty",
        research_track="theoretical",
        used_theoretical_fallback=True,
    )

    forecast = build_forecast(tmp_path, state, get_budget("fast-and-dirty"))
    remaining_stages = {stage.stage for stage in forecast.stages}

    assert "data_finder" not in remaining_stages
    assert "analysis_loop" not in remaining_stages


def test_write_cost_forecast_writes_sidecar_without_event(tmp_path: Path):
    stream_path = tmp_path / "events.jsonl"
    emit = EventEmitter(stream_path, run_id="run-1")
    state = RunState(workspace_path=str(tmp_path), budget_mode="fast-and-dirty", run_id="run-1")

    forecast = write_cost_forecast(tmp_path, state, get_budget("fast-and-dirty"), emit=emit)

    payload = json.loads((tmp_path / "control" / "cost_forecast.json").read_text())
    assert payload["schema_version"] == 2
    assert payload["actual_cost_usd"] == forecast.actual_cost_usd
    assert "display_spend_usd_mid" in payload
    assert not stream_path.exists() or stream_path.read_text() == ""


def test_budget_estimates_expose_range():
    estimate = budget_estimates("fast-and-dirty")

    assert estimate["schema_version"] == 2
    assert estimate["cost_low"] > 0
    assert estimate["cost_high"] > estimate["cost_low"]
    assert estimate["cost_label"].startswith("~$")


def test_local_history_calibrates_forecast(tmp_path: Path):
    history = Path(os.environ["AUTO_RESEARCH_COST_HISTORY_PATH"])
    for idx, cost in enumerate([10.0, 12.0, 14.0], start=1):
        _write_event(
            history,
            {
                "run_id": f"old-{idx}",
                "budget_mode": "fast-and-dirty",
                "research_track": "empirical",
                "stage": "lit_review",
                "model": SONNET_46,
                "cost_usd": cost,
            },
        )
    state = RunState(workspace_path=str(tmp_path), budget_mode="fast-and-dirty", research_track="empirical")
    forecast = build_forecast(tmp_path, state, get_budget("fast-and-dirty"))
    lit_review = {stage.stage: stage for stage in forecast.stages}["lit_review"]

    assert lit_review.projected_total_usd == pytest.approx(12.0)
    assert lit_review.sample_count == 3
    assert "local run history" in lit_review.basis


def test_append_cost_history_writes_canonical_stage_once(tmp_path: Path):
    events = tmp_path / "events.jsonl"
    _write_event(
        events,
        {
            "type": "claude_call_finished",
            "stage": "review_paper_r1",
            "cost_usd": 1.25,
            "model": SONNET_46,
            "run_id": "run-1",
        },
    )
    state = RunState(
        workspace_path=str(tmp_path),
        budget_mode="fast-and-dirty",
        run_id="run-1",
        research_track="empirical",
    )

    append_cost_history(
        tmp_path,
        state,
        get_budget("fast-and-dirty"),
        model_roles=ModelRoles(
            ingest_model=SONNET_46,
            reasoning_model=SONNET_46,
            plugin_model=SONNET_46,
            librarian_model=SONNET_46,
            analysis_model=SONNET_46,
            writing_model=SONNET_46,
        ),
    )
    append_cost_history(tmp_path, state, get_budget("fast-and-dirty"))

    history_path = Path(os.environ["AUTO_RESEARCH_COST_HISTORY_PATH"])
    rows = [json.loads(line) for line in history_path.read_text().splitlines()]
    assert len(rows) == 1
    assert rows[0]["stage"] == "manuscript_review_loop"
