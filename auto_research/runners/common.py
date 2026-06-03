"""Shared helpers for non-Claude-Code runners."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from auto_research.events import utcnow_iso
from auto_research.json_utils import extract_first_json_object
from auto_research.runners.base import (
    RunnerJSONError,
    RunnerProfile,
    RunnerResult,
    provider_label,
)
from auto_research.runtime import RunCancelled, atomic_write_json


def clean_model(value: str | None) -> str | None:
    value = (value or "").strip()
    return value or None


def safe_name(value: str) -> str:
    value = re.sub(r"[^A-Za-z0-9_.-]+", "_", value.strip())
    return value[:80] or "runner"


def classify_transient(exit_code: int, text: str) -> str | None:
    if exit_code == 0:
        return None
    lower = text.lower()
    if "idle timeout" in lower or "timed out" in lower:
        return "idle_timeout"
    if "overloaded" in lower or " 529" in lower or "overloaded_error" in lower:
        return "overloaded"
    if "rate_limit" in lower or "rate limit" in lower or " 429" in lower:
        return "rate_limit"
    if any(s in lower for s in ("econnreset", "connection reset", "socket hang up", "etimedout")):
        return "network"
    if any(s in lower for s in (" 500", " 502", " 503", " 504", "server_error")):
        return "server_error"
    return None


def retry_decision(transient_class: str | None, attempt: int) -> tuple[bool, float]:
    policy: dict[str, tuple[int, tuple[float, ...]]] = {
        "idle_timeout": (1, (30.0,)),
        "overloaded": (2, (30.0, 90.0)),
        "rate_limit": (2, (60.0, 180.0)),
        "network": (2, (5.0, 30.0)),
        "server_error": (2, (15.0, 60.0)),
    }
    if transient_class not in policy:
        return False, 0.0
    max_retries, backoffs = policy[transient_class]
    if attempt > max_retries:
        return False, 0.0
    return True, backoffs[min(attempt - 1, len(backoffs) - 1)]


class BasicProfileMixin:
    provider: str

    def __init_models__(
        self,
        *,
        ingest_model: str | None = None,
        reasoning_model: str | None = None,
        plugin_model: str | None = None,
        analysis_model: str | None = None,
        writing_model: str | None = None,
        default_model: str | None = None,
        reasoning_efforts: dict[str, str] | None = None,
    ) -> None:
        self.ingest_model = clean_model(ingest_model)
        self.reasoning_model = clean_model(reasoning_model)
        self.plugin_model = clean_model(plugin_model)
        self.analysis_model = clean_model(analysis_model)
        self.writing_model = clean_model(writing_model)
        self.default_model = clean_model(default_model)
        self.reasoning_efforts = {
            clean_key: clean_value
            for key, value in (reasoning_efforts or {}).items()
            if (clean_key := clean_model(key)) and (clean_value := clean_model(value))
        }

    def profile(self, name: str | RunnerProfile | Any | None) -> RunnerProfile:
        if isinstance(name, RunnerProfile):
            return name
        model = None
        profile_name = str(name or "plugin_skill")
        if profile_name == "structured_ingest":
            model = self.ingest_model or self.reasoning_model or self.default_model
        elif profile_name == "structured_reasoning":
            model = self.reasoning_model or self.default_model
        elif profile_name == "plugin_analysis":
            model = self.analysis_model or self.plugin_model or self.default_model
        elif profile_name == "plugin_writing":
            model = self.writing_model or self.plugin_model or self.default_model
        else:
            model = self.plugin_model or self.default_model
            profile_name = getattr(name, "name", profile_name)
        system_prompt = getattr(name, "system_prompt", None)
        return RunnerProfile(
            name=profile_name,
            model=clean_model(model),
            reasoning_effort=self._reasoning_effort_for(profile_name),
            system_prompt=system_prompt,
        )

    def _reasoning_effort_for(self, profile_name: str) -> str | None:
        effort = self.reasoning_efforts.get(profile_name)
        if effort:
            return effort
        if profile_name.startswith("plugin_"):
            return self.reasoning_efforts.get("plugin_skill")
        return None


class TraceMixin:
    provider: str
    provider_label: str

    def _next_trace_dir(self, workspace: Path, emit: Any | None, stage: str | None, attempt: int) -> Path | None:
        if emit is None:
            return None
        run_id = str(getattr(emit, "run_id", None) or "no-run")
        suffix = f"_retry{attempt - 1}" if attempt > 1 else ""
        root = Path(workspace) / "traces" / run_id
        root.mkdir(parents=True, exist_ok=True)
        existing = []
        for path in root.iterdir():
            if path.is_dir():
                match = re.match(r"^(\d+)_", path.name)
                if match:
                    existing.append(int(match.group(1)))
        seq = max(existing, default=0) + 1
        trace_dir = root / f"{seq:04d}_{safe_name(stage or self.provider)}{suffix}"
        while trace_dir.exists():
            seq += 1
            trace_dir = root / f"{seq:04d}_{safe_name(stage or self.provider)}{suffix}"
        trace_dir.mkdir(parents=True, exist_ok=True)
        return trace_dir

    def _emit_started(
        self,
        emit: Any | None,
        *,
        stage: str | None,
        profile: RunnerProfile,
        prompt: str,
        prompt_path: str | None,
        trace_path: str | None,
        attempt: int,
    ) -> None:
        if emit is None:
            return
        emit.emit(
            "claude_call_started",
            stage=stage,
            profile=profile.name,
            provider=self.provider,
            provider_label=self.provider_label,
            model=profile.model,
            reasoning_effort=profile.reasoning_effort,
            route_key=profile.route_key,
            prompt_preview=prompt[:200] + ("..." if len(prompt) > 200 else ""),
            prompt_chars=len(prompt),
            prompt_path=prompt_path,
            trace_path=trace_path,
            attempt=attempt if attempt > 1 else None,
        )
        self._write_live_activity(
            Path(getattr(emit, "jsonl_path", Path("."))).parent if getattr(emit, "jsonl_path", None) else Path("."),
            run_id=str(getattr(emit, "run_id", "") or ""),
            stage=stage,
            trace_path=trace_path,
            active=True,
            attempt=attempt if attempt > 1 else None,
        )

    def _emit_finished(
        self,
        emit: Any | None,
        *,
        result: RunnerResult,
        stage: str | None,
        profile: RunnerProfile,
        trace_path: str | None,
        prompt_path: str | None,
        assistant_text_path: str | None,
        result_text_path: str | None,
        attempt: int,
        stream_path: str | None = None,
    ) -> None:
        if emit is None:
            return
        emit.emit(
            "claude_call_finished",
            stage=stage,
            exit_code=result.exit_code,
            duration_s=round(result.duration_s, 2),
            cost_usd=result.cost_usd,
            tokens_in=result.tokens_in,
            tokens_out=result.tokens_out,
            cache_read_tokens=result.cache_read_tokens,
            cache_creation_tokens=result.cache_creation_tokens,
            reasoning_output_tokens=result.reasoning_output_tokens,
            web_search_requests=result.web_search_requests,
            cost_kind=result.cost_kind,
            billing_mode=result.billing_mode,
            api_rate_estimate_usd=result.api_rate_estimate_usd,
            provider_reported_cost_usd=result.provider_reported_cost_usd,
            profile=profile.name,
            provider=self.provider,
            provider_label=self.provider_label,
            model=profile.model,
            reasoning_effort=profile.reasoning_effort,
            route_key=profile.route_key,
            model_usage=result.model_usage,
            raw_model_usage=result.raw_model_usage,
            price_source=result.price_source,
            price_source_url=result.price_source_url,
            price_checked_at=result.price_checked_at,
            structured_output_seen=result.structured_output is not None,
            timed_out=result.transient_class == "idle_timeout",
            transient_class=result.transient_class,
            attempt=attempt if attempt > 1 else None,
            session_id=result.session_id,
            trace_path=trace_path,
            prompt_path=prompt_path,
            stream_path=stream_path,
            assistant_text_path=assistant_text_path,
            result_text_path=result_text_path,
            tool_calls=_result_tool_calls(result),
            text_events=1 if result.assistant_text else 0,
            subagents=0,
        )
        workspace = Path(getattr(emit, "jsonl_path", Path("."))).parent if getattr(emit, "jsonl_path", None) else Path(".")
        self._write_live_activity(
            workspace,
            run_id=str(getattr(emit, "run_id", "") or ""),
            stage=stage,
            trace_path=trace_path,
            active=False,
            attempt=attempt if attempt > 1 else None,
        )

    def _write_live_activity(
        self,
        workspace: Path,
        *,
        run_id: str,
        stage: str | None,
        trace_path: str | None,
        active: bool,
        started_at: str | None = None,
        elapsed_s: float = 0.0,
        tool_calls: int = 0,
        last_tool_name: str = "",
        last_tool_preview: str = "",
        last_text_excerpt: str = "",
        attempt: int | None = None,
    ) -> None:
        if not workspace or workspace == Path("."):
            return
        target = workspace / "control" / "live_activity.json"
        payload = {
            "schema_version": 1,
            "active": active,
            "run_id": run_id,
            "stage": stage,
            "started_at": started_at or utcnow_iso(),
            "elapsed_s": elapsed_s,
            "tool_calls": tool_calls,
            "last_tool_name": last_tool_name or None,
            "last_tool_preview": last_tool_preview or None,
            "last_text_excerpt": last_text_excerpt or None,
            "attempt": attempt,
            "trace_path": trace_path,
            "provider": self.provider,
            "provider_label": self.provider_label,
        }
        atomic_write_json(target, payload)
        root = _analysis_root_workspace(workspace)
        if root is not None:
            mirrored = {**payload, "staging_path": str(workspace)}
            mirror_target = root / "control" / "live_activity.json"
            atomic_write_json(mirror_target, mirrored)


def result_from_text(
    *,
    provider: str,
    text: str,
    profile: RunnerProfile,
    duration_s: float,
    exit_code: int = 0,
    stderr: str = "",
    tokens_in: int = 0,
    tokens_out: int = 0,
    cost_usd: float = 0.0,
    cache_read_tokens: int = 0,
    cache_creation_tokens: int = 0,
    reasoning_output_tokens: int = 0,
    web_search_requests: int = 0,
    cost_kind: str = "unavailable",
    billing_mode: str = "unknown",
    api_rate_estimate_usd: float = 0.0,
    provider_reported_cost_usd: float | None = None,
    model_usage: dict[str, Any] | None = None,
    raw_model_usage: dict[str, Any] | None = None,
    price_source: str = "",
    price_source_url: str = "",
    price_checked_at: str = "",
    trace_path: str | None = None,
    structured_output: dict[str, Any] | None = None,
    all_events: list[dict] | None = None,
    session_id: str = "",
) -> RunnerResult:
    transient = classify_transient(exit_code, "\n".join([text, stderr]))
    return RunnerResult(
        exit_code=exit_code,
        cost_usd=cost_usd,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cache_read_tokens=cache_read_tokens,
        cache_creation_tokens=cache_creation_tokens,
        reasoning_output_tokens=reasoning_output_tokens,
        web_search_requests=web_search_requests,
        cost_kind=cost_kind,
        billing_mode=billing_mode,
        api_rate_estimate_usd=api_rate_estimate_usd,
        provider_reported_cost_usd=provider_reported_cost_usd,
        duration_s=duration_s,
        final_text=text,
        assistant_text=text,
        result_text=text,
        structured_output=structured_output,
        model_usage=model_usage or {},
        raw_model_usage=raw_model_usage or {},
        price_source=price_source,
        price_source_url=price_source_url,
        price_checked_at=price_checked_at,
        profile=profile.name,
        is_error=exit_code != 0,
        errors=[stderr] if stderr and exit_code != 0 else [],
        session_id=session_id,
        all_events=all_events or [],
        stderr=stderr,
        transient_class=transient,
        trace_path=trace_path,
        provider=provider,
        provider_label=provider_label(provider),
        model=profile.model,
        reasoning_effort=profile.reasoning_effort,
        route_key=profile.route_key,
    )


def _result_tool_calls(result: RunnerResult) -> int:
    if isinstance(result.raw_model_usage, dict):
        try:
            return int(result.raw_model_usage.get("tool_calls", 0) or 0)
        except (TypeError, ValueError):
            return 0
    if isinstance(result.model_usage, dict):
        try:
            return int(result.model_usage.get("tool_calls", 0) or 0)
        except (TypeError, ValueError):
            return 0
    return 0


def _analysis_root_workspace(workspace: Path) -> Path | None:
    parts = workspace.parts
    if len(parts) >= 3 and parts[-3:-1] == (".auto_research_cache", "analysis_staging"):
        return workspace.parents[2]
    return None


def raise_if_cancelled(callback: Any | None) -> None:
    if callback is None:
        return
    try:
        if callback():
            raise RunCancelled("run cancelled")
    except RunCancelled:
        raise
    except Exception:
        return


def run_json_from_text(result: RunnerResult) -> dict[str, Any]:
    if result.exit_code != 0 or result.is_error:
        detail = "; ".join(result.errors) or result.stderr.strip() or result.final_text[:300]
        raise RunnerJSONError(f"{result.provider_label} JSON call failed: {detail}", result)
    if result.structured_output is not None:
        return result.structured_output
    try:
        return extract_first_json_object(result.final_text)
    except Exception as e:
        raise RunnerJSONError(f"could not parse JSON: {e}", result) from e


def model_from_env(default: str, *names: str) -> str:
    for name in names:
        value = clean_model(os.environ.get(name))
        if value:
            return value
    return default
