"""Cost accounting and live forecasting for AutoResearch runs."""

from __future__ import annotations

import json
import os
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from auto_research.budget import OPUS_47, SONNET_46

if TYPE_CHECKING:
    from auto_research.budget import BudgetConfig
    from auto_research.events import EventEmitter
    from auto_research.state import RunState

PRICE_SOURCE = "Anthropic pricing docs; overrideable"
SCHEMA_VERSION = 1


@dataclass(frozen=True)
class ModelRate:
    input_per_mtok: float
    output_per_mtok: float
    cache_write_5m_per_mtok: float
    cache_write_1h_per_mtok: float
    cache_hit_per_mtok: float
    web_search_per_1k: float = 10.0
    tokenizer_multiplier: float = 1.0


@dataclass(frozen=True)
class StageCostForecast:
    stage: str
    model: str
    actual_cost_usd: float
    projected_remaining_usd: float
    projected_total_usd: float
    confidence: str
    basis: str


@dataclass(frozen=True)
class CostForecast:
    actual_cost_usd: float
    projected_remaining_usd_low: float
    projected_remaining_usd_mid: float
    projected_remaining_usd_high: float
    projected_total_usd_low: float
    projected_total_usd_mid: float
    projected_total_usd_high: float
    current_stage: str | None
    model_mix: dict[str, float]
    stages: list[StageCostForecast] = field(default_factory=list)
    price_source: str = PRICE_SOURCE


DEFAULT_RATES: dict[str, ModelRate] = {
    SONNET_46: ModelRate(
        input_per_mtok=3.0,
        output_per_mtok=15.0,
        cache_write_5m_per_mtok=3.75,
        cache_write_1h_per_mtok=6.0,
        cache_hit_per_mtok=0.30,
    ),
    OPUS_47: ModelRate(
        input_per_mtok=5.0,
        output_per_mtok=25.0,
        cache_write_5m_per_mtok=6.25,
        cache_write_1h_per_mtok=10.0,
        cache_hit_per_mtok=0.50,
        tokenizer_multiplier=1.35,
    ),
}

_BASE_STAGE_ESTIMATES_SONNET: dict[str, float] = {
    "ingest": 0.12,
    "topic_seed": 0.08,
    "spec_seed": 0.0,
    "lit_review": 3.50,
    "research_design": 0.20,
    "data_finder": 2.40,
    "data_resolver": 0.35,
    "analysis_loop": 4.00,
    "draft": 2.00,
    "proofread_revise": 0.80,
    "manuscript_review_loop": 5.00,
    "final_polish": 0.80,
    "report": 0.0,
}

_STAGE_ORDER = [
    "ingest",
    "topic_seed",
    "spec_seed",
    "lit_review",
    "research_design",
    "data_finder",
    "data_resolver",
    "analysis_loop",
    "draft",
    "proofread_revise",
    "manuscript_review_loop",
    "final_polish",
    "report",
]


