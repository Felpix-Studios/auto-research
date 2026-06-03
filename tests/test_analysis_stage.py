import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from auto_research.budget import OPUS_48, SONNET_46
from auto_research.budget import get as get_budget
from auto_research.claude_runner import ClaudeRunner
from auto_research.events import EventEmitter
from auto_research.stages import analysis
from auto_research.state import RunState
from auto_research.workspace import create_workspace

FAKE_CLAUDE = (Path(__file__).parent / "fixtures" / "fake_claude.py").resolve()


@pytest.fixture
def fake_claude_bin(tmp_path: Path) -> Path:
    shim = tmp_path / "fake-claude"
    shim.write_text(f"#!/bin/bash\nexec python3 {FAKE_CLAUDE} \"$@\"\n")
    shim.chmod(0o755)
    return shim


@pytest.fixture
def fake_rscript_bin(tmp_path: Path) -> Path:
    shim = tmp_path / "fake-rscript"
    shim.write_text(
        """#!/bin/sh
if [ "${FAKE_RSCRIPT_FAIL:-}" = "1" ]; then
  echo "fake rscript failure" >&2
  exit 7
fi
echo "fake rscript running $1"
echo "fake rscript stderr" >&2
if [ "${FAKE_RSCRIPT_LOG_ONLY:-}" = "1" ]; then
  exit 0
fi
mkdir -p output/tables output/figures output/diagnostics output/analysis
printf 'table\\n' > output/tables/table_host.tex
printf 'figure\\n' > output/figures/figure_host.png
printf 'diagnostics ok\\n' > output/diagnostics/diagnostics_host.txt
printf 'model\\n' > output/analysis/model_host.rds
printf '{"inputs":[{"path":"data/raw/public.csv"}]}\\n' > output/analysis/data_provenance.json
"""
    )
    shim.chmod(0o755)
    return shim


def _state_for_workspace(ws: Path) -> RunState:
    (ws / "data" / "raw").mkdir(parents=True, exist_ok=True)
    (ws / "data" / "raw" / "public.csv").write_text("x,y\n1,2\n")
    (ws / "quality_reports" / "data_selection_test.json").write_text(
        '{"analysis_goal": "Test analysis"}\n'
    )
    (ws / "quality_reports" / "data_exploration_test.md").write_text("# Data Exploration\n")
    sidecars = ws / "quality_reports" / "sidecars"
    sidecars.mkdir(parents=True, exist_ok=True)
    (sidecars / "data_access_manifest.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "sidecar_type": "data_access_manifest",
                "stage": "data_resolver",
                "status": "ok",
                "payload": {
                    "real_data_verified": True,
                    "verified_sources": [
                        {
                            "role": "primary",
                            "name": "Public Test Dataset",
                            "source_kind": "local_file",
                            "access_type": "local_file",
                            "source": "data/raw/public.csv",
                            "resolved_source": "data/raw/public.csv",
                            "local_path": "data/raw/public.csv",
                            "sha256": "test",
                            "size_bytes": 8,
                        }
                    ],
                },
            }
        )
        + "\n"
    )
    return RunState(
        workspace_path=str(ws),
        budget_mode="fast-and-dirty",
        research_track="empirical",
        used_theoretical_fallback=False,
        data_selection_path="quality_reports/data_selection_test.json",
        data_finder_report_path="quality_reports/data_exploration_test.md",
        data_source="https://example.com/public.csv",
        real_data_verified=True,
    )


def _emitter(ws: Path) -> EventEmitter:
    return EventEmitter(ws / "events.jsonl", stream=io.StringIO())


def _events(ws: Path) -> list[dict]:
    return [json.loads(line) for line in (ws / "events.jsonl").read_text().splitlines()]


def test_data_analysis_verification_fails_without_artifacts(
    tmp_path: Path, fake_claude_bin: Path, monkeypatch
):
    monkeypatch.setenv("FAKE_CLAUDE_MISSING_ANALYSIS_OUTPUTS", "1")
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    state = _state_for_workspace(ws)
    runner = ClaudeRunner(claude_bin=str(fake_claude_bin), min_interval_s=0)

    result = analysis.run(state, runner, get_budget("fast-and-dirty"), _emitter(ws))

    assert result.analysis_rounds_run == 0
    unresolved = next(e for e in _events(ws) if e["type"] == "analysis_unresolved")
    assert "no R scripts" in unresolved["last_error"]


