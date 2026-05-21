from pathlib import Path

from auto_research.sidecars import ArtifactRef, SidecarEnvelope
from auto_research.validators import report_budget_issues, validate_sidecar


def _issue_codes(sidecar: SidecarEnvelope) -> set[str]:
    return {issue["code"] for issue in sidecar.validation.get("issues", [])}


def test_validator_rejects_unsafe_and_missing_required_artifacts(tmp_path: Path):
    sidecar = SidecarEnvelope(
        sidecar_type="analysis_manifest",
        stage="analysis_loop",
        artifacts=[
            ArtifactRef(path="../outside.csv", required=True),
            ArtifactRef(path="output/missing.csv", required=True),
        ],
    )

    validated = validate_sidecar(tmp_path, sidecar)

    assert validated.status == "invalid"
    assert validated.validation["status"] == "fail"
    assert _issue_codes(validated) >= {"unsafe_path", "missing_artifact"}


def test_data_selection_requires_source_for_automatable_data(tmp_path: Path):
    sidecar = SidecarEnvelope(
        sidecar_type="data_selection_manifest",
        stage="data_finder",
        payload={
            "selected_dataset": "Public data",
            "automatable": True,
            "source_url_or_path": "",
        },
    )

    validated = validate_sidecar(tmp_path, sidecar)

    assert validated.validation["status"] == "fail"
    assert "missing_data_source" in _issue_codes(validated)


def test_analysis_manifest_with_existing_outputs_passes(tmp_path: Path):
    output = tmp_path / "output" / "tables" / "main.tex"
    output.parent.mkdir(parents=True)
    output.write_text("table\n")
    provenance = tmp_path / "output" / "analysis" / "data_provenance.json"
    provenance.parent.mkdir(parents=True)
    provenance.write_text("{}\n")
    sidecar = SidecarEnvelope(
        sidecar_type="analysis_manifest",
        stage="analysis_loop",
        artifacts=[ArtifactRef(path="output/tables/main.tex", kind="table", required=True)],
        payload={"provenance_path": "output/analysis/data_provenance.json"},
    )

    validated = validate_sidecar(tmp_path, sidecar)

    assert validated.status == "ok"
    assert validated.validation["status"] == "pass"


def test_degraded_analysis_manifest_passes_with_caveats(tmp_path: Path):
    sidecar = SidecarEnvelope(
        sidecar_type="analysis_manifest",
        stage="analysis_loop",
        status="degraded",
        caveats=["analysis timed out"],
    )

    validated = validate_sidecar(tmp_path, sidecar)

    assert validated.validation["status"] == "pass_with_caveats"


def test_review_manifest_without_any_review_input_fails(tmp_path: Path):
    sidecar = SidecarEnvelope(
        sidecar_type="review_manifest",
        stage="manuscript_review_loop",
        payload={"quality_gate_report": None, "paper_review_report": None},
    )

    validated = validate_sidecar(tmp_path, sidecar)

    assert validated.validation["status"] == "fail"
    assert "missing_review_inputs" in _issue_codes(validated)


def test_review_manifest_quality_gate_fallback_is_caveated(tmp_path: Path):
    report = tmp_path / "quality_reports" / "quality_gate_test.md"
    report.parent.mkdir(parents=True)
    report.write_text("# Quality Gate\n")
    sidecar = SidecarEnvelope(
        sidecar_type="review_manifest",
        stage="manuscript_review_loop",
        status="degraded",
        payload={"quality_gate_report": "quality_reports/quality_gate_test.md", "paper_review_report": None},
    )

    validated = validate_sidecar(tmp_path, sidecar)

    assert validated.validation["status"] == "pass_with_caveats"
    assert "missing_paper_review" in _issue_codes(validated)


def test_failed_proofread_manifest_requires_unresolved_issues(tmp_path: Path):
    sidecar = SidecarEnvelope(
        sidecar_type="proofread_manifest",
        stage="proofread_revise",
        payload={
            "revise_exit_code": -1,
            "revise_transient_class": "idle_timeout_local",
            "revision_summary_path": None,
            "manuscript_changed": False,
            "unresolved_issues": [],
        },
    )

    validated = validate_sidecar(tmp_path, sidecar)

    assert validated.validation["status"] == "fail"
    assert "missing_unresolved_revision_issues" in _issue_codes(validated)


def test_draft_manifest_fails_for_nonexistent_cited_artifact(tmp_path: Path):
    manuscript = tmp_path / "manuscripts" / "paper.tex"
    manuscript.parent.mkdir(parents=True)
    manuscript.write_text("\\documentclass{article}\n")
    sidecar = SidecarEnvelope(
        sidecar_type="draft_manifest",
        stage="draft",
        payload={
            "manuscript_path": "manuscripts/paper.tex",
            "cited_artifact_paths": ["output/tables/missing_results.tex"],
        },
    )

    validated = validate_sidecar(tmp_path, sidecar)

    assert validated.status == "invalid"
    assert validated.validation["status"] == "fail"
    assert "missing_artifact" in _issue_codes(validated)


def test_report_budget_violation_is_warning_not_failure(tmp_path: Path):
    report = tmp_path / "quality_reports" / "review.md"
    report.parent.mkdir(parents=True)
    report.write_text("word " * 5001)

    issues = report_budget_issues(tmp_path, "review_paper", report)

    assert len(issues) == 1
    assert issues[0].severity == "warning"
    assert issues[0].code == "report_over_budget"
