"""Canonical token and API-rate cost accounting across providers."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

PRICE_SOURCE = "OpenAI API pricing and Anthropic Claude API pricing"
PRICE_SOURCE_URL = "https://openai.com/api/pricing/; https://platform.claude.com/docs/en/about-claude/pricing"
PRICE_CHECKED_AT = "2026-05-21"


class CostKind(StrEnum):
    API_RATE_ESTIMATE = "api_rate_estimate"
    CALCULATED_API = "calculated_api"
    UNAVAILABLE = "unavailable"


class BillingMode(StrEnum):
    API_KEY = "api_key"
    SUBSCRIPTION = "subscription"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class ModelRate:
    provider_family: str
    input_per_mtok: float
    output_per_mtok: float
    cache_write_5m_per_mtok: float
    cache_write_1h_per_mtok: float
    cache_hit_per_mtok: float
    web_search_per_1k: float = 0.0
    tokenizer_multiplier: float = 1.0
    long_context_threshold_tokens: int | None = None
    long_input_per_mtok: float | None = None
    long_output_per_mtok: float | None = None
    long_cache_hit_per_mtok: float | None = None
    long_cache_write_5m_per_mtok: float | None = None


@dataclass(frozen=True)
class UsageAccounting:
    cost_usd: float
    tokens_in: int
    tokens_out: int
    cache_read_tokens: int
    cache_creation_tokens: int
    reasoning_output_tokens: int
    web_search_requests: int
    cost_kind: str
    billing_mode: str
    api_rate_estimate_usd: float
    provider_reported_cost_usd: float | None
    model_usage: dict[str, dict[str, Any]]
    raw_model_usage: dict[str, Any] = field(default_factory=dict)
    price_source: str = PRICE_SOURCE
    price_source_url: str = PRICE_SOURCE_URL
    price_checked_at: str = PRICE_CHECKED_AT


_ANTHROPIC_SONNET = ModelRate("anthropic", 3.0, 15.0, 3.75, 6.0, 0.30, web_search_per_1k=10.0)
_ANTHROPIC_OPUS = ModelRate(
    "anthropic",
    5.0,
    25.0,
    6.25,
    10.0,
    0.50,
    web_search_per_1k=10.0,
    tokenizer_multiplier=1.35,
)
_ANTHROPIC_HAIKU = ModelRate("anthropic", 1.0, 5.0, 1.25, 2.0, 0.10, web_search_per_1k=10.0)
_OPENAI_GPT_55 = ModelRate(
    "openai",
    5.0,
    30.0,
    5.0,
    5.0,
    0.50,
    web_search_per_1k=10.0,
    long_context_threshold_tokens=272_000,
    long_input_per_mtok=10.0,
    long_output_per_mtok=45.0,
    long_cache_hit_per_mtok=1.0,
    long_cache_write_5m_per_mtok=10.0,
)
_OPENAI_GPT_54 = ModelRate(
    "openai",
    2.5,
    15.0,
    2.5,
    2.5,
    0.25,
    web_search_per_1k=10.0,
    long_context_threshold_tokens=272_000,
    long_input_per_mtok=5.0,
    long_output_per_mtok=22.5,
    long_cache_hit_per_mtok=0.50,
    long_cache_write_5m_per_mtok=5.0,
)
_OPENAI_GPT_54_MINI = ModelRate(
    "openai",
    0.75,
    4.5,
    0.75,
    0.75,
    0.075,
    web_search_per_1k=10.0,
)

DEFAULT_MODEL_RATES: dict[str, ModelRate] = {
    "claude-sonnet-4-6": _ANTHROPIC_SONNET,
    "claude-sonnet-4.6": _ANTHROPIC_SONNET,
    "claude-sonnet-4-5": _ANTHROPIC_SONNET,
    "claude-sonnet-4.5": _ANTHROPIC_SONNET,
    "claude-sonnet-4": _ANTHROPIC_SONNET,
    "sonnet": _ANTHROPIC_SONNET,
    "claude-opus-4-8": _ANTHROPIC_OPUS,
    "claude-opus-4.8": _ANTHROPIC_OPUS,
    "claude-opus-4-7": _ANTHROPIC_OPUS,
    "claude-opus-4.7": _ANTHROPIC_OPUS,
    "claude-opus-4-6": _ANTHROPIC_OPUS,
    "claude-opus-4.6": _ANTHROPIC_OPUS,
    "claude-opus-4-5": _ANTHROPIC_OPUS,
    "claude-opus-4.5": _ANTHROPIC_OPUS,
    "opus": _ANTHROPIC_OPUS,
    "claude-haiku-4-5": _ANTHROPIC_HAIKU,
    "claude-haiku-4.5": _ANTHROPIC_HAIKU,
    "haiku": _ANTHROPIC_HAIKU,
    "gpt-5.5": _OPENAI_GPT_55,
    "gpt-5-5": _OPENAI_GPT_55,
    "gpt-5.4": _OPENAI_GPT_54,
    "gpt-5-4": _OPENAI_GPT_54,
    "gpt-5.4-mini": _OPENAI_GPT_54_MINI,
    "gpt-5-4-mini": _OPENAI_GPT_54_MINI,
}


def provider_family(provider: str | None, model: str | None = None) -> str | None:
    raw = (provider or "").lower()
    if raw in {"openai", "openai_api", "codex_cli"}:
        return "openai"
    if raw in {"anthropic", "anthropic_api", "claude_code_cli"}:
        return "anthropic"
    model_raw = (model or "").lower()
    if model_raw.startswith("gpt-"):
        return "openai"
    if "claude" in model_raw or "sonnet" in model_raw or "opus" in model_raw or "haiku" in model_raw:
        return "anthropic"
    return None


def rate_for_model(
    provider: str | None,
    model: str | None,
    rates: dict[str, ModelRate] | None = None,
) -> ModelRate | None:
    if not model:
        return None
    rates = rates or DEFAULT_MODEL_RATES
    normalized = _normalize_model(model)
    family = provider_family(provider, model)
    rate = rates.get(normalized)
    if rate is not None and (family is None or rate.provider_family == family):
        return rate
    lowered = normalized.lower()
    candidates: list[str] = []
    if "gpt-5.5" in lowered or "gpt-5-5" in lowered:
        candidates.append("gpt-5.5")
    if "gpt-5.4-mini" in lowered or "gpt-5-4-mini" in lowered:
        candidates.append("gpt-5.4-mini")
    if "gpt-5.4" in lowered or "gpt-5-4" in lowered:
        candidates.append("gpt-5.4")
    if "haiku" in lowered:
        candidates.append("haiku")
    if "opus" in lowered:
        candidates.append("opus")
    if "sonnet" in lowered:
        candidates.append("sonnet")
    for candidate in candidates:
        rate = rates.get(candidate)
        if rate is not None and (family is None or rate.provider_family == family):
            return rate
    return None


def calculate_api_rate_cost(
    provider: str | None,
    model: str | None,
    *,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    cache_creation_tokens: int = 0,
    web_search_requests: int = 0,
    rates: dict[str, ModelRate] | None = None,
) -> float | None:
    rate = rate_for_model(provider, model, rates)
    if rate is None:
        return None
    input_tokens = max(0, int(input_tokens or 0))
    output_tokens = max(0, int(output_tokens or 0))
    cache_read_tokens = max(0, int(cache_read_tokens or 0))
    cache_creation_tokens = max(0, int(cache_creation_tokens or 0))
    web_search_requests = max(0, int(web_search_requests or 0))
    uncached_input = max(0, input_tokens - cache_read_tokens - cache_creation_tokens)
    input_rate = rate.input_per_mtok
    output_rate = rate.output_per_mtok
    cache_read_rate = rate.cache_hit_per_mtok
    cache_write_rate = rate.cache_write_5m_per_mtok
    if rate.long_context_threshold_tokens and input_tokens > rate.long_context_threshold_tokens:
        input_rate = rate.long_input_per_mtok or input_rate
        output_rate = rate.long_output_per_mtok or output_rate
        cache_read_rate = rate.long_cache_hit_per_mtok or cache_read_rate
        cache_write_rate = rate.long_cache_write_5m_per_mtok or cache_write_rate
    return (
        uncached_input * input_rate / 1_000_000
        + output_tokens * output_rate / 1_000_000
        + cache_read_tokens * cache_read_rate / 1_000_000
        + cache_creation_tokens * cache_write_rate / 1_000_000
        + web_search_requests * rate.web_search_per_1k / 1_000
    )


def account_usage(
    *,
    provider: str,
    model: str | None,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    cache_creation_tokens: int = 0,
    reasoning_output_tokens: int = 0,
    web_search_requests: int = 0,
    cost_kind: str = CostKind.API_RATE_ESTIMATE.value,
    billing_mode: str = BillingMode.UNKNOWN.value,
    source: str = "",
    raw_usage: dict[str, Any] | None = None,
    provider_reported_cost_usd: float | None = None,
) -> UsageAccounting:
    model_name = model or "unknown"
    cost = calculate_api_rate_cost(
        provider,
        model_name,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read_tokens,
        cache_creation_tokens=cache_creation_tokens,
        web_search_requests=web_search_requests,
    )
    has_tokens = any(
        int(v or 0) > 0
        for v in (
            input_tokens,
            output_tokens,
            cache_read_tokens,
            cache_creation_tokens,
            reasoning_output_tokens,
            web_search_requests,
        )
    )
    effective_cost_kind = cost_kind if cost is not None and has_tokens else CostKind.UNAVAILABLE.value
    cost_usd = round(float(cost or 0.0), 6)
    model_usage = _canonical_model_usage_entry(
        model_name,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read_tokens,
        cache_creation_tokens=cache_creation_tokens,
        reasoning_output_tokens=reasoning_output_tokens,
        web_search_requests=web_search_requests,
        cost_usd=cost_usd,
        cost_kind=effective_cost_kind,
        billing_mode=billing_mode,
        source=source,
    )
    return UsageAccounting(
        cost_usd=cost_usd,
        tokens_in=int(input_tokens or 0),
        tokens_out=int(output_tokens or 0),
        cache_read_tokens=int(cache_read_tokens or 0),
        cache_creation_tokens=int(cache_creation_tokens or 0),
        reasoning_output_tokens=int(reasoning_output_tokens or 0),
        web_search_requests=int(web_search_requests or 0),
        cost_kind=effective_cost_kind,
        billing_mode=billing_mode,
        api_rate_estimate_usd=cost_usd,
        provider_reported_cost_usd=provider_reported_cost_usd,
        model_usage=model_usage,
        raw_model_usage=raw_usage or {},
    )


def account_model_usage_map(
    *,
    provider: str,
    fallback_model: str | None,
    raw_model_usage: dict[str, Any] | None,
    fallback_usage: dict[str, Any] | None = None,
    cost_kind: str = CostKind.API_RATE_ESTIMATE.value,
    billing_mode: str = BillingMode.UNKNOWN.value,
    source: str = "",
    provider_reported_cost_usd: float | None = None,
) -> UsageAccounting:
    raw_model_usage = raw_model_usage or {}
    entries: list[tuple[str, dict[str, Any]]] = []
    if raw_model_usage and all(isinstance(v, dict) for v in raw_model_usage.values()):
        entries = [(str(model), values) for model, values in raw_model_usage.items() if isinstance(values, dict)]
    elif fallback_usage:
        entries = [(fallback_model or "unknown", fallback_usage)]
    elif raw_model_usage:
        entries = [(fallback_model or "unknown", raw_model_usage)]

    totals = {
        "input": 0,
        "output": 0,
        "cache_read": 0,
        "cache_creation": 0,
        "reasoning": 0,
        "web_search": 0,
    }
    total_cost = 0.0
    canonical: dict[str, dict[str, Any]] = {}
    any_priced = False
    for model, values in entries:
        input_tokens = _usage_int(values, "inputTokens", "input_tokens")
        output_tokens = _usage_int(values, "outputTokens", "output_tokens")
        cache_read = _usage_int(
            values,
            "cacheReadInputTokens",
            "cache_read_input_tokens",
            "cached_input_tokens",
            "cached_tokens",
        )
        cache_creation = _usage_int(values, "cacheCreationInputTokens", "cache_creation_input_tokens")
        reasoning = _usage_int(values, "reasoningOutputTokens", "reasoning_output_tokens", "reasoning_tokens")
        web_search = _usage_int(values, "webSearchRequests", "web_search_requests")
        cost = calculate_api_rate_cost(
            provider,
            model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read,
            cache_creation_tokens=cache_creation,
            web_search_requests=web_search,
        )
        entry_kind = cost_kind if cost is not None else CostKind.UNAVAILABLE.value
        any_priced = any_priced or cost is not None
        cost_value = round(float(cost or 0.0), 6)
        total_cost += cost_value
        totals["input"] += input_tokens
        totals["output"] += output_tokens
        totals["cache_read"] += cache_read
        totals["cache_creation"] += cache_creation
        totals["reasoning"] += reasoning
        totals["web_search"] += web_search
        canonical[model] = _canonical_model_usage_values(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read,
            cache_creation_tokens=cache_creation,
            reasoning_output_tokens=reasoning,
            web_search_requests=web_search,
            cost_usd=cost_value,
            cost_kind=entry_kind,
            billing_mode=billing_mode,
            source=source,
        )

    has_usage = any(value > 0 for value in totals.values())
    effective_cost_kind = cost_kind if any_priced and has_usage else CostKind.UNAVAILABLE.value
    return UsageAccounting(
        cost_usd=round(total_cost, 6),
        tokens_in=totals["input"],
        tokens_out=totals["output"],
        cache_read_tokens=totals["cache_read"],
        cache_creation_tokens=totals["cache_creation"],
        reasoning_output_tokens=totals["reasoning"],
        web_search_requests=totals["web_search"],
        cost_kind=effective_cost_kind,
        billing_mode=billing_mode,
        api_rate_estimate_usd=round(total_cost, 6),
        provider_reported_cost_usd=provider_reported_cost_usd,
        model_usage=canonical,
        raw_model_usage=raw_model_usage,
    )


def canonical_model_usage_from_event(event: dict[str, Any]) -> dict[str, dict[str, Any]]:
    usage = event.get("model_usage") or {}
    if not isinstance(usage, dict) or not usage:
        return {}
    if all(isinstance(v, dict) for v in usage.values()):
        return {
            str(model): _canonicalize_usage_values(values, event)
            for model, values in usage.items()
            if isinstance(values, dict)
        }
    if any(key in usage for key in ("input_tokens", "inputTokens", "cached_input_tokens", "output_tokens")):
        model = str(event.get("model") or "unknown")
        return {model: _canonicalize_usage_values(usage, event)}
    return {}


def estimate_event_api_rate_cost(event: dict[str, Any]) -> float:
    cost = _as_float(event.get("cost_usd"))
    if cost > 0:
        return cost
    usage = canonical_model_usage_from_event(event)
    if usage:
        existing = sum(_as_float(values.get("costUSD")) for values in usage.values())
        if existing > 0:
            return existing
        total = 0.0
        provider = str(event.get("provider") or "")
        for model, values in usage.items():
            model_cost = calculate_api_rate_cost(
                provider,
                model,
                input_tokens=_usage_int(values, "inputTokens"),
                output_tokens=_usage_int(values, "outputTokens"),
                cache_read_tokens=_usage_int(values, "cacheReadInputTokens"),
                cache_creation_tokens=_usage_int(values, "cacheCreationInputTokens"),
                web_search_requests=_usage_int(values, "webSearchRequests"),
            )
            total += float(model_cost or 0.0)
        return total
    return 0.0


def estimate_event_api_rate_total(event: dict[str, Any]) -> float:
    explicit = _as_float(event.get("api_rate_estimate_usd"))
    return explicit if explicit > 0 else estimate_event_api_rate_cost(event)


def event_has_usage(event: dict[str, Any]) -> bool:
    if any(
        int(event.get(key) or 0) > 0
        for key in (
            "tokens_in",
            "tokens_out",
            "cache_read_tokens",
            "cache_creation_tokens",
            "reasoning_output_tokens",
            "web_search_requests",
        )
    ):
        return True
    for values in canonical_model_usage_from_event(event).values():
        if any(
            _usage_int(values, key) > 0
            for key in (
                "inputTokens",
                "outputTokens",
                "cacheReadInputTokens",
                "cacheCreationInputTokens",
                "reasoningOutputTokens",
                "webSearchRequests",
            )
        ):
            return True
    return False


def rollup_cost_kind(events: list[dict[str, Any]]) -> str:
    kinds: set[str] = set()
    for ev in events:
        if ev.get("type") not in {"claude_done", "claude_call_finished"} or not event_has_usage(ev):
            continue
        kind = str(ev.get("cost_kind") or "")
        if not kind and estimate_event_api_rate_cost(ev) > 0:
            family = provider_family(str(ev.get("provider") or ""), str(ev.get("model") or ""))
            provider = str(ev.get("provider") or "")
            if provider in {"claude_code_cli", "codex_cli"}:
                kind = CostKind.API_RATE_ESTIMATE.value
            elif family in {"anthropic", "openai"}:
                kind = CostKind.CALCULATED_API.value
        if kind:
            kinds.add(kind)
    if not kinds:
        return CostKind.UNAVAILABLE.value
    if CostKind.API_RATE_ESTIMATE.value in kinds:
        return CostKind.API_RATE_ESTIMATE.value
    if CostKind.CALCULATED_API.value in kinds:
        return CostKind.CALCULATED_API.value
    return sorted(kinds)[0]


def rollup_billing_mode(events: list[dict[str, Any]]) -> str:
    modes: set[str] = set()
    for ev in events:
        if ev.get("type") not in {"claude_done", "claude_call_finished"} or not event_has_usage(ev):
            continue
        mode = str(ev.get("billing_mode") or "")
        if not mode:
            provider = str(ev.get("provider") or "")
            if provider in {"claude_code_cli", "codex_cli"}:
                mode = BillingMode.SUBSCRIPTION.value
            elif provider in {"anthropic_api", "openai_api"}:
                mode = BillingMode.API_KEY.value
        if mode:
            modes.add(mode)
    if not modes:
        return BillingMode.UNKNOWN.value
    if BillingMode.SUBSCRIPTION.value in modes:
        return BillingMode.SUBSCRIPTION.value
    if BillingMode.API_KEY.value in modes:
        return BillingMode.API_KEY.value
    return sorted(modes)[0]


def _canonicalize_usage_values(values: dict[str, Any], event: dict[str, Any]) -> dict[str, Any]:
    return _canonical_model_usage_values(
        input_tokens=_usage_int(values, "inputTokens", "input_tokens"),
        output_tokens=_usage_int(values, "outputTokens", "output_tokens"),
        cache_read_tokens=_usage_int(
            values,
            "cacheReadInputTokens",
            "cache_read_input_tokens",
            "cached_input_tokens",
            "cached_tokens",
        ),
        cache_creation_tokens=_usage_int(values, "cacheCreationInputTokens", "cache_creation_input_tokens"),
        reasoning_output_tokens=_usage_int(
            values,
            "reasoningOutputTokens",
            "reasoning_output_tokens",
            "reasoning_tokens",
        ),
        web_search_requests=_usage_int(values, "webSearchRequests", "web_search_requests"),
        cost_usd=_as_float(values.get("costUSD") or values.get("cost_usd")),
        cost_kind=str(values.get("costKind") or event.get("cost_kind") or CostKind.UNAVAILABLE.value),
        billing_mode=str(values.get("billingMode") or event.get("billing_mode") or BillingMode.UNKNOWN.value),
        source=str(values.get("source") or ""),
    )


def _canonical_model_usage_entry(model: str, **kwargs: Any) -> dict[str, dict[str, Any]]:
    return {model: _canonical_model_usage_values(**kwargs)}


def _canonical_model_usage_values(
    *,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int,
    cache_creation_tokens: int,
    reasoning_output_tokens: int,
    web_search_requests: int,
    cost_usd: float,
    cost_kind: str,
    billing_mode: str,
    source: str,
) -> dict[str, Any]:
    return {
        "inputTokens": int(input_tokens or 0),
        "outputTokens": int(output_tokens or 0),
        "cacheReadInputTokens": int(cache_read_tokens or 0),
        "cacheCreationInputTokens": int(cache_creation_tokens or 0),
        "reasoningOutputTokens": int(reasoning_output_tokens or 0),
        "webSearchRequests": int(web_search_requests or 0),
        "costUSD": round(float(cost_usd or 0.0), 6),
        "costKind": cost_kind,
        "billingMode": billing_mode,
        "source": source,
    }


def _usage_int(values: dict[str, Any], *keys: str) -> int:
    for key in keys:
        value = values.get(key)
        if value is not None:
            try:
                return int(value or 0)
            except (TypeError, ValueError):
                return 0
    return 0


def _as_float(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _normalize_model(model: str) -> str:
    return model.strip().lower().replace("_", "-")
