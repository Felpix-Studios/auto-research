"""Stage 5 — lit_review: invoke /lit-review via the plugin."""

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
    topic = state.gap_topic or "the project topic in quality_reports/project_spec_*.md"
    prompt = (
        f"/lit-review {topic}\n\n"
        f"Use roughly {budget.lit_review_fanout} librarian agents in parallel. "
        f"{budget.rigor_hint}. Save the report to "
        f"quality_reports/lit_review_<sanitized_topic>.md as usual."
    )
    prompt = append_context_to_prompt(prompt, workspace)
    before = _snapshot(workspace, "quality_reports/lit_review_*.md")
    result = runner.run(prompt, workspace, emit=emit, stage="lit_review")
    if result.exit_code != 0:
        raise RuntimeError(f"lit_review claude exited {result.exit_code}")
    if result.slash_commands is not None and "social-science-research:lit-review" not in result.slash_commands:
        raise RuntimeError("social-science-research plugin not loaded for /lit-review")

    matches = _new_files(workspace, "quality_reports/lit_review_*.md", before)
    if not matches:
        raise RuntimeError("lit_review produced no new lit_review_*.md report")
    emit.emit("info", message=f"lit_review wrote {matches[-1].name}", output_files=[str(matches[-1].relative_to(workspace))])
    return state


def _snapshot(workspace: Path, glob: str) -> dict[Path, int]:
    return {p: p.stat().st_mtime_ns for p in workspace.glob(glob)}


def _new_files(workspace: Path, glob: str, before: dict[Path, int]) -> list[Path]:
    files = [
        p
        for p in workspace.glob(glob)
        if p not in before or p.stat().st_mtime_ns > before[p]
    ]
    return sorted(files, key=lambda p: p.stat().st_mtime_ns)