def test_empirical_non_automatable_data_skips_analysis_with_manifest(tmp_path: Path):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    state = RunState(
        workspace_path=str(ws),
        budget_mode="fast-and-dirty",
        research_track="empirical",
        used_theoretical_fallback=False,
        data_automatable=False,
    )

    class Runner:
        def run(self, *args, **kwargs):
            raise AssertionError("analysis plugin should not run")

    result = analysis.run(state, Runner(), get_budget("fast-and-dirty"), _emitter(ws))

    assert result.analysis_rounds_run == 0
    manifest = ws / "quality_reports" / "sidecars" / "analysis_manifest.json"
    assert manifest.exists()
    data = json.loads(manifest.read_text())
    assert data["status"] == "blocked"
    assert data["payload"]["execution_status"] == "blocked"
    events = _events(ws)
    assert any(e["type"] == "info" and "not automatable" in e.get("message", "") for e in events)


def test_data_analysis_uses_stage_aware_analysis_and_review_routes(
    tmp_path: Path, fake_claude_bin: Path
):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    state = _state_for_workspace(ws)
    runner = ClaudeRunner(
        claude_bin=str(fake_claude_bin),
        min_interval_s=0,
        plugin_model=SONNET_46,
        analysis_model=OPUS_48,
    )

    result = analysis.run(state, runner, get_budget("caffeinated-post-doc"), _emitter(ws))

    assert result.analysis_rounds_run == 1
    events = _events(ws)
    starts = {
        e["stage"]: e
        for e in events
        if e["type"] == "claude_call_started"
    }
    assert starts["analysis_r1"]["model"] == OPUS_48
    assert starts["analysis_r1"]["reasoning_effort"] == "max"
    assert starts["analysis_r1"]["route_key"] == "analysis"
    assert starts["review_r_r1"]["model"] == OPUS_48
    assert starts["review_r_r1"]["reasoning_effort"] == "high"
    assert starts["review_r_r1"]["route_key"] == "review_r"


def test_python_data_analysis_uses_python_review_route(
    tmp_path: Path, fake_claude_bin: Path
):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    state = _state_for_workspace(ws)
    state.analysis_language = "python"
    runner = ClaudeRunner(
        claude_bin=str(fake_claude_bin),
        min_interval_s=0,
        plugin_model=SONNET_46,
        analysis_model=OPUS_48,
    )

    result = analysis.run(state, runner, get_budget("caffeinated-post-doc"), _emitter(ws))

    assert result.analysis_rounds_run == 1
    assert result.analysis_language == "python"
    assert result.analysis_review_report_paths == ["quality_reports/test_1_python_review.md"]
    assert result.r_review_report_paths == []
    events = _events(ws)
    starts = {
        e["stage"]: e
        for e in events
        if e["type"] == "claude_call_started"
    }
    assert starts["analysis_py1"]["route_key"] == "analysis"
    assert starts["review_py_r1"]["model"] == OPUS_48
    assert starts["review_py_r1"]["reasoning_effort"] == "high"
    assert starts["review_py_r1"]["route_key"] == "review_py"
    assert "review_r_r1" not in starts

    manifest = json.loads((ws / "quality_reports" / "sidecars" / "analysis_manifest.json").read_text())
    assert manifest["status"] == "ok"
    assert manifest["payload"]["analysis_language"] == "python"
    assert manifest["payload"]["run_script"] == "scripts/python/run_all.py"
    assert manifest["payload"]["analysis_review_reports"] == ["quality_reports/test_1_python_review.md"]
    assert manifest["payload"]["r_review_reports"] == []
    assert (ws / "quality_reports" / "sidecars" / "analysis_review_manifest_round_1.json").exists()
    assert not (ws / "quality_reports" / "sidecars" / "r_review_manifest_round_1.json").exists()


