"""Stage-aware model and effort routing for agent CLI calls."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from auto_research.budget import OPUS_48, SONNET_46
from auto_research.runners.base import ProviderMode, normalize_provider_mode

CLAUDE_HAIKU = "haiku"
CODEX_55 = "gpt-5.5"
CODEX_54 = "gpt-5.4"
CODEX_54_MINI = "gpt-5.4-mini"

LOW = "fast-and-dirty"
MEDIUM = "caffeinated-post-doc"
HIGH = "tenure-track-professor"

CLAUDE_PROVIDER_MODES = {ProviderMode.CLAUDE_CODE_CLI, ProviderMode.ANTHROPIC_API}
CODEX_PROVIDER_MODES = {ProviderMode.CODEX_CLI, ProviderMode.OPENAI_API}


@dataclass(frozen=True)
class AgentRoute:
    route_key: str
    model: str
    reasoning_effort: str | None = None


_CLAUDE_ROUTES: dict[str, dict[str, tuple[str, str | None]]] = {
    "plugin_health": {
        LOW: (CLAUDE_HAIKU, None),
        MEDIUM: (CLAUDE_HAIKU, None),
        HIGH: (CLAUDE_HAIKU, None),
    },
    "structured_ingest": {
        LOW: (CLAUDE_HAIKU, None),
        MEDIUM: (SONNET_46, "low"),
        HIGH: (SONNET_46, "high"),
    },
    "topic_seed": {
        LOW: (SONNET_46, "medium"),
        MEDIUM: (OPUS_48, "medium"),
        HIGH: (OPUS_48, "max"),
    },
    "research_design": {
        LOW: (SONNET_46, "medium"),
        MEDIUM: (OPUS_48, "high"),
        HIGH: (OPUS_48, "max"),
    },
    "lit_review": {
        LOW: (SONNET_46, "medium"),
        MEDIUM: (OPUS_48, "medium"),
        HIGH: (OPUS_48, "max"),
    },
    "data_finder": {
        LOW: (SONNET_46, "medium"),
        MEDIUM: (OPUS_48, "medium"),
        HIGH: (OPUS_48, "max"),
    },
    "data_finder_backtrack": {
        LOW: (SONNET_46, "high"),
        MEDIUM: (OPUS_48, "high"),
        HIGH: (OPUS_48, "max"),
    },
    "data_selection": {
        LOW: (SONNET_46, "medium"),
        MEDIUM: (OPUS_48, "medium"),
        HIGH: (OPUS_48, "max"),
    },
    "provider_docs": {
        LOW: (SONNET_46, "medium"),
        MEDIUM: (OPUS_48, "medium"),
        HIGH: (OPUS_48, "max"),
    },
    "analysis": {
        LOW: (SONNET_46, "max"),
        MEDIUM: (OPUS_48, "max"),
        HIGH: (OPUS_48, "max"),
    },
    "analysis_backtrack": {
        LOW: (SONNET_46, "max"),
        MEDIUM: (OPUS_48, "max"),
        HIGH: (OPUS_48, "max"),
    },
    "review_r": {
        LOW: (SONNET_46, "high"),
        MEDIUM: (OPUS_48, "high"),
        HIGH: (OPUS_48, "max"),
    },
    "review_py": {
        LOW: (SONNET_46, "high"),
        MEDIUM: (OPUS_48, "high"),
        HIGH: (OPUS_48, "max"),
    },
    "r_review_summary": {
        LOW: (CLAUDE_HAIKU, None),
        MEDIUM: (SONNET_46, "low"),
        HIGH: (OPUS_48, "high"),
    },
    "analysis_review_summary": {
        LOW: (CLAUDE_HAIKU, None),
        MEDIUM: (SONNET_46, "low"),
        HIGH: (OPUS_48, "high"),
    },
    "draft": {
        LOW: (SONNET_46, "max"),
        MEDIUM: (OPUS_48, "max"),
        HIGH: (OPUS_48, "max"),
    },
    "proofread": {
        LOW: (SONNET_46, "medium"),
        MEDIUM: (OPUS_48, "medium"),
        HIGH: (OPUS_48, "max"),
    },
    "revise_paper": {
        LOW: (SONNET_46, "high"),
        MEDIUM: (OPUS_48, "high"),
        HIGH: (OPUS_48, "max"),
    },
    "quality_gate": {
        LOW: (SONNET_46, "high"),
        MEDIUM: (OPUS_48, "high"),
        HIGH: (OPUS_48, "max"),
    },
    "review_paper": {
        LOW: (SONNET_46, "high"),
        MEDIUM: (OPUS_48, "high"),
        HIGH: (OPUS_48, "max"),
    },
    "review_triage": {
        LOW: (SONNET_46, "high"),
        MEDIUM: (OPUS_48, "high"),
        HIGH: (OPUS_48, "max"),
    },
    "validate_bib": {
        LOW: (SONNET_46, "medium"),
        MEDIUM: (OPUS_48, "medium"),
        HIGH: (OPUS_48, "max"),
    },
    "plugin_skill": {
        LOW: (SONNET_46, "medium"),
        MEDIUM: (OPUS_48, "medium"),
        HIGH: (OPUS_48, "max"),
    },
    "structured_reasoning": {
        LOW: (SONNET_46, "medium"),
        MEDIUM: (OPUS_48, "medium"),
        HIGH: (OPUS_48, "max"),
    },
}

_CODEX_ROUTES: dict[str, dict[str, tuple[str, str | None]]] = {
    "plugin_health": {
        LOW: (CODEX_54_MINI, "minimal"),
        MEDIUM: (CODEX_54_MINI, "minimal"),
        HIGH: (CODEX_54_MINI, "minimal"),
    },
    "structured_ingest": {
        LOW: (CODEX_54_MINI, "minimal"),
        MEDIUM: (CODEX_54, "low"),
        HIGH: (CODEX_54, "high"),
    },
    "topic_seed": {
        LOW: (CODEX_54, "medium"),
        MEDIUM: (CODEX_55, "medium"),
        HIGH: (CODEX_55, "xhigh"),
    },
    "research_design": {
        LOW: (CODEX_54, "medium"),
        MEDIUM: (CODEX_55, "high"),
        HIGH: (CODEX_55, "xhigh"),
    },
    "lit_review": {
        LOW: (CODEX_54, "medium"),
        MEDIUM: (CODEX_55, "medium"),
        HIGH: (CODEX_55, "xhigh"),
    },
    "data_finder": {
        LOW: (CODEX_54, "medium"),
        MEDIUM: (CODEX_55, "medium"),
        HIGH: (CODEX_55, "xhigh"),
    },
    "data_finder_backtrack": {
        LOW: (CODEX_54, "high"),
        MEDIUM: (CODEX_55, "high"),
        HIGH: (CODEX_55, "xhigh"),
    },
    "data_selection": {
        LOW: (CODEX_54, "medium"),
        MEDIUM: (CODEX_55, "medium"),
        HIGH: (CODEX_55, "xhigh"),
    },
    "provider_docs": {
        LOW: (CODEX_54, "medium"),
        MEDIUM: (CODEX_55, "medium"),
        HIGH: (CODEX_55, "xhigh"),
    },
    "analysis": {
        LOW: (CODEX_54, "xhigh"),
        MEDIUM: (CODEX_55, "xhigh"),
        HIGH: (CODEX_55, "xhigh"),
    },
    "analysis_backtrack": {
        LOW: (CODEX_54, "xhigh"),
        MEDIUM: (CODEX_55, "xhigh"),
        HIGH: (CODEX_55, "xhigh"),
    },
    "review_r": {
        LOW: (CODEX_54, "high"),
        MEDIUM: (CODEX_55, "high"),
        HIGH: (CODEX_55, "xhigh"),
    },
    "review_py": {
        LOW: (CODEX_54, "high"),
        MEDIUM: (CODEX_55, "high"),
        HIGH: (CODEX_55, "xhigh"),
    },
    "r_review_summary": {
        LOW: (CODEX_54_MINI, "minimal"),
        MEDIUM: (CODEX_54, "low"),
        HIGH: (CODEX_55, "high"),
    },
    "analysis_review_summary": {
        LOW: (CODEX_54_MINI, "minimal"),
        MEDIUM: (CODEX_54, "low"),
        HIGH: (CODEX_55, "high"),
    },
    "draft": {
        LOW: (CODEX_54, "xhigh"),
        MEDIUM: (CODEX_55, "xhigh"),
        HIGH: (CODEX_55, "xhigh"),
    },
    "proofread": {
        LOW: (CODEX_54, "medium"),
        MEDIUM: (CODEX_55, "medium"),
        HIGH: (CODEX_55, "xhigh"),
    },
    "revise_paper": {
        LOW: (CODEX_54, "high"),
        MEDIUM: (CODEX_55, "high"),
        HIGH: (CODEX_55, "xhigh"),
    },
    "quality_gate": {
        LOW: (CODEX_54, "high"),
        MEDIUM: (CODEX_55, "high"),
        HIGH: (CODEX_55, "xhigh"),
    },
    "review_paper": {
        LOW: (CODEX_54, "high"),
        MEDIUM: (CODEX_55, "high"),
        HIGH: (CODEX_55, "xhigh"),
    },
    "review_triage": {
        LOW: (CODEX_54, "high"),
        MEDIUM: (CODEX_55, "high"),
        HIGH: (CODEX_55, "xhigh"),
    },
    "validate_bib": {
        LOW: (CODEX_54, "medium"),
        MEDIUM: (CODEX_55, "medium"),
        HIGH: (CODEX_55, "xhigh"),
    },
    "plugin_skill": {
        LOW: (CODEX_54, "medium"),
        MEDIUM: (CODEX_55, "medium"),
        HIGH: (CODEX_55, "xhigh"),
    },
    "structured_reasoning": {
        LOW: (CODEX_54, "medium"),
        MEDIUM: (CODEX_55, "medium"),
        HIGH: (CODEX_55, "xhigh"),
    },
}

_ROUTE_OVERRIDE_KEYS: dict[str, str] = {
    "structured_ingest": "ingest_model",
    "topic_seed": "reasoning_model",
    "research_design": "reasoning_model",
    "data_selection": "reasoning_model",
    "review_triage": "reasoning_model",
    "r_review_summary": "reasoning_model",
    "structured_reasoning": "reasoning_model",
    "analysis": "analysis_model",
    "analysis_backtrack": "analysis_model",
    "review_r": "analysis_model",
    "review_py": "analysis_model",
    "draft": "writing_model",
    "analysis_review_summary": "reasoning_model",
}


def route_key_for_call(stage: str | None, profile_name: str | None = None) -> str:
    raw = (stage or "").strip()
    profile = (profile_name or "").strip()
    if raw == "plugin_health":
        return "plugin_health"
    if raw.startswith("ingest:") or profile == "structured_ingest":
        return "structured_ingest"
    if raw in {"gap_finder", "topic_seed"}:
        return "topic_seed"
    if raw == "research_design":
        return "research_design"
    if raw == "lit_review":
        return "lit_review"
    if raw.startswith("data_finder_backtrack"):
        return "data_finder_backtrack"
    if raw in {"data_finder", "data_acquirer"}:
        return "data_finder"
    if raw == "data_selection":
        return "data_selection"
    if raw.startswith("provider_docs"):
        return "provider_docs"
    if raw.startswith("analysis_backtrack"):
        return "analysis_backtrack"
    if re.match(r"^analysis_(?:r|py)\d+$", raw) or raw == "analysis":
        return "analysis"
    if re.match(r"^review_r_r\d+$", raw) or raw == "review_r":
        return "review_r"
    if re.match(r"^review_py_r\d+$", raw) or raw == "review_py":
        return "review_py"
    if raw == "r_review_summary":
        return "r_review_summary"
    if raw == "analysis_review_summary":
        return "analysis_review_summary"
    if raw == "draft":
        return "draft"
    if raw.startswith("proofread"):
        return "proofread"
    if (
        raw.startswith("revise_paper")
        or raw.startswith("revise_proofread")
        or raw.startswith("final_polish_latex_repair")
    ):
        return "revise_paper"
    if raw.startswith("quality_gate"):
        return "quality_gate"
    if raw.startswith("review_paper"):
        return "review_paper"
    if raw == "review_triage":
        return "review_triage"
    if raw == "validate_bib":
        return "validate_bib"
    if profile == "plugin_analysis":
        return "analysis"
    if profile == "plugin_writing":
        return "draft"
    if profile == "structured_reasoning":
        return "structured_reasoning"
    return "plugin_skill"


def route_for(
    provider: str | ProviderMode,
    budget_mode: str,
    stage: str | None = None,
    profile_name: str | None = None,
    *,
    overrides: dict[str, str | None] | None = None,
    profile_model: str | None = None,
) -> AgentRoute:
    provider_mode = normalize_provider_mode(provider)
    route_key = route_key_for_call(stage, profile_name)
    table = _CODEX_ROUTES if provider_mode in CODEX_PROVIDER_MODES else _CLAUDE_ROUTES
    mode = budget_mode if budget_mode in {LOW, MEDIUM, HIGH} else MEDIUM
    model, effort = table.get(route_key, table["plugin_skill"])[mode]
    route = AgentRoute(route_key=route_key, model=model, reasoning_effort=effort)

    override_model = _override_model_for_route(provider_mode, route_key, overrides or {})
    if profile_model and not override_model:
        override_model = profile_model.strip() or None
    if override_model:
        route = replace(route, model=override_model)

    route = _normalize_route_for_model(provider_mode, route)
    validate_route(provider_mode, route)
    return route


def validate_route(provider: str | ProviderMode, route: AgentRoute) -> None:
    provider_mode = normalize_provider_mode(provider)
    effort = route.reasoning_effort
    model = route.model
    if provider_mode in CODEX_PROVIDER_MODES:
        if effort not in {"minimal", "low", "medium", "high", "xhigh"}:
            raise ValueError(f"invalid Codex effort for {route.route_key}: {effort!r}")
        return
    family = claude_model_family(model)
    if family == "haiku":
        if effort is not None:
            raise ValueError(f"Claude Haiku route cannot use effort: {route}")
    elif family == "sonnet":
        if effort not in {"low", "medium", "high", "max"}:
            raise ValueError(f"invalid Claude Sonnet effort for {route.route_key}: {effort!r}")
    elif family == "opus":
        if effort not in {"low", "medium", "high", "xhigh", "max"}:
            raise ValueError(f"invalid Claude Opus effort for {route.route_key}: {effort!r}")


def claude_model_family(model: str | None) -> str:
    value = (model or "").lower()
    if "haiku" in value:
        return "haiku"
    if "sonnet" in value:
        return "sonnet"
    if "opus" in value:
        return "opus"
    return "unknown"


def _override_model_for_route(
    provider: ProviderMode,
    route_key: str,
    overrides: dict[str, str | None],
) -> str | None:
    if provider in CODEX_PROVIDER_MODES:
        codex_model = (overrides.get("codex_model") or "").strip()
        if codex_model:
            return codex_model
    key = _ROUTE_OVERRIDE_KEYS.get(route_key, "plugin_model")
    value = (overrides.get(key) or "").strip()
    if value:
        return value
    if route_key in {"analysis", "analysis_backtrack", "review_r", "review_py"}:
        return (overrides.get("plugin_model") or "").strip() or None
    if route_key == "draft":
        return (overrides.get("plugin_model") or "").strip() or None
    return None


def _normalize_route_for_model(provider: ProviderMode, route: AgentRoute) -> AgentRoute:
    if provider in CODEX_PROVIDER_MODES:
        return route
    family = claude_model_family(route.model)
    if family == "haiku":
        return replace(route, reasoning_effort=None)
    if family == "sonnet" and route.reasoning_effort == "xhigh":
        return replace(route, reasoning_effort="max")
    return route
