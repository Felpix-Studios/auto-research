"""Provider-neutral runner contracts."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol, runtime_checkable


class ProviderMode(StrEnum):
    CLAUDE_CODE_CLI = "claude_code_cli"
    CODEX_CLI = "codex_cli"
    ANTHROPIC_API = "anthropic_api"
    OPENAI_API = "openai_api"


PROVIDER_LABELS: dict[str, str] = {
    ProviderMode.CLAUDE_CODE_CLI.value: "Claude Code",
    ProviderMode.CODEX_CLI.value: "Codex CLI",
    ProviderMode.ANTHROPIC_API.value: "Anthropic API",
    ProviderMode.OPENAI_API.value: "OpenAI API",
}


def normalize_provider_mode(value: str | ProviderMode | None) -> ProviderMode:
    if isinstance(value, ProviderMode):
        return value
    raw = (value or ProviderMode.CLAUDE_CODE_CLI.value).strip()
    try:
        return ProviderMode(raw)
    except ValueError as e:
        valid = ", ".join(m.value for m in ProviderMode)
        raise ValueError(f"unknown provider_mode {raw!r}; valid: {valid}") from e


def provider_label(mode: str | ProviderMode | None) -> str:
    normalized = normalize_provider_mode(mode)
    return PROVIDER_LABELS[normalized.value]


@dataclass(frozen=True)
class RunnerProfile:
    name: str
    model: str | None = None
    reasoning_effort: str | None = None
    route_key: str | None = None
    tools_enabled: bool = True
    system_prompt: str | None = None


@dataclass
class RunnerResult:
    exit_code: int
    cost_usd: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    reasoning_output_tokens: int = 0
    web_search_requests: int = 0
    cost_kind: str = "unavailable"
    billing_mode: str = "unknown"
    api_rate_estimate_usd: float = 0.0
    provider_reported_cost_usd: float | None = None
    raw_model_usage: dict[str, Any] = field(default_factory=dict)
    price_source: str = ""
    price_source_url: str = ""
    price_checked_at: str = ""
    duration_s: float = 0.0
    final_text: str = ""
    assistant_text: str = ""
    result_text: str = ""
    structured_output: dict[str, Any] | None = None
    model_usage: dict[str, Any] = field(default_factory=dict)
    claude_version: str = ""
    profile: str = "plugin_skill"
    is_error: bool = False
    errors: list[str] = field(default_factory=list)
    slash_commands: list[str] | None = None
    plugins: list[dict] | None = None
    session_id: str = ""
    all_events: list[dict] = field(default_factory=list)
    stderr: str = ""
    transient_class: str | None = None
    trace_path: str | None = None
    provider: str = ProviderMode.CLAUDE_CODE_CLI.value
    provider_label: str = PROVIDER_LABELS[ProviderMode.CLAUDE_CODE_CLI.value]
    model: str | None = None
    reasoning_effort: str | None = None
    route_key: str | None = None


class RunnerJSONError(RuntimeError):
    def __init__(self, message: str, result: RunnerResult) -> None:
        super().__init__(message)
        self.result = result


@runtime_checkable
class ModelRunner(Protocol):
    provider: str
    provider_label: str

    def run(
        self,
        prompt: str,
        workspace: Path,
        timeout_s: int | None = ...,
        emit: Any | None = ...,
        stage: str | None = ...,
        profile: str | Any | None = ...,
        json_schema: dict[str, Any] | None = ...,
        idle_timeout_s: float | None = ...,
        max_retries: int = ...,
    ) -> RunnerResult: ...

    def run_json(
        self,
        prompt: str,
        workspace: Path,
        schema: dict[str, Any],
        timeout_s: int | None = ...,
        emit: Any | None = ...,
        stage: str | None = ...,
        profile: str | Any | None = ...,
    ) -> dict[str, Any]: ...

    def inspect_startup(
        self,
        workspace: Path,
        timeout_s: int = ...,
        profile: str | Any | None = ...,
    ) -> RunnerResult: ...


def validate_json_schema_shape(schema: dict[str, Any]) -> None:
    """Small local guard for schemas before handing them to a provider.

    This is intentionally not a full JSON Schema validator; it catches malformed
    or non-object schemas early without adding another dependency.
    """
    if not isinstance(schema, dict):
        raise TypeError("json schema must be a dict")
    if schema.get("type") not in {None, "object"}:
        raise ValueError("AutoResearch structured outputs must use an object schema")
    properties = schema.get("properties")
    if properties is not None and not isinstance(properties, dict):
        raise ValueError("json schema properties must be an object")
    required = schema.get("required")
    if required is not None and not isinstance(required, list):
        raise ValueError("json schema required must be a list")


def schema_instruction(schema: dict[str, Any]) -> str:
    validate_json_schema_shape(schema)
    return (
        "Return only one JSON object that conforms to this JSON Schema. "
        "Do not wrap it in Markdown fences.\n\n"
        + json.dumps(schema, indent=2, sort_keys=True)
    )


def cancellation_requested(callback: Callable[[], bool] | None) -> bool:
    if callback is None:
        return False
    try:
        return bool(callback())
    except Exception:
        return False
