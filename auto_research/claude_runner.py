"""Subprocess wrapper around `claude --print --output-format stream-json`.

The runner owns three invocation profiles:
- structured stages use schema-backed output with isolated tools/MCPs;
- plugin stages keep Claude Code plugin support enabled;
- startup inspection reads the CLI init event before any expensive stage work.

Cost and token accounting are read from Claude Code's own stream-json events.
"""

from __future__ import annotations

import json
import os
import re
import selectors
import signal
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from auto_research.claude_profiles import (
    ClaudeInvocationProfile,
    plugin_skill,
    structured_ingest,
    structured_reasoning,
)
from auto_research.json_utils import extract_first_json_object
from auto_research.runtime import RunCancelled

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


class ClaudeJSONError(RuntimeError):
    def __init__(self, message: str, result: ClaudeResult) -> None:
        super().__init__(message)
        self.result = result


class ClaudeRunner:
    def __init__(
        self,
        claude_bin: str = "claude",
        min_interval_s: float | None = None,
        ingest_model: str | None = None,
        reasoning_model: str | None = None,
        plugin_model: str | None = None,
        cancellation_requested: Callable[[], bool] | None = None,
        on_child_start: Callable[[int, str | None], None] | None = None,
        on_child_exit: Callable[[], None] | None = None,
    ) -> None:
        self.claude_bin = claude_bin
        self.ingest_model = ingest_model
        self.reasoning_model = reasoning_model
        self.plugin_model = plugin_model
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
    ) -> tuple[list[str], ClaudeInvocationProfile]:
        active_profile = self.profile(profile)
        cmd = [
            self.claude_bin,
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
        if active_profile.model:
            cmd += ["--model", active_profile.model]
        if active_profile.exclude_dynamic_system_prompt_sections:
            cmd.append("--exclude-dynamic-system-prompt-sections")
        if json_schema is not None:
            cmd += ["--json-schema", json.dumps(json_schema, separators=(",", ":"))]
        return cmd, active_profile

    def _next_trace_dir(
        self,
        workspace: Path,
        emit: EventEmitter | None,
        stage: str | None,
    ) -> Path | None:
        if emit is None:
            return None
        self._trace_sequence += 1
        run_id = str(getattr(emit, "run_id", None) or "no-run")
        safe_stage = _safe_name(stage or "claude")
        trace_dir = workspace / "traces" / run_id / f"{self._trace_sequence:04d}_{safe_stage}"
        trace_dir.mkdir(parents=True, exist_ok=True)
        return trace_dir

    def inspect_startup(
        self,
        workspace: Path,
        timeout_s: int = 20,
        profile: str | ClaudeInvocationProfile | None = None,
    ) -> ClaudeResult:
        cmd, active_profile = self._build_cmd(workspace, profile=profile)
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
        )

    def run(
        self,
        prompt: str,
        workspace: Path,
        timeout_s: int = 1800,
        emit: EventEmitter | None = None,
        stage: str | None = None,
        profile: str | ClaudeInvocationProfile | None = None,
        json_schema: dict[str, Any] | None = None,
    ) -> ClaudeResult:
        prompt = self._sanitize_prompt(prompt)
        cmd, active_profile = self._build_cmd(workspace, profile=profile, json_schema=json_schema)
        trace_dir = self._next_trace_dir(workspace, emit, stage)
        prompt_path = ""
        trace_path = ""
        if trace_dir is not None:
            (trace_dir / "prompt.md").write_text(prompt)
            prompt_path = (trace_dir / "prompt.md").relative_to(workspace).as_posix()
            trace_path = trace_dir.relative_to(workspace).as_posix()
        if emit is not None:
            emit.emit(
                "claude_invocation",
                stage=stage,
                profile=active_profile.name,
                prompt_preview=prompt[:200] + ("…" if len(prompt) > 200 else ""),
                prompt_path=prompt_path or None,
                trace_path=trace_path or None,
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
        self._notify_child_start(proc, stage)
        if proc.stdin is not None:
            try:
                proc.stdin.write(prompt)
                proc.stdin.close()
            except BrokenPipeError:
                pass

        all_events: list[dict] = []
        cost_usd = 0.0
        tokens_in = 0
        tokens_out = 0
        cache_read_tokens = 0
        cache_creation_tokens = 0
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
        raw_stream_lines: list[str] = []

        def handle_event(ev: dict[str, Any]) -> None:
            nonlocal cost_usd
            nonlocal tokens_in
            nonlocal tokens_out
            nonlocal cache_read_tokens
            nonlocal cache_creation_tokens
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
                cost_usd = float(ev.get("total_cost_usd", 0.0) or 0.0)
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
                else:
                    usage = ev.get("usage", {}) or {}
                    tokens_in = int(usage.get("input_tokens", 0) or 0)
                    tokens_out = int(usage.get("output_tokens", 0) or 0)
                    cache_read_tokens = int(usage.get("cache_read_input_tokens", 0) or 0)
                    cache_creation_tokens = int(usage.get("cache_creation_input_tokens", 0) or 0)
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
                    if isinstance(block, dict) and block.get("type") == "text":
                        t = block.get("text") or ""
                        if t:
                            assistant_chunks.append(t)

        def handle_line(line: str) -> None:
            raw_stream_lines.append(line)
            line = line.rstrip("\n")
            if not line:
                return
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                return
            all_events.append(ev)
            handle_event(ev)

        selector = selectors.DefaultSelector()
        try:
            assert proc.stdout is not None
            selector.register(proc.stdout, selectors.EVENT_READ)
            deadline = t0 + timeout_s
            while True:
                self._raise_if_cancelled(proc)
                remaining = deadline - time.time()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(cmd, timeout_s)
                ready = selector.select(timeout=min(0.5, remaining))
                self._raise_if_cancelled(proc)
                if ready:
                    line = proc.stdout.readline()
                    if line:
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
            proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            timed_out = True
            _terminate_process_group(proc, signal.SIGKILL)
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
        result = ClaudeResult(
            exit_code=proc.returncode if not timed_out else -1,
            cost_usd=cost_usd,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cache_read_tokens=cache_read_tokens,
            cache_creation_tokens=cache_creation_tokens,
            duration_s=duration,
            final_text=final_text,
            assistant_text=assistant_text,
            result_text=result_text.strip(),
            structured_output=structured_output,
            model_usage=model_usage,
            claude_version=claude_version,
            profile=active_profile.name,
            is_error=is_error,
            errors=errors,
            slash_commands=slash_commands,
            plugins=plugins,
            session_id=session_id,
            all_events=all_events,
            stderr=stderr_text,
        )

        if emit is not None:
            emit.emit(
                "claude_done",
                stage=stage,
                exit_code=result.exit_code,
                duration_s=round(result.duration_s, 2),
                cost_usd=result.cost_usd,
                tokens_in=result.tokens_in,
                tokens_out=result.tokens_out,
                cache_read_tokens=result.cache_read_tokens,
                cache_creation_tokens=result.cache_creation_tokens,
                profile=result.profile,
                claude_version=result.claude_version,
                model_usage=result.model_usage,
                structured_output_seen=result.structured_output is not None,
                timed_out=timed_out,
                session_id=result.session_id,
                trace_path=trace_path or None,
                prompt_path=prompt_path or None,
                stream_path=stream_path or None,
                assistant_text_path=assistant_text_path or None,
                result_text_path=result_text_path or None,
            )
        return result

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
        timeout_s: int = 1800,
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
