"""Cost accounting and live forecasting for AutoResearch runs."""

from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from auto_research.agent_routing import CODEX_54, CODEX_54_MINI, CODEX_55, route_for
from auto_research.budget import BUDGETS, OPUS_48, SONNET_46
from auto_research.budget import get as get_budget
from auto_research.runners.base import ProviderMode, normalize_provider_mode
from auto_research.usage_accounting import (
    PRICE_CHECKED_AT,
    PRICE_SOURCE,
    PRICE_SOURCE_URL,
    canonical_model_usage_from_event,
    estimate_event_api_rate_cost,
    estimate_event_api_rate_total,
    rollup_billing_mode,
    rollup_cost_kind,
)

if TYPE_CHECKING:
    from auto_research.budget import BudgetConfig
    from auto_research.events import EventEmitter
    from auto_research.state import RunState

HAIKU_45 = "claude-haiku-4-5"
PRICING_STALE_AFTER_DAYS = 90
SCHEMA_VERSION = 2


@dataclass(frozen=True)
class ModelRate:
    input_per_mtok: float
    output_per_mtok: float
    cache_write_5m_per_mtok: float
    cache_write_1h_per_mtok: float
    cache_hit_per_mtok: float
    web_search_per_1k: float = 10.0
    tokenizer_multiplier: float = 1.0
    long_context_threshold_tokens: int | None = None
    long_input_per_mtok: float | None = None
    long_output_per_mtok: float | None = None
    long_cache_hit_per_mtok: float | None = None
    long_cache_write_5m_per_mtok: float | None = None


@dataclass(frozen=True)
class PricingCatalog:
    rates: dict[str, ModelRate]
    source: str = PRICE_SOURCE
    source_url: str = PRICE_SOURCE_URL
    source_checked_at: str = PRICE_CHECKED_AT
    stale: bool = False


@dataclass(frozen=True)
class ModelRoles:
    ingest_model: str
    reasoning_model: str
    plugin_model: str
    librarian_model: str
    analysis_model: str
    writing_model: str


@dataclass(frozen=True)
class ActiveCallEstimate:
    stage: str
    model: str | None = None
    prompt_chars: int = 0
    elapsed_s: float = 0.0
    tool_calls: int = 0
    text_chars: int = 0
    subagents: int = 0
    attempt: int | None = None


@dataclass(frozen=True)
class StageCostForecast:
    stage: str
    canonical_stage: str
    model: str
    actual_cost_usd: float
    estimated_inflight_usd_mid: float
    projected_remaining_usd: float
    projected_remaining_usd_mid: float
    projected_total_usd: float
    confidence: str
    basis: str
    sample_count: int = 0


@dataclass(frozen=True)
class CostForecast:
    actual_cost_usd: float
    estimated_inflight_usd_low: float
    estimated_inflight_usd_mid: float
    estimated_inflight_usd_high: float
    display_spend_usd_mid: float
    projected_remaining_usd_low: float
    projected_remaining_usd_mid: float
    projected_remaining_usd_high: float
    projected_total_usd_low: float
    projected_total_usd_mid: float
    projected_total_usd_high: float
    current_stage: str | None
    active_call_stage: str | None
    confidence: str
    basis: str
    model_mix: dict[str, float]
    stages: list[StageCostForecast] = field(default_factory=list)
    price_source: str = PRICE_SOURCE
    price_source_url: str = PRICE_SOURCE_URL
    price_checked_at: str = PRICE_CHECKED_AT
    pricing_stale: bool = False
    cost_kind: str = "unavailable"
    billing_mode: str = "unknown"
    api_rate_estimate_usd: float = 0.0
    provider_reported_cost_usd: float = 0.0


