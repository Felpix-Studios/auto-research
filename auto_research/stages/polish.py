"""Proofreading and final polish stages."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from auto_research.prompt_policy import ARTIFACT_FIRST_SUFFIX
from auto_research.user_context import append_context_to_prompt

if TYPE_CHECKING:
    from auto_research.budget import BudgetConfig
    from auto_research.claude_runner import ClaudeRunner
    from auto_research.events import EventEmitter
    from auto_research.state import RunState


REVISE_PROOFREAD_SUFFIX = (
    "Apply all proofreading corrections without asking. Do not stop for confirmation. "
    "Edit the manuscript in place and write a revision_summary_<paper-name>.md."
)


def proofread_revise(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
) -> RunState:
    workspace = Path(state.workspace_path)
    if not state.manuscript_path:
        raise RuntimeError("no manuscript_path in state; draft stage incomplete")
    report = _run_proofread(state, runner, emit, workspace, stage="proofread_initial")
    if report is not None:
        prompt = append_context_to_prompt(
            (
                f"/revise-paper {report.relative_to(workspace)}\n\n"
                f"{REVISE_PROOFREAD_SUFFIX}\n\n{ARTIFACT_FIRST_SUFFIX}"
            ),
            workspace,
        )
        result = runner.run(prompt, workspace, emit=emit, stage="revise_proofread")
        if result.exit_code != 0:
            emit.emit("info", stage="revise_proofread", message=f"revise-paper exited {result.exit_code}; continuing")
    return state


def final_polish(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
) -> RunState:
    workspace = Path(state.workspace_path)
    if not state.manuscript_path:
        emit.emit("info", stage="final_polish", message="no manuscript_path; skipping final polish")
        return state

    _run_proofread(state, runner, emit, workspace, stage="proofread_final")
    vb_prompt = append_context_to_prompt("/validate-bib", workspace)
    vb = runner.run(vb_prompt, workspace, emit=emit, stage="validate_bib")
    if vb.exit_code != 0:
        emit.emit("info", stage="validate_bib", message=f"validate-bib exited {vb.exit_code}; continuing")
    return state


def run(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
) -> RunState:
    """Backward-compatible alias for the old single polish stage."""
    return final_polish(state, runner, budget, emit)


def _run_proofread(
    state: RunState,
    runner: ClaudeRunner,
    emit: EventEmitter,
    workspace: Path,
    *,
    stage: str,
) -> Path | None:
    paper_rel = state.manuscript_path
    if not paper_rel:
        return None
    before = _snapshot_proofread(workspace)
    pr_prompt = append_context_to_prompt(
        f"/proofread {paper_rel}\n\n{ARTIFACT_FIRST_SUFFIX}",
        workspace,
    )
    pr = runner.run(pr_prompt, workspace, emit=emit, stage=stage)
    if pr.exit_code != 0:
        emit.emit("info", stage=stage, message=f"proofread exited {pr.exit_code}; continuing")
    report = _newest_proofread_after(workspace, before)
    if report is not None:
        emit.emit(
            "info",
            stage=stage,
            message=f"proofread wrote {report.name}",
            output_files=[str(report.relative_to(workspace))],
        )
    return report


def _snapshot_proofread(workspace: Path) -> dict[Path, int]:
    quality = workspace / "quality_reports"
    return {p: p.stat().st_mtime_ns for p in quality.glob("*proofread*.md")}


def _newest_proofread_after(workspace: Path, before: dict[Path, int]) -> Path | None:
    files = sorted(
        [
            p
            for p in (workspace / "quality_reports").glob("*proofread*.md")
            if p not in before or p.stat().st_mtime_ns > before[p]
        ],
        key=lambda p: p.stat().st_mtime_ns,
    )
    return files[-1] if files else None
