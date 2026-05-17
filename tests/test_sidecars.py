from pathlib import Path

from auto_research.sidecars import (
    ArtifactRef,
    SidecarEnvelope,
    latest_sidecar,
    load_sidecar,
    sidecar_path,
    sidecar_relpath,
    write_sidecar,
)


def test_write_and_load_sidecar_envelope_refreshes_artifacts(tmp_path: Path):
    artifact = tmp_path / "output" / "tables" / "main_results.tex"
    artifact.parent.mkdir(parents=True)
    artifact.write_text("\\begin{tabular}{lr}A & 1\\end{tabular}\n")
    sidecar = SidecarEnvelope(
        sidecar_type="analysis_manifest",
        stage="analysis_loop",
        summary="Analysis completed.",
        artifacts=[ArtifactRef(path="output/tables/main_results.tex", kind="table")],
        payload={"scripts": ["scripts/R/main.R"]},
    )

    path = write_sidecar(tmp_path, sidecar)
    loaded = load_sidecar(tmp_path, "analysis_manifest")

    assert sidecar_relpath(path, tmp_path) == "quality_reports/sidecars/analysis_manifest.json"
    assert loaded is not None
    assert loaded.sidecar_type == "analysis_manifest"
    assert loaded.artifacts[0].exists is True
    assert loaded.artifacts[0].size_bytes == artifact.stat().st_size
    assert loaded.payload["scripts"] == ["scripts/R/main.R"]


def test_round_sidecars_use_round_suffix_and_latest_round(tmp_path: Path):
    first = SidecarEnvelope(
        sidecar_type="review_manifest",
        stage="manuscript_review_loop",
        payload={"round": 1, "quality_score": 70},
    )
    second = SidecarEnvelope(
        sidecar_type="review_manifest",
        stage="manuscript_review_loop",
        payload={"round": 2, "quality_score": 92},
    )

    first_path = write_sidecar(tmp_path, first)
    second_path = write_sidecar(tmp_path, second)
    latest = latest_sidecar(tmp_path, "review_manifest")
    loaded = load_sidecar(tmp_path, "review_manifest")

    assert first_path.relative_to(tmp_path).as_posix() == "quality_reports/sidecars/review_manifest_round_1.json"
    assert second_path.relative_to(tmp_path).as_posix() == "quality_reports/sidecars/review_manifest_round_2.json"
    assert latest == second_path
    assert loaded is not None
    assert loaded.payload["round"] == 2


def test_sidecar_path_uses_stable_type_names():
    assert sidecar_path("any_stage", "draft_manifest").as_posix() == "quality_reports/sidecars/draft_manifest.json"
    assert (
        sidecar_path("manuscript_review_loop", "review_manifest", round_idx=3).as_posix()
        == "quality_reports/sidecars/review_manifest_round_3.json"
    )
