"""Runner factory and provider availability helpers."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from auto_research.claude_runner import ClaudeRunner
from auto_research.runners.anthropic_api import AnthropicAPIRunner
from auto_research.runners.base import ProviderMode, normalize_provider_mode, provider_label
from auto_research.runners.codex_cli import CodexCLIRunner
from auto_research.runners.openai_api import OpenAIAPIRunner
from auto_research.skill_library import DEFAULT_CODEX_PLUGIN_SOURCE


def create_runner(
    provider_mode: str | ProviderMode | None,
    *,
    claude_bin: str = "claude",
    codex_bin: str = "codex",
    ingest_model: str | None = None,
    reasoning_model: str | None = None,
    plugin_model: str | None = None,
    analysis_model: str | None = None,
    writing_model: str | None = None,
    codex_model: str | None = None,
    openai_reasoning_effort: str | None = None,
    reasoning_efforts: dict[str, str] | None = None,
    codex_plugin_source_path: str | None = None,
    python_path: str | None = None,
    cancellation_requested: Any | None = None,
    on_child_start: Any | None = None,
    on_child_exit: Any | None = None,
) -> Any:
    mode = normalize_provider_mode(provider_mode)
    common = dict(
        ingest_model=ingest_model,
        reasoning_model=reasoning_model,
        plugin_model=plugin_model,
        analysis_model=analysis_model,
        writing_model=writing_model,
        cancellation_requested=cancellation_requested,
        on_child_start=on_child_start,
        on_child_exit=on_child_exit,
    )
    if mode == ProviderMode.CLAUDE_CODE_CLI:
        return ClaudeRunner(claude_bin, **common)
    if mode == ProviderMode.CODEX_CLI:
        return CodexCLIRunner(
            codex_bin,
            codex_model=codex_model,
            reasoning_efforts=reasoning_efforts,
            **common,
        )
    if mode == ProviderMode.ANTHROPIC_API:
        return AnthropicAPIRunner(
            api_key=os.environ.get("ANTHROPIC_API_KEY"),
            codex_plugin_source_path=codex_plugin_source_path,
            python_path=python_path,
            **common,
        )
    if mode == ProviderMode.OPENAI_API:
        return OpenAIAPIRunner(
            api_key=os.environ.get("OPENAI_API_KEY"),
            reasoning_effort=openai_reasoning_effort,
            reasoning_efforts=reasoning_efforts,
            codex_plugin_source_path=codex_plugin_source_path,
            python_path=python_path,
            **common,
        )
    raise AssertionError(f"unhandled provider mode: {mode}")


def provider_availability(
    *,
    claude_bin: str = "claude",
    codex_bin: str = "codex",
    codex_plugin_source_path: str | None = None,
) -> dict[str, Any]:
    plugin_path = Path(codex_plugin_source_path or DEFAULT_CODEX_PLUGIN_SOURCE).expanduser()
    plugin_exists = (plugin_path / ".codex-plugin" / "plugin.json").exists()
    rows = []
    for mode in ProviderMode:
        enabled = False
        reason = ""
        if mode == ProviderMode.CLAUDE_CODE_CLI:
            resolved = _resolve_executable(claude_bin)
            enabled = resolved is not None
            reason = "" if enabled else f"Claude binary not executable: {claude_bin}"
        elif mode == ProviderMode.CODEX_CLI:
            resolved = _resolve_executable(codex_bin)
            enabled = resolved is not None and plugin_exists
            if resolved is None:
                reason = f"Codex binary not executable: {codex_bin}"
            elif not plugin_exists:
                reason = f"Codex plugin source missing: {plugin_path}"
        elif mode == ProviderMode.ANTHROPIC_API:
            enabled = bool(os.environ.get("ANTHROPIC_API_KEY", "").strip())
            reason = "" if enabled else "ANTHROPIC_API_KEY is not configured"
        elif mode == ProviderMode.OPENAI_API:
            enabled = bool(os.environ.get("OPENAI_API_KEY", "").strip())
            reason = "" if enabled else "OPENAI_API_KEY is not configured"
        rows.append(
            {
                "mode": mode.value,
                "label": provider_label(mode),
                "enabled": enabled,
                "reason": reason,
            }
        )
    return {
        "schema_version": 1,
        "default": ProviderMode.CLAUDE_CODE_CLI.value,
        "codex_plugin_source_path": str(plugin_path),
        "providers": rows,
    }


def _resolve_executable(path_or_name: str) -> str | None:
    value = (path_or_name or "").strip()
    if not value:
        return None
    path = Path(value).expanduser()
    if path.is_absolute() or "/" in value:
        return str(path) if os.access(path, os.X_OK) else None
    return shutil.which(value)
