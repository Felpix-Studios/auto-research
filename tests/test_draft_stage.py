import json
from pathlib import Path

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


def test_draft_continues_as_proposal_without_clean_analysis_manifest(tmp_path: Path):
    state = RunState(
        workspace_path=str(tmp_path),
        budget_mode="caffeinated-post-doc",
        research_track="empirical",
        real_data_verified=True,
        analysis_rounds_run=0,
    )
    runner = RecordingRunner()

    result = draft.run(state, runner, get_budget("caffeinated-post-doc"), EventEmitter())

    assert result.manuscript_path == "manuscripts/test-draft.tex"
    assert "empirical research paper idea/proposal" in runner.calls[0]["prompt"]
    manifest = json.loads((tmp_path / "quality_reports" / "sidecars" / "draft_manifest.json").read_text())
    assert manifest["payload"]["draft_disposition"] == "proposal_only"
    assert manifest["payload"]["empirical_claims_allowed"] is False
