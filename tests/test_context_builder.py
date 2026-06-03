import json
from pathlib import Path

from auto_research.context_builder import (
    PromptBuilder,
    build_context,
    policy_for_stage,
    write_registered_context_ledger,
)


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


def test_context_builder_preserves_draftable_degraded_analysis_outputs(tmp_path: Path):
    sidecars = tmp_path / "quality_reports" / "sidecars"
    sidecars.mkdir(parents=True)
    (sidecars / "analysis_manifest.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "sidecar_type": "analysis_manifest",
                "stage": "analysis_loop",
                "status": "degraded",
                "artifacts": [
                    {"path": "scripts/ingest/source_ingest.R", "kind": "ingest_script", "required": False},
                    {"path": "data/processed/source.parquet", "kind": "processed_data", "required": False},
                    {"path": "output/tables/caveated.tex", "kind": "table", "required": False},
                ],
                "payload": {
                    "allows_draft": True,
                    "draft_disposition": "degraded_empirical",
                    "ingest_scripts": ["scripts/ingest/source_ingest.R"],
                    "processed_data": ["data/processed/source.parquet"],
                    "scripts": ["scripts/R/analysis.R"],
                    "run_script": "scripts/R/99_run_all.R",
                    "tables": ["output/tables/caveated.tex"],
                    "figures": [],
                    "diagnostics": ["output/diagnostics/causal_credibility.json"],
                    "model_files": [],
                },
            }
        )
        + "\n"
    )

    context = build_context(tmp_path, "draft")

    assert "output/tables/caveated.tex" in context
    assert "scripts/R/analysis.R" in context
    assert "scripts/ingest/source_ingest.R" in context
    assert "data/processed/source.parquet" in context
    assert "causal_credibility.json" in context


def test_prompt_builder_enforces_updated_hard_limits_and_records_omissions(tmp_path: Path):
    policy = policy_for_stage("analysis_backtrack")
    assert policy.soft_target_chars == 25_000
    assert policy.warning_limit_chars == 40_000
    assert policy.hard_limit_chars == 50_000

    builder = PromptBuilder(stage="analysis_backtrack", workspace=tmp_path)
    builder.add_instruction("required", "/data-analysis source", required=True)
    builder.add_context_section("large", "x" * (policy.hard_limit_chars + 1000), priority=90)

    prompt = builder.render()
    ledger = json.loads((tmp_path / "quality_reports" / "sidecars" / "context_ledger_analysis_backtrack.json").read_text())

    assert prompt.startswith("/data-analysis source")
    assert "x" * 100 not in prompt
    assert ledger["hard_limit_chars"] == 50_000
    assert ledger["omitted_sections"][0]["name"] == "large"


def test_prompt_builder_deduplicates_same_hash_sections(tmp_path: Path):
    builder = PromptBuilder(stage="draft", workspace=tmp_path)
    builder.add_instruction("required", "/write-paper from spec", required=True)
    builder.add_context_section("first", "same content", priority=10)
    builder.add_context_section("second", "same   content", priority=20)

    prompt = builder.render()
    ledger = json.loads((tmp_path / "quality_reports" / "sidecars" / "context_ledger_draft.json").read_text())

    assert prompt.count("same content") == 1
    assert ledger["deduplicated_sections"][0]["name"] == "second"


def test_registered_context_ledger_is_written_to_trace_dir(tmp_path: Path):
    builder = PromptBuilder(stage="draft", workspace=tmp_path)
    builder.add_instruction("required", "/write-paper from spec", required=True)
    prompt = builder.render()
    trace = tmp_path / "traces" / "run" / "0001_draft"
    trace.mkdir(parents=True)

    path = write_registered_context_ledger(prompt, trace)

    assert path == trace / "context_ledger.json"
    assert json.loads(path.read_text())["stage"] == "draft"