def test_host_rscript_runs_when_analysis_writes_scripts_only(
    tmp_path: Path, fake_claude_bin: Path, fake_rscript_bin: Path, monkeypatch
):
    monkeypatch.setenv("FAKE_CLAUDE_ANALYSIS_SCRIPTS_ONLY", "1")
    monkeypatch.setenv("AUTO_RESEARCH_RSCRIPT", str(fake_rscript_bin))
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    state = _state_for_workspace(ws)
    runner = ClaudeRunner(claude_bin=str(fake_claude_bin), min_interval_s=0)

    result = analysis.run(state, runner, get_budget("fast-and-dirty"), _emitter(ws))

    assert result.analysis_rounds_run == 1
    assert (ws / "output" / "tables" / "table_host.tex").exists()
    assert (ws / "output" / "figures" / "figure_host.png").exists()
    assert (ws / "output" / "diagnostics" / "diagnostics_host.txt").exists()
    assert (ws / "output" / "analysis" / "model_host.rds").exists()
    assert (ws / "output" / "diagnostics" / "analysis_exec.log").exists()

    events = _events(ws)
    assert any(e["type"] == "analysis_exec_start" for e in events)
    assert not any(e["type"] == "analysis_exec_stdout" for e in events)
    assert not any(e["type"] == "analysis_exec_stderr" for e in events)
    done = next(e for e in events if e["type"] == "analysis_exec_done")
    assert done["exit_code"] == 0


def test_host_python_runs_when_analysis_writes_scripts_only(
    tmp_path: Path, fake_claude_bin: Path, monkeypatch
):
    monkeypatch.setenv("FAKE_CLAUDE_ANALYSIS_SCRIPTS_ONLY", "1")
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    state = _state_for_workspace(ws)
    state.analysis_language = "python"
    runner = ClaudeRunner(claude_bin=str(fake_claude_bin), min_interval_s=0)

    result = analysis.run(state, runner, get_budget("fast-and-dirty"), _emitter(ws))

    assert result.analysis_rounds_run == 1
    assert (ws / "output" / "tables" / "table_from_run_all.tex").exists()
    assert (ws / "output" / "figures" / "figure_from_run_all.png").exists()
    assert (ws / "output" / "diagnostics" / "diagnostics_from_run_all.txt").exists()
    assert (ws / "output" / "analysis" / "model_from_run_all.pkl").exists()
    assert (ws / "output" / "diagnostics" / "analysis_exec.log").exists()

    events = _events(ws)
    start = next(e for e in events if e["type"] == "analysis_exec_start")
    done = next(e for e in events if e["type"] == "analysis_exec_done")
    assert start["analysis_language"] == "python"
    assert start["script_path"] == "scripts/python/run_all.py"
    assert done["analysis_language"] == "python"
    assert done["exit_code"] == 0


def test_analysis_promotes_ingest_and_processed_data_with_manifest(tmp_path: Path):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    state = _state_for_workspace(ws)

    class Runner:
        provider = "test"
        provider_label = "Test"

        def run(self, prompt, workspace, **kwargs):
            stage = kwargs.get("stage") or ""
            if stage.startswith("analysis"):
                (workspace / "scripts" / "ingest").mkdir(parents=True, exist_ok=True)
                (workspace / "scripts" / "ingest" / "source_ingest.R").write_text("# ingest\n")
                (workspace / "data" / "processed").mkdir(parents=True, exist_ok=True)
                (workspace / "data" / "processed" / "clean.csv").write_text("x,y\n1,2\n")
                (workspace / "scripts" / "R").mkdir(parents=True, exist_ok=True)
                (workspace / "scripts" / "R" / "analysis.R").write_text("# analysis\n")
                (workspace / "scripts" / "R" / "99_run_all.R").write_text("# run\n")
                (workspace / "output" / "tables").mkdir(parents=True, exist_ok=True)
                (workspace / "output" / "tables" / "table.tex").write_text("table\n")
                (workspace / "output" / "analysis").mkdir(parents=True, exist_ok=True)
                (workspace / "output" / "analysis" / "data_provenance.json").write_text(
                    json.dumps(
                        {
                            "inputs": [
                                {"path": "data/raw/public.csv"},
                                {"path": "data/processed/clean.csv"},
                            ]
                        }
                    )
                    + "\n"
                )
                return SimpleNamespace(exit_code=0, transient_class=None, trace_path=None)
            if stage.startswith("review_r"):
                (workspace / "quality_reports").mkdir(parents=True, exist_ok=True)
                (workspace / "quality_reports" / "test_r_review.md").write_text("# R Review\n")
                (workspace / "quality_reports" / "r_review_summary_round_1.json").write_text(
                    json.dumps(
                        {
                            "critical_count": 0,
                            "high_count": 0,
                            "medium_count": 0,
                            "low_count": 0,
                            "requires_rerun": False,
                            "issues": [],
                            "reasoning": "ok",
                        }
                    )
                    + "\n"
                )
                return SimpleNamespace(exit_code=0, transient_class=None, slash_commands=None)
            raise AssertionError(stage)

    result = analysis.run(state, Runner(), get_budget("fast-and-dirty"), _emitter(ws))

    assert result.analysis_rounds_run == 1
    assert (ws / "scripts" / "ingest" / "source_ingest.R").exists()
    assert (ws / "data" / "processed" / "clean.csv").exists()
    manifest = json.loads((ws / "quality_reports" / "sidecars" / "analysis_manifest.json").read_text())
    assert manifest["payload"]["ingest_scripts"] == ["scripts/ingest/source_ingest.R"]
    assert manifest["payload"]["processed_data"] == ["data/processed/clean.csv"]
    artifact_paths = {artifact["path"] for artifact in manifest["artifacts"]}
    assert "scripts/ingest/source_ingest.R" in artifact_paths
    assert "data/processed/clean.csv" in artifact_paths


