"""Stage 6 — analysis: invoke /data-analysis IFF empirical work is in scope.

For v0 we always skip — `data_acquirer` always sets `used_theoretical_fallback = True`.
The stage exists so the pipeline shape is right when real data acquisition lands later.
"""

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
    if state.used_theoretical_fallback:
        emit.emit("info", message="skipping /data-analysis: theoretical fallback path")
        return state

    workspace = Path(state.workspace_path)
    # Reserved for future versions once data_acquirer actually fetches files.
    prompt = (
        "/data-analysis\n\n"
        "Use the dataset referenced in quality_reports/data_exploration_*.md. "
        f"{budget.rigor_hint}. Produce output/tables/ and output/figures/ as usual."
    )
    prompt = append_context_to_prompt(prompt, workspace)
    result = runner.run(prompt, workspace, emit=emit, stage="analysis")
    if result.exit_code != 0:
        emit.emit("info", message=f"warning: data-analysis exited {result.exit_code}; continuing")
    return state