_SONNET_RATE = ModelRate(
    input_per_mtok=3.0,
    output_per_mtok=15.0,
    cache_write_5m_per_mtok=3.75,
    cache_write_1h_per_mtok=6.0,
    cache_hit_per_mtok=0.30,
)
_OPUS_RATE = ModelRate(
    input_per_mtok=5.0,
    output_per_mtok=25.0,
    cache_write_5m_per_mtok=6.25,
    cache_write_1h_per_mtok=10.0,
    cache_hit_per_mtok=0.50,
    tokenizer_multiplier=1.35,
)
_HAIKU_RATE = ModelRate(
    input_per_mtok=1.0,
    output_per_mtok=5.0,
    cache_write_5m_per_mtok=1.25,
    cache_write_1h_per_mtok=2.0,
    cache_hit_per_mtok=0.10,
)
_GPT_55_RATE = ModelRate(
    input_per_mtok=5.0,
    output_per_mtok=30.0,
    cache_write_5m_per_mtok=5.0,
    cache_write_1h_per_mtok=5.0,
    cache_hit_per_mtok=0.50,
    long_context_threshold_tokens=272_000,
    long_input_per_mtok=10.0,
    long_output_per_mtok=45.0,
    long_cache_hit_per_mtok=1.0,
    long_cache_write_5m_per_mtok=10.0,
)
_GPT_54_RATE = ModelRate(
    input_per_mtok=2.5,
    output_per_mtok=15.0,
    cache_write_5m_per_mtok=2.5,
    cache_write_1h_per_mtok=2.5,
    cache_hit_per_mtok=0.25,
    long_context_threshold_tokens=272_000,
    long_input_per_mtok=5.0,
    long_output_per_mtok=22.5,
    long_cache_hit_per_mtok=0.50,
    long_cache_write_5m_per_mtok=5.0,
)
_GPT_54_MINI_RATE = ModelRate(
    input_per_mtok=0.75,
    output_per_mtok=4.5,
    cache_write_5m_per_mtok=0.75,
    cache_write_1h_per_mtok=0.75,
    cache_hit_per_mtok=0.075,
)

