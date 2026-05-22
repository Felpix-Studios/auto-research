"""Subprocess wrapper around `claude --print --output-format stream-json`.

The runner owns stage-specific invocation profiles:
- structured stages use schema-backed output with isolated tools/MCPs;
- plugin stages keep Claude Code plugin support enabled, with optional analysis/writing model roles;
- startup inspection reads the CLI init event before any expensive stage work.

Cost and token accounting are read from Claude Code's own stream-json events.
"""

from __future__ import annotations

import json
import os
import re
import selectors
import shutil
import signal
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from auto_research.agent_routing import AgentRoute, route_for
from auto_research.claude_profiles import (
    ClaudeInvocationProfile,
    plugin_skill,
    structured_ingest,
    structured_reasoning,
)
from auto_research.context_builder import write_registered_context_ledger
from auto_research.events import EventDetail, utcnow_iso
from auto_research.json_utils import extract_first_json_object
from auto_research.plugin_bundle import (
    PluginBundleInfo,
    PluginSourceMode,
    load_stage_plugin_context,
    validate_plugin_bundle,
)
from auto_research.runners.base import ProviderMode, provider_label
from auto_research.runtime import RunCancelled
from auto_research.stage_policy import (
    CLAUDE_IDLE_TIMEOUT_S,
    DEFAULT_CLAUDE_WALL_TIMEOUT_S,
    STRUCTURED_CLAUDE_WALL_TIMEOUT_S,
)
from auto_research.usage_accounting import (
    PRICE_CHECKED_AT,
    PRICE_SOURCE,
    PRICE_SOURCE_URL,
    BillingMode,
    CostKind,
    account_model_usage_map,
)

if TYPE_CHECKING:
    from auto_research.events import EventEmitter


@dataclass
class ClaudeResult:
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
    provider_label: str = provider_label(ProviderMode.CLAUDE_CODE_CLI)
    model: str | None = None
    reasoning_effort: str | None = None
    route_key: str | None = None


class ClaudeJSONError(RuntimeError):
    def __init__(self, message: str, result: ClaudeResult) -> None:
        super().__init__(message)
        self.result = result


class TransientStageError(RuntimeError):
    """A claude invocation failed with a known transient class after retries were exhausted.

    Stages raise this instead of a plain RuntimeError when the underlying ClaudeResult
    carries a recognized transient_class. The orchestrator uses it to mark the error
    event with suggested_action="resume" so the UI can offer the right next step.
    """

    def __init__(self, stage: str, transient_class: str, result: ClaudeResult) -> None:
        super().__init__(
            f"{stage} claude exited {result.exit_code} (transient: {transient_class})"
        )
        self.stage = stage
        self.transient_class = transient_class
        self.result = result


class _IdleTimeoutInternal(Exception):
    """Raised inside the stdout loop when no bytes have arrived for idle_timeout_s."""


# Retry policy keyed by transient class. (max_retries, backoff_seconds_per_attempt)
_RETRY_POLICY: dict[str, tuple[int, tuple[float, ...]]] = {
    "idle_timeout":       (1, (30.0,)),
    "idle_timeout_local": (1, (30.0,)),
    "overloaded":         (2, (30.0, 90.0)),
    "rate_limit":         (2, (60.0, 180.0)),
    "network":            (2, (5.0, 30.0)),
    "server_error":       (2, (15.0, 60.0)),
}
_SKIP_PERMISSIONS_FLAG = "--dangerously-skip-permissions"
CLAUDE_REQUIRED_SKILLS = {
    "lit-review",
    "data-finder",
    "data-analysis",
    "review-r",
    "write-paper",
    "quality-gate",
    "review-paper",
    "revise-paper",
    "proofread",
    "validate-bib",
}


def _classify_transient(
    exit_code: int,
    result_text: str,
    stream_lines: list[str],
    stderr: str,
) -> str | None:
    """Inspect a failed claude invocation's output for known transient error signatures.

    Returns the transient class name or None for semantic/unknown failures. Only call
    after the subprocess has exited non-zero or set is_error; clean exits return None.
    """
    if exit_code == 0:
        return None
    haystack = "\n".join([result_text or "", stderr or "", *(stream_lines or [])])
    lower = haystack.lower()
    if "stream idle timeout" in lower:
        return "idle_timeout"
    if "overloaded" in lower or " 529" in lower or '"status":529' in lower:
        return "overloaded"
    if (
        "rate_limit" in lower
        or "rate limit" in lower
        or " 429" in lower
        or '"status":429' in lower
    ):
        return "rate_limit"
    if any(s in lower for s in ("econnreset", "connection reset", "socket hang up", "etimedout")):
        return "network"
    if any(s in lower for s in (" 500 ", " 502 ", " 503 ", " 504 ")):
        return "server_error"
    return None


def _retry_decision(transient_class: str | None, attempt: int) -> tuple[bool, float]:
    """Return (should_retry, backoff_seconds) for a given transient_class and 1-based attempt."""
    if transient_class is None:
        return False, 0.0
    policy = _RETRY_POLICY.get(transient_class)
    if policy is None:
        return False, 0.0
    max_retries, backoffs = policy
    if attempt > max_retries:
        return False, 0.0
    backoff = backoffs[min(attempt - 1, len(backoffs) - 1)]
    return True, backoff


