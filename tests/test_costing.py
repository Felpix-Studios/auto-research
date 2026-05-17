import json
from pathlib import Path

import pytest

from auto_research.budget import OPUS_47, SONNET_46
from auto_research.budget import get as get_budget
from auto_research.costing import (
    build_forecast,
    calculate_usage_cost,
    load_rates,
    write_cost_forecast,
)
from auto_research.events import EventEmitter
from auto_research.state import RunState


def _write_event(path: Path, payload: dict) -> None:
    with path.open("a") as f:
        f.write(json.dumps(payload) + "\n")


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
    assert unknown == pytest.approx(sonnet)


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
    assert stages["data_finder"].model == SONNET_46
    assert stages["analysis_loop"].model == OPUS_47
    assert stages["draft"].model == OPUS_47
    assert stages["manuscript_review_loop"].model == SONNET_46
    assert forecast.model_mix[SONNET_46] == pytest.approx(1.0)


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


def test_write_cost_forecast_writes_sidecar_and_compact_event(tmp_path: Path):
    stream_path = tmp_path / "events.jsonl"
    emit = EventEmitter(stream_path, run_id="run-1")
    state = RunState(workspace_path=str(tmp_path), budget_mode="fast-and-dirty", run_id="run-1")

    forecast = write_cost_forecast(tmp_path, state, get_budget("fast-and-dirty"), emit=emit)

    payload = json.loads((tmp_path / "control" / "cost_forecast.json").read_text())
    assert payload["schema_version"] == 1
    assert payload["actual_cost_usd"] == forecast.actual_cost_usd
    events = [json.loads(line) for line in stream_path.read_text().splitlines()]
    assert events[-1]["type"] == "cost_forecast"
