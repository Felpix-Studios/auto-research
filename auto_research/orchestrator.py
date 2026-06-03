"""Orchestrator — drives the state machine, owns error handling, persists state per stage."""

from __future__ import annotations

import hashlib
import json
import signal
import threading
import time
from collections.abc import Callable
from enum import Enum
from os import environ
from pathlib import Path
from uuid import uuid4

from auto_research import artifacts, runtime
from auto_research.analysis_language import language_label, normalize_analysis_language
from auto_research.budget import BudgetConfig
from auto_research.budget import get as get_budget
from auto_research.claude_runner import TransientStageError
from auto_research.control import (
    cancel_requested,
    clear_cancel_request,
    clear_pause_request,
    pause_requested,
    process_pending_inputs,
    write_resume_markdown,
)
from auto_research.costing import (
    ActiveCallEstimate,
    ModelRoles,
    append_cost_history,
    effective_model_roles,
    write_cost_forecast,
)
from auto_research.credentials import CredentialRequired
from auto_research.events import EventEmitter
from auto_research.plugin_bundle import (
    PluginBundleInfo,
    PluginSourceMode,
    validate_plugin_bundle,
)
from auto_research.reporters import final_report
from auto_research.runners.base import ModelRunner, ProviderMode, normalize_provider_mode
from auto_research.runners.factory import create_runner
from auto_research.stages import (
    analysis,
    data_acquirer,
    data_resolver,
    draft,
    gap_finder,
    ingest,
    lit_review,
    polish,
    qa_loop,
    research_design,
    spec_writer,
)
from auto_research.state import RunState, ThreadStatus, utcnow_iso
from auto_research.usage_accounting import BillingMode, CostKind
from auto_research.workspace import ensure_plugin_bundle_settings, ensure_plugin_settings

StageFn = Callable[[RunState, ModelRunner, BudgetConfig, EventEmitter], RunState]

STAGES: list[tuple[str, StageFn]] = [
    ("ingest",                   ingest.run),
    ("topic_seed",               gap_finder.run),
    ("spec_seed",                spec_writer.run),
    ("lit_review",               lit_review.run),
    ("research_design",          research_design.run),
    ("data_finder",              data_acquirer.run),
    ("data_resolver",            data_resolver.run),
    ("analysis_loop",            analysis.run),
    ("draft",                    draft.run),
    ("proofread_revise",         polish.proofread_revise),
    ("manuscript_review_loop",   qa_loop.run),
    ("final_polish",             polish.final_polish),
]

STAGE_ALIASES: dict[str, set[str]] = {
    "topic_seed": {"gap_finder"},
    "spec_seed": {"spec_writer"},
    "data_finder": {"data_acquirer"},
    "data_resolver": {"data_access"},
    "analysis_loop": {"analysis"},
    "manuscript_review_loop": {"qa_loop"},
    "final_polish": {"polish", "render_pdf"},
}


class EmpiricalRetryDecision(Enum):
    DONE = "done"
    RERUN_DATA = "rerun_data"
    RERUN_ANALYSIS = "rerun_analysis"
    NEEDS_ATTENTION = "needs_attention"

_AUTH_HINT_FRAGMENTS = (
    "websearch",
    "webfetch",
    "permission",
    "not allowed",
    "haven't granted",
    "havent granted",
    "have not granted",
    "permission denied",
)


def _classify_error(exc: BaseException) -> str:
    if isinstance(exc, TransientStageError):
        return "transient"
    msg = str(exc).lower()
    if any(fragment in msg for fragment in _AUTH_HINT_FRAGMENTS):
        return "auth"
    if isinstance(exc, RuntimeError):
        return "semantic"
    return "unknown"


def _suggest_action(exc: BaseException, state: RunState) -> str:
    if isinstance(exc, TransientStageError):
        return "resume"
    msg = str(exc).lower()
    if any(fragment in msg for fragment in _AUTH_HINT_FRAGMENTS):
        return "fix_permissions"
    if state.stages_completed:
        return "resume"
    return "restart"


def _emit_error(
    emit: EventEmitter,
    *,
    stage: str | None,
    exc: BaseException,
    state: RunState,
    fatal: bool = True,
) -> None:
    transient_class: str | None = None
    if isinstance(exc, TransientStageError):
        transient_class = exc.transient_class
    emit.emit(
        "error",
        stage=stage,
        message=str(exc),
        fatal=fatal,
        error_class=_classify_error(exc),
        transient_class=transient_class,
        last_completed_stage=state.stages_completed[-1] if state.stages_completed else None,
        suggested_action=_suggest_action(exc, state),
    )


REQUIRED_SLASH_COMMANDS = {
    "social-science-research:lit-review",
    "social-science-research:data-finder",
    "social-science-research:data-analysis",
    "social-science-research:review-r",
    "social-science-research:write-paper",
    "social-science-research:quality-gate",
    "social-science-research:review-paper",
    "social-science-research:revise-paper",
    "social-science-research:proofread",
    "social-science-research:validate-bib",
}


def _plugin_adapter_mode(provider_mode: ProviderMode, bundle: PluginBundleInfo) -> str:
    if provider_mode == ProviderMode.CLAUDE_CODE_CLI and bundle.source_mode == PluginSourceMode.INSTALLED:
        return "installed_native_plugin"
    return "bundled_prompt_adapter"


def _emit_plugin_bundle_events(emit: EventEmitter, bundle: PluginBundleInfo) -> None:
    requested = bundle.requested_source_mode or bundle.source_mode
    if requested == PluginSourceMode.INSTALLED and bundle.source_mode == PluginSourceMode.BUNDLED:
        emit.emit(
            "plugin_installed_override_missing",
            requested_source_mode=requested.value,
            fallback_source_mode=bundle.source_mode.value,
            fallback_reason=bundle.fallback_reason,
            plugin_source_path=str(bundle.root),
        )
    emit.emit(
        "plugin_bundle_resolved",
        name=bundle.name,
        version=bundle.version,
        source_mode=bundle.source_mode.value,
        requested_source_mode=requested.value,
        source_path=str(bundle.root),
        tree_hash=bundle.tree_hash,
        canonical_provider=bundle.canonical_provider,
        fallback_reason=bundle.fallback_reason,
    )
    issues = validate_plugin_bundle(bundle.root)
    emit.emit(
        "plugin_bundle_validated",
        name=bundle.name,
        version=bundle.version,
        source_path=str(bundle.root),
        valid=not any(issue.severity == "error" for issue in issues),
        issues=[issue.__dict__ for issue in issues],
    )
    emit.emit(
        "plugin_bundle_materialized",
        name=bundle.name,
        version=bundle.version,
        materialized_path=".auto_research/plugin/social-science-research",
        tree_hash=bundle.tree_hash,
    )


