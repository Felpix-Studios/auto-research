"""Claude Code invocation profiles used by the engine."""

from __future__ import annotations

import os
from dataclasses import dataclass

STRUCTURED_SYSTEM_PROMPT = (
    "You are a strict structured extraction worker for an automated research pipeline. "
    "Use only the user-provided text. Do not browse, do not call tools except the "
    "StructuredOutput tool when a JSON schema is supplied, and do not add prose."
)


@dataclass(frozen=True)
class ClaudeInvocationProfile:
    name: str
    permission_mode: str = "acceptEdits"
    setting_sources: str | None = None
    tools: str | None = None
    strict_empty_mcp: bool = False
    system_prompt: str | None = None
    model: str | None = None
    exclude_dynamic_system_prompt_sections: bool = False
    add_workspace_dir: bool = True


def _clean_model(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None


def structured_ingest(model: str | None = None) -> ClaudeInvocationProfile:
    return ClaudeInvocationProfile(
        name="structured_ingest",
        permission_mode="dontAsk",
        setting_sources="project,local",
        tools="",
        strict_empty_mcp=True,
        system_prompt=STRUCTURED_SYSTEM_PROMPT,
        model=_clean_model(model) or _clean_model(os.environ.get("AUTO_RESEARCH_INGEST_MODEL")) or "haiku",
    )


def structured_reasoning(model: str | None = None) -> ClaudeInvocationProfile:
    return ClaudeInvocationProfile(
        name="structured_reasoning",
        permission_mode="dontAsk",
        setting_sources="project,local",
        tools="",
        strict_empty_mcp=True,
        system_prompt=STRUCTURED_SYSTEM_PROMPT,
        model=_clean_model(model)
        or _clean_model(os.environ.get("AUTO_RESEARCH_REASONING_MODEL"))
        or "sonnet",
    )


def plugin_skill(model: str | None = None) -> ClaudeInvocationProfile:
    return ClaudeInvocationProfile(
        name="plugin_skill",
        permission_mode="acceptEdits",
        setting_sources="project,local",
        strict_empty_mcp=True,
        model=_clean_model(model) or _clean_model(os.environ.get("AUTO_RESEARCH_PLUGIN_MODEL")),
        exclude_dynamic_system_prompt_sections=True,
    )