DEFAULT_RATES: dict[str, ModelRate] = {
    SONNET_46: _SONNET_RATE,
    "claude-sonnet-4.6": _SONNET_RATE,
    "claude-sonnet-4-5": _SONNET_RATE,
    "claude-sonnet-4.5": _SONNET_RATE,
    "claude-sonnet-4": _SONNET_RATE,
    "sonnet": _SONNET_RATE,
    OPUS_48: _OPUS_RATE,
    "claude-opus-4.8": _OPUS_RATE,
    "claude-opus-4-7": _OPUS_RATE,
    "claude-opus-4.7": _OPUS_RATE,
    "claude-opus-4-6": _OPUS_RATE,
    "claude-opus-4.6": _OPUS_RATE,
    "claude-opus-4-5": _OPUS_RATE,
    "claude-opus-4.5": _OPUS_RATE,
    "opus": _OPUS_RATE,
    HAIKU_45: _HAIKU_RATE,
    "claude-haiku-4.5": _HAIKU_RATE,
    "haiku": _HAIKU_RATE,
    CODEX_55: _GPT_55_RATE,
    CODEX_54: _GPT_54_RATE,
    CODEX_54_MINI: _GPT_54_MINI_RATE,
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


def load_pricing_catalog() -> PricingCatalog:
    catalog = PricingCatalog(
        rates=dict(DEFAULT_RATES),
        stale=_pricing_stale(PRICE_CHECKED_AT),
    )
    for candidate in _pricing_override_candidates():
        if not candidate.exists():
            continue
        parsed = _read_pricing_override(candidate)
        if parsed is not None:
            catalog = parsed
            break
    return catalog


def load_rates() -> dict[str, ModelRate]:
    return load_pricing_catalog().rates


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
    if rate is None:
        return 0.0
    uncached_input = max(0, int(input_tokens) - int(cache_read_tokens) - int(cache_creation_tokens))
    input_rate = rate.input_per_mtok
    output_rate = rate.output_per_mtok
    cache_hit_rate = rate.cache_hit_per_mtok
    cache_write_rate = rate.cache_write_5m_per_mtok
    if rate.long_context_threshold_tokens and int(input_tokens) > rate.long_context_threshold_tokens:
        input_rate = rate.long_input_per_mtok or input_rate
        output_rate = rate.long_output_per_mtok or output_rate
        cache_hit_rate = rate.long_cache_hit_per_mtok or cache_hit_rate
        cache_write_rate = rate.long_cache_write_5m_per_mtok or cache_write_rate
    return (
        uncached_input * input_rate / 1_000_000
        + int(output_tokens) * output_rate / 1_000_000
        + int(cache_read_tokens) * cache_hit_rate / 1_000_000
        + int(cache_creation_tokens) * cache_write_rate / 1_000_000
        + int(web_search_requests) * rate.web_search_per_1k / 1_000
    )


def canonical_stage_for_cost(stage: str | None) -> str:
    name = str(stage or "")
    if not name:
        return ""
    if name.startswith("ingest:"):
        return "ingest"
    if name == "gap_finder":
        return "topic_seed"
    if name == "spec_writer":
        return "spec_seed"
    if name == "data_selection" or name == "data_acquirer":
        return "data_finder"
    if name == "data_access" or name.startswith("provider_docs_"):
        return "data_resolver"
    if (
        re.match(r"^analysis(_backtrack)?_(?:r|py)\d+$", name)
        or re.match(r"^review_r_r\d+$", name)
        or re.match(r"^review_py_r\d+$", name)
        or name == "r_review_summary"
        or name == "analysis_review_summary"
        or name == "analysis"
    ):
        return "analysis_loop"
    if name in {"proofread_initial", "revise_proofread"}:
        return "proofread_revise"
    if (
        re.match(r"^quality_gate_r\d+$", name)
        or re.match(r"^review_paper_r\d+$", name)
        or re.match(r"^revise_paper_r\d+$", name)
        or name in {"review_triage", "qa_loop", "data_finder_backtrack"}
    ):
        return "manuscript_review_loop"
    if name in {"proofread_final", "validate_bib", "polish"}:
        return "final_polish"
    return name


def effective_model_roles(
    budget: BudgetConfig,
    runner_or_overrides: object | dict[str, str | None] | None = None,
) -> ModelRoles:
    plugin_override = False

    def value(name: str, default: str) -> str:
        raw: str | None = None
        if isinstance(runner_or_overrides, dict):
            raw = runner_or_overrides.get(name)
        elif runner_or_overrides is not None:
            raw = getattr(runner_or_overrides, name, None)
        raw = (raw or "").strip()
        return raw or default

    if isinstance(runner_or_overrides, dict):
        plugin_override = bool((runner_or_overrides.get("plugin_model") or "").strip())
    plugin_model = value("plugin_model", budget.plugin_model)
    analysis_default = plugin_model if plugin_override else budget.analysis_model
    writing_default = plugin_model if plugin_override else budget.writing_model
    return ModelRoles(
        ingest_model=value("ingest_model", budget.ingest_model),
        reasoning_model=value("reasoning_model", budget.reasoning_model),
        plugin_model=plugin_model,
        librarian_model=value("librarian_model", budget.librarian_model),
        analysis_model=value("analysis_model", analysis_default),
        writing_model=value("writing_model", writing_default),
    )


def build_forecast(
    workspace: Path,
    state: RunState,
    budget: BudgetConfig,
    *,
    current_stage: str | None = None,
    model_roles: ModelRoles | None = None,
    active_call: ActiveCallEstimate | None = None,
) -> CostForecast:
    workspace = Path(workspace)
    catalog = load_pricing_catalog()
    events = _read_events(workspace / "events.jsonl", getattr(state, "run_id", None))
    roles = model_roles or effective_model_roles(budget)
    provider = normalize_provider_mode(getattr(state, "provider_mode", None))
    route_models = model_roles is None and provider in {
        ProviderMode.CLAUDE_CODE_CLI,
        ProviderMode.CODEX_CLI,
    }
    model_overrides = getattr(state, "provider_model_overrides", {}) or {}
    actual = _actual_cost(events)
    api_rate_estimate = _api_rate_estimate_cost(events)
    provider_reported = _provider_reported_cost(events)
    stage_actual = _actual_by_stage(events)
    active_stage = current_stage or getattr(state, "current_stage", None)
    active_estimate = _estimate_active_call(active_call, roles, catalog.rates) if active_call else None
    stage_inflight = (
        {canonical_stage_for_cost(active_call.stage): active_estimate[1]}
        if active_call and active_estimate
        else {}
    )
    history = _load_history(workspace)
    remaining = _remaining_stage_forecasts(
        state,
        budget,
        roles,
        provider,
        getattr(state, "budget_mode", None) or budget.key,
        model_overrides,
        route_models,
        stage_actual,
        stage_inflight,
        history,
    )
    remaining_mid = sum(s.projected_remaining_usd_mid for s in remaining)
    confidence = _overall_confidence(remaining, active_call)
    low_factor = 0.75 if history else 0.65
    high_factor = _high_multiplier(remaining, active_call)
    inflight_low, inflight_mid, inflight_high = active_estimate or (0.0, 0.0, 0.0)
    remaining_low = remaining_mid * low_factor
    remaining_high = remaining_mid * high_factor
    basis = _forecast_basis(history, active_call)
    if any("pricing unavailable" in stage.basis for stage in remaining):
        basis += "; pricing unavailable for at least one selected provider model"
    return CostForecast(
        actual_cost_usd=round(actual, 4),
        estimated_inflight_usd_low=round(inflight_low, 4),
        estimated_inflight_usd_mid=round(inflight_mid, 4),
        estimated_inflight_usd_high=round(inflight_high, 4),
        display_spend_usd_mid=round(actual + inflight_mid, 4),
        projected_remaining_usd_low=round(remaining_low, 4),
        projected_remaining_usd_mid=round(remaining_mid, 4),
        projected_remaining_usd_high=round(remaining_high, 4),
        projected_total_usd_low=round(actual + inflight_low + remaining_low, 4),
        projected_total_usd_mid=round(actual + inflight_mid + remaining_mid, 4),
        projected_total_usd_high=round(actual + inflight_high + remaining_high, 4),
        current_stage=active_stage,
        active_call_stage=active_call.stage if active_call else None,
        confidence=confidence,
        basis=basis,
        model_mix=_model_mix(events, roles, provider, budget.key, model_overrides, route_models),
        stages=remaining,
        price_source=catalog.source,
        price_source_url=catalog.source_url,
        price_checked_at=catalog.source_checked_at,
        pricing_stale=catalog.stale,
        cost_kind=rollup_cost_kind(events),
        billing_mode=rollup_billing_mode(events),
        api_rate_estimate_usd=round(api_rate_estimate, 4),
        provider_reported_cost_usd=round(provider_reported, 4),
    )


def write_cost_forecast(
    workspace: Path,
    state: RunState,
    budget: BudgetConfig,
    *,
    emit: EventEmitter | None = None,
    current_stage: str | None = None,
    model_roles: ModelRoles | None = None,
    active_call: ActiveCallEstimate | None = None,
) -> CostForecast:
    workspace = Path(workspace)
    forecast = build_forecast(
        workspace,
        state,
        budget,
        current_stage=current_stage,
        model_roles=model_roles,
        active_call=active_call,
    )
    payload = forecast_to_dict(forecast)
    payload["schema_version"] = SCHEMA_VERSION
    target = workspace / "control" / "cost_forecast.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    # `emit` is intentionally retained for caller compatibility. Forecasts are
    # live sidecar state now, not durable log events.
    _ = emit
    return forecast


def forecast_to_dict(forecast: CostForecast) -> dict[str, Any]:
    return asdict(forecast)


def budget_estimates(
    mode: str,
    research_track: str = "empirical",
    *,
    model_roles: ModelRoles | None = None,
) -> dict[str, Any]:
    from auto_research.state import RunState

    budget = get_budget(mode)
    state = RunState(
        workspace_path="",
        budget_mode=mode,
        research_track=research_track,
        used_theoretical_fallback=research_track == "theoretical",
    )
    forecast = build_forecast(
        Path("__auto_research_no_workspace__"),
        state,
        budget,
        model_roles=model_roles,
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "mode": mode,
        "research_track": research_track,
        "cost_low": forecast.projected_total_usd_low,
        "cost_mid": forecast.projected_total_usd_mid,
        "cost_high": forecast.projected_total_usd_high,
        "cost_label": _format_range(forecast.projected_total_usd_low, forecast.projected_total_usd_high),
        "confidence": forecast.confidence,
        "basis": forecast.basis,
        "price_source": forecast.price_source,
        "price_source_url": forecast.price_source_url,
        "price_checked_at": forecast.price_checked_at,
        "pricing_stale": forecast.pricing_stale,
    }


def append_cost_history(
    workspace: Path,
    state: RunState,
    budget: BudgetConfig,
    *,
    model_roles: ModelRoles | None = None,
) -> None:
    workspace = Path(workspace)
    events = _read_events(workspace / "events.jsonl", getattr(state, "run_id", None))
    if not events or not getattr(state, "run_id", None):
        return
    actual_by_stage = _actual_by_stage(events)
    if not actual_by_stage:
        return
    roles = model_roles or effective_model_roles(budget)
    model_by_stage = _dominant_model_by_stage(events, roles)
    history_path = _history_path(workspace)
    history_path.parent.mkdir(parents=True, exist_ok=True)
    existing = _history_keys(history_path)
    lines: list[str] = []
    now = datetime.now(UTC).isoformat()
    for stage, cost in sorted(actual_by_stage.items()):
        if cost <= 0:
            continue
        key = (str(state.run_id), stage)
        if key in existing:
            continue
        lines.append(
            json.dumps(
                {
                    "schema_version": 2,
                    "recorded_at": now,
                    "run_id": state.run_id,
                    "budget_mode": budget.key,
                    "research_track": state.research_track or "unknown",
                    "stage": stage,
                    "model": model_by_stage.get(stage) or _model_for_stage(stage, roles),
                    "cost_usd": round(cost, 4),
                    "api_rate_estimate_usd": round(cost, 4),
                    "cost_kind": getattr(state, "cost_kind", "unavailable"),
                    "billing_mode": getattr(state, "billing_mode", "unknown"),
                },
                sort_keys=True,
            )
        )
    if lines:
        with history_path.open("a") as f:
            for line in lines:
                f.write(line + "\n")


def _pricing_override_candidates() -> list[Path]:
    out: list[Path] = []
    path = os.environ.get("AUTO_RESEARCH_PRICING_PATH")
    if path:
        out.append(Path(path).expanduser())
    out.append(Path("~/.auto-research/pricing.json").expanduser())
    return out


def _read_pricing_override(path: Path) -> PricingCatalog | None:
    try:
        raw = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    if "models" in raw and isinstance(raw.get("models"), dict):
        rates = _parse_rate_map(raw.get("models"))
        if not rates:
            return None
        source_checked_at = str(raw.get("source_checked_at") or raw.get("price_checked_at") or "")
        return PricingCatalog(
            rates={**DEFAULT_RATES, **rates},
            source=str(raw.get("source") or raw.get("price_source") or f"local override: {path}"),
            source_url=str(raw.get("source_url") or raw.get("price_source_url") or ""),
            source_checked_at=source_checked_at or datetime.fromtimestamp(path.stat().st_mtime, UTC).date().isoformat(),
            stale=_pricing_stale(source_checked_at) if source_checked_at else False,
        )
    rates = _parse_rate_map(raw)
    if not rates:
        return None
    checked_at = datetime.fromtimestamp(path.stat().st_mtime, UTC).date().isoformat()
    return PricingCatalog(
        rates={**DEFAULT_RATES, **rates},
        source=f"local override: {path}",
        source_url="",
        source_checked_at=checked_at,
        stale=False,
    )


def _parse_rate_map(raw: Any) -> dict[str, ModelRate]:
    if not isinstance(raw, dict):
        return {}
    rates: dict[str, ModelRate] = {}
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


def _pricing_stale(checked_at: str) -> bool:
    try:
        checked = date.fromisoformat(checked_at[:10])
    except ValueError:
        return True
    return (datetime.now(UTC).date() - checked).days > PRICING_STALE_AFTER_DAYS


def _rate_for_model(model: str, rates: dict[str, ModelRate]) -> ModelRate | None:
    if model in rates:
        return rates[model]
    lowered = model.lower()
    normalized = lowered.replace("_", "-")
    if normalized in rates:
        return rates[normalized]
    if "gpt-5.5" in lowered or "gpt-5-5" in lowered:
        return rates.get(CODEX_55)
    if "gpt-5.4-mini" in lowered or "gpt-5-4-mini" in lowered:
        return rates.get(CODEX_54_MINI)
    if "gpt-5.4" in lowered or "gpt-5-4" in lowered:
        return rates.get(CODEX_54)
    if "haiku" in lowered:
        return rates.get(HAIKU_45) or rates.get("haiku")
    if "opus" in lowered:
        return rates.get(OPUS_48) or rates.get("opus")
    if "sonnet" in lowered:
        return rates.get(SONNET_46) or rates.get("sonnet")
    return None


def _rate_known_for_model(model: str, rates: dict[str, ModelRate]) -> bool:
    if model in rates:
        return True
    lowered = model.lower()
    normalized = lowered.replace("_", "-")
    if normalized in rates:
        return True
    return _rate_for_model(model, rates) is not None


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
        estimate_event_api_rate_cost(ev)
        for ev in events
        if ev.get("type") in {"claude_done", "claude_call_finished"}
    )