def run(
    workspace: Path,
    mode: str,
    provider_mode: str | None = None,
    claude_bin: str = "claude",
    codex_bin: str = "codex",
    restart: bool = False,
    resume: bool = False,
    ingest_model: str | None = None,
    reasoning_model: str | None = None,
    plugin_model: str | None = None,
    analysis_model: str | None = None,
    writing_model: str | None = None,
    codex_model: str | None = None,
    codex_plugin_source_path: str | None = None,
    plugin_source_mode: str | PluginSourceMode = PluginSourceMode.BUNDLED,
    installed_plugin_path: str | None = None,
    analysis_language: str | None = None,
    python_path: str | None = None,
    allow_generated_data_collection: bool = False,
) -> int:
    workspace = Path(workspace).resolve()
    if not workspace.exists():
        raise FileNotFoundError(f"workspace not found: {workspace}")
    ensure_plugin_settings(workspace)
    deprecated_plugin_arg_used = False
    if codex_plugin_source_path and installed_plugin_path is None:
        installed_plugin_path = codex_plugin_source_path
        plugin_source_mode = PluginSourceMode.INSTALLED
        deprecated_plugin_arg_used = True
    plugin_bundle = ensure_plugin_bundle_settings(
        workspace,
        plugin_source_mode,
        installed_plugin_path=installed_plugin_path,
    )

    state = RunState.load_or_create(workspace, mode)
    persisted_analysis_language = normalize_analysis_language(state.analysis_language).value
    state, _ = runtime.reconcile_stale_state(workspace, state)
    _, is_live, _ = runtime.effective_status(workspace, state)

    if restart or (state.status in {ThreadStatus.FAILED.value, ThreadStatus.DONE.value} and not resume):
        runtime.clear_runtime(workspace)
        clear_pause_request(workspace)
        clear_cancel_request(workspace)
        state = RunState(
            workspace_path=str(workspace),
            budget_mode=mode,
            run_id=uuid4().hex,
            analysis_language=persisted_analysis_language,
        )
    elif state.status in runtime.ACTIVE_STATUSES and is_live:
        raise RuntimeError(f"workspace already has a live run; use --restart: {workspace}")
    elif state.status in runtime.ACTIVE_STATUSES and not resume:
        raise RuntimeError(f"workspace has an interrupted active state; use --resume or --restart: {workspace}")
    elif state.status in {
        ThreadStatus.PAUSED.value,
        ThreadStatus.CANCELLED.value,
        ThreadStatus.INTERRUPTED.value,
    } and not resume:
        raise RuntimeError(f"workspace is {state.status}; use --resume or --restart: {workspace}")
    elif not state.run_id:
        state.run_id = uuid4().hex
    active_provider = normalize_provider_mode(provider_mode or state.provider_mode)
    active_analysis_language = normalize_analysis_language(analysis_language or state.analysis_language)
    if resume:
        clear_pause_request(workspace)
        clear_cancel_request(workspace)
    state.budget_mode = mode  # update in case the user re-ran with a different mode
    state.provider_mode = active_provider.value
    state.analysis_language = active_analysis_language.value
    state.plugin_source_mode = plugin_bundle.source_mode.value
    state.plugin_source_path = str(plugin_bundle.root)
    state.plugin_version = plugin_bundle.version
    state.plugin_tree_hash = plugin_bundle.tree_hash
    state.plugin_adapter_mode = _plugin_adapter_mode(active_provider, plugin_bundle)
    state.provider_model_overrides = {
        key: value
        for key, value in {
            "ingest_model": ingest_model,
            "reasoning_model": reasoning_model,
            "plugin_model": plugin_model,
            "analysis_model": analysis_model,
            "writing_model": writing_model,
            "codex_model": codex_model,
        }.items()
        if (value or "").strip()
    }
    state.allow_generated_data_collection = False
    state_path = workspace / "state.json"

    budget: BudgetConfig = get_budget(mode)
    emit_ref: dict[str, EventEmitter] = {}
    model_roles_ref: dict[str, ModelRoles] = {}
    active_call_ref: dict[str, ActiveCallEstimate | None] = {"active": None}
    history_appended = False

    def on_engine_event(event: dict) -> None:
        nonlocal history_appended
        event_type = event.get("type")
        if event_type == "claude_call_started":
            active_call_ref["active"] = ActiveCallEstimate(
                stage=str(event.get("stage") or state.current_stage or ""),
                model=event.get("model"),
                prompt_chars=int(event.get("prompt_chars") or 0),
                attempt=event.get("attempt"),
            )
        elif event_type == "claude_progress" and active_call_ref.get("active") is not None:
            active = active_call_ref["active"]
            assert active is not None
            active_call_ref["active"] = ActiveCallEstimate(
                stage=active.stage,
                model=active.model,
                prompt_chars=active.prompt_chars,
                elapsed_s=float(event.get("elapsed_s") or active.elapsed_s or 0.0),
                tool_calls=int(event.get("tool_calls") or active.tool_calls or 0),
                text_chars=int(event.get("text_chars") or active.text_chars or 0),
                subagents=active.subagents,
                attempt=active.attempt,
            )
        elif event_type == "claude_subagent" and active_call_ref.get("active") is not None:
            active = active_call_ref["active"]
            assert active is not None
            active_call_ref["active"] = replace_active_call(active, subagents=active.subagents + 1)
        elif event_type == "claude_tool_call" and active_call_ref.get("active") is not None:
            active = active_call_ref["active"]
            assert active is not None
            active_call_ref["active"] = replace_active_call(active, tool_calls=active.tool_calls + 1)
        elif event_type == "claude_call_finished":
            active_call_ref["active"] = None
            try:
                state.cost_usd += float(event.get("cost_usd") or 0.0)
                state.tokens_in += int(event.get("tokens_in") or 0)
                state.tokens_out += int(event.get("tokens_out") or 0)
                state.cache_read_tokens += int(event.get("cache_read_tokens") or 0)
                state.cache_creation_tokens += int(event.get("cache_creation_tokens") or 0)
                state.reasoning_output_tokens += int(event.get("reasoning_output_tokens") or 0)
                state.web_search_requests += int(event.get("web_search_requests") or 0)
                state.api_rate_estimate_usd += float(event.get("api_rate_estimate_usd") or 0.0)
                state.provider_reported_cost_usd += float(event.get("provider_reported_cost_usd") or 0.0)
                state.cost_kind = _merge_cost_kind(state.cost_kind, event.get("cost_kind"))
                state.billing_mode = _merge_billing_mode(state.billing_mode, event.get("billing_mode"))
            except (TypeError, ValueError):
                pass

        if event_type not in {
            "engine_start",
            "stage_start",
            "claude_call_started",
            "claude_progress",
            "claude_tool_call",
            "claude_subagent",
            "stage_end",
            "claude_call_finished",
            "engine_done",
        }:
            return
        active_emit = emit_ref.get("emit")
        if active_emit is None:
            return
        _safe_write_cost_forecast(
            workspace,
            state,
            budget,
            None if event_type == "engine_done" else active_emit,
            model_roles=model_roles_ref.get("roles"),
            active_call=active_call_ref.get("active"),
        )
        if event_type == "engine_done" and not history_appended:
            append_cost_history(
                workspace,
                state,
                budget,
                model_roles=model_roles_ref.get("roles"),
            )
            history_appended = True

    emit = EventEmitter(workspace / "events.jsonl", run_id=state.run_id, on_event=on_engine_event)
    emit_ref["emit"] = emit

    state.status = ThreadStatus.STARTING.value
    if state.started_at is None or restart or not resume:
        state.started_at = utcnow_iso()
    state.finished_at = None
    state.error = None
    state.pause_requested_at = None
    state.paused_at = None
    state.current_stage = None
    state.save(state_path)
    runtime.init_runtime(workspace, run_id=str(state.run_id), status=ThreadStatus.STARTING.value)

    cancel_event = threading.Event()
    restore_signal_handlers = _install_cancel_handlers(cancel_event)
    heartbeat_stop = threading.Event()
    runtime.start_heartbeat(workspace, heartbeat_stop)

    defaults = _provider_model_defaults(active_provider, budget, codex_model=codex_model)
    plugin_model_effective = _model_or_budget_default(plugin_model, defaults["plugin_model"])
    plugin_override = bool((plugin_model or "").strip())
    analysis_default = plugin_model_effective if plugin_override else defaults["analysis_model"]
    writing_default = plugin_model_effective if plugin_override else defaults["writing_model"]

    runner = create_runner(
        active_provider,
        claude_bin=claude_bin,
        codex_bin=codex_bin,
        ingest_model=_model_or_budget_default(ingest_model, defaults["ingest_model"]),
        reasoning_model=_model_or_budget_default(reasoning_model, defaults["reasoning_model"]),
        plugin_model=plugin_model_effective,
        analysis_model=_model_or_budget_default(analysis_model, analysis_default),
        writing_model=_model_or_budget_default(writing_model, writing_default),
        codex_model=codex_model,
        reasoning_efforts=_provider_reasoning_efforts(active_provider, mode),
        budget_mode=mode,
        model_overrides=state.provider_model_overrides,
        plugin_source_mode=plugin_bundle.source_mode,
        installed_plugin_path=installed_plugin_path,
        plugin_bundle_info=plugin_bundle,
        python_path=python_path,
        cancellation_requested=lambda: _cancellation_requested(workspace, cancel_event),
        on_child_start=lambda pid, stage: runtime.mark_child_active(workspace, pid, stage),
        on_child_exit=lambda: runtime.clear_child(workspace),
    )
    if active_provider not in {ProviderMode.CLAUDE_CODE_CLI, ProviderMode.CODEX_CLI}:
        model_roles_ref["roles"] = effective_model_roles(budget, runner)

    try:
        emit.emit(
            "engine_start",
            workspace=str(workspace),
            mode=mode,
            budget=budget.name,
            provider_mode=active_provider.value,
            provider_label=getattr(runner, "provider_label", active_provider.value),
            analysis_language=active_analysis_language.value,
            analysis_language_label=language_label(active_analysis_language),
            restart=restart,
            resume=resume,
            allow_generated_data_collection=False,
            plugin_source_mode=plugin_bundle.source_mode.value,
            plugin_source_path=str(plugin_bundle.root),
            plugin_version=plugin_bundle.version,
            plugin_tree_hash=plugin_bundle.tree_hash,
            plugin_adapter_mode=state.plugin_adapter_mode,
        )
        if deprecated_plugin_arg_used:
            emit.emit(
                "plugin_deprecation_warning",
                deprecated_arg="--codex-plugin-source-path",
                replacement_args=[
                    "--plugin-source-mode",
                    "installed",
                    "--installed-plugin-path",
                    installed_plugin_path,
                ],
            )
        _emit_plugin_bundle_events(emit, plugin_bundle)
        emit.emit(
            "plugin_adapter_mode_selected",
            provider=active_provider.value,
            adapter_mode=state.plugin_adapter_mode,
            source_mode=plugin_bundle.source_mode.value,
        )
        if allow_generated_data_collection:
            emit.emit(
                "validation_warning",
                stage="engine_start",
                severity="warning",
                code="generated_data_flag_ignored",
                message=(
                    "--allow-generated-data-collection is deprecated and ignored; "
                    "empirical runs require verified real data."
                ),
            )
        state.status = ThreadStatus.RUNNING.value
        state.save(state_path)
        runtime.update_runtime(workspace, status=ThreadStatus.RUNNING.value)

        if not environ.get("AUTO_RESEARCH_SKIP_PLUGIN_HEALTH"):
            try:
                _raise_if_cancelled(workspace, cancel_event)
                health = runner.inspect_startup(workspace, profile="plugin_skill")
                if active_provider == ProviderMode.CLAUDE_CODE_CLI:
                    if health.slash_commands is None:
                        raise RuntimeError(f"could not inspect Claude Code startup: {health.stderr.strip()}")
                    if plugin_bundle.source_mode == PluginSourceMode.INSTALLED:
                        missing = sorted(REQUIRED_SLASH_COMMANDS - set(health.slash_commands))
                        if missing:
                            raise RuntimeError(
                                "social-science-research plugin missing slash commands: "
                                + ", ".join(missing)
                            )
                        message = "social-science-research installed plugin loaded with required workflow commands"
                    else:
                        if health.exit_code != 0:
                            raise RuntimeError(f"bundled plugin health failed: {health.stderr.strip()}")
                        message = "bundled Social Science Research plugin prompt adapter is available"
                elif active_provider == ProviderMode.CODEX_CLI:
                    if health.exit_code != 0:
                        raise RuntimeError(f"Codex plugin health failed: {health.stderr.strip()}")
                    message = "social-science-research Codex plugin workspace wiring is available"
                else:
                    if health.exit_code != 0:
                        raise RuntimeError(f"direct API tool harness unavailable: {health.stderr.strip()}")
                    message = "direct API tool harness and Social Science Research skill library are available"
                emit.emit(
                    "info",
                    stage="plugin_health",
                    message=message,
                    provider=active_provider.value,
                    provider_label=getattr(runner, "provider_label", active_provider.value),
                    claude_version=health.claude_version,
                    profile=health.profile,
                )
            except runtime.RunCancelled:
                raise
            except Exception as e:
                _emit_error(emit, stage="plugin_health", exc=e, state=state, fatal=True)
                state.status = ThreadStatus.FAILED.value
                state.error = f"plugin_health: {e}"
                state.current_stage = None
                state.finished_at = utcnow_iso()
                runtime.update_runtime(
                    workspace,
                    status=ThreadStatus.FAILED.value,
                    active_stage=None,
                    last_error=state.error,
                )
                state.save(state_path)
                try:
                    final_report.run(state, runner, budget, emit)
                    state.save(state_path)
                except Exception as e2:
                    _emit_error(
                        emit,
                        stage="report",
                        exc=RuntimeError(f"final_report failed too: {e2}"),
                        state=state,
                        fatal=False,
                    )
                emit.emit(
                    "engine_done",
                    status=state.status,
                    manuscript_path=None,
                    error=state.error,
                    last_completed_stage=state.stages_completed[-1] if state.stages_completed else None,
                )
                return 1

        aborted = False
        for idx, (name, fn) in enumerate(STAGES):
            if name == "report":
                continue
            _raise_if_cancelled(workspace, cancel_event)
            if (
                name in {"data_finder", "data_resolver", "analysis_loop"}
                and state.research_track == "empirical"
                and not _empirical_analysis_ready(state, workspace)
            ):
                try:
                    state, paused = _run_empirical_real_data_loop(
                        workspace,
                        state,
                        state_path,
                        runner,
                        budget,
                        emit,
                        cancel_event,
                    )
                except runtime.RunCancelled:
                    raise
                except CredentialRequired as e:
                    return _pause_for_credential(
                        workspace,
                        state,
                        state_path,
                        emit,
                        stage="data_resolver",
                        credential=e,
                    )
                except Exception as e:
                    _emit_error(emit, stage="analysis_loop", exc=e, state=state, fatal=True)
                    state.status = ThreadStatus.FAILED.value
                    state.error = f"analysis_loop: {e}"
                    state.current_stage = None
                    state.finished_at = utcnow_iso()
                    state.save(state_path)
                    runtime.update_runtime(
                        workspace,
                        status=ThreadStatus.FAILED.value,
                        active_stage=None,
                        last_error=state.error,
                    )
                    aborted = True
                if aborted:
                    break
                if paused:
                    return _pause_at_boundary(workspace, state, state_path, emit, next_stage=name)
                continue
            if _stage_already_completed(name, state.stages_completed):
                emit.emit("info", message=f"skipping {name} (already completed)")
                continue
            if pause_requested(workspace):
                return _pause_at_boundary(workspace, state, state_path, emit, next_stage=name)
            before_context = artifacts.snapshot(workspace)
            state = process_pending_inputs(workspace, runner, budget, emit, state)
            artifacts.emit_changes(workspace, before_context, artifacts.snapshot(workspace), "user_context", emit)
            state.save(state_path)
            _raise_if_cancelled(workspace, cancel_event)
            if pause_requested(workspace):
                return _pause_at_boundary(workspace, state, state_path, emit, next_stage=name)
            state.current_stage = name
            state.status = ThreadStatus.RUNNING.value
            state.save(state_path)
            runtime.update_runtime(workspace, status=ThreadStatus.RUNNING.value, active_stage=name)
            emit.emit("stage_start", stage=name)
            t0 = time.time()
            try:
                with artifacts.LiveArtifactMonitor(workspace, name, emit):
                    state = fn(state, runner, budget, emit)
                    _raise_if_cancelled(workspace, cancel_event)
            except runtime.RunCancelled:
                raise
            except CredentialRequired as e:
                return _pause_for_credential(
                    workspace,
                    state,
                    state_path,
                    emit,
                    stage=name,
                    credential=e,
                )
            except Exception as e:
                _emit_error(emit, stage=name, exc=e, state=state, fatal=True)
                state.status = ThreadStatus.FAILED.value
                state.error = f"{name}: {e}"
                state.current_stage = None
                state.finished_at = utcnow_iso()
                state.save(state_path)
                runtime.update_runtime(
                    workspace,
                    status=ThreadStatus.FAILED.value,
                    active_stage=None,
                    last_error=state.error,
                )
                aborted = True
                break
            state.stages_completed.append(name)
            # Claude call costs are aggregated from compact finish events when reports or the UI need them.
            state.save(state_path)
            runtime.update_runtime(workspace, active_stage=None)
            emit.emit("stage_end", stage=name, duration_s=round(time.time() - t0, 2))
            next_stage = _next_stage_after(idx, state.stages_completed)
            if pause_requested(workspace):
                return _pause_at_boundary(workspace, state, state_path, emit, next_stage=next_stage)

        if not aborted:
            state.status = ThreadStatus.DONE.value
        state.current_stage = None
        state.finished_at = utcnow_iso()
        runtime.update_runtime(workspace, status=state.status, active_stage=None, exit_code=0 if not aborted else 1)
        state.save(state_path)
        try:
            final_report.run(state, runner, budget, emit)
            state.save(state_path)
        except Exception as e:
            _emit_error(
                emit,
                stage="report",
                exc=RuntimeError(f"final_report failed: {e}"),
                state=state,
                fatal=False,
            )
        emit.emit(
            "engine_done",
            status=state.status,
            manuscript_path=state.manuscript_path,
            error=state.error,
            last_completed_stage=state.stages_completed[-1] if state.stages_completed else None,
        )
        return 0 if state.status == ThreadStatus.DONE.value else 1
    except runtime.RunCancelled:
        return _cancel_run(workspace, state, state_path, emit)
    finally:
        heartbeat_stop.set()
        restore_signal_handlers()
        if state.status not in runtime.ACTIVE_STATUSES:
            runtime.clear_runtime(workspace)


