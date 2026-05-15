"""Stage 10 — manuscript_review_loop with bounded data/analysis backtracking."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

from auto_research.claude_runner import TransientStageError
from auto_research.prompt_policy import ARTIFACT_FIRST_SUFFIX
from auto_research.schemas import REVIEW_TRIAGE_SCHEMA
from auto_research.stages import analysis, data_acquirer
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

    score: int | None = state.quality_gate_score
    fatal: int | None = state.fatal_flaws_count

    for round_idx in range(1, budget.qa_rounds + 1):
        qg_report, parsed_score = _run_quality_gate(runner, emit, workspace, paper_rel, round_idx)
        if parsed_score is not None:
            score = parsed_score

        review_path, parsed_fatal = _run_review_paper(runner, emit, workspace, paper_rel, round_idx)
        if parsed_fatal is not None:
            fatal = parsed_fatal

        triage = _triage_review(
            runner,
            emit,
            workspace,
            qg_report,
            review_path,
            parsed_score=score,
            parsed_fatal=fatal,
        )
        score = _valid_score(triage.get("quality_score"), score)
        fatal = _valid_count(triage.get("fatal_flaws_count"), fatal)

        state.qa_rounds_run = round_idx
        state.quality_gate_score = score
        state.fatal_flaws_count = fatal

        emit.emit(
            "qa_iteration",
            round=round_idx,
            score=score,
            fatal_flaws=fatal,
            requires_new_data=bool(triage.get("requires_new_data")),
            requires_new_analysis=bool(triage.get("requires_new_analysis")),
        )

        if score is not None and score >= 90 and fatal == 0:
            emit.emit("info", stage="manuscript_review_loop", message=f"review loop converged at round {round_idx}")
            return state

        state = _maybe_backtrack(
            state,
            runner,
            budget,
            emit,
            workspace,
            review_path,
            requires_new_data=bool(triage.get("requires_new_data")),
            requires_new_analysis=bool(triage.get("requires_new_analysis")),
            round_idx=round_idx,
        )

        if review_path is None:
            emit.emit("info", stage="manuscript_review_loop", message="no paper_review_*.md to feed /revise-paper; stopping loop")
            return state

        rel = review_path.relative_to(workspace)
        rev_prompt = append_context_to_prompt(f"/revise-paper {rel}\n\n{REVISE_SUFFIX}", workspace)
        rev = runner.run(rev_prompt, workspace, emit=emit, stage=f"revise_paper_r{round_idx}")
        if rev.exit_code != 0:
            emit.emit("info", stage=f"revise_paper_r{round_idx}", message=f"revise_paper exited {rev.exit_code}; continuing")

        if round_idx == budget.qa_rounds:
            emit.emit(
                "info",
                stage="manuscript_review_loop",
                message=f"review loop hit max rounds ({budget.qa_rounds}); proceeding with caveats",
            )
            return state

    return state


def _run_quality_gate(
    runner: ClaudeRunner,
    emit: EventEmitter,
    workspace: Path,
    paper_rel: str,
    round_idx: int,
) -> tuple[Path | None, int | None]:
    qg_prompt = append_context_to_prompt(
        f"/quality-gate {paper_rel}\n\n{ARTIFACT_FIRST_SUFFIX}",
        workspace,
    )
    qg_before = _snapshot(workspace, "quality_reports/quality_gate_*.md")
    qg = runner.run(qg_prompt, workspace, emit=emit, stage=f"quality_gate_r{round_idx}")
    if qg.exit_code != 0:
        emit.emit("info", stage=f"quality_gate_r{round_idx}", message=f"quality_gate exited {qg.exit_code}; continuing")
    qg_report = _newest_after(workspace, "quality_reports/quality_gate_*.md", qg_before)
    return qg_report, _parse_score(qg_report)


def _run_review_paper(
    runner: ClaudeRunner,
    emit: EventEmitter,
    workspace: Path,
    paper_rel: str,
    round_idx: int,
) -> tuple[Path | None, int | None]:
    rv_prompt = append_context_to_prompt(
        (
            f"/review-paper {paper_rel}\n\n"
            f"Also write `quality_reports/review_triage_round_{round_idx}.json` with keys "
            "quality_score, fatal_flaws_count, requires_new_data, requires_new_analysis, "
            "revision_needed, caveats, and reasoning.\n\n"
            f"{ARTIFACT_FIRST_SUFFIX}"
        ),
        workspace,
    )
    rv_before = _snapshot(workspace, "quality_reports/paper_review_*.md")
    rv = runner.run(rv_prompt, workspace, emit=emit, stage=f"review_paper_r{round_idx}")
    if rv.exit_code != 0:
        emit.emit("info", stage=f"review_paper_r{round_idx}", message=f"review_paper exited {rv.exit_code}; continuing")
    review_path = _newest_after(workspace, "quality_reports/paper_review_*.md", rv_before)
    return review_path, _parse_fatal_flaws(review_path)


def _triage_review(
    runner: ClaudeRunner,
    emit: EventEmitter,
    workspace: Path,
    qg_report: Path | None,
    review_path: Path | None,
    *,
    parsed_score: int | None,
    parsed_fatal: int | None,
) -> dict:
    sidecar = _newest_review_triage_sidecar(workspace, review_path)
    if sidecar is not None:
        try:
            data = json.loads(sidecar.read_text(errors="replace"))
            if _valid_review_triage(data):
                emit.emit(
                    "info",
                    stage="review_triage",
                    message=f"used sidecar triage {sidecar.name}",
                )
                return data
        except json.JSONDecodeError:
            pass
    qg_text = _read(qg_report, 30_000)
    review_text = _read(review_path, 60_000)
    prompt = f"""Triage this manuscript review round using the structured output schema.