def _api_rate_estimate_cost(events: list[dict[str, Any]]) -> float:
    return sum(
        estimate_event_api_rate_total(ev)
        for ev in events
        if ev.get("type") in {"claude_done", "claude_call_finished"}
    )


def _provider_reported_cost(events: list[dict[str, Any]]) -> float:
    return sum(
        float(ev.get("provider_reported_cost_usd", 0.0) or 0.0)
        for ev in events
        if ev.get("type") in {"claude_done", "claude_call_finished"}
    )


def _actual_by_stage(events: list[dict[str, Any]]) -> dict[str, float]:
    actual: dict[str, float] = defaultdict(float)
    for ev in events:
        if ev.get("type") not in {"claude_done", "claude_call_finished"}:
            continue
        stage = canonical_stage_for_cost(str(ev.get("stage") or ""))
        if stage:
            actual[stage] += estimate_event_api_rate_cost(ev)
    return dict(actual)


def _model_mix(
    events: list[dict[str, Any]],
    roles: ModelRoles,
    provider: ProviderMode,
    budget_mode: str,
    overrides: dict[str, str | None],
    route_models: bool,
) -> dict[str, float]:
    cost_by_model: dict[str, float] = defaultdict(float)
    for ev in events:
        if ev.get("type") not in {"claude_done", "claude_call_finished"}:
            continue
        usage = canonical_model_usage_from_event(ev)
        if usage:
            for model, values in usage.items():
                value_cost = float(values.get("costUSD", 0.0) or 0.0)
                if value_cost <= 0:
                    value_cost = calculate_usage_cost(
                        str(model),
                        input_tokens=int(values.get("inputTokens", 0) or 0),
                        output_tokens=int(values.get("outputTokens", 0) or 0),
                        cache_read_tokens=int(values.get("cacheReadInputTokens", 0) or 0),
                        cache_creation_tokens=int(values.get("cacheCreationInputTokens", 0) or 0),
                        web_search_requests=int(values.get("webSearchRequests", 0) or 0),
                    )
                cost_by_model[str(model)] += value_cost
        elif ev.get("model"):
            cost_by_model[str(ev["model"])] += estimate_event_api_rate_cost(ev)
    if not cost_by_model:
        cost_by_model[_model_for_stage("lit_review", roles, provider, budget_mode, overrides, route_models)] = 1.0
    total = sum(cost_by_model.values()) or 1.0
    return {model: round(cost / total, 4) for model, cost in sorted(cost_by_model.items())}