def _summarize_tool_input(tool_input: dict[str, Any] | Any) -> str:
    """Compact preview of a tool_use's input. Picks a recognized key when available."""
    if not isinstance(tool_input, dict):
        return ""
    preferred_keys = (
        "file_path",
        "path",
        "pattern",
        "command",
        "query",
        "url",
        "description",
        "subagent_type",
    )
    for key in preferred_keys:
        v = tool_input.get(key)
        if v:
            return f"{key}={str(v)[:100]}"
    try:
        return json.dumps(tool_input, separators=(",", ":"))[:120]
    except (TypeError, ValueError):
        return ""


def _excerpt(text: str, limit: int = 160) -> str:
    """One-line excerpt of arbitrary assistant text, collapsing whitespace."""
    if not text:
        return ""
    return " ".join(text.split())[:limit]


def require_clean_exit(result: ClaudeResult, stage: str) -> None:
    """Stage helper: raise on a non-zero claude exit, preferring TransientStageError when applicable."""
    if result.exit_code == 0:
        return
    if result.transient_class is not None:
        raise TransientStageError(stage, result.transient_class, result)
    raise RuntimeError(f"{stage} claude exited {result.exit_code}")


class ClaudeRunner:
    def __init__(
        self,
        claude_bin: str = "claude",
        min_interval_s: float | None = None,
        ingest_model: str | None = None,
        reasoning_model: str | None = None,
        plugin_model: str | None = None,
        analysis_model: str | None = None,
        writing_model: str | None = None,
        budget_mode: str = "caffeinated-post-doc",
        model_overrides: dict[str, str | None] | None = None,
        plugin_bundle_info: PluginBundleInfo | None = None,
        cancellation_requested: Callable[[], bool] | None = None,
        on_child_start: Callable[[int, str | None], None] | None = None,
        on_child_exit: Callable[[], None] | None = None,
    ) -> None:
        self.claude_bin = claude_bin
        self.ingest_model = ingest_model
        self.reasoning_model = reasoning_model
        self.plugin_model = plugin_model
        self.analysis_model = analysis_model
        self.writing_model = writing_model
        self.budget_mode = budget_mode
        self.model_overrides = {
            key: value
            for key, value in (model_overrides or {}).items()
            if (value or "").strip()
        }
        self.plugin_bundle_info = plugin_bundle_info
        self.provider = ProviderMode.CLAUDE_CODE_CLI.value
        self.provider_label = provider_label(self.provider)
        self.cancellation_requested = cancellation_requested
        self.on_child_start = on_child_start
        self.on_child_exit = on_child_exit
        if min_interval_s is None:
            min_interval_s = float(os.environ.get("AUTO_RESEARCH_CLAUDE_MIN_INTERVAL_S", "1.0"))
        self.min_interval_s = max(0.0, min_interval_s)
        self._last_started_at: float | None = None
        self._trace_sequence = 0

    def profile(self, name: str | ClaudeInvocationProfile | None) -> ClaudeInvocationProfile:
        if isinstance(name, ClaudeInvocationProfile):
            return name
        if name == "structured_ingest":
            return structured_ingest(self.ingest_model)
        if name == "structured_reasoning":
            return structured_reasoning(self.reasoning_model)
        if name == "plugin_analysis":
            return plugin_skill(self.analysis_model)
        if name == "plugin_writing":
            return plugin_skill(self.writing_model)
        return plugin_skill(self.plugin_model)

    @staticmethod
    def _sanitize_prompt(prompt: str) -> str:
        # subprocess argv cannot contain NUL bytes. PDF text extraction can emit them.
        return prompt.replace("\x00", "")

    def _wait_until_ready(self) -> None:
        if self.min_interval_s <= 0 or self._last_started_at is None:
            return
        elapsed = time.time() - self._last_started_at
        delay_s = self.min_interval_s - elapsed
        if delay_s > 0:
            time.sleep(delay_s)

    def _build_cmd(
        self,
        workspace: Path,
        profile: str | ClaudeInvocationProfile | None = None,
        json_schema: dict[str, Any] | None = None,
        stage: str | None = None,
    ) -> tuple[list[str], ClaudeInvocationProfile, AgentRoute]:
        active_profile = self.profile(profile)
        direct_profile_model = active_profile.model if isinstance(profile, ClaudeInvocationProfile) else None
        route = route_for(
            self.provider,
            self.budget_mode,
            stage,
            active_profile.name,
            overrides=self.model_overrides,
            profile_model=direct_profile_model,
        )
        cmd = [
            self.claude_bin,
            _SKIP_PERMISSIONS_FLAG,
            "--print",
            "--output-format", "stream-json",
            "--verbose",
            "--permission-mode", active_profile.permission_mode,
            "--no-session-persistence",
        ]
        if active_profile.add_workspace_dir:
            cmd += ["--add-dir", str(workspace)]
        if active_profile.setting_sources:
            cmd += ["--setting-sources", active_profile.setting_sources]
        if active_profile.tools is not None:
            cmd += ["--tools", active_profile.tools]
        if active_profile.strict_empty_mcp:
            cmd += ["--mcp-config", '{"mcpServers":{}}', "--strict-mcp-config"]
        if active_profile.system_prompt:
            cmd += ["--system-prompt", active_profile.system_prompt]
        if route.model:
            cmd += ["--model", route.model]
        if route.reasoning_effort:
            cmd += ["--effort", route.reasoning_effort]
        if active_profile.exclude_dynamic_system_prompt_sections:
            cmd.append("--exclude-dynamic-system-prompt-sections")
        if json_schema is not None:
            cmd += ["--json-schema", json.dumps(json_schema, separators=(",", ":"))]
        return cmd, active_profile, route

    def _next_trace_dir(
        self,
        workspace: Path,
        emit: EventEmitter | None,
        stage: str | None,
        attempt: int = 1,
    ) -> Path | None:
        if emit is None:
            return None
        run_id = str(getattr(emit, "run_id", None) or "no-run")
        safe_stage = _safe_name(stage or "claude")
        suffix = f"_retry{attempt - 1}" if attempt > 1 else ""
        root = workspace / "traces" / run_id
        root.mkdir(parents=True, exist_ok=True)
        existing: list[int] = []
        for path in root.iterdir():
            if not path.is_dir():
                continue
            match = re.match(r"^(\d+)_", path.name)
            if match:
                existing.append(int(match.group(1)))
        self._trace_sequence = max([self._trace_sequence, *existing], default=0) + 1
        trace_dir = root / f"{self._trace_sequence:04d}_{safe_stage}{suffix}"
        while trace_dir.exists():
            self._trace_sequence += 1
            trace_dir = root / f"{self._trace_sequence:04d}_{safe_stage}{suffix}"
        trace_dir.mkdir(parents=True, exist_ok=True)
        return trace_dir

    def inspect_startup(
        self,
        workspace: Path,
        timeout_s: int = 20,
        profile: str | ClaudeInvocationProfile | None = None,
    ) -> ClaudeResult:
        if self.plugin_bundle_info is not None and (
            self.plugin_bundle_info.source_mode == PluginSourceMode.BUNDLED
        ):
            return self._inspect_bundled_startup(workspace, profile)
        cmd, active_profile, route = self._build_cmd(workspace, profile=profile, stage="plugin_health")
        t0 = time.time()
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=str(workspace),
            start_new_session=True,
        )
        self._notify_child_start(proc, None)
        if proc.stdin is not None:
            proc.stdin.write("Startup health check. No substantive response is needed.")
            proc.stdin.close()
        all_events: list[dict] = []
        slash_commands: list[str] | None = None
        plugins: list[dict] | None = None
        claude_version = ""
        selector = selectors.DefaultSelector()
        assert proc.stdout is not None
        selector.register(proc.stdout, selectors.EVENT_READ)
        deadline = time.time() + timeout_s
        try:
            while time.time() < deadline:
                self._raise_if_cancelled(proc)
                events = selector.select(timeout=max(0.0, deadline - time.time()))
                if not events:
                    break
                line = proc.stdout.readline()
                if not line:
                    if proc.poll() is not None:
                        break
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                all_events.append(ev)
                if ev.get("type") == "system" and ev.get("subtype") == "init":
                    claude_version = str(ev.get("claude_code_version", "") or "")
                    if isinstance(ev.get("slash_commands"), list):
                        slash_commands = [str(x) for x in ev.get("slash_commands", [])]
                    if isinstance(ev.get("plugins"), list):
                        plugins = [p for p in ev.get("plugins", []) if isinstance(p, dict)]
                    break
        finally:
            selector.close()
            if proc.poll() is None:
                _terminate_process_group(proc, signal.SIGTERM)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    _terminate_process_group(proc, signal.SIGKILL)
                    proc.wait(timeout=5)
            self._notify_child_exit()
        stderr_text = ""
        if proc.stderr is not None:
            stderr_text = proc.stderr.read() or ""
        return ClaudeResult(
            exit_code=0 if slash_commands is not None else (proc.returncode or -1),
            duration_s=time.time() - t0,
            claude_version=claude_version,
            profile=active_profile.name,
            slash_commands=slash_commands,
            plugins=plugins,
            all_events=all_events,
            stderr=stderr_text,
            provider=self.provider,
            provider_label=self.provider_label,
            model=route.model,
            reasoning_effort=route.reasoning_effort,
            route_key=route.route_key,
        )

    def run(
        self,
        prompt: str,
        workspace: Path,
        timeout_s: int | None = DEFAULT_CLAUDE_WALL_TIMEOUT_S,
        emit: EventEmitter | None = None,
        stage: str | None = None,
        profile: str | ClaudeInvocationProfile | None = None,
        json_schema: dict[str, Any] | None = None,
        idle_timeout_s: float | None = float(CLAUDE_IDLE_TIMEOUT_S),
        max_retries: int = 2,
    ) -> ClaudeResult:
        prompt = self._sanitize_prompt(prompt)
        prompt = self._rewrite_bundled_slash_prompt(prompt, stage)
        cmd, active_profile, route = self._build_cmd(
            workspace,
            profile=profile,
            json_schema=json_schema,
            stage=stage,
        )

        attempt = 1
        while True:
            result, trace_path = self._invoke_once(
                cmd=cmd,
                active_profile=active_profile,
                route=route,
                prompt=prompt,
                workspace=workspace,
                timeout_s=timeout_s,
                emit=emit,
                stage=stage,
                idle_timeout_s=idle_timeout_s,
                attempt=attempt,
            )
            should_retry, backoff = _retry_decision(result.transient_class, attempt)
            if not should_retry or attempt >= max_retries + 1:
                return result
            if emit is not None:
                emit.emit(
                    "claude_retry",
                    stage=stage,
                    attempt=attempt,
                    transient_class=result.transient_class,
                    prev_trace_path=trace_path or None,
                    backoff_s=backoff,
                )
            self._sleep_with_cancel(backoff)
            attempt += 1

    def _inspect_bundled_startup(
        self,
        workspace: Path,
        profile: str | ClaudeInvocationProfile | None,
    ) -> ClaudeResult:
        active_profile = self.profile(profile or "plugin_skill")
        route = route_for(
            self.provider,
            self.budget_mode,
            "plugin_health",
            active_profile.name,
            overrides=self.model_overrides,
        )
        executable = _resolve_executable(self.claude_bin)
        issues = validate_plugin_bundle(self.plugin_bundle_info.root) if self.plugin_bundle_info else []
        errors = [issue.message for issue in issues if issue.severity == "error"]
        if executable is None:
            errors.append(f"Claude binary not executable: {self.claude_bin}")
        stderr = "\n".join(errors)
        return ClaudeResult(
            exit_code=0 if not errors else 1,
            profile="bundled_plugin_health",
            slash_commands=[f"social-science-research:{name}" for name in sorted(CLAUDE_REQUIRED_SKILLS)]
            if not errors
            else [],
            plugins=[
                {
                    "name": "social-science-research",
                    "source": str(self.plugin_bundle_info.root) if self.plugin_bundle_info else "",
                    "adapter": "bundled_prompt_adapter",
                }
            ]
            if not errors and self.plugin_bundle_info is not None
            else [],
            stderr=stderr,
            provider=self.provider,
            provider_label=self.provider_label,
            model=route.model,
            reasoning_effort=route.reasoning_effort,
            route_key=route.route_key,
        )

    def _rewrite_bundled_slash_prompt(self, prompt: str, stage: str | None) -> str:
        if self.plugin_bundle_info is None:
            return prompt
        if self.plugin_bundle_info.source_mode != PluginSourceMode.BUNDLED:
            return prompt
        stripped = prompt.lstrip()
        if not stripped.startswith("/"):
            return prompt
        first, _, rest = stripped.partition("\n")
        command, _, inline_args = first[1:].partition(" ")
        skill = command.strip()
        if skill not in CLAUDE_REQUIRED_SKILLS:
            return prompt
        arguments = (inline_args + ("\n" + rest if rest else "")).strip()
        context = load_stage_plugin_context(
            self.plugin_bundle_info,
            stage or skill.replace("-", "_"),
            provider_mode=self.provider,
        ).prompt_text
        return (
            f"{context}\n\n"
            "# AutoResearch Stage Request\n\n"
            f"Run the bundled Social Science Research skill `{skill}`.\n\n"
            f"Arguments:\n{arguments}\n\n"
            "Run non-interactively. Apply all permitted workspace edits directly. "
            "Do not ask follow-up questions; infer from workspace state where possible."
        )

    def _invoke_once(
        self,
        cmd: list[str],
        active_profile: ClaudeInvocationProfile,
        route: AgentRoute,
        prompt: str,
        workspace: Path,
        timeout_s: int | None,
        emit: EventEmitter | None,
        stage: str | None,
        idle_timeout_s: float | None,
        attempt: int,
    ) -> tuple[ClaudeResult, str]:
        trace_dir = self._next_trace_dir(workspace, emit, stage, attempt=attempt)
        prompt_path = ""
        trace_path = ""
        if trace_dir is not None:
            (trace_dir / "prompt.md").write_text(prompt)
            write_registered_context_ledger(prompt, trace_dir)
            prompt_path = (trace_dir / "prompt.md").relative_to(workspace).as_posix()
            trace_path = trace_dir.relative_to(workspace).as_posix()
        started_at_iso = utcnow_iso()
        if emit is not None:
            emit.emit(
                "claude_call_started",
                stage=stage,
                profile=active_profile.name,
                provider=self.provider,
                provider_label=self.provider_label,
                model=route.model,
                reasoning_effort=route.reasoning_effort,
                route_key=route.route_key,
                prompt_preview=prompt[:200] + ("…" if len(prompt) > 200 else ""),
                prompt_chars=len(prompt),
                prompt_path=prompt_path or None,
                trace_path=trace_path or None,
                attempt=attempt if attempt > 1 else None,
            )

        self._wait_until_ready()
        t0 = time.time()
        self._last_started_at = t0
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=str(workspace),
            start_new_session=True,
        )
        child_pid = proc.pid
        try:
            child_pgid: int | None = os.getpgid(proc.pid)
        except Exception:
            child_pgid = None
        self._notify_child_start(proc, stage)
        if proc.stdin is not None:
            try:
                proc.stdin.write(prompt)
                proc.stdin.close()
            except BrokenPipeError:
                pass

        all_events: list[dict] = []
        provider_reported_cost_usd: float | None = None
        tokens_in = 0
        tokens_out = 0
        cache_read_tokens = 0
        cache_creation_tokens = 0
        reasoning_output_tokens = 0
        web_search_requests = 0
        assistant_chunks: list[str] = []
        result_text = ""
        structured_output: dict[str, Any] | None = None
        model_usage: dict[str, Any] = {}
        claude_version = ""
        is_error = False
        errors: list[str] = []
        slash_commands: list[str] | None = None
        plugins: list[dict] | None = None
        session_id = ""
        timed_out = False
        idle_timed_out = False
        raw_stream_lines: list[str] = []

        # Throttled mid-call progress so the UI can show what claude is doing for
        # long-running stages instead of dead air. State persists across events
        # via the closure dict.
        mid_call_state: dict[str, Any] = {
            "tool_calls": 0,
            "last_progress_at": t0,
            "last_text_at": 0.0,
            "progress_interval_s": 15.0,
            "text_interval_s": 10.0,
            "live_interval_s": 5.0,
            "last_live_at": 0.0,
            "tool_name_by_id": {},
            "last_tool_name": "",
            "last_tool_preview": "",
            "last_text_excerpt": "",
            "text_events": 0,
            "subagents": 0,
            "last_stream_at": started_at_iso,
            "last_stream_event_type": "",
        }
        attempt_field = attempt if attempt > 1 else None

        def write_live_activity(force: bool = False, active: bool = True) -> None:
            if emit is None:
                return
            now = time.time()
            if active and not force and now - mid_call_state["last_live_at"] < mid_call_state["live_interval_s"]:
                return
            mid_call_state["last_live_at"] = now
            _write_live_activity(
                workspace,
                run_id=str(getattr(emit, "run_id", "") or ""),
                stage=stage,
                started_at=started_at_iso,
                elapsed_s=round(now - t0, 1),
                tool_calls=int(mid_call_state["tool_calls"]),
                last_tool_name=str(mid_call_state["last_tool_name"]),
                last_tool_preview=str(mid_call_state["last_tool_preview"]),
                last_text_excerpt=str(mid_call_state["last_text_excerpt"]),
                attempt=attempt_field,
                trace_path=trace_path or None,
                active=active,
            )

        write_live_activity(force=True)

        def emit_progress_if_due() -> None:
            if emit is None:
                return
            now = time.time()
            if now - mid_call_state["last_progress_at"] < mid_call_state["progress_interval_s"]:
                return
            mid_call_state["last_progress_at"] = now
            emit.emit(
                "claude_progress",
                detail=EventDetail.TRACE_ONLY,
                stage=stage,
                elapsed_s=round(now - t0, 1),
                tool_calls=mid_call_state["tool_calls"],
                text_chars=sum(len(c) for c in assistant_chunks),
                attempt=attempt_field,
            )
            write_live_activity(force=True)

        def handle_event(ev: dict[str, Any]) -> None:
            nonlocal provider_reported_cost_usd
            nonlocal tokens_in
            nonlocal tokens_out
            nonlocal cache_read_tokens
            nonlocal cache_creation_tokens
            nonlocal reasoning_output_tokens
            nonlocal web_search_requests
            nonlocal result_text
            nonlocal structured_output
            nonlocal model_usage
            nonlocal claude_version
            nonlocal is_error
            nonlocal errors
            nonlocal slash_commands
            nonlocal plugins
            nonlocal session_id

            ev_type = ev.get("type")
            if ev_type == "result":
                provider_reported_cost_usd = float(ev.get("total_cost_usd", 0.0) or 0.0)
                is_error = bool(ev.get("is_error", False))
                errors = [str(e) for e in (ev.get("errors") or [])]
                model_usage = ev.get("modelUsage", {}) or {}
                if model_usage:
                    tokens_in = sum(int(v.get("inputTokens", 0) or 0) for v in model_usage.values())
                    tokens_out = sum(int(v.get("outputTokens", 0) or 0) for v in model_usage.values())
                    cache_read_tokens = sum(
                        int(v.get("cacheReadInputTokens", 0) or 0)
                        for v in model_usage.values()
                    )
                    cache_creation_tokens = sum(
                        int(v.get("cacheCreationInputTokens", 0) or 0)
                        for v in model_usage.values()
                    )
                    reasoning_output_tokens = sum(
                        int(v.get("reasoningOutputTokens", 0) or 0)
                        for v in model_usage.values()
                    )
                    web_search_requests = sum(
                        int(v.get("webSearchRequests", 0) or 0)
                        for v in model_usage.values()
                    )
                else:
                    usage = ev.get("usage", {}) or {}
                    tokens_in = int(usage.get("input_tokens", 0) or 0)
                    tokens_out = int(usage.get("output_tokens", 0) or 0)
                    cache_read_tokens = int(usage.get("cache_read_input_tokens", 0) or 0)
                    cache_creation_tokens = int(usage.get("cache_creation_input_tokens", 0) or 0)
                    reasoning_output_tokens = int(usage.get("reasoning_output_tokens", 0) or 0)
                    server_tool_use = usage.get("server_tool_use", {}) or {}
                    web_search_requests = int(server_tool_use.get("web_search_requests", 0) or 0)
                if isinstance(ev.get("structured_output"), dict):
                    structured_output = ev["structured_output"]
                final = ev.get("result")
                if isinstance(final, str):
                    result_text = final
            elif ev_type == "system" and ev.get("subtype") == "init":
                claude_version = str(ev.get("claude_code_version", "") or "")
                session_id = str(ev.get("session_id", "") or "")
                if isinstance(ev.get("slash_commands"), list):
                    slash_commands = [str(x) for x in ev.get("slash_commands", [])]
                if isinstance(ev.get("plugins"), list):
                    plugins = [p for p in ev.get("plugins", []) if isinstance(p, dict)]
            elif ev_type == "assistant":
                msg = ev.get("message", {}) or {}
                for block in msg.get("content", []) or []:
                    if not isinstance(block, dict):
                        continue
                    btype = block.get("type")
                    if btype == "text":
                        t = block.get("text") or ""
                        if t:
                            assistant_chunks.append(t)
                            mid_call_state["text_events"] += 1
                            mid_call_state["last_text_excerpt"] = _excerpt(t, 160)
                            if emit is not None:
                                now = time.time()
                                if now - mid_call_state["last_text_at"] >= mid_call_state["text_interval_s"]:
                                    mid_call_state["last_text_at"] = now
                                    emit.emit(
                                        "claude_text",
                                        detail=EventDetail.TRACE_ONLY,
                                        stage=stage,
                                        excerpt=_excerpt(t, 160),
                                        attempt=attempt_field,
                                    )
                                    write_live_activity()
                    elif btype == "tool_use":
                        mid_call_state["tool_calls"] += 1
                        tool_name = str(block.get("name") or "")
                        tool_id = str(block.get("id") or "")
                        tool_input = block.get("input") or {}
                        if tool_id:
                            mid_call_state["tool_name_by_id"][tool_id] = tool_name
                        if emit is not None:
                            if tool_name == "Task" and isinstance(tool_input, dict):
                                subagent_type = str(tool_input.get("subagent_type") or "")
                                description = str(tool_input.get("description") or "")
                                prompt_preview = _excerpt(str(tool_input.get("prompt") or ""), 200)
                                mid_call_state["subagents"] += 1
                                mid_call_state["last_tool_name"] = subagent_type or description or "Task"
                                mid_call_state["last_tool_preview"] = prompt_preview
                                emit.emit(
                                    "claude_subagent",
                                    detail=EventDetail.TRACE_ONLY,
                                    stage=stage,
                                    subagent_label=subagent_type or description or "Task",
                                    prompt_preview=prompt_preview,
                                    attempt=attempt_field,
                                )
                            else:
                                preview = _summarize_tool_input(tool_input)
                                mid_call_state["last_tool_name"] = tool_name
                                mid_call_state["last_tool_preview"] = preview
                                emit.emit(
                                    "claude_tool_call",
                                    detail=EventDetail.TRACE_ONLY,
                                    stage=stage,
                                    tool_name=tool_name,
                                    input_preview=preview,
                                    attempt=attempt_field,
                                )
                            write_live_activity()
                emit_progress_if_due()
            elif ev_type == "user":
                msg = ev.get("message", {}) or {}
                for block in msg.get("content", []) or []:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "tool_result":
                        tool_use_id = str(block.get("tool_use_id") or "")
                        tool_name = mid_call_state["tool_name_by_id"].get(tool_use_id, "")
                        ok = not bool(block.get("is_error", False))
                        if emit is not None:
                            emit.emit(
                                "claude_tool_result",
                                detail=EventDetail.TRACE_ONLY,
                                stage=stage,
                                tool_name=tool_name,
                                ok=ok,
                                attempt=attempt_field,
                            )
                            if tool_name:
                                mid_call_state["last_tool_name"] = tool_name
                                mid_call_state["last_tool_preview"] = "ok" if ok else "error"
                            write_live_activity()
                emit_progress_if_due()

        def handle_line(line: str) -> None:
            raw_stream_lines.append(line)
            line = line.rstrip("\n")
            if not line:
                return
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                return
            mid_call_state["last_stream_at"] = utcnow_iso()
            mid_call_state["last_stream_event_type"] = str(ev.get("type") or "")
            all_events.append(ev)
            handle_event(ev)

        selector = selectors.DefaultSelector()
        try:
            assert proc.stdout is not None
            selector.register(proc.stdout, selectors.EVENT_READ)
            deadline = None if timeout_s is None else t0 + timeout_s
            last_byte_at = t0
            last_activity_at = t0
            last_fs_activity_at = _workspace_activity_mtime(workspace) if _is_analysis_stage(stage) else 0.0
            idle_warning_emitted = False
            termination_signal: int | None = None
            process_group_killed = False
            while True:
                self._raise_if_cancelled(proc)
                now = time.time()
                remaining = 0.5 if deadline is None else deadline - now
                if deadline is not None and remaining <= 0:
                    raise subprocess.TimeoutExpired(cmd, timeout_s)
                if _is_analysis_stage(stage):
                    fs_activity = _workspace_activity_mtime(workspace)
                    if fs_activity > last_fs_activity_at:
                        last_fs_activity_at = fs_activity
                        last_activity_at = now
                    warning_after_s = _analysis_idle_warning_s()
                    if (
                        emit is not None
                        and idle_timeout_s is not None
                        and not idle_warning_emitted
                        and now - last_activity_at > warning_after_s
                        and proc.poll() is None
                    ):
                        idle_warning_emitted = True
                        emit.emit(
                            "analysis_idle_warning",
                            stage=stage,
                            idle_for_s=round(now - last_activity_at, 2),
                            stdout_silent_for_s=round(now - last_byte_at, 2),
                            idle_timeout_s=idle_timeout_s,
                            trace_path=trace_path or None,
                        )
                if idle_timeout_s is not None and now - last_activity_at > idle_timeout_s and proc.poll() is None:
                    raise _IdleTimeoutInternal()
                ready = selector.select(timeout=min(0.5, remaining))
                self._raise_if_cancelled(proc)
                if ready:
                    line = proc.stdout.readline()
                    if line:
                        last_byte_at = time.time()
                        last_activity_at = last_byte_at
                        handle_line(line)
                    elif proc.poll() is not None:
                        break
                    continue
                if proc.poll() is not None:
                    while selector.select(timeout=0):
                        line = proc.stdout.readline()
                        if not line:
                            break
                        handle_line(line)
                    break
                # No output this tick but proc still alive — emit throttled progress
                # so the UI gets a heartbeat during silent subagent fanouts.
                emit_progress_if_due()
            proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            timed_out = True
            termination_signal = signal.SIGKILL
            _terminate_process_group(proc, signal.SIGKILL)
            process_group_killed = True
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
        except _IdleTimeoutInternal:
            idle_timed_out = True
            termination_signal = signal.SIGKILL
            _terminate_process_group(proc, signal.SIGKILL)
            process_group_killed = True
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
        finally:
            selector.close()
            self._notify_child_exit()

        duration = time.time() - t0
        stderr_text = ""
        if proc.stderr is not None:
            try:
                stderr_text = proc.stderr.read() or ""
            except Exception:
                stderr_text = ""

        assistant_text = "\n".join(assistant_chunks).strip()
        final_text = result_text.strip() if result_text else assistant_text
        assistant_text_path = ""
        result_text_path = ""
        stream_path = ""
        if trace_dir is not None:
            (trace_dir / "stream.jsonl").write_text("".join(raw_stream_lines))
            (trace_dir / "assistant.md").write_text(assistant_text)
            (trace_dir / "result.md").write_text(final_text)
            stream_path = (trace_dir / "stream.jsonl").relative_to(workspace).as_posix()
            assistant_text_path = (trace_dir / "assistant.md").relative_to(workspace).as_posix()
            result_text_path = (trace_dir / "result.md").relative_to(workspace).as_posix()

        exit_code = proc.returncode if not (timed_out or idle_timed_out) else -1
        if idle_timed_out:
            transient_class: str | None = "idle_timeout_local"
        elif timed_out:
            transient_class = "wall_clock"
        else:
            transient_class = _classify_transient(exit_code, final_text, raw_stream_lines, stderr_text)
        if idle_timed_out:
            timeout_kind: str | None = "idle_timeout_local"
        elif timed_out:
            timeout_kind = "wall_clock"
        elif transient_class == "idle_timeout":
            timeout_kind = "idle_timeout_api"
        else:
            timeout_kind = None
        silent_for_s = (
            round(time.time() - last_activity_at, 2)
            if timeout_kind is not None and "last_activity_at" in locals()
            else None
        )
        accounting = account_model_usage_map(
            provider=self.provider,
            fallback_model=route.model,
            raw_model_usage=model_usage,
            fallback_usage={
                "input_tokens": tokens_in,
                "output_tokens": tokens_out,
                "cache_read_input_tokens": cache_read_tokens,
                "cache_creation_input_tokens": cache_creation_tokens,
                "reasoning_output_tokens": reasoning_output_tokens,
                "web_search_requests": web_search_requests,
            },
            cost_kind=CostKind.API_RATE_ESTIMATE.value,
            billing_mode=BillingMode.SUBSCRIPTION.value,
            source="claude_code_cli.stream-json.result",
            provider_reported_cost_usd=provider_reported_cost_usd,
        )

        result = ClaudeResult(
            exit_code=exit_code,
            cost_usd=accounting.cost_usd,
            tokens_in=accounting.tokens_in,
            tokens_out=accounting.tokens_out,
            cache_read_tokens=accounting.cache_read_tokens,
            cache_creation_tokens=accounting.cache_creation_tokens,
            reasoning_output_tokens=accounting.reasoning_output_tokens,
            web_search_requests=accounting.web_search_requests,
            cost_kind=accounting.cost_kind,
            billing_mode=accounting.billing_mode,
            api_rate_estimate_usd=accounting.api_rate_estimate_usd,
            provider_reported_cost_usd=accounting.provider_reported_cost_usd,
            duration_s=duration,
            final_text=final_text,
            assistant_text=assistant_text,
            result_text=result_text.strip(),
            structured_output=structured_output,
            model_usage=accounting.model_usage,
            raw_model_usage=accounting.raw_model_usage,
            price_source=PRICE_SOURCE,
            price_source_url=PRICE_SOURCE_URL,
            price_checked_at=PRICE_CHECKED_AT,
            claude_version=claude_version,
            profile=active_profile.name,
            is_error=is_error,
            errors=errors,
            slash_commands=slash_commands,
            plugins=plugins,
            session_id=session_id,
            all_events=all_events,
            stderr=stderr_text,
            transient_class=transient_class,
            trace_path=trace_path or None,
            provider=self.provider,
            provider_label=self.provider_label,
            model=route.model,
            reasoning_effort=route.reasoning_effort,
            route_key=route.route_key,
        )

        if emit is not None:
            write_live_activity(force=True, active=False)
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
                profile=result.profile,
                provider=result.provider,
                provider_label=result.provider_label,
                model=route.model,
                reasoning_effort=route.reasoning_effort,
                route_key=route.route_key,
                claude_version=result.claude_version,
                model_usage=result.model_usage,
                raw_model_usage=result.raw_model_usage,
                price_source=result.price_source,
                price_source_url=result.price_source_url,
                price_checked_at=result.price_checked_at,
                structured_output_seen=result.structured_output is not None,
                timed_out=timed_out or idle_timed_out,
                timeout_kind=timeout_kind,
                silent_for_s=silent_for_s,
                last_stream_at=mid_call_state.get("last_stream_at") or None,
                last_stream_event_type=mid_call_state.get("last_stream_event_type") or None,
                last_tool_name=mid_call_state.get("last_tool_name") or None,
                last_tool_preview=mid_call_state.get("last_tool_preview") or None,
                child_pid=child_pid,
                child_pgid=child_pgid,
                termination_signal=termination_signal,
                process_group_killed=process_group_killed,
                transient_class=transient_class,
                attempt=attempt if attempt > 1 else None,
                session_id=result.session_id,
                trace_path=trace_path or None,
                prompt_path=prompt_path or None,
                stream_path=stream_path or None,
                assistant_text_path=assistant_text_path or None,
                result_text_path=result_text_path or None,
                tool_calls=mid_call_state["tool_calls"],
                text_events=mid_call_state["text_events"],
                subagents=mid_call_state["subagents"],
            )
        return result, trace_path

    def _sleep_with_cancel(self, duration_s: float) -> None:
        if duration_s <= 0:
            return
        end = time.time() + duration_s
        while True:
            now = time.time()
            if now >= end:
                return
            if self.cancellation_requested is not None:
                try:
                    if self.cancellation_requested():
                        raise RunCancelled("run cancelled")
                except RunCancelled:
                    raise
                except Exception:
                    pass
            time.sleep(min(0.5, end - now))

    def _notify_child_start(self, proc: subprocess.Popen, stage: str | None) -> None:
        if self.on_child_start is None:
            return
        try:
            self.on_child_start(proc.pid, stage)
        except Exception:
            pass

    def _notify_child_exit(self) -> None:
        if self.on_child_exit is None:
            return
        try:
            self.on_child_exit()
        except Exception:
            pass

    def _raise_if_cancelled(self, proc: subprocess.Popen) -> None:
        if self.cancellation_requested is None:
            return
        try:
            requested = self.cancellation_requested()
        except Exception:
            requested = False
        if not requested:
            return
        _terminate_process_group(proc, signal.SIGTERM)
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            _terminate_process_group(proc, signal.SIGKILL)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        raise RunCancelled("run cancelled")

    def run_json(
        self,
        prompt: str,
        workspace: Path,
        schema: dict[str, Any],
        timeout_s: int | None = STRUCTURED_CLAUDE_WALL_TIMEOUT_S,
        emit: EventEmitter | None = None,
        stage: str | None = None,
        profile: str | ClaudeInvocationProfile | None = "structured_reasoning",
    ) -> dict[str, Any]:
        result = self.run(
            prompt,
            workspace,
            timeout_s=timeout_s,
            emit=emit,
            stage=stage,
            profile=profile,
            json_schema=schema,
        )
        if result.exit_code != 0 or result.is_error:
            detail = "; ".join(result.errors) or result.stderr.strip() or result.final_text[:300]
            raise ClaudeJSONError(f"claude JSON call failed: {detail}", result)
        if result.structured_output is not None:
            return result.structured_output
        try:
            return extract_first_json_object(result.final_text)
        except Exception as e:
            raise ClaudeJSONError(f"could not parse JSON: {e}", result) from e


