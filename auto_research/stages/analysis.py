"""Stage 7 — analysis_loop: run /data-analysis in R and review the R code."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from auto_research.schemas import R_REVIEW_SUMMARY_SCHEMA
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
    *,
    extra_context: str | None = None,
    backtrack: bool = False,
) -> RunState:
    if state.used_theoretical_fallback:
        emit.emit("info", stage="analysis_loop", message="skipping /data-analysis: theoretical fallback path")
        return state

    workspace = Path(state.workspace_path)
    state.analysis_language = "R"
    max_rounds = _max_analysis_rounds(budget)
    last_error: str | None = None

    for round_idx in range(1, max_rounds + 1):
        before_scripts = _snapshot(workspace, "scripts/R/*.R")
        before_outputs = _snapshot_outputs(workspace)
        result = runner.run(
            _analysis_prompt(state, workspace, budget, round_idx, extra_context),
            workspace,
            emit=emit,
            stage=f"analysis_r{round_idx}" if not backtrack else f"analysis_backtrack_r{round_idx}",
        )
        if result.exit_code != 0:
            last_error = f"data-analysis exited {result.exit_code}"
            emit.emit("info", stage="analysis_loop", message=last_error)
            if round_idx == max_rounds:
                break
            continue

        try:
            _verify_analysis_outputs(workspace, before_scripts, before_outputs, require_regenerated=round_idx > 1 or backtrack)
        except RuntimeError as e:
            last_error = str(e)
            emit.emit("info", stage="analysis_loop", message=last_error)
            if round_idx == max_rounds:
                break
            continue

        state.analysis_rounds_run = round_idx
        review_report = _run_r_review(state, runner, budget, emit, workspace, round_idx, extra_context)
        summary = _summarize_r_review(runner, emit, workspace, review_report, budget)
        state.r_review_report_paths.append(str(review_report.relative_to(workspace)))
        state.r_review_critical_count = int(summary.get("critical_count", 0) or 0)
        state.r_review_high_count = int(summary.get("high_count", 0) or 0)

        if state.r_review_critical_count == 0 and state.r_review_high_count == 0:
            emit.emit("info", stage="analysis_loop", message=f"analysis accepted after round {round_idx}")
            return state

        last_error = (
            f"review-r found {state.r_review_critical_count} Critical and "
            f"{state.r_review_high_count} High issues"
        )
        emit.emit("info", stage="analysis_loop", message=last_error)
        if round_idx == max_rounds:
            break
        extra_context = _read(review_report, 30_000)

    raise RuntimeError(f"analysis failed after {max_rounds} round(s): {last_error or 'unknown error'}")


def _analysis_prompt(
    state: RunState,
    workspace: Path,
    budget: BudgetConfig,
    round_idx: int,
    extra_context: str | None,
) -> str:
    selection = _read(workspace / state.data_selection_path, 20_000) if state.data_selection_path else ""
    finder = _read(workspace / state.data_finder_report_path, 40_000) if state.data_finder_report_path else ""
    source = state.data_source or "the dataset recommended by `/data-finder`"
    analysis_goal = _extract_analysis_goal(selection) or state.gap_topic or "the project analysis goal"
    prompt = f"""/data-analysis {source}

Use R. Do not ask language-selection questions.
Use the `/data-finder` recommended dataset and R ingest recipe.
Run non-tabular, API, compressed, or remote ingestion when needed.
Write scripts under `scripts/R/`.
Produce outputs under all relevant directories:
- `output/tables/`
- `output/figures/`
- `output/diagnostics/`
- `output/analysis/`

The analysis goal is: {analysis_goal}

Round: {round_idx}
Budget guidance: {budget.rigor_hint}

DATA SELECTION
---
{selection}
---

DATA-FINDER REPORT
---
{finder}
---
"""
    if extra_context:
        prompt += "\nREVIEW / FIX CONTEXT\n---\n" + extra_context[:40_000] + "\n---\n"
    return append_context_to_prompt(prompt, workspace)


def _run_r_review(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
    workspace: Path,
    round_idx: int,
    extra_context: str | None,
) -> Path:
    prompt = "/review-r all\n\nReview every R script in `scripts/R/` and the analysis outputs. "
    prompt += "Classify findings as Critical, High, Medium, or Low. "
    prompt += "Write a report to `quality_reports/<slug>_r_review.md`. "
    prompt += budget.rigor_hint + "."
    if extra_context:
        prompt += "\n\nRelevant context:\n---\n" + extra_context[:20_000] + "\n---\n"
    prompt = append_context_to_prompt(prompt, workspace)
    before = _snapshot(workspace, "quality_reports/*_r_review.md")
    result = runner.run(prompt, workspace, emit=emit, stage=f"review_r_r{round_idx}")
    if result.exit_code != 0:
        raise RuntimeError(f"review-r exited {result.exit_code}")
    if (
        result.slash_commands is not None
        and "social-science-research:review-r" not in result.slash_commands
    ):
        raise RuntimeError("social-science-research plugin not loaded for /review-r")
    report = _newest_after(workspace, "quality_reports/*_r_review.md", before)
    if report is None:
        raise RuntimeError("review-r produced no *_r_review.md report")
    return report


def _summarize_r_review(
    runner: ClaudeRunner,
    emit: EventEmitter,
    workspace: Path,
    report: Path,
    budget: BudgetConfig,
) -> dict:
    text = _read(report, 60_000)
    prompt = f"""Summarize this R review report using the structured output schema.