def _remaining_stage_forecasts(
    state: RunState,
    budget: BudgetConfig,
    roles: ModelRoles,
    provider: ProviderMode,
    budget_mode: str,
    overrides: dict[str, str | None],
    route_models: bool,
    actual_by_stage: dict[str, float],
    inflight_by_stage: dict[str, float],
    history: list[dict[str, Any]],
) -> list[StageCostForecast]:
    completed = {canonical_stage_for_cost(s) for s in (getattr(state, "stages_completed", []) or [])}
    remaining: list[StageCostForecast] = []
    for stage in _STAGE_ORDER:
        if stage in completed:
            continue
        if _skip_stage(stage, state):
            continue
        model = _model_for_stage(stage, roles, provider, budget_mode, overrides, route_models)
        estimate, sample_count, basis = _stage_estimate(stage, model, budget, state, history)
        actual = float(actual_by_stage.get(stage, 0.0) or 0.0)
        inflight = float(inflight_by_stage.get(stage, 0.0) or 0.0)
        remaining_mid = max(0.0, estimate - actual - inflight)
        remaining.append(
            StageCostForecast(
                stage=stage,
                canonical_stage=stage,
                model=model,
                actual_cost_usd=round(actual, 4),
                estimated_inflight_usd_mid=round(inflight, 4),
                projected_remaining_usd=round(remaining_mid, 4),
                projected_remaining_usd_mid=round(remaining_mid, 4),
                projected_total_usd=round(max(estimate, actual + inflight), 4),
                confidence=_stage_confidence(stage, sample_count),
                basis=basis,
                sample_count=sample_count,
            )
        )
    return remaining


