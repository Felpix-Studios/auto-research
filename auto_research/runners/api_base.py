"""Shared direct API runner scaffolding."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from auto_research.context_builder import write_registered_context_ledger
from auto_research.plugin_bundle import PluginBundleInfo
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
    retry_decision,
    run_json_from_text,
)
from auto_research.runners.tools import WorkspaceTools
from auto_research.skill_library import SkillLibrary


class DirectAPIRunner(BasicProfileMixin, TraceMixin):
    def __init__(
        self,
        *,
        provider: ProviderMode,
        api_key: str | None = None,
        ingest_model: str | None = None,
        reasoning_model: str | None = None,
        plugin_model: str | None = None,
        analysis_model: str | None = None,
        writing_model: str | None = None,
        default_model: str,
        reasoning_efforts: dict[str, str] | None = None,
        python_path: str | None = None,
        codex_plugin_source_path: str | None = None,
        plugin_bundle_info: PluginBundleInfo | None = None,
        cancellation_requested: Any | None = None,
        on_child_start: Any | None = None,
        on_child_exit: Any | None = None,
    ) -> None:
        self.provider = provider.value
        self.provider_label = provider_label(provider)
        self.api_key = api_key
        self.python_path = python_path
        self.skill_library = SkillLibrary(
            codex_plugin_source_path,
            bundle=plugin_bundle_info,
            provider_mode=provider.value,
        )
        self.cancellation_requested = cancellation_requested
        self.on_child_start = on_child_start
        self.on_child_exit = on_child_exit
        self.__init_models__(
            ingest_model=ingest_model,
            reasoning_model=reasoning_model,
            plugin_model=plugin_model,
            analysis_model=analysis_model,
            writing_model=writing_model,
            default_model=default_model,
            reasoning_efforts=reasoning_efforts,
        )

    def inspect_startup(
        self,
        workspace: Path,
        timeout_s: int = 20,
        profile: str | RunnerProfile | None = None,
    ) -> RunnerResult:
        del timeout_s, profile
        ok = self.skill_library.exists()
        return RunnerResult(
            exit_code=0 if ok else 1,
            profile="api_tool_harness",
            plugins=[{"name": "social-science-research", "source": str(self.skill_library.plugin_root)}]
            if ok
            else [],
            stderr="" if ok else f"Plugin bundle missing: {self.skill_library.plugin_root}",
            provider=self.provider,
            provider_label=self.provider_label,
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
        del idle_timeout_s
        active_profile = self.profile(profile)
        if json_schema is not None:
            prompt = prompt.rstrip() + "\n\n" + schema_instruction(json_schema)
        prompt = self._augment_prompt(prompt, stage)
        attempt = 1
        while True:
            result = self._invoke_once(
                prompt,
                Path(workspace).resolve(),
                timeout_s=timeout_s,
                emit=emit,
                stage=stage,
                profile=active_profile,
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
        emit: Any | None,
        stage: str | None,
        profile: RunnerProfile,
        attempt: int,
    ) -> RunnerResult:
        trace_dir = self._next_trace_dir(workspace, emit, stage, attempt)
        prompt_path = trace_path = None
        if trace_dir is not None:
            (trace_dir / "prompt.md").write_text(prompt)
            write_registered_context_ledger(prompt, trace_dir)
            prompt_path = (trace_dir / "prompt.md").relative_to(workspace).as_posix()
            trace_path = trace_dir.relative_to(workspace).as_posix()
        self._emit_started(
            emit,
            stage=stage,
            profile=profile,
            prompt=prompt,
            prompt_path=prompt_path,
            trace_path=trace_path,
            attempt=attempt,
        )
        t0 = time.time()
        try:
            result = self._complete(
                prompt,
                workspace,
                profile=profile,
                timeout_s=timeout_s,
                trace_path=trace_path,
            )
        except Exception as e:
            result = RunnerResult(
                exit_code=1,
                duration_s=time.time() - t0,
                final_text="",
                assistant_text="",
                result_text="",
                profile=profile.name,
                is_error=True,
                errors=[str(e)],
                stderr=str(e),
                transient_class=_classify_api_exception(e),
                trace_path=trace_path,
                provider=self.provider,
                provider_label=self.provider_label,
                model=profile.model,
            )
        result.duration_s = result.duration_s or (time.time() - t0)
        assistant_path = result_path = None
        if trace_dir is not None:
            (trace_dir / "assistant_text.md").write_text(result.assistant_text or result.final_text)
            (trace_dir / "result_text.md").write_text(result.result_text or result.final_text)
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
        )
        return result

    def _augment_prompt(self, prompt: str, stage: str | None) -> str:
        skill_context = self.skill_library.stage_context(stage)
        if not skill_context:
            return prompt
        return (
            skill_context
            + "\n\n# AutoResearch Stage Request\n\n"
            + prompt
            + "\n\nUse available workspace tools to inspect and write files directly. "
            "Do not ask the user questions. If information is missing, use conservative defaults "
            "and document assumptions in the generated artifacts."
        )

    def _tools(self, workspace: Path) -> WorkspaceTools:
        return WorkspaceTools(workspace, python_path=self.python_path)

    def _complete(
        self,
        prompt: str,
        workspace: Path,
        *,
        profile: RunnerProfile,
        timeout_s: int | None,
        trace_path: str | None,
    ) -> RunnerResult:
        raise NotImplementedError

    def _sleep_with_cancel(self, duration_s: float) -> None:
        end = time.time() + max(0.0, duration_s)
        while time.time() < end:
            raise_if_cancelled(self.cancellation_requested)
            time.sleep(min(0.5, end - time.time()))


def _classify_api_exception(exc: BaseException) -> str | None:
    text = f"{type(exc).__name__}: {exc}".lower()
    if "rate" in text or "429" in text:
        return "rate_limit"
    if "overload" in text or "529" in text:
        return "overloaded"
    if any(s in text for s in ("timeout", "timed out")):
        return "idle_timeout"
    if any(s in text for s in ("connection", "network", "econnreset")):
        return "network"
    if any(s in text for s in ("500", "502", "503", "504", "server")):
        return "server_error"
    return None