Count Critical, High, Medium, and Low findings. Set requires_rerun true if any
Critical or High issue remains.

Budget guidance: {budget.rigor_hint}

R REVIEW REPORT
---
{text}
---
"""
    try:
        return runner.run_json(
            prompt,
            workspace,
            schema=R_REVIEW_SUMMARY_SCHEMA,
            emit=emit,
            stage="r_review_summary",
            profile="structured_reasoning",
        )
    except Exception as e:
        emit.emit("info", stage="r_review_summary", message=f"structured R review summary failed: {e}")
        return _heuristic_r_review_summary(text)


def _verify_analysis_outputs(
    workspace: Path,
    before_scripts: dict[Path, int],
    before_outputs: dict[Path, int],
    *,
    require_regenerated: bool,
) -> None:
    scripts = sorted((workspace / "scripts" / "R").glob("*.R"))
    outputs = _output_files(workspace)
    if not scripts:
        raise RuntimeError("data-analysis produced no R scripts under scripts/R/")
    if not outputs:
        raise RuntimeError("data-analysis produced no files under output/")
    if require_regenerated:
        changed_scripts = _changed_after(scripts, before_scripts)
        changed_outputs = _changed_after(outputs, before_outputs)
        if not changed_scripts:
            raise RuntimeError("data-analysis did not regenerate any R scripts")
        if not changed_outputs:
            raise RuntimeError("data-analysis did not regenerate any output artifacts")


def _heuristic_r_review_summary(text: str) -> dict:
    counts = {
        "critical_count": _count_severity(text, "Critical"),
        "high_count": _count_severity(text, "High"),
        "medium_count": _count_severity(text, "Medium"),
        "low_count": _count_severity(text, "Low"),
    }
    return {
        **counts,
        "requires_rerun": counts["critical_count"] > 0 or counts["high_count"] > 0,
        "issues": [],
        "reasoning": "Heuristic severity counts from the R review report.",
    }


def _count_severity(text: str, severity: str) -> int:
    pattern = re.compile(rf"\b{re.escape(severity)}\b", re.IGNORECASE)
    return len(pattern.findall(text))


def _max_analysis_rounds(budget: BudgetConfig) -> int:
    configured = getattr(budget, "analysis_rounds", None)
    if configured is not None:
        return max(1, int(configured))
    if budget.name.lower() == "low":
        return 1
    if budget.name.lower() == "medium":
        return 2
    return 3


def _extract_analysis_goal(selection_json: str) -> str:
    match = re.search(r'"analysis_goal"\s*:\s*"([^"]+)"', selection_json)
    return match.group(1) if match else ""


def _snapshot(workspace: Path, glob: str) -> dict[Path, int]:
    return {p: p.stat().st_mtime_ns for p in workspace.glob(glob)}


def _snapshot_outputs(workspace: Path) -> dict[Path, int]:
    return {p: p.stat().st_mtime_ns for p in _output_files(workspace)}


def _output_files(workspace: Path) -> list[Path]:
    roots = [
        workspace / "output" / "tables",
        workspace / "output" / "figures",
        workspace / "output" / "diagnostics",
        workspace / "output" / "analysis",
    ]
    files: list[Path] = []
    for root in roots:
        if root.exists():
            files.extend(p for p in root.rglob("*") if p.is_file())
    return sorted(files)


def _changed_after(files: list[Path], before: dict[Path, int]) -> list[Path]:
    return [p for p in files if p not in before or p.stat().st_mtime_ns > before[p]]


def _newest_after(workspace: Path, glob: str, before: dict[Path, int]) -> Path | None:
    files = sorted(
        [p for p in workspace.glob(glob) if p not in before or p.stat().st_mtime_ns > before[p]],
        key=lambda p: p.stat().st_mtime_ns,
    )
    return files[-1] if files else None


def _read(path: Path, limit: int) -> str:
    if not path.exists():
        return ""
    return path.read_text(errors="replace")[:limit]