def _next_stage_after(idx: int, completed: list[str]) -> str | None:
    for name, _ in STAGES[idx + 1 :]:
        if name == "report":
            continue
        if not _stage_already_completed(name, completed):
            return name
    return None


def _run_empirical_real_data_loop(
    workspace: Path,
    state: RunState,
    state_path: Path,
    runner: ModelRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
    cancel_event: threading.Event,
) -> tuple[RunState, bool]:
    """Run empirical data stages with stage-aware retry routing."""
    loop_attempt = 0
    data_attempt = 0
    analysis_attempt = 0
    retry_context: str | None = None
    retry_data = not state.real_data_verified
    max_loops = _empirical_retry_loop_limit()
    while True:
        loop_attempt += 1
        if max_loops is not None and loop_attempt > max_loops:
            failure_class = "data_unverified" if not state.real_data_verified else _analysis_failure_class(workspace)
            return _continue_empirical_loop_with_caveats(
                workspace,
                state,
                state_path,
                emit,
                loop_attempt=loop_attempt,
                max_loops=max_loops,
                failure_class=failure_class,
                degradation_reason="empirical_retry_limit_continuing_with_caveats",
                reason=(
                    f"empirical real-data retry loop reached limit ({max_loops}) "
                    "without clean real-data analysis"
                ),
            )
        _raise_if_cancelled(workspace, cancel_event)
        if pause_requested(workspace):
            return state, True

        if retry_data:
            data_attempt += 1
            backtrack = data_attempt > 1
            data_retry_context = retry_context
            data_backtrack = backtrack
            state = _run_loop_stage(
                workspace,
                state,
                state_path,
                runner,
                budget,
                emit,
                cancel_event,
                "data_finder",
                lambda s, r, b, e, ctx=data_retry_context, bt=data_backtrack: data_acquirer.run(
                    s,
                    r,
                    b,
                    e,
                    extra_context=ctx,
                    backtrack=bt,
                ),
            )
            state = _run_loop_stage(
                workspace,
                state,
                state_path,
                runner,
                budget,
                emit,
                cancel_event,
                "data_resolver",
                data_resolver.run,
            )
        if not state.real_data_verified:
            state.data_search_redos_run += 1
            retry_context = _empirical_retry_context(workspace, "real data source group did not verify")
            _emit_empirical_retry(
                emit,
                state,
                loop_attempt,
                retry_context,
                decision=EmpiricalRetryDecision.RERUN_DATA,
                retry_plan=["data_finder", "data_resolver"],
            )
            retry_data = True
            _sleep_empirical_retry(loop_attempt)
            continue

        retry_data = False
        analysis_attempt += 1
        analysis_retry_context = retry_context
        analysis_backtrack = analysis_attempt > 1 or data_attempt > 1
        state = _run_loop_stage(
            workspace,
            state,
            state_path,
            runner,
            budget,
            emit,
            cancel_event,
            "analysis_loop",
            lambda s, r, b, e, ctx=analysis_retry_context, bt=analysis_backtrack: analysis.run(
                s,
                r,
                b,
                e,
                extra_context=ctx,
                backtrack=bt,
            ),
        )
        decision = _empirical_retry_decision(state, workspace)
        emit.emit(
            "analysis_retry_decision",
            stage="analysis_loop",
            decision=decision.value,
            loop_attempt=loop_attempt,
            data_attempt=data_attempt,
            analysis_attempt=analysis_attempt,
            failure_class=_analysis_failure_class(workspace),
            data_selection_hash=_file_hash(workspace / state.data_selection_path) if state.data_selection_path else "",
            data_access_hash=_file_hash(workspace / "quality_reports" / "sidecars" / "data_access_manifest.json"),
        )
        if decision is EmpiricalRetryDecision.DONE:
            for stage_name in ("data_finder", "data_resolver", "analysis_loop"):
                if not _stage_already_completed(stage_name, state.stages_completed):
                    state.stages_completed.append(stage_name)
            state.current_stage = None
            state.save(state_path)
            runtime.update_runtime(workspace, active_stage=None)
            return state, False

        if decision is EmpiricalRetryDecision.NEEDS_ATTENTION:
            return _continue_empirical_loop_with_caveats(
                workspace,
                state,
                state_path,
                emit,
                loop_attempt=loop_attempt,
                max_loops=max_loops,
                failure_class=_analysis_failure_class(workspace),
                degradation_reason="empirical_review_blocker_continuing_with_caveats",
                reason="empirical analysis requires attention; continuing with caveats",
            )

        if decision is EmpiricalRetryDecision.RERUN_DATA:
            state.data_search_redos_run += 1
            retry_context = _empirical_retry_context(workspace, "analysis invalidated the verified data selection")
            _emit_empirical_retry(
                emit,
                state,
                loop_attempt,
                retry_context,
                decision=decision,
                retry_plan=["data_finder", "data_resolver"],
            )
            retry_data = True
            _sleep_empirical_retry(loop_attempt)
            continue

        retry_context = _empirical_retry_context(workspace, "analysis did not pass real-data policy")
        _emit_empirical_retry(
            emit,
            state,
            loop_attempt,
            retry_context,
            decision=EmpiricalRetryDecision.RERUN_ANALYSIS,
            retry_plan=["analysis_loop"],
        )
        retry_data = False
        _sleep_empirical_retry(loop_attempt)


