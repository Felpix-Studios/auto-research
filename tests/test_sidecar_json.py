import json
from pathlib import Path

from auto_research.budget import get as get_budget
from auto_research.events import EventEmitter
from auto_research.stages import analysis, data_acquirer, qa_loop
from auto_research.state import RunState


class StubRunner:
    def __init__(self, payload: dict | None = None) -> None:
        self.calls = 0
        self.payload = payload or {}

    def run_json(self, *args, **kwargs) -> dict:
        self.calls += 1
        return self.payload


def _emitter(tmp_path: Path) -> EventEmitter:
    return EventEmitter(tmp_path / "events.jsonl")


def test_data_finder_uses_valid_selection_sidecar(tmp_path: Path):
    quality = tmp_path / "quality_reports"
    quality.mkdir()
    report = quality / "data_exploration_test.md"
    report.write_text("# Data\n")
    (quality / "data_selection_test.json").write_text(
        json.dumps(
            {
                "data_available": True,
                "automatable": True,
                "best_dataset": "Sidecar Dataset",
                "access_type": "public_download",
                "source_url_or_path": "https://example.com/data.csv",
                "analysis_goal": "Analyze sidecar data.",
                "reasoning": "Sidecar is valid.",
            }
        )
    )
    state = RunState(workspace_path=str(tmp_path), budget_mode="fast-and-dirty")
    runner = StubRunner()

    selection = data_acquirer._select_data(
        state,
        runner,
        get_budget("fast-and-dirty"),
        _emitter(tmp_path),
        tmp_path,
        report,
        extra_context=None,
    )

    assert runner.calls == 0
    assert selection["best_dataset"] == "Sidecar Dataset"
    assert selection["analysis_language"] == "r"


def test_data_finder_falls_back_to_extractor_when_sidecar_invalid(tmp_path: Path):
    quality = tmp_path / "quality_reports"
    quality.mkdir()
    report = quality / "data_exploration_test.md"
    report.write_text("# Data\n")
    (quality / "data_selection_test.json").write_text('{"invalid": true}')
    runner = StubRunner(
        {
            "data_available": True,
            "automatable": True,
            "best_dataset": "Extractor Dataset",
            "access_type": "public_download",
            "source_url_or_path": "https://example.com/data.csv",
            "analysis_goal": "Analyze extractor data.",
            "reasoning": "Extractor fallback.",
        }
    )
    state = RunState(workspace_path=str(tmp_path), budget_mode="fast-and-dirty")

    selection = data_acquirer._select_data(
        state,
        runner,
        get_budget("fast-and-dirty"),
        _emitter(tmp_path),
        tmp_path,
        report,
        extra_context=None,
    )

    assert runner.calls == 1
    assert selection["best_dataset"] == "Extractor Dataset"
    assert selection["analysis_language"] == "r"


def test_review_r_uses_summary_sidecar(tmp_path: Path):
    quality = tmp_path / "quality_reports"
    quality.mkdir()
    report = quality / "test_r_review.md"
    report.write_text("# R Review\n")
    (quality / "r_review_summary_round_1.json").write_text(
        json.dumps(
            {
                "critical_count": 0,
                "high_count": 0,
                "medium_count": 1,
                "low_count": 2,
                "requires_rerun": False,
                "issues": [],
                "reasoning": "Sidecar summary.",
            }
        )
    )
    runner = StubRunner()

    summary = analysis._summarize_r_review(
        runner,
        _emitter(tmp_path),
        tmp_path,
        report,
        get_budget("fast-and-dirty"),
    )

    assert runner.calls == 0
    assert summary["medium_count"] == 1


def test_qa_loop_uses_review_triage_sidecar(tmp_path: Path):
    quality = tmp_path / "quality_reports"
    quality.mkdir()
    qg = quality / "quality_gate.md"
    review = quality / "paper_review.md"
    qg.write_text("# Quality\n")
    review.write_text("# Review\n")
    (quality / "review_triage_round_1.json").write_text(
        json.dumps(
            {
                "quality_score": 92,
                "fatal_flaws_count": 0,
                "requires_new_data": False,
                "requires_new_analysis": False,
                "revision_needed": True,
                "caveats": [],
                "reasoning": "Sidecar triage.",
            }
        )
    )
    runner = StubRunner()

    triage = qa_loop._triage_review(
        runner,
        _emitter(tmp_path),
        tmp_path,
        qg,
        review,
        round_idx=1,
        parsed_score=None,
        parsed_fatal=None,
    )

    assert runner.calls == 0
    assert triage["quality_score"] == 92
