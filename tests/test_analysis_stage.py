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


def test_data_analysis_verification_fails_without_artifacts(
    tmp_path: Path, fake_claude_bin: Path, monkeypatch
):
    monkeypatch.setenv("FAKE_CLAUDE_MISSING_ANALYSIS_OUTPUTS", "1")
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    (ws / "quality_reports" / "data_selection_test.json").write_text(
        '{"analysis_goal": "Test analysis"}\n'
    )
    (ws / "quality_reports" / "data_exploration_test.md").write_text("# Data Exploration\n")
    state = RunState(
        workspace_path=str(ws),
        budget_mode="fast-and-dirty",
        research_track="empirical",
        used_theoretical_fallback=False,
        data_selection_path="quality_reports/data_selection_test.json",
        data_finder_report_path="quality_reports/data_exploration_test.md",
        data_source="https://example.com/public.csv",
    )
    runner = ClaudeRunner(claude_bin=str(fake_claude_bin), min_interval_s=0)

    with pytest.raises(RuntimeError, match=r"no R scripts|no files under output"):
        analysis.run(state, runner, get_budget("fast-and-dirty"), EventEmitter())
