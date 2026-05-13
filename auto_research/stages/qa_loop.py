"""Stage 8 — qa_loop: /quality-gate → /review-paper → /revise-paper, up to budget.qa_rounds."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from auto_research.user_context import append_context_to_prompt

if TYPE_CHECKING:
    from auto_research.budget import BudgetConfig
    from auto_research.claude_runner import ClaudeRunner
    from auto_research.events import EventEmitter
    from auto_research.state import RunState


REVISE_SUFFIX = (
    "Apply ALL proposed revisions without asking. Do NOT stop for confirmation. "
    "Edit the manuscript in place and write a revision_summary_<paper-name>.md."
)


def run(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
) -> RunState:
    workspace = Path(state.workspace_path)
    if not state.manuscript_path:
        raise RuntimeError("no manuscript_path in state; draft stage incomplete")
    paper_rel = state.manuscript_path

    score: int | None = None
    fatal: int | None = None

    for round_idx in range(1, budget.qa_rounds + 1):
        # /quality-gate
        qg_prompt = append_context_to_prompt(f"/quality-gate {paper_rel}", workspace)
        qg_before = _snapshot(workspace, "quality_reports/quality_gate_*.md")
        qg = runner.run(qg_prompt, workspace, emit=emit, stage=f"quality_gate_r{round_idx}")
        if qg.exit_code != 0:
            emit.emit("info", message=f"quality_gate exited {qg.exit_code}; continuing")
        qg_report = _newest_after(workspace, "quality_reports/quality_gate_*.md", qg_before)
        parsed_score = _parse_score(qg_report)
        if parsed_score is not None:
            score = parsed_score

        # /review-paper
        rv_prompt = append_context_to_prompt(f"/review-paper {paper_rel}", workspace)
        rv_before = _snapshot(workspace, "quality_reports/paper_review_*.md")
        rv = runner.run(rv_prompt, workspace, emit=emit, stage=f"review_paper_r{round_idx}")
        if rv.exit_code != 0:
            emit.emit("info", message=f"review_paper exited {rv.exit_code}; continuing")
        review_path = _newest_after(workspace, "quality_reports/paper_review_*.md", rv_before)
        parsed_fatal = _parse_fatal_flaws(review_path)
        if parsed_fatal is not None:
            fatal = parsed_fatal

        emit.emit("qa_iteration", round=round_idx, score=score, fatal_flaws=fatal)

        state.qa_rounds_run = round_idx
        state.quality_gate_score = score
        state.fatal_flaws_count = fatal

        if score is not None and score >= 90 and fatal == 0:
            emit.emit("info", message=f"qa_loop converged at round {round_idx}")
            return state

        if round_idx == budget.qa_rounds:
            emit.emit(
                "info",
                message=f"qa_loop hit max rounds ({budget.qa_rounds}); proceeding with caveats",
            )
            return state

        # /revise-paper (skip on the last round; nothing to do after it)
        if not review_path:
            emit.emit("info", message="no paper_review_*.md to feed /revise-paper; stopping loop")
            return state
        rel = review_path.relative_to(workspace)
        rev_prompt = append_context_to_prompt(f"/revise-paper {rel}\n\n{REVISE_SUFFIX}", workspace)
        rev = runner.run(rev_prompt, workspace, emit=emit, stage=f"revise_paper_r{round_idx}")
        if rev.exit_code != 0:
            emit.emit("info", message=f"revise_paper exited {rev.exit_code}; continuing")

    return state


def _latest(workspace: Path, glob: str) -> Path | None:
    files = sorted(workspace.glob(glob), key=lambda p: p.stat().st_mtime)
    return files[-1] if files else None


def _snapshot(workspace: Path, glob: str) -> dict[Path, int]:
    return {p: p.stat().st_mtime_ns for p in workspace.glob(glob)}


def _newest_after(workspace: Path, glob: str, before: dict[Path, int]) -> Path | None:
    files = sorted(
        [p for p in workspace.glob(glob) if p not in before or p.stat().st_mtime_ns > before[p]],
        key=lambda p: p.stat().st_mtime_ns,
    )
    return files[-1] if files else None


_SCORE_PATTERNS = [
    re.compile(r"\bscore\s*[:=]\s*(\d{1,3})\b", re.IGNORECASE),
    re.compile(r"\bquality\s*score\s*[:=]\s*(\d{1,3})\b", re.IGNORECASE),
    re.compile(r"\b(\d{1,3})\s*/\s*100\b"),
]


def _parse_score(report_path: Path | None) -> int | None:
    if not report_path:
        return None
    text = report_path.read_text()
    for pat in _SCORE_PATTERNS:
        m = pat.search(text)
        if m:
            try:
                v = int(m.group(1))
                if 0 <= v <= 100:
                    return v
            except ValueError:
                pass
    return None


def _parse_fatal_flaws(report_path: Path | None) -> int | None:
    if not report_path:
        return None
    text = report_path.read_text().lower()
    # Heuristic: count items under a "fatal flaws" or "fatal_flaws" section
    m = re.search(r"#{1,4}\s*fatal[_\s]?flaws.*?\n(.+?)(?:\n#{1,4}|\Z)", text, re.DOTALL)
    if not m:
        return 0
    section = m.group(1)
    # Count bullet lines starting with -, *, or 1./2./etc.
    items = re.findall(r"^\s*(?:[-*]|\d+\.)\s+\S", section, re.MULTILINE)
    if not items:
        if "none" in section[:200] or "n/a" in section[:200]:
            return 0
    return len(items)
