"""Codex CLI runner."""

from __future__ import annotations

import json
import os
import selectors
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, TextIO

from auto_research.agent_routing import AgentRoute, route_for
from auto_research.context_builder import write_registered_context_ledger
from auto_research.events import EventDetail, utcnow_iso
from auto_research.plugin_bundle import PluginBundleInfo, load_stage_plugin_context
from auto_research.runners.base import (
    ProviderMode,
    RunnerProfile,
    RunnerResult,
    provider_label,
    schema_instruction,
)
from auto_research.runners.common import (
    BasicProfileMixin,
    TraceMixin,
    raise_if_cancelled,
    result_from_text,
    retry_decision,
    run_json_from_text,
)
from auto_research.runtime import RunCancelled
from auto_research.usage_accounting import (
    BillingMode,
    CostKind,
    account_usage,
)

CODEX_REQUIRED_SKILLS = {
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


@dataclass
class _CodexLiveState:
    started_at: str
    started_monotonic: float
    stage: str | None
    trace_path: str | None
    attempt: int | None
    tool_calls: int = 0
    text_chars: int = 0
    last_tool_name: str = ""
    last_tool_preview: str = ""
    last_text_excerpt: str = ""
    last_live_at: float = 0.0

    def elapsed_s(self) -> float:
        return round(max(0.0, time.time() - self.started_monotonic), 1)


class CodexCLIRunner(BasicProfileMixin, TraceMixin):
    def __init__(
        self,
        codex_bin: str = "codex",
        *,
        ingest_model: str | None = None,
        reasoning_model: str | None = None,
        plugin_model: str | None = None,
        analysis_model: str | None = None,
        writing_model: str | None = None,
        codex_model: str | None = None,
        reasoning_efforts: dict[str, str] | None = None,
        budget_mode: str = "caffeinated-post-doc",
        model_overrides: dict[str, str | None] | None = None,
        plugin_bundle_info: PluginBundleInfo | None = None,
        cancellation_requested: Any | None = None,
        on_child_start: Any | None = None,
        on_child_exit: Any | None = None,
    ) -> None:
        self.codex_bin = codex_bin
        self.provider = ProviderMode.CODEX_CLI.value
        self.provider_label = provider_label(self.provider)
        self.budget_mode = budget_mode
        self.model_overrides = {
            key: value
            for key, value in (model_overrides or {}).items()
            if (value or "").strip()
        }
        self.plugin_bundle_info = plugin_bundle_info
        self.cancellation_requested = cancellation_requested
        self.on_child_start = on_child_start
        self.on_child_exit = on_child_exit
        self.__init_models__(
            ingest_model=ingest_model,
            reasoning_model=reasoning_model,
            plugin_model=plugin_model,
            analysis_model=analysis_model,
            writing_model=writing_model,
            default_model=codex_model,
            reasoning_efforts=reasoning_efforts,
        )

    def inspect_startup(
        self,
        workspace: Path,
        timeout_s: int = 20,
        profile: str | RunnerProfile | None = None,
    ) -> RunnerResult:
        workspace = Path(workspace).resolve()
        active_profile = self.profile(profile or "plugin_skill")
        route = self._resolve_route("plugin_health", active_profile, profile)
        plugin_root = workspace / ".auto_research" / "plugin" / "social-science-research"
        plugin_manifest = plugin_root / ".codex-plugin" / "plugin.json"
        if not plugin_manifest.exists():
            plugin_manifest = (
                workspace
                / "plugins"
                / "social-science-research"
                / ".codex-plugin"
                / "plugin.json"
            )
        executable = _resolve_executable(self.codex_bin)
        errors: list[str] = []
        if executable is None:
            errors.append(f"Codex binary not executable: {self.codex_bin}")
        if not plugin_manifest.exists():
            errors.append(f"Codex plugin manifest missing: {plugin_manifest}")
        slash_commands = (
            [f"social-science-research:{name}" for name in sorted(CODEX_REQUIRED_SKILLS)]
            if not errors
            else []
        )
        return RunnerResult(
            exit_code=0 if not errors else 1,
            profile="codex_health",
            slash_commands=slash_commands,
            plugins=[{"name": "social-science-research", "source": str(plugin_manifest.parent.parent)}]
            if not errors
            else [],
            stderr="\n".join(errors),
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
        timeout_s: int | None = 2 * 60 * 60,
        emit: Any | None = None,
        stage: str | None = None,
        profile: str | RunnerProfile | None = None,
        json_schema: dict[str, Any] | None = None,
        idle_timeout_s: float | None = 30 * 60,
        max_retries: int = 2,
    ) -> RunnerResult:
        active_profile = self.profile(profile)
        if json_schema is not None:
            prompt = prompt.rstrip() + "\n\n" + schema_instruction(json_schema)
        prompt = self._rewrite_slash_prompt(prompt, stage)
        attempt = 1
        while True:
            result = self._invoke_once(
                prompt,
                Path(workspace).resolve(),
                timeout_s=timeout_s,
                idle_timeout_s=idle_timeout_s,
                emit=emit,
                stage=stage,
                profile=active_profile,
                original_profile=profile,
                attempt=attempt,
            )
            should_retry, backoff = retry_decision(result.transient_class, attempt)
            if not should_retry or attempt >= max_retries + 1:
                return result
            if emit is not None:
                emit.emit(
                    "claude_retry",
                    stage=stage,
                    provider=self.provider,
                    provider_label=self.provider_label,
                    attempt=attempt,
                    transient_class=result.transient_class,
                    prev_trace_path=result.trace_path,
                    backoff_s=backoff,
                )
            self._sleep_with_cancel(backoff)
            attempt += 1

    def run_json(
        self,
        prompt: str,
        workspace: Path,
        schema: dict[str, Any],
        timeout_s: int | None = 30 * 60,
        emit: Any | None = None,
        stage: str | None = None,
        profile: str | RunnerProfile | None = "structured_reasoning",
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
        return run_json_from_text(result)

    def _invoke_once(
        self,
        prompt: str,
        workspace: Path,
        *,
        timeout_s: int | None,
        idle_timeout_s: float | None,
        emit: Any | None,
        stage: str | None,
        profile: RunnerProfile,
        original_profile: str | RunnerProfile | None,
        attempt: int,
    ) -> RunnerResult:
        route = self._resolve_route(stage, profile, original_profile)
        profile = replace(
            profile,
            model=route.model,
            reasoning_effort=route.reasoning_effort,
            route_key=route.route_key,
        )
        trace_dir = self._next_trace_dir(workspace, emit, stage, attempt)
        prompt_path = trace_path = stream_path = last_message_path = None
        stream_file_path: Path | None = None
        if trace_dir is not None:
            (trace_dir / "prompt.md").write_text(prompt)
            write_registered_context_ledger(prompt, trace_dir)
            prompt_path = (trace_dir / "prompt.md").relative_to(workspace).as_posix()
            trace_path = trace_dir.relative_to(workspace).as_posix()
            stream_file_path = trace_dir / "codex_stream.jsonl"
            stream_path = stream_file_path.relative_to(workspace).as_posix()
            last_message_path = trace_dir / "last_message.txt"
        else:
            control = workspace / "control"
            control.mkdir(parents=True, exist_ok=True)
            last_message_path = control / f"codex_last_message_{stage or 'run'}.txt"
        self._emit_started(
            emit,
            stage=stage,
            profile=profile,
            prompt=prompt,
            prompt_path=prompt_path,
            trace_path=trace_path,
            attempt=attempt,
        )
        cmd = [
            self.codex_bin,
            "exec",
            "--json",
            "--cd",
            str(workspace),
            "--skip-git-repo-check",
            "--sandbox",
            "danger-full-access",
            "--dangerously-bypass-approvals-and-sandbox",
        ]
        if last_message_path is not None:
            cmd += ["--output-last-message", str(last_message_path)]
        if profile.model:
            cmd += ["--model", profile.model]
        if profile.reasoning_effort:
            cmd += ["--config", f'model_reasoning_effort="{profile.reasoning_effort}"']
        cmd.append("-")

        t0 = time.time()
        live_state = _CodexLiveState(
            started_at=utcnow_iso(),
            started_monotonic=t0,
            stage=stage,
            trace_path=trace_path,
            attempt=attempt if attempt > 1 else None,
        )
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=str(workspace),
            start_new_session=True,
            env=os.environ.copy(),
        )
        if self.on_child_start is not None:
            try:
                self.on_child_start(proc.pid, stage)
            except Exception:
                pass
        if proc.stdin is not None:
            proc.stdin.write(prompt)
            proc.stdin.close()

        events: list[dict[str, Any]] = []
        stdout_lines: list[str] = []
        stderr_text = ""
        timed_out = False
        last_byte_at = time.time()
        stream_handle: TextIO | None = None
        if stream_file_path is not None:
            stream_handle = stream_file_path.open("a", encoding="utf-8")
        self._write_codex_live_activity(emit, workspace, live_state, force=True, active=True)
        selector = selectors.DefaultSelector()
        assert proc.stdout is not None
        selector.register(proc.stdout, selectors.EVENT_READ)
        deadline = None if timeout_s is None else time.time() + timeout_s
        try:
            while True:
                raise_if_cancelled(self.cancellation_requested)
                if deadline is not None and time.time() > deadline:
                    timed_out = True
                    _terminate_process_group(proc, signal.SIGTERM)
                    break
                if idle_timeout_s is not None and time.time() - last_byte_at > idle_timeout_s:
                    timed_out = True
                    _terminate_process_group(proc, signal.SIGTERM)
                    break
                timeout = 0.25
                if deadline is not None:
                    timeout = min(timeout, max(0.0, deadline - time.time()))
                ready = selector.select(timeout)
                if not ready:
                    self._write_codex_live_activity(emit, workspace, live_state, active=True)
                    if proc.poll() is not None:
                        break
                    continue
                line = proc.stdout.readline()
                if not line:
                    if proc.poll() is not None:
                        break
                    continue
                last_byte_at = time.time()
                stdout_lines.append(line)
                if stream_handle is not None:
                    stream_handle.write(line)
                    stream_handle.flush()
                try:
                    event = json.loads(line)
                    events.append(event)
                    changed = _update_codex_live_state(live_state, event)
                    self._write_codex_live_activity(
                        emit,
                        workspace,
                        live_state,
                        force=changed,
                        active=True,
                    )
                except json.JSONDecodeError:
                    pass
        except RunCancelled:
            _terminate_process_group(proc, signal.SIGTERM)
            raise
        finally:
            selector.close()
            if stream_handle is not None:
                stream_handle.close()
            if proc.poll() is None:
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    _terminate_process_group(proc, signal.SIGKILL)
                    proc.wait(timeout=5)
            if self.on_child_exit is not None:
                try:
                    self.on_child_exit()
                except Exception:
                    pass
        if proc.stderr is not None:
            stderr_text = proc.stderr.read() or ""
        duration = time.time() - t0
        final_text = ""
        if last_message_path is not None and last_message_path.exists():
            final_text = last_message_path.read_text(errors="replace")
        if not final_text:
            final_text = _extract_codex_text(events) or "".join(stdout_lines)
        exit_code = -1 if timed_out else int(proc.returncode or 0)
        accounting = _account_codex_usage(events, profile.model)
        result = result_from_text(
            provider=self.provider,
            text=final_text,
            profile=profile,
            duration_s=duration,
            exit_code=exit_code,
            stderr=stderr_text,
            all_events=events,
            trace_path=trace_path,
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
            model_usage=accounting.model_usage,
            raw_model_usage=accounting.raw_model_usage,
            price_source=accounting.price_source,
            price_source_url=accounting.price_source_url,
            price_checked_at=accounting.price_checked_at,
        )
        if timed_out and result.transient_class is None:
            result.transient_class = "idle_timeout"
        if live_state.tool_calls > 0:
            result.raw_model_usage = {**result.raw_model_usage, "tool_calls": live_state.tool_calls}
        assistant_path = result_path = None
        if trace_dir is not None:
            (trace_dir / "assistant_text.md").write_text(final_text)
            (trace_dir / "result_text.md").write_text(final_text)
            assistant_path = (trace_dir / "assistant_text.md").relative_to(workspace).as_posix()
            result_path = (trace_dir / "result_text.md").relative_to(workspace).as_posix()
        self._emit_finished(
            emit,
            result=result,
            stage=stage,
            profile=profile,
            trace_path=trace_path,
            prompt_path=prompt_path,
            assistant_text_path=assistant_path,
            result_text_path=result_path,
            attempt=attempt,
            stream_path=stream_path,
        )
        self._write_codex_live_activity(emit, workspace, live_state, force=True, active=False)
        return result

    def _write_codex_live_activity(
        self,
        emit: Any | None,
        workspace: Path,
        live_state: _CodexLiveState,
        *,
        force: bool = False,
        active: bool,
    ) -> None:
        if emit is None:
            return
        now = time.time()
        if active and not force and now - live_state.last_live_at < 5.0:
            return
        live_state.last_live_at = now
        elapsed_s = live_state.elapsed_s()
        self._write_live_activity(
            workspace,
            run_id=str(getattr(emit, "run_id", "") or ""),
            stage=live_state.stage,
            trace_path=live_state.trace_path,
            active=active,
            started_at=live_state.started_at,
            elapsed_s=elapsed_s,
            tool_calls=live_state.tool_calls,
            last_tool_name=live_state.last_tool_name,
            last_tool_preview=live_state.last_tool_preview,
            last_text_excerpt=live_state.last_text_excerpt,
            attempt=live_state.attempt,
        )
        if active:
            emit.emit(
                "claude_progress",
                detail=EventDetail.TRACE_ONLY,
                stage=live_state.stage,
                provider=self.provider,
                provider_label=self.provider_label,
                elapsed_s=elapsed_s,
                tool_calls=live_state.tool_calls,
                text_chars=live_state.text_chars,
                attempt=live_state.attempt,
            )

    def _resolve_route(
        self,
        stage: str | None,
        profile: RunnerProfile,
        original_profile: str | RunnerProfile | None,
    ) -> AgentRoute:
        profile_model = profile.model if isinstance(original_profile, RunnerProfile) else None
        return route_for(
            self.provider,
            self.budget_mode,
            stage,
            profile.name,
            overrides=self.model_overrides,
            profile_model=profile_model,
        )

    def _rewrite_slash_prompt(self, prompt: str, stage: str | None) -> str:
        stripped = prompt.lstrip()
        if not stripped.startswith("/"):
            return prompt
        first, _, rest = stripped.partition("\n")
        command, _, inline_args = first[1:].partition(" ")
        skill = command.strip()
        arguments = (inline_args + ("\n" + rest if rest else "")).strip()
        if skill in CODEX_REQUIRED_SKILLS:
            context = ""
            if self.plugin_bundle_info is not None:
                context = load_stage_plugin_context(
                    self.plugin_bundle_info,
                    stage or skill.replace("-", "_"),
                    provider_mode=self.provider,
                ).prompt_text
            if context:
                return (
                    f"{context}\n\n"
                    "# AutoResearch Stage Request\n\n"
                    f"Run the bundled Social Science Research skill `{skill}`.\n\n"
                    f"Arguments:\n{arguments}\n\n"
                    "Run non-interactively. Apply all permitted workspace edits directly. "
                    "Do not ask follow-up questions; use conservative defaults and write the required artifacts."
                )
            return (
                f"Use the bundled Social Science Research skill `{skill}`. "
                f"Arguments:\n{arguments}\n\n"
                "Run non-interactively. Apply all permitted workspace edits directly. "
                "Do not ask follow-up questions; use conservative defaults and write the required artifacts."
            )
        return prompt

    def _sleep_with_cancel(self, duration_s: float) -> None:
        end = time.time() + max(0.0, duration_s)
        while time.time() < end:
            raise_if_cancelled(self.cancellation_requested)
            time.sleep(min(0.5, end - time.time()))


def _extract_codex_text(events: list[dict[str, Any]]) -> str:
    texts: list[str] = []
    for ev in events:
        event_text = _codex_event_text(ev)
        if event_text:
            texts.append(event_text)
            continue
        msg = ev.get("msg") if isinstance(ev.get("msg"), dict) else ev
        content = msg.get("content")
        if isinstance(content, str):
            texts.append(content)
        elif isinstance(content, list):
            for item in content:
                if isinstance(item, dict) and isinstance(item.get("text"), str):
                    texts.append(item["text"])
        elif isinstance(msg.get("text"), str):
            texts.append(msg["text"])
    return "\n".join(texts).strip()


def _update_codex_live_state(state: _CodexLiveState, event: dict[str, Any]) -> bool:
    changed = False
    event_type = str(event.get("type") or "")
    item = event.get("item") if isinstance(event.get("item"), dict) else {}
    item_type = str(item.get("type") or "")

    if event_type == "item.completed" and item_type in {
        "function_call",
        "command_execution",
        "web_search",
    }:
        state.tool_calls += 1
        state.last_tool_name = _codex_tool_name(item_type, item)
        state.last_tool_preview = _codex_tool_preview(item)
        changed = True
    elif event_type in {"function_call", "web_search_call"}:
        state.tool_calls += 1
        state.last_tool_name = "web_search" if event_type == "web_search_call" else _codex_tool_name(event_type, event)
        state.last_tool_preview = _codex_tool_preview(event)
        changed = True

    text = _codex_event_text(event)
    if text:
        state.text_chars += len(text)
        state.last_text_excerpt = _excerpt(text, 160)
        changed = True

    return changed


def _codex_event_text(event: dict[str, Any]) -> str:
    item = event.get("item") if isinstance(event.get("item"), dict) else {}
    if item:
        for key in ("text", "message", "content"):
            value = item.get(key)
            text = _text_from_value(value)
            if text:
                return text

    msg = event.get("msg") if isinstance(event.get("msg"), dict) else event
    for key in ("content", "text", "message"):
        text = _text_from_value(msg.get(key))
        if text:
            return text
    return ""


def _text_from_value(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, dict):
                text = item.get("text") or item.get("content")
                if isinstance(text, str):
                    parts.append(text)
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(part.strip() for part in parts if part.strip()).strip()
    return ""


def _codex_tool_name(item_type: str, item: dict[str, Any]) -> str:
    for key in ("name", "tool_name"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    function = item.get("function")
    if isinstance(function, dict):
        name = function.get("name")
        if isinstance(name, str) and name.strip():
            return name.strip()
    if item_type == "command_execution":
        return "command_execution"
    if item_type in {"web_search", "web_search_call"}:
        return "web_search"
    return item_type or "tool"


def _codex_tool_preview(item: dict[str, Any]) -> str:
    for key in ("arguments", "input", "query", "command"):
        if key not in item:
            continue
        value = item.get(key)
        if isinstance(value, str):
            return _excerpt(value, 160)
        if isinstance(value, (dict, list)):
            try:
                return _excerpt(json.dumps(value, sort_keys=True), 160)
            except TypeError:
                return _excerpt(str(value), 160)
        if value is not None:
            return _excerpt(str(value), 160)
    return ""


def _excerpt(text: str, limit: int) -> str:
    clean = " ".join(str(text).split())
    if len(clean) <= limit:
        return clean
    return clean[: max(0, limit - 3)].rstrip() + "..."


def _extract_usage(events: list[dict[str, Any]]) -> dict[str, Any]:
    usage: dict[str, Any] = {}
    for ev in events:
        for candidate in (ev.get("usage"), ev.get("token_usage")):
            if isinstance(candidate, dict):
                usage.update(candidate)
    return usage


def _account_codex_usage(events: list[dict[str, Any]], model: str | None):
    usage = _extract_usage(events)
    billing_mode = _codex_billing_mode()
    cost_kind = (
        CostKind.CALCULATED_API.value
        if billing_mode == BillingMode.API_KEY.value
        else CostKind.API_RATE_ESTIMATE.value
    )
    return account_usage(
        provider=ProviderMode.CODEX_CLI.value,
        model=model,
        input_tokens=int(usage.get("input_tokens", 0) or 0),
        output_tokens=int(usage.get("output_tokens", 0) or 0),
        cache_read_tokens=int(usage.get("cached_input_tokens", 0) or 0),
        cache_creation_tokens=int(usage.get("cache_creation_input_tokens", 0) or 0),
        reasoning_output_tokens=int(usage.get("reasoning_output_tokens", 0) or 0),
        web_search_requests=_count_completed_web_searches(events),
        cost_kind=cost_kind,
        billing_mode=billing_mode,
        source="codex_cli.turn.completed.usage",
        raw_usage=usage,
    )


def _codex_billing_mode() -> str:
    raw = os.environ.get("AUTO_RESEARCH_CODEX_BILLING_MODE", "").strip().lower()
    if raw in {BillingMode.API_KEY.value, BillingMode.SUBSCRIPTION.value}:
        return raw
    return BillingMode.SUBSCRIPTION.value


def _count_completed_web_searches(events: list[dict[str, Any]]) -> int:
    seen: set[str] = set()
    count = 0
    for ev in events:
        if ev.get("type") != "item.completed":
            continue
        item = ev.get("item")
        if not isinstance(item, dict) or item.get("type") != "web_search":
            continue
        item_id = str(item.get("id") or "")
        if item_id:
            if item_id in seen:
                continue
            seen.add(item_id)
        count += 1
    return count


def _terminate_process_group(proc: subprocess.Popen, sig: signal.Signals) -> None:
    try:
        os.killpg(os.getpgid(proc.pid), sig)
    except Exception:
        try:
            proc.send_signal(sig)
        except Exception:
            pass


def _resolve_executable(path_or_name: str) -> str | None:
    value = (path_or_name or "").strip()
    if not value:
        return None
    path = Path(value).expanduser()
    if path.is_absolute() or "/" in value:
        return str(path) if os.access(path, os.X_OK) else None
    return shutil.which(value)