def _skip_stage(stage: str, state: RunState) -> bool:
    if stage in {"data_finder", "data_resolver", "analysis_loop"}:
        return bool(getattr(state, "used_theoretical_fallback", False)) or (
            getattr(state, "research_track", None) == "theoretical"
        )
    return False


def _model_for_stage(
    stage: str,
    roles: ModelRoles,
    provider: ProviderMode | None = None,
    budget_mode: str | None = None,
    overrides: dict[str, str | None] | None = None,
    route_models: bool = False,
) -> str:
    if route_models and provider is not None:
        return route_for(
            provider,
            budget_mode or "caffeinated-post-doc",
            _route_stage_for_cost_stage(stage),
            "plugin_skill",
            overrides=overrides or {},
        ).model
    if stage == "ingest":
        return roles.ingest_model
    if stage == "lit_review":
        return roles.librarian_model
    if stage == "analysis_loop":
        return roles.analysis_model
    if stage == "draft":
        return roles.writing_model
    if stage in {"topic_seed", "research_design"}:
        return roles.reasoning_model
    return roles.plugin_model


def _route_stage_for_cost_stage(stage: str) -> str:
    if stage == "ingest":
        return "ingest:batch_1"
    if stage == "topic_seed":
        return "gap_finder"
    if stage == "analysis_loop":
        return "analysis_r1"
    if stage == "proofread_revise":
        return "revise_proofread"
    if stage == "manuscript_review_loop":
        return "review_paper_r1"
    if stage == "final_polish":
        return "validate_bib"
    return stage