def test_run_status_stub_does_not_satisfy_artifact_gate(
    tmp_path: Path, fake_claude_bin: Path, fake_rscript_bin: Path, monkeypatch
):
    monkeypatch.setenv("FAKE_CLAUDE_ANALYSIS_RUN_STATUS_ONLY", "1")
    monkeypatch.setenv("AUTO_RESEARCH_RSCRIPT", str(fake_rscript_bin))
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    state = _state_for_workspace(ws)
    runner = ClaudeRunner(claude_bin=str(fake_claude_bin), min_interval_s=0)

    result = analysis.run(state, runner, get_budget("fast-and-dirty"), _emitter(ws))

    assert result.analysis_rounds_run == 1
    assert (ws / "output" / "diagnostics" / "run_status.txt").exists()
    assert (ws / "output" / "tables" / "table_host.tex").exists()
    events = _events(ws)
    assert any(e["type"] == "analysis_exec_start" for e in events)


def test_unresolved_r_review_issues_proceed_with_caveats(
    tmp_path: Path, fake_claude_bin: Path, monkeypatch
):
    monkeypatch.setenv("FAKE_CLAUDE_R_REVIEW", "critical")
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    state = _state_for_workspace(ws)
    runner = ClaudeRunner(claude_bin=str(fake_claude_bin), min_interval_s=0)

    result = analysis.run(state, runner, get_budget("fast-and-dirty"), _emitter(ws))

    assert result.analysis_rounds_run == 2
    assert len(result.analysis_review_report_paths) == 2
    assert (result.analysis_review_critical_count or 0) > 0
    assert len(result.r_review_report_paths) == 2
    assert (result.r_review_critical_count or 0) > 0
    manifest = json.loads((ws / "quality_reports" / "sidecars" / "analysis_manifest.json").read_text())
    assert manifest["status"] == "degraded"
    assert manifest["payload"]["analysis_review_reports"]
    assert manifest["artifacts"], "degraded real-data analysis should retain caveated artifacts"
    assert manifest["payload"]["allows_draft"] is True
    assert manifest["payload"]["draft_disposition"] == "degraded_empirical"
    assert manifest["payload"]["tables"]
    events = _events(ws)
    assert any(e["type"] == "analysis_review_unresolved" for e in events)


def test_host_rscript_missing_reports_clear_error(
    tmp_path: Path, fake_claude_bin: Path, monkeypatch
):
    monkeypatch.setenv("FAKE_CLAUDE_ANALYSIS_SCRIPTS_ONLY", "1")
    monkeypatch.setenv("AUTO_RESEARCH_RSCRIPT", str(tmp_path / "missing-rscript"))
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    state = _state_for_workspace(ws)
    runner = ClaudeRunner(claude_bin=str(fake_claude_bin), min_interval_s=0)

    result = analysis.run(state, runner, get_budget("fast-and-dirty"), _emitter(ws))

    assert result.analysis_rounds_run == 0
    unresolved = next(e for e in _events(ws) if e["type"] == "analysis_unresolved")
    assert "Rscript not found" in unresolved["last_error"]


