"""Stage 1 — ingest: parse PDFs, summarize each, write paper_summaries.md."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from auto_research.ingest.papers import (
    merge_user_bib_files,
    summarize_papers,
    write_summaries,
)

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
    papers_dir = workspace / "references" / "papers"
    pdf_paths = sorted(papers_dir.glob("*.pdf"))
    if not pdf_paths:
        if state.research_idea:
            emit.emit(
                "info",
                stage="ingest",
                message="skipping PDF ingest; initial research idea supplied",
            )
            return state
        raise RuntimeError(f"no PDFs in {papers_dir}")

    emit.emit("info", message=f"ingesting {len(pdf_paths)} PDFs")
    summaries = summarize_papers(pdf_paths, workspace, runner, budget.rigor_hint, emit=emit)

    target = write_summaries(workspace, summaries)
    state.paper_summaries_path = str(target.relative_to(workspace))

    failures = [s for s in summaries if s.error]
    successes = [s for s in summaries if not s.error]
    if failures:
        emit.emit(
            "info",
            stage="ingest",
            message=f"{len(failures)}/{len(summaries)} paper summaries failed",
        )
    if not successes:
        first = failures[0].error if failures else "unknown error"
        raise RuntimeError(f"ingest produced zero usable paper summaries; first error: {first}")
    if len(failures) > len(successes):
        raise RuntimeError(
            f"ingest failed validation: {len(failures)} failures, {len(successes)} successes"
        )

    n_merged = merge_user_bib_files(workspace)
    if n_merged:
        emit.emit("info", message=f"merged {n_merged} bib entries from user-supplied .bib files")
    return state