def load_rates() -> dict[str, ModelRate]:
    rates = dict(DEFAULT_RATES)
    path = os.environ.get("AUTO_RESEARCH_PRICING_PATH")
    candidates: list[Path] = []
    if path:
        candidates.append(Path(path).expanduser())
    candidates.append(Path("~/.auto-research/pricing.json").expanduser())
    for candidate in candidates:
        if not candidate.exists():
            continue
        try:
            raw = json.loads(candidate.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(raw, dict):
            continue
        for model, values in raw.items():
            if not isinstance(values, dict):
                continue
            try:
                rates[str(model)] = ModelRate(
                    input_per_mtok=float(values["input_per_mtok"]),
                    output_per_mtok=float(values["output_per_mtok"]),
                    cache_write_5m_per_mtok=float(values["cache_write_5m_per_mtok"]),
                    cache_write_1h_per_mtok=float(values["cache_write_1h_per_mtok"]),
                    cache_hit_per_mtok=float(values["cache_hit_per_mtok"]),
                    web_search_per_1k=float(values.get("web_search_per_1k", 10.0)),
                    tokenizer_multiplier=float(values.get("tokenizer_multiplier", 1.0)),
                )
            except (KeyError, TypeError, ValueError):
                continue
    return rates


def calculate_usage_cost(
    model: str,
    *,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    cache_creation_tokens: int = 0,
    web_search_requests: int = 0,
    rates: dict[str, ModelRate] | None = None,
) -> float:
    rate = _rate_for_model(model, rates or load_rates())
    uncached_input = max(0, int(input_tokens) - int(cache_read_tokens) - int(cache_creation_tokens))
    return (
        uncached_input * rate.input_per_mtok / 1_000_000
        + int(output_tokens) * rate.output_per_mtok / 1_000_000
        + int(cache_read_tokens) * rate.cache_hit_per_mtok / 1_000_000
        + int(cache_creation_tokens) * rate.cache_write_5m_per_mtok / 1_000_000
        + int(web_search_requests) * rate.web_search_per_1k / 1_000
    )


def build_forecast(
    workspace: Path,
    state: RunState,
    budget: BudgetConfig,
    *,
    current_stage: str | None = None,
) -> CostForecast:
    events = _read_events(Path(workspace) / "events.jsonl", getattr(state, "run_id", None))
    actual = _actual_cost(events)
    stage_actual = _actual_by_stage(events)
    model_mix = _model_mix(events, budget)
    remaining = _remaining_stage_forecasts(state, budget, stage_actual)
    remaining_mid = sum(s.projected_remaining_usd for s in remaining)
    remaining_low = remaining_mid * 0.65
    remaining_high = remaining_mid * _high_multiplier(remaining)
    active_stage = current_stage or getattr(state, "current_stage", None)
    return CostForecast(
        actual_cost_usd=round(actual, 4),
        projected_remaining_usd_low=round(remaining_low, 4),
        projected_remaining_usd_mid=round(remaining_mid, 4),
        projected_remaining_usd_high=round(remaining_high, 4),
        projected_total_usd_low=round(actual + remaining_low, 4),
        projected_total_usd_mid=round(actual + remaining_mid, 4),
        projected_total_usd_high=round(actual + remaining_high, 4),
        current_stage=active_stage,
        model_mix=model_mix,
        stages=remaining,
    )


def write_cost_forecast(
    workspace: Path,
    state: RunState,
    budget: BudgetConfig,
    *,
    emit: EventEmitter | None = None,
    current_stage: str | None = None,
) -> CostForecast:
    workspace = Path(workspace)
    forecast = build_forecast(workspace, state, budget, current_stage=current_stage)
    payload = forecast_to_dict(forecast)
    payload["schema_version"] = SCHEMA_VERSION
    target = workspace / "control" / "cost_forecast.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    previous_payload: dict[str, Any] | None = None
    if target.exists():
        try:
            previous_payload = json.loads(target.read_text())
        except Exception:
            previous_payload = None
    target.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    if emit is not None and _forecast_event_changed(previous_payload, payload):
        emit.emit(
            "cost_forecast",
            actual_cost_usd=forecast.actual_cost_usd,
            projected_total_usd_mid=forecast.projected_total_usd_mid,
            projected_remaining_usd_mid=forecast.projected_remaining_usd_mid,
        )
    return forecast


def forecast_to_dict(forecast: CostForecast) -> dict[str, Any]:
    data = asdict(forecast)
    data["stages"] = [asdict(stage) for stage in forecast.stages]
    return data


def _forecast_event_changed(previous: dict[str, Any] | None, current: dict[str, Any]) -> bool:
    if previous is None:
        return True
    keys = (
        "actual_cost_usd",
        "projected_total_usd_mid",
        "projected_remaining_usd_mid",
        "current_stage",
    )
    for key in keys:
        if previous.get(key) != current.get(key):
            return True
    return False


def _rate_for_model(model: str, rates: dict[str, ModelRate]) -> ModelRate:
    if model in rates:
        return rates[model]
    lowered = model.lower()
    if "opus" in lowered:
        return rates[OPUS_47]
    if "sonnet" in lowered:
        return rates[SONNET_46]
    return rates[SONNET_46]


def _read_events(path: Path, run_id: str | None) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    for line in path.read_text(errors="replace").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if run_id and event.get("run_id") != run_id:
            continue
        out.append(event)
    return out


def _actual_cost(events: list[dict[str, Any]]) -> float:
    return sum(
        float(ev.get("cost_usd", 0.0) or 0.0)
        for ev in events
        if ev.get("type") in {"claude_done", "claude_call_finished"}
    )


def _actual_by_stage(events: list[dict[str, Any]]) -> dict[str, float]:
    actual: dict[str, float] = defaultdict(float)
    for ev in events:
        if ev.get("type") not in {"claude_done", "claude_call_finished"}:
            continue
        stage = str(ev.get("stage") or "")
        if stage:
            actual[stage] += float(ev.get("cost_usd", 0.0) or 0.0)
    return dict(actual)


def _model_mix(events: list[dict[str, Any]], budget: BudgetConfig) -> dict[str, float]:
    cost_by_model: dict[str, float] = defaultdict(float)
    for ev in events:
        if ev.get("type") not in {"claude_done", "claude_call_finished"}:
            continue
        usage = ev.get("model_usage")
        if isinstance(usage, dict) and usage:
            for model, values in usage.items():
                if isinstance(values, dict):
                    cost_by_model[str(model)] += float(values.get("costUSD", 0.0) or 0.0)
        elif ev.get("model"):
            cost_by_model[str(ev["model"])] += float(ev.get("cost_usd", 0.0) or 0.0)
    if not cost_by_model:
        cost_by_model[budget.plugin_model] = 1.0
    total = sum(cost_by_model.values()) or 1.0
    return {model: round(cost / total, 4) for model, cost in sorted(cost_by_model.items())}


def _remaining_stage_forecasts(
    state: RunState,
    budget: BudgetConfig,
    actual_by_stage: dict[str, float],
) -> list[StageCostForecast]:
    completed = set(getattr(state, "stages_completed", []) or [])
    remaining: list[StageCostForecast] = []
    for stage in _STAGE_ORDER:
        if stage in completed:
            continue
        if _skip_stage(stage, state):
            continue
        model = _model_for_stage(stage, budget)
        estimate = _stage_estimate(stage, model, budget)
        actual = sum(cost for name, cost in actual_by_stage.items() if name == stage or name.startswith(stage))
        remaining.append(
            StageCostForecast(
                stage=stage,
                model=model,
                actual_cost_usd=round(actual, 4),
                projected_remaining_usd=round(max(0.0, estimate - actual), 4),
                projected_total_usd=round(max(estimate, actual), 4),
                confidence="medium" if stage in {"lit_review", "data_finder", "draft"} else "low",
                basis="seeded per-stage estimate adjusted for budget model routing",
            )
        )
    return remaining


def _skip_stage(stage: str, state: RunState) -> bool:
    if stage in {"data_finder", "data_resolver", "analysis_loop"}:
        return bool(getattr(state, "used_theoretical_fallback", False)) or (
            getattr(state, "research_track", None) == "theoretical"
        )
    return False


def _model_for_stage(stage: str, budget: BudgetConfig) -> str:
    if stage == "ingest":
        return budget.ingest_model
    if stage == "lit_review":
        return budget.librarian_model
    if stage == "analysis_loop":
        return budget.analysis_model
    if stage == "draft":
        return budget.writing_model
    if stage in {"topic_seed", "research_design"}:
        return budget.reasoning_model
    return budget.plugin_model


def _stage_estimate(stage: str, model: str, budget: BudgetConfig) -> float:
    base = _BASE_STAGE_ESTIMATES_SONNET.get(stage, 0.0)
    if stage == "manuscript_review_loop":
        base *= max(1, int(getattr(budget, "qa_rounds", 1) or 1))
    rate = _rate_for_model(model, load_rates())
    sonnet = _rate_for_model(SONNET_46, load_rates())
    multiplier = (rate.input_per_mtok + rate.output_per_mtok) / (
        sonnet.input_per_mtok + sonnet.output_per_mtok
    )
    return round(base * multiplier, 4)


def _high_multiplier(stages: list[StageCostForecast]) -> float:
    if any(stage.model == OPUS_47 for stage in stages):
        return 1.75
    return 1.50