def test_host_rscript_nonzero_exit_writes_log(
    tmp_path: Path, fake_claude_bin: Path, fake_rscript_bin: Path, monkeypatch
):
    monkeypatch.setenv("FAKE_CLAUDE_ANALYSIS_SCRIPTS_ONLY", "1")
    monkeypatch.setenv("AUTO_RESEARCH_RSCRIPT", str(fake_rscript_bin))
    monkeypatch.setenv("FAKE_RSCRIPT_FAIL", "1")
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    state = _state_for_workspace(ws)
    runner = ClaudeRunner(claude_bin=str(fake_claude_bin), min_interval_s=0)

    result = analysis.run(state, runner, get_budget("fast-and-dirty"), _emitter(ws))

    assert result.analysis_rounds_run == 0

    log = ws / "output" / "diagnostics" / "analysis_exec.log"
    assert log.exists()
    assert "fake rscript failure" in log.read_text()
    unresolved = next(e for e in _events(ws) if e["type"] == "analysis_unresolved")
    assert "analysis execution exited 7" in unresolved["last_error"]


def test_host_rscript_log_alone_does_not_satisfy_artifact_gate(
    tmp_path: Path, fake_claude_bin: Path, fake_rscript_bin: Path, monkeypatch
):
    monkeypatch.setenv("FAKE_CLAUDE_ANALYSIS_SCRIPTS_ONLY", "1")
    monkeypatch.setenv("AUTO_RESEARCH_RSCRIPT", str(fake_rscript_bin))
    monkeypatch.setenv("FAKE_RSCRIPT_LOG_ONLY", "1")
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    state = _state_for_workspace(ws)
    runner = ClaudeRunner(claude_bin=str(fake_claude_bin), min_interval_s=0)

    result = analysis.run(state, runner, get_budget("fast-and-dirty"), _emitter(ws))

    assert result.analysis_rounds_run == 0
    assert (ws / "output" / "diagnostics" / "analysis_exec.log").exists()
    unresolved = next(e for e in _events(ws) if e["type"] == "analysis_unresolved")
    assert "data-analysis produced no files under output" in unresolved["last_error"]


def test_synthetic_analysis_is_blocked_and_not_promoted(
    tmp_path: Path, fake_claude_bin: Path, monkeypatch
):
    monkeypatch.setenv("FAKE_CLAUDE_ANALYSIS_SYNTHETIC", "1")
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    state = _state_for_workspace(ws)
    runner = ClaudeRunner(claude_bin=str(fake_claude_bin), min_interval_s=0)

    result = analysis.run(state, runner, get_budget("fast-and-dirty"), _emitter(ws))

    assert result.analysis_rounds_run == 0
    assert not list((ws / "scripts" / "R").glob("analysis_*.R"))
    manifest = json.loads((ws / "quality_reports" / "sidecars" / "analysis_manifest.json").read_text())
    assert manifest["status"] == "blocked"
    assert manifest["artifacts"] == []
    assert manifest["payload"]["rejected_artifacts"]
    events = _events(ws)
    assert any(e["type"] == "synthetic_data_blocked" for e in events)


def test_synthetic_python_analysis_is_blocked_and_not_promoted(
    tmp_path: Path, fake_claude_bin: Path, monkeypatch
):
    monkeypatch.setenv("FAKE_CLAUDE_ANALYSIS_SYNTHETIC", "1")
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    state = _state_for_workspace(ws)
    state.analysis_language = "python"
    runner = ClaudeRunner(claude_bin=str(fake_claude_bin), min_interval_s=0)

    result = analysis.run(state, runner, get_budget("fast-and-dirty"), _emitter(ws))

    assert result.analysis_rounds_run == 0
    assert not list((ws / "scripts" / "python").glob("analysis_*.py"))
    manifest = json.loads((ws / "quality_reports" / "sidecars" / "analysis_manifest.json").read_text())
    assert manifest["status"] == "blocked"
    assert manifest["payload"]["analysis_language"] == "python"
    assert manifest["artifacts"] == []
    assert manifest["payload"]["rejected_artifacts"]
    events = _events(ws)
    assert any(e["type"] == "synthetic_data_blocked" for e in events)