def _continue_empirical_loop_with_caveats(
    workspace: Path,
    state: RunState,
    state_path: Path,
    emit: EventEmitter,
    *,
    loop_attempt: int,
    max_loops: int | None,
    failure_class: str,
    degradation_reason: str,
    reason: str,
) -> tuple[RunState, bool]:
    emit.emit(
        "analysis_retry_decision",
        stage="analysis_loop",
        decision=EmpiricalRetryDecision.NEEDS_ATTENTION.value,
        loop_attempt=loop_attempt,
        max_loops=max_loops,
        failure_class=failure_class,
        message=reason,
    )
    analysis.write_empirical_continuation_manifest(
        state,
        workspace,
        emit,
        reason=reason,
        failure_class=failure_class,
    )
    emit.emit(
        "stage_degraded",
        stage="analysis_loop",
        degradation_reason=degradation_reason,
        failure_class=failure_class,
        message=reason,
    )
    for stage_name in ("data_finder", "data_resolver", "analysis_loop"):
        if not _stage_already_completed(stage_name, state.stages_completed):
            state.stages_completed.append(stage_name)
    state.current_stage = None
    state.save(state_path)
    runtime.update_runtime(workspace, active_stage=None)
    return state, False


def _run_loop_stage(
    workspace: Path,
    state: RunState,
    state_path: Path,
    runner: ModelRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
    cancel_event: threading.Event,
    name: str,
    fn: StageFn,
) -> RunState:
    _raise_if_cancelled(workspace, cancel_event)
    if pause_requested(workspace):
        return state
    state.current_stage = name
    state.status = ThreadStatus.RUNNING.value
    state.save(state_path)
    runtime.update_runtime(workspace, status=ThreadStatus.RUNNING.value, active_stage=name)
    emit.emit("stage_start", stage=name)
    t0 = time.time()
    with artifacts.LiveArtifactMonitor(workspace, name, emit):
        state = fn(state, runner, budget, emit)
        _raise_if_cancelled(workspace, cancel_event)
    state.save(state_path)
    runtime.update_runtime(workspace, active_stage=None)
    emit.emit("stage_end", stage=name, duration_s=round(time.time() - t0, 2))
    return state


