"""Proofreading and final polish stages."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from auto_research.prompt_policy import ARTIFACT_FIRST_SUFFIX, stage_output_contract
from auto_research.sidecars import ArtifactRef, SidecarEnvelope
from auto_research.stage_policy import runner_kwargs
from auto_research.user_context import append_context_to_prompt
from auto_research.validators import emit_report_budget_warnings, write_validated_sidecar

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
                f"{REVISE_PROOFREAD_SUFFIX}\n\n{ARTIFACT_FIRST_SUFFIX}{stage_output_contract('revise_paper')}"
            ),
            workspace,
        )
        before_hash = _file_hash(workspace / state.manuscript_path)
        before_revision_reports = _snapshot_revision_summaries(workspace)
        result = runner.run(prompt, workspace, emit=emit, stage="revise_proofread", **runner_kwargs("revise_paper"))
        revision_summary = _newest_revision_summary_after(workspace, before_revision_reports)
        after_hash = _file_hash(workspace / state.manuscript_path)
        manuscript_changed = bool(before_hash and before_hash != after_hash)
        unresolved_issues: list[str] = []
        if result.exit_code != 0:
            if manuscript_changed:
                revision_summary = _write_recovered_revision_summary(
                    workspace,
                    source_report=report,
                    stage="revise_proofread",
                    result=result,
                    manuscript_changed=True,
                )
                emit.emit(
                    "stage_recovered",
                    stage="revise_proofread",
                    reason="revision_summary_recovered_from_manuscript_changes",
                    output_files=[revision_summary.relative_to(workspace).as_posix()],
                )
            else:
                unresolved_issues.append(
                    f"revise-paper exited {result.exit_code}"
                    + (f" ({result.transient_class})" if result.transient_class else "")
                )
                emit.emit(
                    "stage_degraded",
                    stage="revise_proofread",
                    degradation_reason="revise_paper_failed_without_manuscript_change",
                    transient_class=result.transient_class,
                )
            emit.emit("info", stage="revise_proofread", message=f"revise-paper exited {result.exit_code}; continuing with recorded caveats")
        revise_metadata = {
            "revise_exit_code": result.exit_code,
            "revise_transient_class": result.transient_class,
            "revision_summary_path": revision_summary.relative_to(workspace).as_posix() if revision_summary else None,
            "manuscript_changed": manuscript_changed,
            "unresolved_issues": unresolved_issues,
        }
    else:
        revise_metadata = {
            "revise_exit_code": None,
            "revise_transient_class": None,
            "revision_summary_path": None,
            "manuscript_changed": False,
            "unresolved_issues": [],
        }
    _write_proofread_manifest(state, workspace, emit, report, stage="proofread_revise", revise_metadata=revise_metadata)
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

    report = _run_proofread(state, runner, emit, workspace, stage="proofread_final")
    if report is not None and _proofread_report_has_actionable_issues(report):
        # Apply the proofread fixes to the manuscript. Previously this stage
        # only generated a report and never acted on it, so the final .tex was
        # missing fixes the proofreader had explicitly flagged. Now we run
        # /revise-paper with the report as input.
        prompt = append_context_to_prompt(
            (
                f"/revise-paper {report.relative_to(workspace)}\n\n"
                f"{REVISE_PROOFREAD_SUFFIX}\n\n{ARTIFACT_FIRST_SUFFIX}{stage_output_contract('revise_paper')}"
            ),
            workspace,
        )
        before_hash = _file_hash(workspace / state.manuscript_path)
        before_revision_reports = _snapshot_revision_summaries(workspace)
        result = runner.run(prompt, workspace, emit=emit, stage="revise_proofread_final", **runner_kwargs("revise_paper"))
        revision_summary = _newest_revision_summary_after(workspace, before_revision_reports)
        after_hash = _file_hash(workspace / state.manuscript_path)
        manuscript_changed = bool(before_hash and before_hash != after_hash)
        if result.exit_code != 0:
            if manuscript_changed:
                revision_summary = _write_recovered_revision_summary(
                    workspace,
                    source_report=report,
                    stage="revise_proofread_final",
                    result=result,
                    manuscript_changed=True,
                )
                emit.emit(
                    "stage_recovered",
                    stage="revise_proofread_final",
                    reason="revision_summary_recovered_from_manuscript_changes",
                    output_files=[revision_summary.relative_to(workspace).as_posix()],
                )
            else:
                emit.emit(
                    "stage_degraded",
                    stage="revise_proofread_final",
                    degradation_reason="revise_paper_failed_without_manuscript_change",
                    transient_class=result.transient_class,
                )
            emit.emit(
                "info",
                stage="revise_proofread_final",
                message=f"revise-paper exited {result.exit_code}; continuing with recorded caveats",
            )
        else:
            emit.emit(
                "info",
                stage="revise_proofread_final",
                message=(
                    f"applied final proofread fixes (manuscript_changed={manuscript_changed})"
                ),
            )

    vb_prompt = append_context_to_prompt("/validate-bib", workspace)
    vb = runner.run(vb_prompt, workspace, emit=emit, stage="validate_bib", **runner_kwargs("validate_bib"))
    if vb.exit_code != 0:
        emit.emit("info", stage="validate_bib", message=f"validate-bib exited {vb.exit_code}; continuing")
    return state


def _proofread_report_has_actionable_issues(report: Path) -> bool:
    """Heuristic: does the proofread report list any non-zero count of issues?

    Looks for the standard summary header ("Total actionable issues: N") that the
    proofread skill emits. Returns True if N > 0. Falls back to True if the
    report exists but the header is missing (better to attempt a revise than
    silently skip).
    """
    try:
        text = report.read_text(errors="replace")
    except OSError:
        return False
    match = re.search(r"Total actionable issues:\s*(\d+)", text, re.IGNORECASE)
    if match:
        try:
            return int(match.group(1)) > 0
        except ValueError:
            return True
    # If the count header is missing but the report is non-trivial, attempt a
    # revise rather than silently skipping.
    return len(text.strip()) > 200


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
        f"/proofread {paper_rel}\n\n{ARTIFACT_FIRST_SUFFIX}{stage_output_contract('proofread')}",
        workspace,
    )
    pr = runner.run(pr_prompt, workspace, emit=emit, stage=stage, **runner_kwargs("proofread"))
    if pr.exit_code != 0:
        emit.emit("info", stage=stage, message=f"proofread exited {pr.exit_code}; continuing")
    report = _newest_proofread_after(workspace, before)
    if report is not None:
        emit_report_budget_warnings(workspace, emit, "proofread", report)
        emit.emit(
            "info",
            stage=stage,
            message=f"proofread wrote {report.name}",
            output_files=[str(report.relative_to(workspace))],
        )
    return report


def _write_proofread_manifest(
    state: RunState,
    workspace: Path,
    emit: EventEmitter,
    report: Path | None,
    *,
    stage: str,
    revise_metadata: dict | None = None,
) -> None:
    revise_metadata = revise_metadata or {
        "revise_exit_code": None,
        "revise_transient_class": None,
        "revision_summary_path": None,
        "manuscript_changed": False,
        "unresolved_issues": [],
    }
    artifacts = []
    if state.manuscript_path:
        artifacts.append(ArtifactRef(path=state.manuscript_path, kind="manuscript", required=True))
    report_rel = None
    if report is not None:
        report_rel = report.relative_to(workspace).as_posix()
        artifacts.append(ArtifactRef(path=report_rel, kind="proofread_report", required=False))
    sidecar = SidecarEnvelope(
        sidecar_type="proofread_manifest",
        stage=stage,
        source_markdown=report_rel,
        summary="Proofread/revise pass completed." if report_rel else "Proofread/revise pass completed without a report.",
        artifacts=artifacts,
        payload={
            "manuscript_path": state.manuscript_path,
            "proofread_report": report_rel,
            "changed_files": [state.manuscript_path] if state.manuscript_path else [],
            **revise_metadata,
        },
    )
    path = write_validated_sidecar(workspace, sidecar, emit=emit)
    state.sidecar_paths["proofread_manifest"] = str(path.relative_to(workspace))
    state.validation_status = sidecar.validation.get("status")


def _snapshot_proofread(workspace: Path) -> dict[Path, int]:
    quality = workspace / "quality_reports"
    return {p: p.stat().st_mtime_ns for p in quality.glob("*proofread*.md")}


def _snapshot_revision_summaries(workspace: Path) -> dict[Path, int]:
    return {p: p.stat().st_mtime_ns for p in workspace.glob("quality_reports/revision_summary_*.md")}


def _newest_revision_summary_after(workspace: Path, before: dict[Path, int]) -> Path | None:
    files = sorted(
        [
            p for p in workspace.glob("quality_reports/revision_summary_*.md")
            if p not in before or p.stat().st_mtime_ns > before[p]
        ],
        key=lambda p: p.stat().st_mtime_ns,
    )
    return files[-1] if files else None


def _file_hash(path: Path) -> str:
    if not path.exists() or not path.is_file():
        return ""
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_recovered_revision_summary(
    workspace: Path,
    *,
    source_report: Path,
    stage: str,
    result,
    manuscript_changed: bool,
) -> Path:
    target = workspace / "quality_reports" / f"revision_summary_recovered_{stage}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    source_rel = source_report.relative_to(workspace).as_posix()
    target.write_text(
        "\n".join(
            [
                "# Recovered Revision Summary",
                "",
                f"Source report: `{source_rel}`",
                f"Claude exit code: `{result.exit_code}`",
                f"Transient class: `{result.transient_class or 'none'}`",
                f"Manuscript changed: `{str(manuscript_changed).lower()}`",
                "",
                "Claude changed the manuscript but did not produce the requested revision summary before exiting. "
                "AutoResearch recovered this summary deterministically from the manuscript hash change.",
            ]
        )
        + "\n"
    )
    return target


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