def _stage_estimate(
    stage: str,
    model: str,
    budget: BudgetConfig,
    state: RunState,
    history: list[dict[str, Any]],
) -> tuple[float, int, str]:
    samples = _history_samples(history, budget.key, stage, model, getattr(state, "research_track", None))
    if len(samples) >= 3:
        return round(_percentile(samples, 0.50), 4), len(samples), "local run history p50"
    base = _BASE_STAGE_ESTIMATES_SONNET.get(stage, 0.0)
    if stage == "manuscript_review_loop":
        base *= max(1, int(getattr(budget, "qa_rounds", 1) or 1))
    rates = load_rates()
    if not _rate_known_for_model(model, rates):
        return 0.0, len(samples), f"pricing unavailable for model {model}"
    rate = _rate_for_model(model, rates)
    sonnet = _rate_for_model(SONNET_46, rates)
    if rate is None or sonnet is None:
        return 0.0, len(samples), f"pricing unavailable for model {model}"
    multiplier = (rate.input_per_mtok + rate.output_per_mtok) / (
        sonnet.input_per_mtok + sonnet.output_per_mtok
    )
    multiplier *= rate.tokenizer_multiplier
    return round(base * multiplier, 4), len(samples), "seeded per-stage estimate adjusted for effective model routing"


def _history_samples(
    history: list[dict[str, Any]],
    mode: str,
    stage: str,
    model: str,
    research_track: str | None,
) -> list[float]:
    track = research_track or "unknown"
    samples = [
        float(item.get("cost_usd") or 0.0)
        for item in history
        if item.get("budget_mode") == mode
        and item.get("stage") == stage
        and str(item.get("model") or "") == model
        and (item.get("research_track") in {track, "unknown"} or track == "unknown")
        and float(item.get("cost_usd") or 0.0) > 0
    ]
    return sorted(samples)


def _percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    if len(values) == 1:
        return values[0]
    pos = (len(values) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(values) - 1)
    frac = pos - lo
    return values[lo] * (1 - frac) + values[hi] * frac


def _estimate_active_call(
    active: ActiveCallEstimate,
    roles: ModelRoles,
    rates: dict[str, ModelRate],
) -> tuple[float, float, float]:
    canonical = canonical_stage_for_cost(active.stage)
    model = active.model or _model_for_stage(canonical, roles)
    if not _rate_known_for_model(model, rates):
        return 0.0, 0.0, 0.0
    rate = _rate_for_model(model, rates)
    if rate is None:
        return 0.0, 0.0, 0.0
    prompt_tokens = max(0, int(active.prompt_chars / 4 * rate.tokenizer_multiplier))
    observed_output_tokens = max(0, int(active.text_chars / 4 * rate.tokenizer_multiplier))
    activity_output_tokens = int(
        active.elapsed_s * 8
        + active.tool_calls * 180
        + active.subagents * 900
    )
    output_tokens_mid = max(250, observed_output_tokens, activity_output_tokens)
    input_tokens_mid = max(prompt_tokens, prompt_tokens + active.tool_calls * 120 + active.subagents * 400)
    mid = calculate_usage_cost(
        model,
        input_tokens=input_tokens_mid,
        output_tokens=output_tokens_mid,
        rates=rates,
    )
    return round(mid * 0.60, 4), round(mid, 4), round(mid * 1.80, 4)