def _empirical_analysis_ready(state: RunState, workspace: Path) -> bool:
    if analysis.analysis_manifest_ok(workspace):
        return True
    return analysis.analysis_manifest_allows_draft(workspace)


def _empirical_retry_context(workspace: Path, reason: str) -> str:
    chunks = [f"Empirical real-data retry required: {reason}."]
    for rel in (
        "quality_reports/sidecars/data_access_manifest.json",
        "quality_reports/sidecars/analysis_manifest.json",
    ):
        path = workspace / rel
        if path.exists():
            chunks.append(f"\n{rel}\n---\n{path.read_text(errors='replace')[:6000]}\n---")
    chunks.append(
        "\nFind a complete external real-data source group. Do not recommend synthetic, simulated, "
        "placeholder, fabricated, model-generated, or internally generated empirical observations."
    )
    return "\n".join(chunks)


def _empirical_retry_decision(state: RunState, workspace: Path) -> EmpiricalRetryDecision:
    if analysis.analysis_manifest_ok(workspace):
        return EmpiricalRetryDecision.DONE
    if not state.real_data_verified:
        return EmpiricalRetryDecision.RERUN_DATA
    failure_class = _analysis_failure_class(workspace)
    if analysis.analysis_manifest_allows_draft(workspace) or failure_class in {
        "substantive_identification_blocker",
        "review_requires_attention",
        "manuscript_handoff_blocker",
        "artifact_size_warning",
    }:
        return EmpiricalRetryDecision.NEEDS_ATTENTION
    if failure_class in {
        "synthetic_data",
        "missing_provenance",
        "invalid_provenance",
        "misplaced_provenance",
        "idle_timeout",
        "analysis_exec_failure",
        "python_dependency_missing",
        "r_dependency_missing",
        "missing_run_script",
        "provider_exit",
        "analysis_failed",
    }:
        return EmpiricalRetryDecision.RERUN_ANALYSIS
    return EmpiricalRetryDecision.RERUN_ANALYSIS


