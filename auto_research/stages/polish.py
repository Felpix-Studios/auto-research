"""Proofreading and final polish stages."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from auto_research.context_builder import PromptBuilder, build_context_packet
from auto_research.prompt_policy import ARTIFACT_FIRST_SUFFIX, stage_output_contract
from auto_research.sidecars import ArtifactRef, SidecarEnvelope
from auto_research.stage_policy import runner_kwargs
from auto_research.stages.render_pdf import PDFRenderResult, compile_manuscript_pdf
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
LATEX_REPAIR_CAPS = {
    "fast-and-dirty": 3,
    "caffeinated-post-doc": 5,
    "tenure-track-professor": 10,
}
LATEX_REPAIR_SUFFIX = (
    "Final polish LaTeX repair: Fix only LaTeX compilation blockers. "
    "Use the latexmk failure report as the source of truth. Preserve the paper's "
    "substantive claims, results, citations, tables, and interpretation. Edit the "
    "manuscript in place and write a revision_summary_<paper-name>.md."
)


def _build_revise_prompt(workspace: Path, emit: EventEmitter | None, report_rel: str, stage: str) -> str:
    builder = PromptBuilder(stage=stage, workspace=workspace, emit=emit)
    builder.add_instruction(
        "revise_paper_contract",
        f"/revise-paper {report_rel}\n\n"
        f"{REVISE_PROOFREAD_SUFFIX}\n\n{ARTIFACT_FIRST_SUFFIX}{stage_output_contract('revise_paper')}",
        required=True,
    )
    builder.add_context_packet(build_context_packet(workspace, "revise_paper", emit=emit))
    builder.add_user_context()
    return builder.render()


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
        prompt = _build_revise_prompt(workspace, emit, report.relative_to(workspace).as_posix(), "revise_paper")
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
        prompt = _build_revise_prompt(workspace, emit, report.relative_to(workspace).as_posix(), "revise_paper")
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

    vb_builder = PromptBuilder(stage="proofread", workspace=workspace, emit=emit)
    vb_builder.add_instruction("validate_bib_contract", "/validate-bib", required=True)
    vb_builder.add_user_context()
    vb_prompt = vb_builder.render()
    vb = runner.run(vb_prompt, workspace, emit=emit, stage="validate_bib", **runner_kwargs("validate_bib"))
    if vb.exit_code != 0:
        emit.emit("info", stage="validate_bib", message=f"validate-bib exited {vb.exit_code}; continuing")
    _verify_pdf_compiles_with_repairs(state, runner, budget, emit, workspace)
    return state


def _verify_pdf_compiles_with_repairs(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
    workspace: Path,
) -> None:
    repair_cap = LATEX_REPAIR_CAPS.get(getattr(budget, "key", ""), 5)
    compile_attempts = 0
    repair_attempts = 0
    failure_reports: list[str] = []
    repair_exit_codes: list[int | None] = []

    result = _compile_final_pdf(state, workspace, emit, stage="final_polish_latex_compile_initial")
    compile_attempts += 1
    _append_failure_report(failure_reports, result)
    if result.status == "ok":
        _write_final_polish_manifest(
            state,
            workspace,
            emit,
            pdf_result=result,
            compile_attempts=compile_attempts,
            repair_attempts=repair_attempts,
            repair_cap=repair_cap,
            failure_reports=failure_reports,
            repair_exit_codes=repair_exit_codes,
        )
        return

    if result.status == "tool_missing":
        _write_final_polish_manifest(
            state,
            workspace,
            emit,
            pdf_result=result,
            compile_attempts=compile_attempts,
            repair_attempts=repair_attempts,
            repair_cap=repair_cap,
            failure_reports=failure_reports,
            repair_exit_codes=repair_exit_codes,
        )
        raise RuntimeError("final polish could not verify PDF output: latexmk binary not found on PATH")

    for attempt in range(1, repair_cap + 1):
        repair_attempts = attempt
        repair_stage = f"final_polish_latex_repair_r{attempt}"
        repair_prompt = _latex_repair_prompt(state, workspace, result, attempt, repair_cap)
        repair = runner.run(
            repair_prompt,
            workspace,
            emit=emit,
            stage=repair_stage,
            **runner_kwargs("revise_paper"),
        )
        repair_exit_codes.append(repair.exit_code)
        if repair.exit_code != 0:
            emit.emit(
                "stage_degraded",
                stage=repair_stage,
                degradation_reason="latex_repair_failed",
                transient_class=repair.transient_class,
                message=f"latex repair exited {repair.exit_code}; recompiling to verify current manuscript",
            )
        result = _compile_final_pdf(state, workspace, emit, stage=f"final_polish_latex_compile_r{attempt}")
        compile_attempts += 1
        _append_failure_report(failure_reports, result)
        if result.status == "ok":
            _write_final_polish_manifest(
                state,
                workspace,
                emit,
                pdf_result=result,
                compile_attempts=compile_attempts,
                repair_attempts=repair_attempts,
                repair_cap=repair_cap,
                failure_reports=failure_reports,
                repair_exit_codes=repair_exit_codes,
            )
            return

    _write_final_polish_manifest(
        state,
        workspace,
        emit,
        pdf_result=result,
        compile_attempts=compile_attempts,
        repair_attempts=repair_attempts,
        repair_cap=repair_cap,
        failure_reports=failure_reports,
        repair_exit_codes=repair_exit_codes,
    )
    raise RuntimeError(
        "final polish could not produce a compilable PDF after "
        f"{repair_cap} LaTeX repair attempts; last status={result.status}, reason={result.reason}"
    )


def _compile_final_pdf(
    state: RunState,
    workspace: Path,
    emit: EventEmitter,
    *,
    stage: str,
) -> PDFRenderResult:
    suffix = stage.removeprefix("final_polish_latex_compile_")
    safe_suffix = re.sub(r"[^A-Za-z0-9_-]+", "_", suffix).strip("_") or "attempt"
    return compile_manuscript_pdf(
        state,
        workspace,
        emit,
        stage=stage,
        sidecar_stage="final_polish",
        manifest_key="pdf_render_manifest",
        failure_report_name=f"pdf_render_failure_final_polish_{safe_suffix}.md",
    )


def _latex_repair_prompt(
    state: RunState,
    workspace: Path,
    result: PDFRenderResult,
    attempt: int,
    repair_cap: int,
) -> str:
    failure_report = result.failure_report or ""
    report_text = _read_failure_report_excerpt(workspace, failure_report)
    report_arg = failure_report or state.manuscript_path or "manuscript"
    prompt = (
        f"/revise-paper {report_arg}\n\n"
        f"{LATEX_REPAIR_SUFFIX}\n\n"
        f"Repair attempt {attempt} of {repair_cap}.\n"
        f"Manuscript path: `{state.manuscript_path}`\n"
        f"Last compile status: `{result.status}`\n"
        f"Last compile reason: `{result.reason}`\n"
        f"Failure report path: `{failure_report or 'none'}`\n\n"
        "Failure report excerpt:\n\n"
        "```text\n"
        f"{report_text}\n"
        "```\n\n"
        f"{ARTIFACT_FIRST_SUFFIX}{stage_output_contract('revise_paper')}"
    )
    builder = PromptBuilder(stage="final_polish", workspace=workspace)
    builder.add_instruction("latex_repair_contract", prompt, required=True)
    builder.add_context_packet(build_context_packet(workspace, "final_polish"))
    builder.add_user_context()
    return builder.render()


def _read_failure_report_excerpt(workspace: Path, failure_report: str, limit: int = 12000) -> str:
    if not failure_report:
        return "No failure report was written."
    path = workspace / failure_report
    if not path.exists():
        return f"Failure report not found: {failure_report}"
    text = path.read_text(errors="replace")
    if len(text) <= limit:
        return text
    return text[-limit:]


def _append_failure_report(failure_reports: list[str], result: PDFRenderResult) -> None:
    if result.failure_report and result.failure_report not in failure_reports:
        failure_reports.append(result.failure_report)


def _write_final_polish_manifest(
    state: RunState,
    workspace: Path,
    emit: EventEmitter,
    *,
    pdf_result: PDFRenderResult,
    compile_attempts: int,
    repair_attempts: int,
    repair_cap: int,
    failure_reports: list[str],
    repair_exit_codes: list[int | None],
) -> None:
    artifacts: list[ArtifactRef] = []
    if state.manuscript_path:
        artifacts.append(ArtifactRef(path=state.manuscript_path, kind="manuscript", required=True))
    if state.manuscript_pdf_path:
        artifacts.append(ArtifactRef(path=state.manuscript_pdf_path, kind="manuscript_pdf", required=True))
    for report in failure_reports:
        artifacts.append(ArtifactRef(path=report, kind="latex_failure_report", required=False))
    status = "ok" if pdf_result.status == "ok" else "degraded"
    sidecar = SidecarEnvelope(
        sidecar_type="final_polish_manifest",
        stage="final_polish",
        status=status,
        summary=(
            "Final polish verified a compiled PDF."
            if pdf_result.status == "ok"
            else "Final polish could not verify a compiled PDF."
        ),
        artifacts=artifacts,
        caveats=[] if pdf_result.status == "ok" else [pdf_result.reason],
        payload={
            "manuscript_path": state.manuscript_path,
            "manuscript_pdf_path": state.manuscript_pdf_path,
            "pdf_compile_status": pdf_result.status,
            "pdf_compile_attempts": compile_attempts,
            "latex_repair_attempts": repair_attempts,
            "latex_repair_cap": repair_cap,
            "failure_reports": failure_reports,
            "terminal_reason": pdf_result.reason,
            "repair_exit_codes": repair_exit_codes,
        },
    )
    path = write_validated_sidecar(workspace, sidecar, emit=emit)
    state.sidecar_paths["final_polish_manifest"] = str(path.relative_to(workspace))
    state.validation_status = sidecar.validation.get("status")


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
    builder = PromptBuilder(stage="proofread", workspace=workspace, emit=emit)
    builder.add_instruction(
        "proofread_contract",
        f"/proofread {paper_rel}\n\n{ARTIFACT_FIRST_SUFFIX}{stage_output_contract('proofread')}",
        required=True,
    )
    builder.add_context_packet(build_context_packet(workspace, "proofread", emit=emit))
    builder.add_user_context()
    pr_prompt = builder.render()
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