Extract:
- quality_score
- fatal_flaws_count
- whether the review requires new/more data
- whether it requires new analyses or reruns
- whether ordinary manuscript revision is needed
- caveats and reasoning

QUALITY GATE REPORT
---
{qg_text}
---

PAPER REVIEW REPORT
---
{review_text}
---
"""
    try:
        return runner.run_json(
            prompt,
            workspace,
            schema=REVIEW_TRIAGE_SCHEMA,
            emit=emit,
            stage="review_triage",
            profile="structured_reasoning",
        )
    except Exception as e:
        emit.emit("info", stage="review_triage", message=f"structured review triage failed: {e}")
        return _heuristic_triage(review_text, parsed_score, parsed_fatal)


def _newest_review_triage_sidecar(workspace: Path, review_path: Path | None) -> Path | None:
    candidates = sorted(
        (workspace / "quality_reports").glob("review_triage_round_*.json"),
        key=lambda p: p.stat().st_mtime_ns,
    )
    if not candidates:
        return None
    if review_path is None:
        return candidates[-1]
    after_review = [p for p in candidates if p.stat().st_mtime_ns >= review_path.stat().st_mtime_ns]
    return after_review[-1] if after_review else None


def _valid_review_triage(data: object) -> bool:
    if not isinstance(data, dict):
        return False
    required = {
        "quality_score",
        "fatal_flaws_count",
        "requires_new_data",
        "requires_new_analysis",
        "revision_needed",
        "caveats",
        "reasoning",
    }
    if not required.issubset(data):
        return False
    return isinstance(data["requires_new_data"], bool) and isinstance(
        data["requires_new_analysis"], bool
    )


def _maybe_backtrack(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
    workspace: Path,
    review_path: Path | None,
    *,
    requires_new_data: bool,
    requires_new_analysis: bool,
    round_idx: int,
) -> RunState:
    if not (requires_new_data or requires_new_analysis):
        return state

    allowed = _max_data_backtracks(budget)
    review_text = _read(review_path, 60_000)
    if state.data_backtracks_run >= allowed:
        _write_deferred_backtrack(workspace, round_idx, review_text, allowed)
        emit.emit(
            "info",
            stage="manuscript_review_loop",
            message="review requested data/analysis backtracking, but budget does not allow more backtracks",
        )
        return state

    state.data_backtracks_run += 1
    emit.emit(
        "info",
        stage="manuscript_review_loop",
        message=f"running data/analysis backtrack {state.data_backtracks_run}/{allowed}",
    )

    try:
        if requires_new_data:
            state = data_acquirer.run(
                state,
                runner,
                budget,
                emit,
                extra_context=review_text,
                backtrack=True,
            )
        if not state.used_theoretical_fallback and (requires_new_data or requires_new_analysis):
            state = analysis.run(
                state,
                runner,
                budget,
                emit,
                extra_context=review_text,
                backtrack=True,
            )
    except TransientStageError as e:
        artifact = _write_failed_backtrack(workspace, round_idx, review_text, allowed, e)
        emit.emit(
            "info",
            stage="manuscript_review_loop",
            message=(
                "review requested data/analysis backtracking, but the backtrack failed "
                f"transiently ({e.transient_class}); proceeding with caveats"
            ),
            output_files=[str(artifact.relative_to(workspace))],
        )
    return state


def _write_deferred_backtrack(workspace: Path, round_idx: int, review_text: str, allowed: int) -> None:
    target = workspace / "quality_reports" / f"backtrack_deferred_round_{round_idx}.md"
    target.write_text(
        "\n".join(
            [
                "# Deferred Data/Analysis Backtrack",
                "",
                f"Allowed backtracks for this budget: {allowed}.",
                "The review requested additional data or analysis, but the budget policy did not allow another backtrack.",
                "",
                "## Review Context",
                "",
                review_text[:4_000],
            ]
        )
    )


def _write_failed_backtrack(
    workspace: Path,
    round_idx: int,
    review_text: str,
    allowed: int,
    error: TransientStageError,
) -> Path:
    target = workspace / "quality_reports" / f"backtrack_failed_round_{round_idx}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "\n".join(
            [
                "# Failed Data/Analysis Backtrack",
                "",
                f"Allowed backtracks for this budget: {allowed}.",
                f"Backtrack stage: {error.stage}.",
                f"Transient class: {error.transient_class}.",
                f"Claude exit code: {error.result.exit_code}.",
                "",
                "The review requested additional data or analysis, but the backtrack failed "
                "with a transient Claude error. The manuscript review loop continued with "
                "the existing review report and this caveat.",
                "",
                "## Review Context",
                "",
                review_text[:4_000],
            ]
        )
    )
    return target


def _max_data_backtracks(budget: BudgetConfig) -> int:
    configured = getattr(budget, "data_backtracks", None)
    if configured is not None:
        return max(0, int(configured))
    name = budget.name.lower()
    if name == "low":
        return 0
    if name == "medium":
        return 1
    return 2


def _valid_score(value: object, fallback: int | None) -> int | None:
    try:
        score = int(value)
    except (TypeError, ValueError):
        return fallback
    return score if 0 <= score <= 100 else fallback


def _valid_count(value: object, fallback: int | None) -> int | None:
    try:
        count = int(value)
    except (TypeError, ValueError):
        return fallback
    return count if count >= 0 else fallback


def _heuristic_triage(review_text: str, score: int | None, fatal: int | None) -> dict:
    lower = review_text.lower()
    requires_new_data = any(
        phrase in lower
        for phrase in (
            "new data",
            "more data",
            "additional data",
            "better data",
            "find data",
            "dataset",
            "data source",
        )
    )
    requires_new_analysis = any(
        phrase in lower
        for phrase in (
            "new analysis",
            "additional analysis",
            "rerun",
            "re-run",
            "robustness",
            "specification",
            "estimate",
        )
    )
    return {
        "quality_score": score if score is not None else 0,
        "fatal_flaws_count": fatal if fatal is not None else 0,
        "requires_new_data": requires_new_data,
        "requires_new_analysis": requires_new_analysis,
        "revision_needed": True,
        "caveats": [],
        "reasoning": "Heuristic triage from review text.",
    }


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
    text = _read(report_path, 80_000)
    if not text:
        return None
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
    text = _read(report_path, 80_000).lower()
    if not text:
        return None
    m = re.search(r"#{1,4}\s*fatal[_\s-]?flaws.*?\n(.+?)(?:\n#{1,4}|\Z)", text, re.DOTALL)
    if not m:
        return 0
    section = m.group(1)
    items = re.findall(r"^\s*(?:[-*]|\d+\.)\s+\S", section, re.MULTILINE)
    if not items and ("none" in section[:200] or "n/a" in section[:200]):
        return 0
    return len(items)


def _read(path: Path | None, limit: int) -> str:
    if path is None or not path.exists():
        return ""
    return path.read_text(errors="replace")[:limit]