def test_python_analysis_missing_run_all_is_rejected(tmp_path: Path):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    state = _state_for_workspace(ws)
    state.analysis_language = "python"

    class Runner:
        provider = "test"
        provider_label = "Test"

        def run(self, prompt, workspace, **kwargs):
            stage = kwargs.get("stage") or ""
            if stage.startswith("analysis"):
                (workspace / "scripts" / "python").mkdir(parents=True, exist_ok=True)
                (workspace / "scripts" / "python" / "analysis.py").write_text("# analysis\n")
                return SimpleNamespace(exit_code=0, transient_class=None, trace_path=None)
            raise AssertionError(stage)

    result = analysis.run(state, Runner(), get_budget("fast-and-dirty"), _emitter(ws))

    assert result.analysis_rounds_run == 0
    unresolved = next(e for e in _events(ws) if e["type"] == "analysis_unresolved")
    assert unresolved["failure_class"] == "missing_run_script"
    assert "scripts/python/99_run_all.py" in unresolved["last_error"]


def test_root_level_provenance_is_rejected_and_trace_is_promoted(tmp_path: Path):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    state = _state_for_workspace(ws)

    class Runner:
        provider = "test"
        provider_label = "Test"

        def run(self, prompt, workspace, **kwargs):
            trace = workspace / "traces" / "run-1" / "0001_analysis_r1"
            trace.mkdir(parents=True, exist_ok=True)
            (trace / "prompt.md").write_text(prompt)
            (workspace / "scripts" / "R").mkdir(parents=True, exist_ok=True)
            (workspace / "scripts" / "R" / "run_all.R").write_text("# run\n")
            (workspace / "data_provenance.json").write_text('{"inputs":[{"path":"data/raw/public.csv"}]}\n')
            return SimpleNamespace(exit_code=0, transient_class=None, trace_path="traces/run-1/0001_analysis_r1")

    result = analysis.run(state, Runner(), get_budget("fast-and-dirty"), _emitter(ws))

    assert result.analysis_rounds_run == 0
    unresolved = next(e for e in _events(ws) if e["type"] == "analysis_unresolved")
    assert "workspace root" in unresolved["last_error"]
    assert unresolved["failure_class"] == "misplaced_provenance"
    assert (ws / "traces" / "run-1" / "0001_analysis_r1" / "prompt.md").exists()
    assert (
        ws
        / "output"
        / "diagnostics"
        / "analysis_failures"
        / "round_1"
        / "data_provenance.json"
    ).exists()


def test_select_run_script_prefers_99_run_all(tmp_path: Path):
    ws = tmp_path / "ws"
    scripts = ws / "scripts" / "R"
    scripts.mkdir(parents=True)
    (scripts / "run_all.R").write_text("# fallback\n")
    (scripts / "99_run_all.R").write_text("# preferred\n")

    assert analysis._select_run_script(ws) == scripts / "99_run_all.R"


def test_select_python_run_script_prefers_99_run_all(tmp_path: Path):
    ws = tmp_path / "ws"
    scripts = ws / "scripts" / "python"
    scripts.mkdir(parents=True)
    (scripts / "analysis.py").write_text("# analysis\n")
    (scripts / "run_all.py").write_text("# fallback\n")
    (scripts / "99_run_all.py").write_text("# preferred\n")

    assert analysis._select_run_script(ws, "python") == scripts / "99_run_all.py"


def test_processed_provenance_passes_with_verified_raw_source(tmp_path: Path):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    _state_for_workspace(ws)
    (ws / "data" / "processed").mkdir(parents=True, exist_ok=True)
    (ws / "data" / "processed" / "clean.csv").write_text("x,y\n1,2\n")
    (ws / "output" / "analysis").mkdir(parents=True, exist_ok=True)
    (ws / "output" / "analysis" / "data_provenance.json").write_text(
        json.dumps(
            {
                "inputs": [
                    {"path": "data/raw/public.csv"},
                    {"path": "data/processed/clean.csv"},
                ]
            }
        )
        + "\n"
    )

    analysis._validate_data_provenance(ws)


def test_processed_provenance_fails_without_verified_raw_source(tmp_path: Path):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    _state_for_workspace(ws)
    (ws / "data" / "processed").mkdir(parents=True, exist_ok=True)
    (ws / "data" / "processed" / "clean.csv").write_text("x,y\n1,2\n")
    (ws / "output" / "analysis").mkdir(parents=True, exist_ok=True)
    (ws / "output" / "analysis" / "data_provenance.json").write_text(
        json.dumps({"inputs": [{"path": "data/processed/clean.csv"}]}) + "\n"
    )

    with pytest.raises(RuntimeError, match="unverified input"):
        analysis._validate_data_provenance(ws)
