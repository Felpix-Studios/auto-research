"""Orchestrator — drives the state machine, owns error handling, persists state per stage."""

from __future__ import annotations

import time
from collections.abc import Callable
from os import environ
from pathlib import Path
from uuid import uuid4

from auto_research.budget import BudgetConfig
from auto_research.budget import get as get_budget
from auto_research.claude_runner import ClaudeRunner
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
    elif state.status == ThreadStatus.RUNNING.value and not resume:
        raise RuntimeError(f"workspace already has a running state; use --restart or --resume: {workspace}")
    elif not state.run_id:
        state.run_id = uuid4().hex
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
    for name, fn in STAGES:
        if name in state.stages_completed:
            emit.emit("info", message=f"skipping {name} (already completed)")
            continue
        state.current_stage = name
        state.save(state_path)
        emit.emit("stage_start", stage=name)
        t0 = time.time()
        try:
            state = fn(state, runner, budget, emit)
        except Exception as e:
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
        # Accumulate cost from the most recent claude_done events
        # (each stage's runner.run() call already emits claude_done; we can sum from events.jsonl later).
        state.save(state_path)
        emit.emit("stage_end", stage=name, duration_s=round(time.time() - t0, 2))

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
