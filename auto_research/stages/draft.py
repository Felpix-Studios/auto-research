"""Stage 7 — draft: invoke /write-paper with the prose-track bypass suffix."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from auto_research.claude_runner import require_clean_exit
from auto_research.prompt_policy import ARTIFACT_FIRST_SUFFIX
from auto_research.user_context import append_context_to_prompt

if TYPE_CHECKING:
    from auto_research.budget import BudgetConfig
    from auto_research.claude_runner import ClaudeRunner
    from auto_research.events import EventEmitter
    from auto_research.state import RunState


BYPASS_SUFFIX = (
    "Do NOT propose an outline first for review. Do NOT pause for confirmation. "
    "Draft the manuscript directly from the spec in one pass and write it to "
    "manuscripts/<project-name>-draft.tex. Apply all editorial choices without asking."
)


def run(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
) -> RunState:
    workspace = Path(state.workspace_path)
    track_suffix = _track_suffix(state)
    prompt = (
        f"/write-paper from spec\n\n{BYPASS_SUFFIX}\n\n{track_suffix}\n\n"
        f"{budget.rigor_hint}.\n\n{ARTIFACT_FIRST_SUFFIX}"
    )
    prompt = append_context_to_prompt(prompt, workspace)
    before = _snapshot_manuscripts(workspace)
    result = runner.run(prompt, workspace, emit=emit, stage="draft")
    require_clean_exit(result, "draft")

    manuscripts = _new_or_modified_manuscripts(workspace, before)
    if not manuscripts:
        raise RuntimeError("draft stage produced no .tex/.qmd in manuscripts/")
    if manuscripts[-1].stat().st_size < 50:
        raise RuntimeError(f"draft output too small: {manuscripts[-1].name}")
    state.manuscript_path = str(manuscripts[-1].relative_to(workspace))
    emit.emit(
        "info",
        message=f"draft wrote {manuscripts[-1].name}",
        output_files=[state.manuscript_path],
    )
    return state


def _track_suffix(state: RunState) -> str:
    if state.used_theoretical_fallback or state.research_track == "theoretical":
        return (
            "This is a theoretical/literature-synthesis paper. Do not invent data, "
            "estimates, tables, figures, p-values, model coefficients, datasets, or "
            "empirical findings. Any tables or figures must be conceptual or explicitly "
            "identified as literature summaries."
        )
    if int(state.analysis_rounds_run or 0) == 0:
        return (
            "This is an empirical research idea, but the automated analysis did not "
            "complete successfully. Draft the manuscript as a transparent research "
            "proposal or paper idea: describe the question, design, intended data, "
            "and failure diagnostics. Do not invent estimates, completed tables, "
            "completed figures, p-values, model coefficients, or empirical findings."
        )
    review_note = ""
    critical = int(state.r_review_critical_count or 0)
    high = int(state.r_review_high_count or 0)
    if critical > 0 or high > 0:
        review_note = (
            f" The latest R review still reports {critical} Critical and {high} High "
            "issues after the automated repair budget. You may still draft the paper, "
            "but frame empirical results as exploratory, foreground identification and "
            "data limitations, and do not claim publication-ready causal evidence."
        )
    return (
        "This is an empirical paper. Reference only real analysis artifacts that exist "
        "under `output/`; include real table/figure paths from `output/tables/`, "
        "`output/figures/`, `output/diagnostics/`, or `output/analysis/`. Do not invent "
        "estimates or placeholder results."
        + review_note
    )


def _snapshot_manuscripts(workspace: Path) -> dict[Path, int]:
    files = list((workspace / "manuscripts").glob("*.tex")) + list(
        (workspace / "manuscripts").glob("*.qmd")
    )
    return {p: p.stat().st_mtime_ns for p in files}


def _new_or_modified_manuscripts(workspace: Path, before: dict[Path, int]) -> list[Path]:
    files = list((workspace / "manuscripts").glob("*.tex")) + list(
        (workspace / "manuscripts").glob("*.qmd")
    )
    changed = [p for p in files if p not in before or p.stat().st_mtime_ns > before[p]]
    return sorted(changed, key=lambda p: p.stat().st_mtime_ns)
