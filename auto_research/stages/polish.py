"""Stage 9 — polish: /proofread + /validate-bib. Findings surface in CAVEATS, not auto-fixed."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from auto_research.user_context import append_context_to_prompt

if TYPE_CHECKING:
    from auto_research.budget import BudgetConfig
    from auto_research.claude_runner import ClaudeRunner
    from auto_research.events import EventEmitter
    from auto_research.state import RunState


def run(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
) -> RunState:
    workspace = Path(state.workspace_path)
    if not state.manuscript_path:
        emit.emit("info", message="no manuscript_path; skipping polish")
        return state

    paper_rel = state.manuscript_path

    before = {p: p.stat().st_mtime_ns for p in (workspace / "quality_reports").glob("*proofread*.md")}
    pr_prompt = append_context_to_prompt(f"/proofread {paper_rel}", workspace)
    pr = runner.run(pr_prompt, workspace, emit=emit, stage="proofread")
    if pr.exit_code != 0:
        emit.emit("info", message=f"proofread exited {pr.exit_code}; continuing")
    new_reports = sorted(
        [
            p
            for p in (workspace / "quality_reports").glob("*proofread*.md")
            if p not in before or p.stat().st_mtime_ns > before[p]
        ],
        key=lambda p: p.stat().st_mtime_ns,
    )
    if new_reports:
        emit.emit(
            "info",
            stage="proofread",
            message=f"proofread wrote {new_reports[-1].name}",
            output_files=[str(new_reports[-1].relative_to(workspace))],
        )

    vb_prompt = append_context_to_prompt("/validate-bib", workspace)
    vb = runner.run(vb_prompt, workspace, emit=emit, stage="validate_bib")
    if vb.exit_code != 0:
        emit.emit("info", message=f"validate-bib exited {vb.exit_code}; continuing")
    return state