def _analysis_failure_class(workspace: Path) -> str:
    manifest = workspace / "quality_reports" / "sidecars" / "analysis_manifest.json"
    if not manifest.exists():
        return "missing_analysis_manifest"
    try:
        data = json.loads(manifest.read_text(errors="replace"))
    except json.JSONDecodeError:
        return "invalid_analysis_manifest"
    payload = data.get("payload", {}) if isinstance(data, dict) else {}
    caveats = data.get("caveats", []) if isinstance(data, dict) else []
    if isinstance(payload, dict):
        payload_class = str(payload.get("failure_class") or "").strip()
        if payload_class and payload_class != "none":
            return payload_class
    text = " ".join(str(item) for item in [data.get("summary", ""), *list(caveats or [])])
    if isinstance(payload, dict):
        text += " " + " ".join(str(item) for item in payload.get("limitations", []) or [])
        text += " " + str(payload.get("analysis_review_summary") or "")
        text += " " + str(payload.get("analysis_review_issue_categories") or "")
        text += " " + str(payload.get("r_review_summary") or "")
        text += " " + str(payload.get("r_review_issue_categories") or "")
        rejected = payload.get("rejected_artifacts")
        if rejected:
            text += " synthetic"
    lower = text.lower()
    if any(
        marker in lower
        for marker in (
            "causal credibility",
            "causal-credibility",
            "identification",
            "pretrend",
            "pre-trend",
            "placebo",
            "parallel trends",
            "unsupported causal",
            "not manuscript-ready causal",
        )
    ):
        return "substantive_identification_blocker"
    if (
        ("analysis review" in lower or "r review" in lower or "python review" in lower)
        and ("critical" in lower or "high" in lower or "severe" in lower)
    ):
        return "review_requires_attention"
    if "synthetic" in lower or "simulated" in lower or "placeholder" in lower:
        return "synthetic_data"
    if "workspace root" in lower and "data_provenance.json" in lower:
        return "misplaced_provenance"
    if "not valid json" in lower and "data_provenance.json" in lower:
        return "invalid_provenance"
    if "data_provenance.json" in lower:
        return "missing_provenance"
    if "idle_timeout_local" in lower or "idle timeout" in lower:
        return "idle_timeout"
    if "rscript not found" in lower:
        return "r_dependency_missing"
    if "analysis execution exited" in lower:
        return "r_exec_failure"
    if "no run-all" in lower:
        return "missing_run_script"
    return "analysis_failed"