def _stage_confidence(stage: str, sample_count: int) -> str:
    if sample_count >= 8:
        return "high"
    if sample_count >= 3 or stage in {"lit_review", "data_finder", "draft"}:
        return "medium"
    return "low"


def _overall_confidence(stages: list[StageCostForecast], active_call: ActiveCallEstimate | None) -> str:
    if active_call is not None:
        return "low"
    if stages and all(stage.confidence == "high" for stage in stages):
        return "high"
    if any(stage.sample_count >= 3 for stage in stages):
        return "medium"
    return "low"


def _forecast_basis(history: list[dict[str, Any]], active_call: ActiveCallEstimate | None) -> str:
    parts = []
    if history:
        parts.append("local run history when available")
    parts.append("seeded stage estimates")
    if active_call is not None:
        parts.append("active call estimate from prompt size and live progress")
    return "; ".join(parts)


def _high_multiplier(stages: list[StageCostForecast], active_call: ActiveCallEstimate | None) -> float:
    if active_call is not None:
        return 1.50
    if any(stage.model == OPUS_48 or "opus" in stage.model.lower() for stage in stages):
        return 1.75
    return 1.50


def _load_history(workspace: Path) -> list[dict[str, Any]]:
    path = _history_path(workspace)
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    for line in path.read_text(errors="replace").splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            out.append(item)
    return out


def _history_path(workspace: Path) -> Path:
    override = os.environ.get("AUTO_RESEARCH_COST_HISTORY_PATH")
    if override:
        return Path(override).expanduser()
    return Path("~/.auto-research/cost-history.jsonl").expanduser()


def _history_keys(path: Path) -> set[tuple[str, str]]:
    if not path.exists():
        return set()
    keys: set[tuple[str, str]] = set()
    for line in path.read_text(errors="replace").splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        run_id = str(item.get("run_id") or "")
        stage = str(item.get("stage") or "")
        if run_id and stage:
            keys.add((run_id, stage))
    return keys


def _dominant_model_by_stage(events: list[dict[str, Any]], roles: ModelRoles) -> dict[str, str]:
    by_stage_model: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for ev in events:
        if ev.get("type") not in {"claude_done", "claude_call_finished"}:
            continue
        stage = canonical_stage_for_cost(str(ev.get("stage") or ""))
        if not stage:
            continue
        usage = canonical_model_usage_from_event(ev)
        if usage:
            for model, values in usage.items():
                value_cost = float(values.get("costUSD") or 0.0)
                if value_cost <= 0:
                    value_cost = calculate_usage_cost(
                        str(model),
                        input_tokens=int(values.get("inputTokens", 0) or 0),
                        output_tokens=int(values.get("outputTokens", 0) or 0),
                        cache_read_tokens=int(values.get("cacheReadInputTokens", 0) or 0),
                        cache_creation_tokens=int(values.get("cacheCreationInputTokens", 0) or 0),
                        web_search_requests=int(values.get("webSearchRequests", 0) or 0),
                    )
                by_stage_model[stage][str(model)] += value_cost
        elif ev.get("model"):
            by_stage_model[stage][str(ev["model"])] += estimate_event_api_rate_cost(ev)
        else:
            by_stage_model[stage][_model_for_stage(stage, roles)] += estimate_event_api_rate_cost(ev)
    return {
        stage: max(values.items(), key=lambda item: item[1])[0]
        for stage, values in by_stage_model.items()
        if values
    }


def _format_range(low: float, high: float) -> str:
    if high >= 100:
        return f"~${low:.0f}-${high:.0f}"
    return f"~${low:.0f}-${high:.0f}"


def budget_estimates_for_all(research_track: str = "empirical") -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "research_track": research_track,
        "modes": {
            mode: budget_estimates(mode, research_track=research_track)
            for mode in sorted(BUDGETS)
        },
    }