def _write_live_activity(
    workspace: Path,
    *,
    run_id: str,
    stage: str | None,
    started_at: str,
    elapsed_s: float,
    tool_calls: int,
    last_tool_name: str,
    last_tool_preview: str,
    last_text_excerpt: str,
    attempt: int | None,
    trace_path: str | None,
    active: bool,
) -> None:
    target = workspace / "control" / "live_activity.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": 1,
        "active": active,
        "run_id": run_id,
        "stage": stage,
        "started_at": started_at,
        "elapsed_s": elapsed_s,
        "tool_calls": tool_calls,
        "last_tool_name": last_tool_name or None,
        "last_tool_preview": last_tool_preview or None,
        "last_text_excerpt": last_text_excerpt or None,
        "attempt": attempt,
        "trace_path": trace_path,
    }
    target.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    root = _analysis_root_workspace(workspace)
    if root is not None:
        mirrored = {**payload, "staging_path": str(workspace)}
        mirror_target = root / "control" / "live_activity.json"
        mirror_target.parent.mkdir(parents=True, exist_ok=True)
        mirror_target.write_text(json.dumps(mirrored, indent=2, sort_keys=True) + "\n")


def _terminate_process_group(proc: subprocess.Popen, sig: int) -> None:
    try:
        os.killpg(proc.pid, sig)
    except ProcessLookupError:
        return
    except Exception:
        if sig == signal.SIGKILL:
            proc.kill()
        else:
            proc.terminate()


