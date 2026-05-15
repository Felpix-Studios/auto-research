import io
import json
from pathlib import Path

import pytest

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
"""
    )
    shim.chmod(0o755)
    return shim


def _state_for_workspace(ws: Path) -> RunState:
    (ws / "quality_reports" / "data_selection_test.json").write_text(
        '{"analysis_goal": "Test analysis"}\n'
    )
    (ws / "quality_reports" / "data_exploration_test.md").write_text("# Data Exploration\n")
    return RunState(
        workspace_path=str(ws),
        budget_mode="fast-and-dirty",
        research_track="empirical",
        used_theoretical_fallback=False,
        data_selection_path="quality_reports/data_selection_test.json",
        data_finder_report_path="quality_reports/data_exploration_test.md",
        data_source="https://example.com/public.csv",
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
    assert len(result.r_review_report_paths) == 2
    assert (result.r_review_critical_count or 0) > 0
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


def test_select_run_script_prefers_99_run_all(tmp_path: Path):
    ws = tmp_path / "ws"
    scripts = ws / "scripts" / "R"
    scripts.mkdir(parents=True)
    (scripts / "run_all.R").write_text("# fallback\n")
    (scripts / "99_run_all.R").write_text("# preferred\n")

    assert analysis._select_run_script(ws) == scripts / "99_run_all.R"