def _file_hash(path: Path) -> str:
    if not path.exists() or not path.is_file():
        return ""
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _emit_empirical_retry(
    emit: EventEmitter,
    state: RunState,
    attempt: int,
    context: str,
    *,
    decision: EmpiricalRetryDecision,
    retry_plan: list[str],
) -> None:
    backoff = _empirical_retry_backoff_s(attempt)
    emit.emit(
        "stage_retrying",
        stage=retry_plan[0],
        attempt=attempt,
        transient_class="real_data_policy",
        decision=decision.value,
        retry_plan=retry_plan,
        next_backoff_s=backoff,
        message=(
            "empirical run did not obtain clean real-data analysis; "
            + ("retrying analysis with existing verified data" if retry_plan == ["analysis_loop"] else "retrying data discovery")
        ),
        data_search_redos_run=state.data_search_redos_run,
        context_preview=context[:500],
    )


def _sleep_empirical_retry(attempt: int) -> None:
    delay = _empirical_retry_backoff_s(attempt)
    if delay > 0:
        time.sleep(delay)


def _empirical_retry_backoff_s(attempt: int) -> float:
    raw = environ.get("AUTO_RESEARCH_DATA_RETRY_BACKOFF_S", "0")
    try:
        base = float(raw)
    except ValueError:
        base = 0.0
    if base <= 0:
        return 0.0
    return min(30.0, base * (2 ** max(0, min(attempt - 1, 5))))


def _empirical_retry_loop_limit() -> int | None:
    raw = environ.get("AUTO_RESEARCH_EMPIRICAL_MAX_LOOPS") or environ.get("AUTO_RESEARCH_DATA_RETRY_MAX_LOOPS") or "6"
    raw = raw.strip()
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value > 0 else None


def _stage_already_completed(name: str, completed: list[str]) -> bool:
    completed_set = set(completed)
    return name in completed_set or bool(STAGE_ALIASES.get(name, set()) & completed_set)


def _model_or_budget_default(configured: str | None, default: str | None) -> str:
    configured = (configured or "").strip()
    return configured or (default or "")


def _provider_model_defaults(
    provider: ProviderMode,
    budget: BudgetConfig,
    *,
    codex_model: str | None = None,
) -> dict[str, str]:
    if provider == ProviderMode.CODEX_CLI:
        model = (codex_model or "").strip() or "gpt-5.5"
        return {
            "ingest_model": model,
            "reasoning_model": model,
            "plugin_model": model,
            "analysis_model": model,
            "writing_model": model,
        }
    if provider == ProviderMode.OPENAI_API:
        model = "gpt-5.5"
        return {
            "ingest_model": model,
            "reasoning_model": model,
            "plugin_model": model,
            "analysis_model": model,
            "writing_model": model,
        }
    return {
        "ingest_model": budget.ingest_model,
        "reasoning_model": budget.reasoning_model,
        "plugin_model": budget.plugin_model,
        "analysis_model": budget.analysis_model,
        "writing_model": budget.writing_model,
    }


def _provider_reasoning_efforts(provider: ProviderMode, mode: str) -> dict[str, str]:
    if provider not in {ProviderMode.CODEX_CLI, ProviderMode.OPENAI_API}:
        return {}
    if mode == "fast-and-dirty":
        effort = "low"
        return {
            "structured_ingest": effort,
            "structured_reasoning": effort,
            "plugin_skill": effort,
            "plugin_analysis": effort,
            "plugin_writing": effort,
        }
    if mode == "tenure-track-professor":
        effort = "high"
        return {
            "structured_ingest": effort,
            "structured_reasoning": effort,
            "plugin_skill": effort,
            "plugin_analysis": effort,
            "plugin_writing": effort,
        }
    return {
        "structured_ingest": "medium",
        "structured_reasoning": "medium",
        "plugin_skill": "medium",
        "plugin_analysis": "high",
        "plugin_writing": "high",
    }


def _openai_effort_for_mode(mode: str) -> str:
    if mode == "fast-and-dirty":
        return "low"
    if mode == "tenure-track-professor":
        return "high"
    return "medium"


def replace_active_call(active: ActiveCallEstimate, **updates) -> ActiveCallEstimate:
    data = {
        "stage": active.stage,
        "model": active.model,
        "prompt_chars": active.prompt_chars,
        "elapsed_s": active.elapsed_s,
        "tool_calls": active.tool_calls,
        "text_chars": active.text_chars,
        "subagents": active.subagents,
        "attempt": active.attempt,
    }
    data.update(updates)
    return ActiveCallEstimate(**data)


def _safe_write_cost_forecast(
    workspace: Path,
    state: RunState,
    budget: BudgetConfig,
    emit: EventEmitter | None,
    *,
    model_roles: ModelRoles | None = None,
    active_call: ActiveCallEstimate | None = None,
) -> None:
    try:
        write_cost_forecast(
            workspace,
            state,
            budget,
            emit=emit,
            current_stage=state.current_stage,
            model_roles=model_roles,
            active_call=active_call,
        )
    except Exception as e:
        if emit is not None:
            emit.emit(
                "info",
                stage="cost_forecast",
                message=f"cost forecast unavailable: {e}",
            )


