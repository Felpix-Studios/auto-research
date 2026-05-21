from pathlib import Path
import json

from auto_research.budget import get as get_budget
from auto_research.claude_runner import ClaudeResult
from auto_research.events import EventEmitter
from auto_research.stages import draft
from auto_research.state import RunState


class RecordingRunner:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def run(self, prompt: str, workspace: Path, **kwargs) -> ClaudeResult:
        self.calls.append({"prompt": prompt, **kwargs})
        target = workspace / "manuscripts" / "test-draft.tex"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("\\documentclass{article}\n\\begin{document}\nTest.\n\\end{document}\n")
        return ClaudeResult(exit_code=0)


def test_draft_uses_writing_profile(tmp_path: Path):
    sidecars = tmp_path / "quality_reports" / "sidecars"
    sidecars.mkdir(parents=True)
    (sidecars / "analysis_manifest.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "sidecar_type": "analysis_manifest",
                "stage": "analysis_loop",
                "status": "ok",
                "artifacts": [],
                "payload": {"provenance_path": "output/analysis/data_provenance.json"},
            }
        )
        + "\n"
    )
    state = RunState(
        workspace_path=str(tmp_path),
        budget_mode="caffeinated-post-doc",
        research_track="empirical",
        real_data_verified=True,
        analysis_rounds_run=1,
    )
    runner = RecordingRunner()

    result = draft.run(state, runner, get_budget("caffeinated-post-doc"), EventEmitter())

    assert result.manuscript_path == "manuscripts/test-draft.tex"
    assert runner.calls[0]["stage"] == "draft"
    assert runner.calls[0]["profile"] == "plugin_writing"


def test_draft_blocks_empirical_without_clean_analysis_manifest(tmp_path: Path):
    state = RunState(
        workspace_path=str(tmp_path),
        budget_mode="caffeinated-post-doc",
        research_track="empirical",
        real_data_verified=True,
        analysis_rounds_run=0,
    )

    try:
        draft.run(state, RecordingRunner(), get_budget("caffeinated-post-doc"), EventEmitter())
    except RuntimeError as e:
        assert "empirical draft blocked" in str(e)
    else:
        raise AssertionError("draft should block empirical runs without clean analysis")
