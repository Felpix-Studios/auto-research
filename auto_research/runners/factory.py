"""Runner factory and provider availability helpers."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from auto_research.claude_runner import ClaudeRunner
from auto_research.plugin_bundle import (
    PluginBundleInfo,
    PluginSourceMode,
    resolve_plugin_bundle,
    validate_plugin_bundle,
)
from auto_research.runners.anthropic_api import AnthropicAPIRunner
from auto_research.runners.base import ProviderMode, normalize_provider_mode, provider_label
from auto_research.runners.codex_cli import CodexCLIRunner
from auto_research.runners.openai_api import OpenAIAPIRunner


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
    budget_mode: str = "caffeinated-post-doc",
    model_overrides: dict[str, str | None] | None = None,
    codex_plugin_source_path: str | None = None,
    plugin_source_mode: str | PluginSourceMode = PluginSourceMode.BUNDLED,
    installed_plugin_path: str | None = None,
    plugin_bundle_info: PluginBundleInfo | None = None,
    python_path: str | None = None,
    cancellation_requested: Any | None = None,
    on_child_start: Any | None = None,
    on_child_exit: Any | None = None,
) -> Any:
    mode = normalize_provider_mode(provider_mode)
    if codex_plugin_source_path and installed_plugin_path is None:
        installed_plugin_path = codex_plugin_source_path
        plugin_source_mode = PluginSourceMode.INSTALLED
    bundle = plugin_bundle_info or resolve_plugin_bundle(plugin_source_mode, installed_plugin_path)
    common = dict(
        ingest_model=ingest_model,
        reasoning_model=reasoning_model,
        plugin_model=plugin_model,
        analysis_model=analysis_model,
        writing_model=writing_model,
        cancellation_requested=cancellation_requested,
        on_child_start=on_child_start,
        on_child_exit=on_child_exit,
        plugin_bundle_info=bundle,
    )
    cli_common = dict(common, budget_mode=budget_mode, model_overrides=model_overrides)
    if mode == ProviderMode.CLAUDE_CODE_CLI:
        return ClaudeRunner(claude_bin, **cli_common)
    if mode == ProviderMode.CODEX_CLI:
        return CodexCLIRunner(
            codex_bin,
            codex_model=codex_model,
            reasoning_efforts=reasoning_efforts,
            **cli_common,
        )
    if mode == ProviderMode.ANTHROPIC_API:
        return AnthropicAPIRunner(
            api_key=os.environ.get("ANTHROPIC_API_KEY"),
            python_path=python_path,
            **common,
        )
    if mode == ProviderMode.OPENAI_API:
        return OpenAIAPIRunner(
            api_key=os.environ.get("OPENAI_API_KEY"),
            reasoning_effort=openai_reasoning_effort,
            reasoning_efforts=reasoning_efforts,
            python_path=python_path,
            **common,
        )
    raise AssertionError(f"unhandled provider mode: {mode}")


def provider_availability(
    *,
    claude_bin: str = "claude",
    codex_bin: str = "codex",
    codex_plugin_source_path: str | None = None,
    plugin_source_mode: str | PluginSourceMode = PluginSourceMode.BUNDLED,
    installed_plugin_path: str | None = None,
) -> dict[str, Any]:
    if codex_plugin_source_path and installed_plugin_path is None:
        installed_plugin_path = codex_plugin_source_path
        plugin_source_mode = PluginSourceMode.INSTALLED
    bundle = resolve_plugin_bundle(plugin_source_mode, installed_plugin_path)
    issues = validate_plugin_bundle(bundle.root)
    plugin_exists = not any(issue.severity == "error" for issue in issues)
    rows = []
    for mode in ProviderMode:
        enabled = False
        reason = ""
        if mode == ProviderMode.CLAUDE_CODE_CLI:
            resolved = _resolve_executable(claude_bin)
            enabled = resolved is not None and plugin_exists
            if resolved is None:
                reason = f"Claude binary not executable: {claude_bin}"
            elif not plugin_exists:
                reason = f"Plugin bundle invalid: {bundle.root}"
        elif mode == ProviderMode.CODEX_CLI:
            resolved = _resolve_executable(codex_bin)
            enabled = resolved is not None and plugin_exists
            if resolved is None:
                reason = f"Codex binary not executable: {codex_bin}"
            elif not plugin_exists:
                reason = f"Plugin bundle invalid: {bundle.root}"
        elif mode == ProviderMode.ANTHROPIC_API:
            has_key = bool(os.environ.get("ANTHROPIC_API_KEY", "").strip())
            enabled = has_key and plugin_exists
            if not has_key:
                reason = "ANTHROPIC_API_KEY is not configured"
            elif not plugin_exists:
                reason = f"Plugin bundle invalid: {bundle.root}"
        elif mode == ProviderMode.OPENAI_API:
            has_key = bool(os.environ.get("OPENAI_API_KEY", "").strip())
            enabled = has_key and plugin_exists
            if not has_key:
                reason = "OPENAI_API_KEY is not configured"
            elif not plugin_exists:
                reason = f"Plugin bundle invalid: {bundle.root}"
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
        "plugin_source_mode": bundle.source_mode.value,
        "requested_plugin_source_mode": (bundle.requested_source_mode or bundle.source_mode).value,
        "plugin_source_path": str(bundle.root),
        "plugin_version": bundle.version,
        "plugin_tree_hash": bundle.tree_hash,
        "plugin_fallback_reason": bundle.fallback_reason,
        "plugin_issues": [issue.__dict__ for issue in issues],
        "codex_plugin_source_path": str(bundle.root),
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