def _install_cancel_handlers(cancel_event: threading.Event) -> Callable[[], None]:
    previous: dict[int, signal.Handlers] = {}

    def handler(signum: int, _frame: object) -> None:
        cancel_event.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            previous[sig] = signal.getsignal(sig)
            signal.signal(sig, handler)
        except ValueError:
            # Signals can only be installed from the main thread.
            continue

    def restore() -> None:
        for sig, old_handler in previous.items():
            try:
                signal.signal(sig, old_handler)
            except ValueError:
                pass

    return restore


def _cancellation_requested(workspace: Path, cancel_event: threading.Event) -> bool:
    return cancel_event.is_set() or cancel_requested(workspace)


def _raise_if_cancelled(workspace: Path, cancel_event: threading.Event) -> None:
    if _cancellation_requested(workspace, cancel_event):
        raise runtime.RunCancelled("run cancelled")


def _cancel_run(
    workspace: Path,
    state: RunState,
    state_path: Path,
    emit: EventEmitter,
) -> int:
    clear_cancel_request(workspace)
    state.status = ThreadStatus.CANCELLED.value
    state.current_stage = None
    state.finished_at = utcnow_iso()
    state.save(state_path)
    runtime.update_runtime(
        workspace,
        status=ThreadStatus.CANCELLED.value,
        active_stage=None,
        active_child_pid=None,
        active_child_pgid=None,
        exit_code=0,
    )
    emit.emit(
        "engine_done",
        status=state.status,
        manuscript_path=state.manuscript_path,
        error=state.error,
        last_completed_stage=state.stages_completed[-1] if state.stages_completed else None,
    )
    return 0


def _pause_at_boundary(
    workspace: Path,
    state: RunState,
    state_path: Path,
    emit: EventEmitter,
    next_stage: str | None,
) -> int:
    request_path = workspace / "control" / "pause_requested.json"
    if request_path.exists():
        try:
            request = json.loads(request_path.read_text())
            requested_at = request.get("requested_at")
            if requested_at:
                state.pause_requested_at = str(requested_at)
        except json.JSONDecodeError:
            pass
    clear_pause_request(workspace)
    state.status = ThreadStatus.PAUSED.value
    state.current_stage = None
    state.paused_at = utcnow_iso()
    state.resume_markdown_path = write_resume_markdown(workspace, state, next_stage)
    state.save(state_path)
    runtime.update_runtime(
        workspace,
        status=ThreadStatus.PAUSED.value,
        active_stage=None,
        active_child_pid=None,
        active_child_pgid=None,
        exit_code=0,
    )
    emit.emit(
        "pause_acknowledged",
        next_stage=next_stage,
        resume_markdown_path=state.resume_markdown_path,
        output_files=[state.resume_markdown_path],
    )
    emit.emit(
        "engine_done",
        status=state.status,
        manuscript_path=state.manuscript_path,
        error=state.error,
        last_completed_stage=state.stages_completed[-1] if state.stages_completed else None,
    )
    return 0


def _merge_cost_kind(current: str | None, incoming: object) -> str:
    incoming_text = str(incoming or "")
    current_text = str(current or "")
    if not incoming_text:
        return current_text or CostKind.UNAVAILABLE.value
    if incoming_text == CostKind.API_RATE_ESTIMATE.value:
        return incoming_text
    if current_text in {"", CostKind.UNAVAILABLE.value}:
        return incoming_text
    if current_text == incoming_text:
        return current_text
    if current_text == CostKind.API_RATE_ESTIMATE.value:
        return current_text
    return incoming_text


def _merge_billing_mode(current: str | None, incoming: object) -> str:
    incoming_text = str(incoming or "")
    current_text = str(current or "")
    if not incoming_text:
        return current_text or BillingMode.UNKNOWN.value
    if incoming_text == BillingMode.SUBSCRIPTION.value:
        return incoming_text
    if current_text in {"", BillingMode.UNKNOWN.value}:
        return incoming_text
    if current_text == incoming_text:
        return current_text
    if current_text == BillingMode.SUBSCRIPTION.value:
        return current_text
    return incoming_text


def _pause_for_credential(
    workspace: Path,
    state: RunState,
    state_path: Path,
    emit: EventEmitter,
    *,
    stage: str,
    credential: CredentialRequired,
) -> int:
    request_id = uuid4().hex
    created_at = utcnow_iso()
    request_dir = workspace / "control" / "credential_requests"
    request_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "id": request_id,
        "provider": credential.provider,
        "display_name": credential.display_name,
        "env_var": credential.env_var,
        "purpose": credential.purpose,
        "docs_url": credential.docs_url,
        "stage": stage,
        "status": "requested",
        "created_at": created_at,
    }
    request_path = request_dir / f"{request_id}.json"
    request_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")

    state.status = ThreadStatus.PAUSED.value
    state.current_stage = None
    state.paused_at = created_at
    state.resume_markdown_path = write_resume_markdown(workspace, state, stage)
    state.save(state_path)
    runtime.update_runtime(
        workspace,
        status=ThreadStatus.PAUSED.value,
        active_stage=None,
        active_child_pid=None,
        active_child_pgid=None,
        exit_code=0,
    )
    rel_request = request_path.relative_to(workspace).as_posix()
    emit.emit(
        "credential_required",
        stage=stage,
        provider=credential.provider,
        display_name=credential.display_name,
        env_var=credential.env_var,
        purpose=credential.purpose,
        docs_url=credential.docs_url,
        request_id=request_id,
        request_path=rel_request,
        output_files=[rel_request],
    )
    emit.emit(
        "pause_acknowledged",
        next_stage=stage,
        reason="credential_required",
        resume_markdown_path=state.resume_markdown_path,
        output_files=[state.resume_markdown_path, rel_request],
    )
    emit.emit(
        "engine_done",
        status=state.status,
        manuscript_path=state.manuscript_path,
        error=state.error,
        last_completed_stage=state.stages_completed[-1] if state.stages_completed else None,
    )
    return 0
