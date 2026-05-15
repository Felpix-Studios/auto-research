import io
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from auto_research.budget import get as get_budget
from auto_research.claude_runner import ClaudeResult, TransientStageError
from auto_research.events import EventEmitter
from auto_research.reporters import final_report
from auto_research.stages import qa_loop
from auto_research.state import RunState


def _emitter(ws: Path) -> EventEmitter:
    return EventEmitter(ws / "events.jsonl", stream=io.StringIO())


def _state(ws: Path) -> RunState:
    (ws / "quality_reports").mkdir(parents=True, exist_ok=True)
    return RunState(
        workspace_path=str(ws),
        budget_mode="fast-and-dirty",
        manuscript_path="manuscripts/test-draft.tex",
        research_track="empirical",
    )


def _review(ws: Path, text: str = "Reviewer requested real data and new analysis.") -> Path:
    path = ws / "quality_reports" / "paper_review_test.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# Paper Review\n\n" + text + "\n")
    return path


def _transient(stage: str = "data_finder", transient_class: str = "wall_clock") -> TransientStageError:
    result = ClaudeResult(exit_code=-1, transient_class=transient_class)
    return TransientStageError(stage, transient_class, result)


def test_transient_backtrack_failure_writes_caveat_and_does_not_raise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    ws = tmp_path / "ws"
    state = _state(ws)
    review = _review(ws, "Need real YRBSS data before the claims are credible.")

    def fail_data(*args, **kwargs):
        raise _transient("data_finder", "wall_clock")

    def unexpected_analysis(*args, **kwargs):
        raise AssertionError("analysis should not run after data backtrack timeout")

    monkeypatch.setattr(qa_loop.data_acquirer, "run", fail_data)
    monkeypatch.setattr(qa_loop.analysis, "run", unexpected_analysis)

    out = qa_loop._maybe_backtrack(
        state,
        runner=object(),
        budget=get_budget("fast-and-dirty"),
        emit=_emitter(ws),
        workspace=ws,
        review_path=review,
        requires_new_data=True,
        requires_new_analysis=True,
        round_idx=1,
    )

    assert out is state
    assert state.data_backtracks_run == 1
    artifact = ws / "quality_reports" / "backtrack_failed_round_1.md"
    assert artifact.exists()
    text = artifact.read_text()
    assert "Transient class: wall_clock." in text
    assert "Backtrack stage: data_finder." in text
    assert "Need real YRBSS data" in text


def test_review_loop_runs_revise_after_transient_backtrack_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    ws = tmp_path / "ws"
    state = _state(ws)
    (ws / "manuscripts").mkdir(parents=True, exist_ok=True)
    (ws / state.manuscript_path).write_text("\\documentclass{article}\n")
    review = _review(ws)
    qg = ws / "quality_reports" / "quality_gate_test.md"
    qg.write_text("# Quality Gate\n\nScore: 70\n")

    monkeypatch.setattr(qa_loop, "_run_quality_gate", lambda *args, **kwargs: (qg, 70))
    monkeypatch.setattr(qa_loop, "_run_review_paper", lambda *args, **kwargs: (review, 1))
    monkeypatch.setattr(
        qa_loop,
        "_triage_review",
        lambda *args, **kwargs: {
            "quality_score": 70,
            "fatal_flaws_count": 1,
            "requires_new_data": True,
            "requires_new_analysis": True,
            "revision_needed": True,
            "caveats": [],
            "reasoning": "Needs data.",
        },
    )
    monkeypatch.setattr(
        qa_loop.data_acquirer,
        "run",
        lambda *args, **kwargs: (_ for _ in ()).throw(_transient("data_finder")),
    )

    class Runner:
        def __init__(self) -> None:
            self.stages: list[str | None] = []

        def run(self, *args, **kwargs):
            self.stages.append(kwargs.get("stage"))
            return SimpleNamespace(exit_code=0)

    runner = Runner()
    budget = replace(get_budget("fast-and-dirty"), qa_rounds=1)

    result = qa_loop.run(state, runner, budget, _emitter(ws))

    assert result is state
    assert "revise_paper_r1" in runner.stages
    assert (ws / "quality_reports" / "backtrack_failed_round_1.md").exists()


def test_non_transient_backtrack_error_still_propagates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    ws = tmp_path / "ws"
    state = _state(ws)
    review = _review(ws)

    def fail_data(*args, **kwargs):
        raise RuntimeError("semantic data-finder failure")

    monkeypatch.setattr(qa_loop.data_acquirer, "run", fail_data)

    with pytest.raises(RuntimeError, match="semantic data-finder failure"):
        qa_loop._maybe_backtrack(
            state,
            runner=object(),
            budget=get_budget("fast-and-dirty"),
            emit=_emitter(ws),
            workspace=ws,
            review_path=review,
            requires_new_data=True,
            requires_new_analysis=False,
            round_idx=1,
        )


def test_backtrack_budget_exhausted_still_writes_deferred_artifact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    ws = tmp_path / "ws"
    state = _state(ws)
    state.data_backtracks_run = 1
    review = _review(ws, "Reviewer still wants more data.")

    def unexpected_data(*args, **kwargs):
        raise AssertionError("data backtrack should not run after budget exhaustion")

    monkeypatch.setattr(qa_loop.data_acquirer, "run", unexpected_data)

    out = qa_loop._maybe_backtrack(
        state,
        runner=object(),
        budget=get_budget("fast-and-dirty"),
        emit=_emitter(ws),
        workspace=ws,
        review_path=review,
        requires_new_data=True,
        requires_new_analysis=True,
        round_idx=2,
    )

    assert out is state
    artifact = ws / "quality_reports" / "backtrack_deferred_round_2.md"
    assert artifact.exists()
    text = artifact.read_text()
    assert "Allowed backtracks for this budget: 1." in text
    assert "Reviewer still wants more data." in text


def test_caveats_include_backtrack_failure_artifact(tmp_path: Path):
    ws = tmp_path / "ws"
    state = _state(ws)
    failed = ws / "quality_reports" / "backtrack_failed_round_1.md"
    failed.write_text(
        "# Failed Data/Analysis Backtrack\n\n"
        "Transient class: wall_clock.\n\n"
        "The review-triggered data backtrack timed out.\n"
    )

    final_report.run(state, runner=None, budget=get_budget("fast-and-dirty"), emit=_emitter(ws))

    report = (ws / "run-report.md").read_text()
    assert "- backtrack_reports: `quality_reports/backtrack_failed_round_1.md`" in report
    caveats = (ws / "CAVEATS.md").read_text()
    assert "## Backtrack Failure: `backtrack_failed_round_1.md`" in caveats
    assert "Transient class: wall_clock." in caveats
