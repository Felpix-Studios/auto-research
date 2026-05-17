"""Orchestrator — drives the state machine, owns error handling, persists state per stage."""

from __future__ import annotations

import json
import signal
import threading
import time
from collections.abc import Callable
from os import environ
from pathlib import Path
from uuid import uuid4

from auto_research import artifacts, runtime
from auto_research.budget import BudgetConfig
from auto_research.budget import get as get_budget
from auto_research.claude_runner import ClaudeRunner, TransientStageError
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
from auto_research.reporters import final_report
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
from auto_research.workspace import ensure_plugin_settings

StageFn = Callable[[RunState, ClaudeRunner, BudgetConfig, EventEmitter], RunState]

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
    "final_polish": {"polish"},
}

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


def run(
    workspace: Path,
    mode: str,
    claude_bin: str = "claude",
    restart: bool = False,
    resume: bool = False,
    ingest_model: str | None = None,
    reasoning_model: str | None = None,
    plugin_model: str | None = None,
    analysis_model: str | None = None,
    writing_model: str | None = None,
    allow_generated_data_collection: bool = False,
) -> int:
    workspace = Path(workspace).resolve()
    if not workspace.exists():
        raise FileNotFoundError(f"workspace not found: {workspace}")
    ensure_plugin_settings(workspace)

    state = RunState.load_or_create(workspace, mode)
    state, _ = runtime.reconcile_stale_state(workspace, state)
    _, is_live, _ = runtime.effective_status(workspace, state)

    if restart or (state.status in {ThreadStatus.FAILED.value, ThreadStatus.DONE.value} and not resume):
        runtime.clear_runtime(workspace)
        clear_pause_request(workspace)
        clear_cancel_request(workspace)
        state = RunState(workspace_path=str(workspace), budget_mode=mode, run_id=uuid4().hex)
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
    if resume:
        clear_pause_request(workspace)
        clear_cancel_request(workspace)
    state.budget_mode = mode  # update in case the user re-ran with a different mode
    state.allow_generated_data_collection = allow_generated_data_collection
    state_path = workspace / "state.json"

    budget: BudgetConfig = get_budget(mode)
    emit_ref: dict[str, EventEmitter] = {}
    model_roles_ref: dict[str, ModelRoles] = {}
    active_call_ref: dict[str, ActiveCallEstimate | None] = {"active": None}
    history_appended = False

    def on_engine_event(event: dict) -> None:
        nonlocal history_appended
        event_type = event.get("type")
        if event_type == "cost_forecast":
            return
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

    plugin_model_effective = _model_or_budget_default(plugin_model, budget.plugin_model)
    plugin_override = bool((plugin_model or "").strip())
    analysis_default = plugin_model_effective if plugin_override else budget.analysis_model
    writing_default = plugin_model_effective if plugin_override else budget.writing_model

    runner = ClaudeRunner(
        claude_bin,
        ingest_model=_model_or_budget_default(ingest_model, budget.ingest_model),
        reasoning_model=_model_or_budget_default(reasoning_model, budget.reasoning_model),
        plugin_model=plugin_model_effective,
        analysis_model=_model_or_budget_default(analysis_model, analysis_default),
        writing_model=_model_or_budget_default(writing_model, writing_default),
        cancellation_requested=lambda: _cancellation_requested(workspace, cancel_event),
        on_child_start=lambda pid, stage: runtime.mark_child_active(workspace, pid, stage),
        on_child_exit=lambda: runtime.clear_child(workspace),
    )
    model_roles_ref["roles"] = effective_model_roles(budget, runner)

    try:
        emit.emit(
            "engine_start",
            workspace=str(workspace),
            mode=mode,
            budget=budget.name,
            restart=restart,
            resume=resume,
            allow_generated_data_collection=allow_generated_data_collection,
        )
        state.status = ThreadStatus.RUNNING.value
        state.save(state_path)
        runtime.update_runtime(workspace, status=ThreadStatus.RUNNING.value)

        if not environ.get("AUTO_RESEARCH_SKIP_PLUGIN_HEALTH"):
            try:
                _raise_if_cancelled(workspace, cancel_event)
                health = runner.inspect_startup(workspace, profile="plugin_skill")
                if health.slash_commands is None:
                    raise RuntimeError(f"could not inspect Claude Code startup: {health.stderr.strip()}")
                missing = sorted(REQUIRED_SLASH_COMMANDS - set(health.slash_commands))
                if missing:
                    raise RuntimeError(
                        "social-science-research plugin missing slash commands: "
                        + ", ".join(missing)
                    )
                emit.emit(
                    "info",
                    stage="plugin_health",
                    message="social-science-research plugin loaded with required workflow commands",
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


def _stage_already_completed(name: str, completed: list[str]) -> bool:
    completed_set = set(completed)
    return name in completed_set or bool(STAGE_ALIASES.get(name, set()) & completed_set)


def _model_or_budget_default(configured: str | None, default: str) -> str:
    configured = (configured or "").strip()
    return configured or default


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
