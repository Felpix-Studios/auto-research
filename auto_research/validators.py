"""Validation helpers for canonical sidecars and workflow artifacts."""

from __future__ import annotations

import re
from pathlib import Path

from auto_research.sidecars import SidecarEnvelope, ValidationIssue, write_sidecar
from auto_research.stage_policy import report_word_limit

VALID_SEVERITIES = {"error", "warning", "caveat"}


def validate_sidecar(workspace: Path, sidecar: SidecarEnvelope) -> SidecarEnvelope:
    issues: list[ValidationIssue] = []
    if not sidecar.sidecar_type:
        issues.append(ValidationIssue("error", "missing_sidecar_type", "Sidecar type is required."))
    if not sidecar.stage:
        issues.append(ValidationIssue("error", "missing_stage", "Stage is required."))
    for artifact in sidecar.artifacts:
        issues.extend(validate_artifact_path(workspace, artifact.path, required=artifact.required))
    issues.extend(_validate_by_type(workspace, sidecar))
    sidecar.validation = {
        "status": _status_for_issues(issues, sidecar_status=sidecar.status),
        "issues": [issue.__dict__ for issue in issues],
    }
    if any(issue.severity == "error" for issue in issues) and sidecar.status == "ok":
        sidecar.status = "invalid"
    return sidecar


def write_validated_sidecar(workspace: Path, sidecar: SidecarEnvelope, emit=None) -> Path:
    sidecar = validate_sidecar(workspace, sidecar)
    path = write_sidecar(workspace, sidecar)
    issues = sidecar.validation.get("issues", [])
    if emit is not None:
        rel = path.relative_to(workspace).as_posix()
        emit.emit(
            "sidecar_validated",
            stage=sidecar.stage,
            sidecar_type=sidecar.sidecar_type,
            validation_status=sidecar.validation.get("status"),
            issue_count=len(issues),
            sidecar_path=rel,
            output_files=[rel],
        )
        for issue in issues:
            if issue.get("severity") in {"warning", "caveat"}:
                emit.emit(
                    "validation_warning",
                    stage=sidecar.stage,
                    sidecar_type=sidecar.sidecar_type,
                    severity=issue.get("severity"),
                    code=issue.get("code"),
                    message=issue.get("message"),
                    path=issue.get("path"),
                )
    return path


def validate_artifact_path(workspace: Path, rel_path: str, *, required: bool = True) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    raw = str(rel_path or "").strip()
    if not raw:
        if required:
            issues.append(ValidationIssue("error", "empty_path", "Required artifact path is empty."))
        return issues
    candidate = Path(raw)
    if candidate.is_absolute() or ".." in candidate.parts:
        issues.append(ValidationIssue("error", "unsafe_path", "Artifact path must stay inside the workspace.", raw))
        return issues
    full = (Path(workspace) / candidate).resolve()
    root = Path(workspace).resolve()
    if root not in full.parents and full != root:
        issues.append(ValidationIssue("error", "unsafe_path", "Artifact path escapes the workspace.", raw))
        return issues
    if required and not full.exists():
        issues.append(ValidationIssue("error", "missing_artifact", "Required artifact is missing.", raw))
    return issues


def report_budget_issues(workspace: Path, stage: str, path: Path | None) -> list[ValidationIssue]:
    limit = report_word_limit(stage)
    if limit is None or path is None or not path.exists():
        return []
    words = len(re.findall(r"\S+", path.read_text(errors="replace")))
    if words <= limit:
        return []
    rel = path.relative_to(workspace).as_posix()
    return [
        ValidationIssue(
            "warning",
            "report_over_budget",
            f"{stage} report has {words} words, above the {limit}-word budget.",
            rel,
        )
    ]


def emit_report_budget_warnings(workspace: Path, emit, stage: str, path: Path | None) -> None:
    for issue in report_budget_issues(workspace, stage, path):
        emit.emit(
            "validation_warning",
            stage=stage,
            severity=issue.severity,
            code=issue.code,
            message=issue.message,
            path=issue.path,
        )


def _validate_by_type(workspace: Path, sidecar: SidecarEnvelope) -> list[ValidationIssue]:
    payload = sidecar.payload
    typ = sidecar.sidecar_type
    issues: list[ValidationIssue] = []
    if typ == "data_selection_manifest":
        if payload.get("automatable") and not str(payload.get("source_url_or_path") or "").strip():
            issues.append(ValidationIssue("error", "missing_data_source", "Automatable data requires a source URL or path."))
    elif typ == "analysis_manifest":
        if sidecar.status == "ok" and not sidecar.artifacts:
            issues.append(ValidationIssue("error", "missing_analysis_outputs", "Analysis manifest requires output artifacts."))
        if sidecar.status == "ok" and not payload.get("provenance_path"):
            issues.append(ValidationIssue("error", "missing_data_provenance", "Real-data analysis requires output/analysis/data_provenance.json."))
    elif typ == "review_manifest":
        qg_report = payload.get("quality_gate_report")
        paper_review = payload.get("paper_review_report")
        if not qg_report and not paper_review:
            issues.append(ValidationIssue("error", "missing_review_inputs", "Review manifest requires a quality-gate report or paper-review report."))
        elif qg_report and not paper_review:
            issues.append(ValidationIssue("caveat", "missing_paper_review", "Paper review report is missing; quality-gate report was used as fallback.", str(qg_report)))
    elif typ == "proofread_manifest":
        required = {
            "revise_exit_code",
            "revise_transient_class",
            "revision_summary_path",
            "manuscript_changed",
            "unresolved_issues",
        }
        missing = sorted(key for key in required if key not in payload)
        for key in missing:
            issues.append(ValidationIssue("warning", "missing_revision_metadata", f"Proofread manifest missing {key}."))
        exit_code = payload.get("revise_exit_code")
        unresolved = payload.get("unresolved_issues")
        if exit_code not in (None, 0):
            if not isinstance(unresolved, list) or not unresolved:
                issues.append(ValidationIssue("error", "missing_unresolved_revision_issues", "Failed revise-paper must record unresolved issues."))
            if payload.get("manuscript_changed") and not payload.get("revision_summary_path"):
                issues.append(ValidationIssue("warning", "missing_revision_summary", "Revision changed the manuscript but no revision summary path was recorded."))
    elif typ == "draft_manifest":
        manuscript = payload.get("manuscript_path")
        if manuscript:
            issues.extend(validate_artifact_path(workspace, str(manuscript), required=True))
        else:
            issues.append(ValidationIssue("error", "missing_manuscript", "Draft manifest requires manuscript_path."))
        for path in payload.get("cited_artifact_paths", []) or []:
            issues.extend(validate_artifact_path(workspace, str(path), required=True))
    return issues


def _status_for_issues(issues: list[ValidationIssue], *, sidecar_status: str = "ok") -> str:
    if any(issue.severity == "error" for issue in issues):
        return "fail"
    if any(issue.severity == "warning" for issue in issues):
        return "warn"
    if issues or sidecar_status in {"degraded", "recovered", "incomplete"}:
        return "pass_with_caveats"
    return "pass"
