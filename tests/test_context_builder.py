import json
from pathlib import Path

from auto_research.context_builder import build_context


def test_context_builder_hides_non_ok_analysis_outputs(tmp_path: Path):
    sidecars = tmp_path / "quality_reports" / "sidecars"
    sidecars.mkdir(parents=True)
    (sidecars / "analysis_manifest.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "sidecar_type": "analysis_manifest",
                "stage": "analysis_loop",
                "status": "blocked",
                "artifacts": [
                    {"path": "output/tables/bad.tex", "kind": "table", "required": False}
                ],
                "payload": {
                    "scripts": ["scripts/R/bad.R"],
                    "run_script": "scripts/R/99_run_all.R",
                    "tables": ["output/tables/bad.tex"],
                    "figures": ["output/figures/bad.png"],
                    "diagnostics": ["output/diagnostics/bad.txt"],
                    "model_files": ["output/analysis/bad.rds"],
                    "rejected_artifacts": [{"path": "scripts/R/bad.R"}],
                },
            }
        )
        + "\n"
    )

    context = build_context(tmp_path, "draft")

    assert "output/tables/bad.tex" not in context
    assert "scripts/R/bad.R" in context  # retained only as rejected_artifacts context
    assert '"tables": []' in context
