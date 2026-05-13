"""Orchestrator — drives the state machine, owns error handling, persists state per stage."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from os import environ
from pathlib import Path
from uuid import uuid4

from auto_research import artifacts
from auto_research.budget import BudgetConfig
from auto_research.budget import get as get_budget
from auto_research.claude_runner import ClaudeRunner
from auto_research.control import (
    clear_pause_request,
    pause_requested,
    process_pending_inputs,
    write_resume_markdown,
)
from auto_research.events import EventEmitter
from auto_research.reporters import final_report
from auto_research.stages import (
    analysis,
    data_acquirer,
    draft,
    gap_finder,
    ingest,
    lit_review,
    polish,
    qa_loop,
    spec_writer,
)
from auto_research.state import RunState, ThreadStatus, utcnow_iso
from auto_research.workspace import ensure_plugin_settings

StageFn = Callable[[RunState, ClaudeRunner, BudgetConfig, EventEmitter], RunState]

STAGES: list[tuple[str, StageFn]] = [
    ("ingest",         ingest.run),
    ("gap_finder",     gap_finder.run),
    ("data_acquirer",  data_acquirer.run),
    ("spec_writer",    spec_writer.run),
    ("lit_review",     lit_review.run),
    ("analysis",       analysis.run),
    ("draft",          draft.run),
    ("qa_loop",        qa_loop.run),
    ("polish",         polish.run),
    ("report",         final_report.run),
]


def run(
    workspace: Path,
    mode: str,
    claude_bin: str = "claude",
    restart: bool = False,
    resume: bool = False,
    ingest_model: str | None = None,
    reasoning_model: str | None = None,
    plugin_model: str | None = None,
) -> int:
    workspace = Path(workspace).resolve()
    if not workspace.exists():
        raise FileNotFoundError(f"workspace not found: {workspace}")
    ensure_plugin_settings(workspace)

    state = RunState.load_or_create(workspace, mode)
    if restart or (state.status in {ThreadStatus.FAILED.value, ThreadStatus.DONE.value} and not resume):
        state = RunState(workspace_path=str(workspace), budget_mode=mode, run_id=uuid4().hex)
    elif state.status in {ThreadStatus.RUNNING.value, ThreadStatus.PAUSING.value} and not resume:
        raise RuntimeError(f"workspace already has a running state; use --restart or --resume: {workspace}")
    elif state.status == ThreadStatus.PAUSED.value and not resume:
        raise RuntimeError(f"workspace is paused; use --resume: {workspace}")
    elif not state.run_id:
        state.run_id = uuid4().hex
    if resume:
        clear_pause_request(workspace)
    state.budget_mode = mode  # update in case the user re-ran with a different mode
    state_path = workspace / "state.json"

    budget: BudgetConfig = get_budget(mode)
    emit = EventEmitter(workspace / "events.jsonl", run_id=state.run_id)
    runner = ClaudeRunner(
        claude_bin,
        ingest_model=ingest_model,
        reasoning_model=reasoning_model,
        plugin_model=plugin_model,
    )

    emit.emit(
        "engine_start",
        workspace=str(workspace),
        mode=mode,
        budget=budget.name,
        restart=restart,
        resume=resume,
    )
    state.status = ThreadStatus.RUNNING.value
    if state.started_at is None or restart or not resume:
        state.started_at = utcnow_iso()
    state.finished_at = None
    state.error = None
    state.pause_requested_at = None
    state.paused_at = None
    state.save(state_path)

    if not environ.get("AUTO_RESEARCH_SKIP_PLUGIN_HEALTH"):
        try:
            health = runner.inspect_startup(workspace, profile="plugin_skill")
            if (
                health.slash_commands is not None
                and "social-science-research:lit-review" not in health.slash_commands
            ):
                raise RuntimeError("social-science-research plugin is not loaded in Claude Code")
            if health.slash_commands is None:
                raise RuntimeError(f"could not inspect Claude Code startup: {health.stderr.strip()}")
            emit.emit(
                "info",
                stage="plugin_health",
                message="social-science-research plugin loaded",
                claude_version=health.claude_version,
                profile=health.profile,
            )
        except Exception as e:
            emit.emit("error", stage="plugin_health", message=str(e), fatal=True)
            state.status = ThreadStatus.FAILED.value
            state.error = f"plugin_health: {e}"
            state.current_stage = None
            state.finished_at = utcnow_iso()
            state.save(state_path)
            try:
                final_report.run(state, runner, budget, emit)
            except Exception as e2:
                emit.emit("error", stage="report", message=f"final_report failed too: {e2}", fatal=False)
            emit.emit("engine_done", status=state.status, manuscript_path=None, error=state.error)
            return 1

    aborted = False
    for idx, (name, fn) in enumerate(STAGES):
        if name in state.stages_completed:
            emit.emit("info", message=f"skipping {name} (already completed)")
            continue
        if pause_requested(workspace):
            return _pause_at_boundary(workspace, state, state_path, emit, next_stage=name)
        before_context = artifacts.snapshot(workspace)
        state = process_pending_inputs(workspace, runner, budget, emit, state)
        artifacts.emit_changes(workspace, before_context, artifacts.snapshot(workspace), "user_context", emit)
        state.save(state_path)
        if pause_requested(workspace):
            return _pause_at_boundary(workspace, state, state_path, emit, next_stage=name)
        state.current_stage = name
        state.save(state_path)
        emit.emit("stage_start", stage=name)
        t0 = time.time()
        before_stage = artifacts.snapshot(workspace)
        try:
            state = fn(state, runner, budget, emit)
        except Exception as e:
            artifacts.emit_changes(workspace, before_stage, artifacts.snapshot(workspace), name, emit)
            emit.emit("error", stage=name, message=str(e), fatal=True)
            state.status = ThreadStatus.FAILED.value
            state.error = f"{name}: {e}"
            state.save(state_path)
            aborted = True
            # Still try to emit a final report so the user has *something*.
            try:
                final_report.run(state, runner, budget, emit)
            except Exception as e2:
                emit.emit("error", stage="report", message=f"final_report failed too: {e2}", fatal=False)
            break
        state.stages_completed.append(name)
        artifacts.emit_changes(workspace, before_stage, artifacts.snapshot(workspace), name, emit)
        # Accumulate cost from the most recent claude_done events
        # (each stage's runner.run() call already emits claude_done; we can sum from events.jsonl later).
        state.save(state_path)
        emit.emit("stage_end", stage=name, duration_s=round(time.time() - t0, 2))
        next_stage = _next_stage_after(idx, state.stages_completed)
        if pause_requested(workspace):
            return _pause_at_boundary(workspace, state, state_path, emit, next_stage=next_stage)

    if not aborted:
        state.status = ThreadStatus.DONE.value
    state.current_stage = None
    state.finished_at = utcnow_iso()
    state.save(state_path)
    emit.emit(
        "engine_done",
        status=state.status,
        manuscript_path=state.manuscript_path,
        error=state.error,
    )
    return 0 if state.status == ThreadStatus.DONE.value else 1


def _next_stage_after(idx: int, completed: list[str]) -> str | None:
    for name, _ in STAGES[idx + 1 :]:
        if name not in completed:
            return name
    return None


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
    )
    return 0