def _safe_name(value: str) -> str:
    value = re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip("-._")
    return value[:80] or "claude"


def _is_analysis_stage(stage: str | None) -> bool:
    raw = (stage or "").strip()
    return raw.startswith("analysis_r") or raw.startswith("analysis_backtrack")


def _analysis_idle_warning_s() -> float:
    raw = os.environ.get("AUTO_RESEARCH_ANALYSIS_IDLE_WARNING_S", "1200")
    try:
        value = float(raw)
    except ValueError:
        value = 1200.0
    return max(1.0, value)


def _workspace_activity_mtime(workspace: Path) -> float:
    roots = [
        workspace / "data",
        workspace / "scripts",
        workspace / "output",
        workspace / "quality_reports",
        workspace / "control",
    ]
    latest = 0.0
    for root in roots:
        if not root.exists():
            continue
        try:
            latest = max(latest, root.stat().st_mtime)
        except OSError:
            continue
        if root.is_file():
            continue
        try:
            iterator = root.rglob("*")
            for path in iterator:
                try:
                    stat = path.stat()
                except OSError:
                    continue
                latest = max(latest, stat.st_mtime)
        except OSError:
            continue
    return latest


def _analysis_root_workspace(workspace: Path) -> Path | None:
    parts = workspace.parts
    if len(parts) < 3:
        return None
    if parts[-3:-1] == (".auto_research_cache", "analysis_staging"):
        return workspace.parents[2]
    return None


def _resolve_executable(path_or_name: str) -> str | None:
    value = (path_or_name or "").strip()
    if not value:
        return None
    path = Path(value).expanduser()
    if path.is_absolute() or "/" in value:
        return str(path) if os.access(path, os.X_OK) else None
    return shutil.which(value)
