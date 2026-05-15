"""Integration test: full orchestrator run against the fake-claude binary.

Skips the real `ingest` stage because pymupdf needs real PDFs. Instead, we pre-populate
the workspace as if ingest had already run.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import auto_research.orchestrator as orchestrator_module
from auto_research import runtime
from auto_research.budget import OPUS_47, SONNET_46
from auto_research.budget import get as get_budget
from auto_research.control import request_cancel, request_pause
from auto_research.orchestrator import run as orchestrator_run
from auto_research.reporters import final_report
from auto_research.state import RunState, ThreadStatus
from auto_research.workspace import create_workspace

FAKE_CLAUDE = (Path(__file__).parent / "fixtures" / "fake_claude.py").resolve()


@pytest.fixture
def fake_claude_bin(tmp_path: Path) -> Path:
    shim = tmp_path / "fake-claude"
    shim.write_text(f"#!/bin/bash\nexec python3 {FAKE_CLAUDE} \"$@\"\n")
    shim.chmod(0o755)
    return shim


def _prime_workspace_post_ingest(ws: Path) -> None:
    # Pretend ingest already ran by writing paper_summaries.md
    (ws / "quality_reports" / "paper_summaries.md").write_text(
        "# Paper Summaries\n\n"
        "## Fake Paper 1\n"
        "- **File:** `fake1.pdf`\n"
        "\n**Methods.** Fake methods.\n"
        "\n**Key findings.** Fake findings.\n"
        "\n**Identified gaps.** Fake gap.\n\n"
        "## Fake Paper 2\n"
        "- **File:** `fake2.pdf`\n"
        "\n**Methods.** Fake methods.\n"
        "\n**Key findings.** Fake findings.\n"
        "\n**Identified gaps.** Fake gap.\n"
    )


def test_orchestrator_budget_model_defaults_allow_explicit_overrides():
    budget = get_budget("caffeinated-post-doc")

    assert orchestrator_module._model_or_budget_default(None, budget.ingest_model) == SONNET_46
    assert orchestrator_module._model_or_budget_default("", budget.plugin_model) == OPUS_47
    assert orchestrator_module._model_or_budget_default("custom-model", budget.plugin_model) == "custom-model"


def test_full_orchestrator_skipping_ingest(tmp_path: Path, fake_claude_bin: Path):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    _prime_workspace_post_ingest(ws)

    # Initialize state with ingest already complete
    state = RunState(workspace_path=str(ws), budget_mode="fast-and-dirty", stages_completed=["ingest"])
    state.save(ws / "state.json")

    rc = orchestrator_run(ws, "fast-and-dirty", claude_bin=str(fake_claude_bin))
    assert rc == 0

    final_state = RunState.load(ws / "state.json")
    assert final_state.status == "done"
    assert "draft" in final_state.stages_completed
    assert "manuscript_review_loop" in final_state.stages_completed
    assert final_state.manuscript_path is not None
    assert final_state.research_track == "empirical"
    assert final_state.data_finder_report_path is not None
    assert final_state.analysis_rounds_run == 1

    # Artifacts
    assert (ws / "manuscripts").iterdir(), "no manuscripts produced"
    assert (ws / "run-report.md").exists()
    assert (ws / "CAVEATS.md").exists()

    # Events log
    events = (ws / "events.jsonl").read_text().splitlines()
    assert len(events) > 0
    types = {json.loads(e)["type"] for e in events}
    assert "engine_start" in types
    assert "engine_done" in types
    assert "stage_start" in types
    assert "claude_call_started" in types
    assert "claude_call_finished" in types
    assert "cost_forecast" in types
    assert "claude_tool_call" not in types
    assert "claude_tool_result" not in types
    assert "claude_text" not in types
    assert (ws / "control" / "cost_forecast.json").exists()
    stage_starts = [json.loads(e)["stage"] for e in events if json.loads(e)["type"] == "stage_start"]
    assert stage_starts[:5] == [
        "topic_seed",
        "spec_seed",
        "lit_review",
        "research_design",
        "data_finder",
    ]


def test_qa_loop_converges_on_pass(tmp_path: Path, fake_claude_bin: Path):
    """The fake responds with Score 95 and zero fatal flaws — review loop should converge in 1 round."""
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    _prime_workspace_post_ingest(ws)
    state = RunState(workspace_path=str(ws), budget_mode="caffeinated-post-doc", stages_completed=["ingest"])
    state.save(ws / "state.json")

    rc = orchestrator_run(ws, "caffeinated-post-doc", claude_bin=str(fake_claude_bin))
    assert rc == 0

    final = RunState.load(ws / "state.json")
    assert final.qa_rounds_run == 1
    assert final.quality_gate_score == 95
    assert final.fatal_flaws_count == 0


def test_question_only_project_still_runs_lit_review(tmp_path: Path, fake_claude_bin: Path):
    ws = tmp_path / "ws"
    create_workspace(
        ws,
        field="econ",
        author="A",
        project_name="P",
        research_idea="Do zoning reforms affect rent growth?",
    )
    state = RunState(
        workspace_path=str(ws),
        budget_mode="fast-and-dirty",
        research_idea="Do zoning reforms affect rent growth?",
    )
    state.save(ws / "state.json")

    rc = orchestrator_run(ws, "fast-and-dirty", claude_bin=str(fake_claude_bin))

    final = RunState.load(ws / "state.json")
    assert rc == 0
    assert "lit_review" in final.stages_completed
    assert final.lit_review_report_path is not None


def test_restricted_data_selection_triggers_fallback(tmp_path: Path, fake_claude_bin: Path, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_DATA_SELECTION", "restricted")
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    _prime_workspace_post_ingest(ws)
    state = RunState(workspace_path=str(ws), budget_mode="fast-and-dirty", stages_completed=["ingest"])
    state.save(ws / "state.json")

    rc = orchestrator_run(ws, "fast-and-dirty", claude_bin=str(fake_claude_bin))

    final = RunState.load(ws / "state.json")
    assert rc == 0
    assert final.used_theoretical_fallback is True
    assert final.data_available is True
    assert final.data_automatable is False
    assert not list((ws / "scripts" / "R").glob("*.R"))
    assert list((ws / "quality_reports").glob("data_fallback_*.md"))


def test_review_r_critical_high_triggers_bounded_analysis_fix_loop(
    tmp_path: Path, fake_claude_bin: Path, monkeypatch
):
    monkeypatch.setenv("FAKE_CLAUDE_R_REVIEW", "critical_once")
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    _prime_workspace_post_ingest(ws)
    state = RunState(workspace_path=str(ws), budget_mode="caffeinated-post-doc", stages_completed=["ingest"])
    state.save(ws / "state.json")

    rc = orchestrator_run(ws, "caffeinated-post-doc", claude_bin=str(fake_claude_bin))

    final = RunState.load(ws / "state.json")
    assert rc == 0
    assert final.analysis_rounds_run == 2
    assert len(final.r_review_report_paths) == 2
    assert final.r_review_critical_count == 0


def test_unresolved_r_review_issues_do_not_abort_paper_generation(
    tmp_path: Path, fake_claude_bin: Path, monkeypatch
):
    monkeypatch.setenv("FAKE_CLAUDE_R_REVIEW", "critical")
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    _prime_workspace_post_ingest(ws)
    state = RunState(workspace_path=str(ws), budget_mode="fast-and-dirty", stages_completed=["ingest"])
    state.save(ws / "state.json")

    rc = orchestrator_run(ws, "fast-and-dirty", claude_bin=str(fake_claude_bin))

    final = RunState.load(ws / "state.json")
    assert rc == 0
    assert final.status == ThreadStatus.DONE.value
    assert "draft" in final.stages_completed
    assert final.manuscript_path is not None
    assert (final.r_review_critical_count or 0) > 0
    events = [json.loads(line) for line in (ws / "events.jsonl").read_text().splitlines()]
    assert any(e["type"] == "analysis_review_unresolved" for e in events)


def test_proofread_runs_before_first_review_paper(tmp_path: Path, fake_claude_bin: Path):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    _prime_workspace_post_ingest(ws)
    state = RunState(workspace_path=str(ws), budget_mode="fast-and-dirty", stages_completed=["ingest"])
    state.save(ws / "state.json")

    rc = orchestrator_run(ws, "fast-and-dirty", claude_bin=str(fake_claude_bin))

    assert rc == 0
    events = [json.loads(line) for line in (ws / "events.jsonl").read_text().splitlines()]
    stages = [e["stage"] for e in events if e["type"] == "claude_call_started"]
    assert stages.index("proofread_initial") < stages.index("review_paper_r1")


def test_review_requiring_new_data_backtracks_when_budget_allows(
    tmp_path: Path, fake_claude_bin: Path, monkeypatch
):
    monkeypatch.setenv("FAKE_CLAUDE_REVIEW_NEEDS_DATA", "1")
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    _prime_workspace_post_ingest(ws)
    state = RunState(workspace_path=str(ws), budget_mode="caffeinated-post-doc", stages_completed=["ingest"])
    state.save(ws / "state.json")

    rc = orchestrator_run(ws, "caffeinated-post-doc", claude_bin=str(fake_claude_bin))

    final = RunState.load(ws / "state.json")
    assert rc == 0
    assert final.data_backtracks_run == 1
    events = [json.loads(line) for line in (ws / "events.jsonl").read_text().splitlines()]
    invocations = [e["stage"] for e in events if e["type"] == "claude_call_started"]
    assert "data_finder_backtrack" in invocations


def test_plugin_health_requires_data_workflow_commands(
    tmp_path: Path, fake_claude_bin: Path, monkeypatch
):
    monkeypatch.setenv("FAKE_CLAUDE_MISSING_COMMANDS", "social-science-research:data-finder")
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    _prime_workspace_post_ingest(ws)
    state = RunState(workspace_path=str(ws), budget_mode="fast-and-dirty", stages_completed=["ingest"])
    state.save(ws / "state.json")

    rc = orchestrator_run(ws, "fast-and-dirty", claude_bin=str(fake_claude_bin))

    final = RunState.load(ws / "state.json")
    assert rc == 1
    assert final.status == ThreadStatus.FAILED.value
    assert "data-finder" in (final.error or "")


def test_failed_state_restarts_by_default_and_filters_old_events(
    tmp_path: Path, fake_claude_bin: Path, monkeypatch
):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    old_run_id = "old-run"
    state = RunState(
        workspace_path=str(ws),
        budget_mode="fast-and-dirty",
        run_id=old_run_id,
        status=ThreadStatus.FAILED.value,
        stages_completed=["old_stage"],
        error="old failure",
    )
    state.save(ws / "state.json")
    (ws / "events.jsonl").write_text(
        '{"type":"claude_done","stage":"old_stage","cost_usd":999,'
        '"tokens_in":999,"tokens_out":999,"run_id":"old-run"}\n'
    )

    def dummy_stage(state, runner, budget, emit):
        emit.emit("info", stage="dummy", message="dummy complete")
        return state

    monkeypatch.setattr(
        orchestrator_module,
        "STAGES",
        [("dummy", dummy_stage), ("report", final_report.run)],
    )

    rc = orchestrator_module.run(ws, "fast-and-dirty", claude_bin=str(fake_claude_bin))
    assert rc == 0

    final = RunState.load(ws / "state.json")
    assert final.status == ThreadStatus.DONE.value
    assert final.run_id != old_run_id
    assert final.error is None
    assert final.stages_completed == ["dummy", "report"]
    report = (ws / "run-report.md").read_text()
    assert "$999" not in report


def test_pause_at_stage_boundary_then_resume(tmp_path: Path, monkeypatch):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    monkeypatch.setenv("AUTO_RESEARCH_SKIP_PLUGIN_HEALTH", "1")
    calls: list[str] = []

    def stage_one(state, runner, budget, emit):
        calls.append("one")
        request_pause(ws)
        return state

    def stage_two(state, runner, budget, emit):
        calls.append("two")
        return state

    monkeypatch.setattr(
        orchestrator_module,
        "STAGES",
        [("one", stage_one), ("two", stage_two)],
    )

    rc = orchestrator_module.run(ws, "fast-and-dirty", claude_bin="unused")

    paused = RunState.load(ws / "state.json")
    assert rc == 0
    assert paused.status == ThreadStatus.PAUSED.value
    assert paused.stages_completed == ["one"]
    assert paused.resume_markdown_path == "RESUME.md"
    assert (ws / "RESUME.md").exists()
    assert calls == ["one"]

    rc = orchestrator_module.run(ws, "fast-and-dirty", claude_bin="unused", resume=True)

    final = RunState.load(ws / "state.json")
    assert rc == 0
    assert final.status == ThreadStatus.DONE.value
    assert final.stages_completed == ["one", "two"]
    assert calls == ["one", "two"]


def test_cancel_mid_stage_marks_cancelled_without_completing_stage(tmp_path: Path, monkeypatch):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    monkeypatch.setenv("AUTO_RESEARCH_SKIP_PLUGIN_HEALTH", "1")

    def stage_one(state, runner, budget, emit):
        request_cancel(ws)
        return state

    def stage_two(state, runner, budget, emit):
        pytest.fail("cancelled run should not continue")

    monkeypatch.setattr(
        orchestrator_module,
        "STAGES",
        [("one", stage_one), ("two", stage_two)],
    )

    rc = orchestrator_module.run(ws, "fast-and-dirty", claude_bin="unused")

    final = RunState.load(ws / "state.json")
    assert rc == 0
    assert final.status == ThreadStatus.CANCELLED.value
    assert final.current_stage is None
    assert final.stages_completed == []
    assert not (ws / "control" / "runtime.json").exists()
    events = [json.loads(line) for line in (ws / "events.jsonl").read_text().splitlines()]
    assert events[-1]["type"] == "engine_done"
    assert events[-1]["status"] == ThreadStatus.CANCELLED.value


def test_stale_running_state_reconciles_to_interrupted(tmp_path: Path, monkeypatch):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    state = RunState(
        workspace_path=str(ws),
        budget_mode="fast-and-dirty",
        status=ThreadStatus.RUNNING.value,
        current_stage="one",
        stages_completed=["ingest"],
    )
    state.save(ws / "state.json")
    monkeypatch.setenv("AUTO_RESEARCH_SKIP_PLUGIN_HEALTH", "1")

    with pytest.raises(RuntimeError, match="interrupted"):
        orchestrator_module.run(ws, "fast-and-dirty", claude_bin="unused")

    saved = RunState.load(ws / "state.json")
    assert saved.status == ThreadStatus.INTERRUPTED.value
    assert saved.current_stage is None
    assert saved.stages_completed == ["ingest"]


def test_resume_after_interrupted_continues_at_next_incomplete_stage(tmp_path: Path, monkeypatch):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    monkeypatch.setenv("AUTO_RESEARCH_SKIP_PLUGIN_HEALTH", "1")
    state = RunState(
        workspace_path=str(ws),
        budget_mode="fast-and-dirty",
        status=ThreadStatus.INTERRUPTED.value,
        stages_completed=["one"],
    )
    state.save(ws / "state.json")
    calls: list[str] = []

    def stage_one(state, runner, budget, emit):
        calls.append("one")
        return state

    def stage_two(state, runner, budget, emit):
        calls.append("two")
        return state

    monkeypatch.setattr(
        orchestrator_module,
        "STAGES",
        [("one", stage_one), ("two", stage_two)],
    )

    rc = orchestrator_module.run(ws, "fast-and-dirty", claude_bin="unused", resume=True)

    final = RunState.load(ws / "state.json")
    assert rc == 0
    assert final.status == ThreadStatus.DONE.value
    assert final.stages_completed == ["one", "two"]
    assert calls == ["two"]


def test_error_event_includes_last_completed_stage_and_suggests_resume(tmp_path: Path, monkeypatch):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    monkeypatch.setenv("AUTO_RESEARCH_SKIP_PLUGIN_HEALTH", "1")

    def stage_one(state, runner, budget, emit):
        return state

    def stage_two(state, runner, budget, emit):
        raise RuntimeError("data_finder produced no new data_exploration_*.md report")

    monkeypatch.setattr(
        orchestrator_module,
        "STAGES",
        [("one", stage_one), ("two", stage_two), ("report", final_report.run)],
    )

    rc = orchestrator_module.run(ws, "fast-and-dirty", claude_bin="unused")
    assert rc == 1

    events = [json.loads(line) for line in (ws / "events.jsonl").read_text().splitlines()]
    error_events = [e for e in events if e["type"] == "error" and e.get("fatal")]
    assert error_events, "expected fatal error event"
    err = error_events[0]
    assert err["stage"] == "two"
    assert err["error_class"] == "semantic"
    assert err["last_completed_stage"] == "one"
    assert err["suggested_action"] == "resume"


def test_error_event_suggests_fix_permissions_on_websearch_denial(tmp_path: Path, monkeypatch):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    monkeypatch.setenv("AUTO_RESEARCH_SKIP_PLUGIN_HEALTH", "1")

    def stage_perm_fail(state, runner, budget, emit):
        raise RuntimeError(
            "subagent denied: Claude requested permissions to use WebSearch, but you haven't granted it"
        )

    monkeypatch.setattr(
        orchestrator_module,
        "STAGES",
        [("data_finder", stage_perm_fail), ("report", final_report.run)],
    )

    rc = orchestrator_module.run(ws, "fast-and-dirty", claude_bin="unused")
    assert rc == 1

    events = [json.loads(line) for line in (ws / "events.jsonl").read_text().splitlines()]
    err = next(e for e in events if e["type"] == "error" and e.get("fatal"))
    assert err["error_class"] == "auth"
    assert err["suggested_action"] == "fix_permissions"


def test_error_event_classifies_transient_stage_error(tmp_path: Path, monkeypatch):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    monkeypatch.setenv("AUTO_RESEARCH_SKIP_PLUGIN_HEALTH", "1")

    from auto_research.claude_runner import ClaudeResult, TransientStageError

    def stage_transient_fail(state, runner, budget, emit):
        fake_result = ClaudeResult(exit_code=1, transient_class="idle_timeout")
        raise TransientStageError("data_finder", "idle_timeout", fake_result)

    monkeypatch.setattr(
        orchestrator_module,
        "STAGES",
        [("data_finder", stage_transient_fail), ("report", final_report.run)],
    )

    rc = orchestrator_module.run(ws, "fast-and-dirty", claude_bin="unused")
    assert rc == 1

    events = [json.loads(line) for line in (ws / "events.jsonl").read_text().splitlines()]
    err = next(e for e in events if e["type"] == "error" and e.get("fatal"))
    assert err["error_class"] == "transient"
    assert err["transient_class"] == "idle_timeout"
    assert err["suggested_action"] == "resume"


def test_engine_done_includes_last_completed_stage(tmp_path: Path, monkeypatch):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    monkeypatch.setenv("AUTO_RESEARCH_SKIP_PLUGIN_HEALTH", "1")

    def stage_one(state, runner, budget, emit):
        return state

    monkeypatch.setattr(
        orchestrator_module,
        "STAGES",
        [("one", stage_one), ("report", final_report.run)],
    )

    rc = orchestrator_module.run(ws, "fast-and-dirty", claude_bin="unused")
    assert rc == 0

    events = [json.loads(line) for line in (ws / "events.jsonl").read_text().splitlines()]
    engine_done = next(e for e in events if e["type"] == "engine_done")
    assert engine_done["last_completed_stage"] == "report"


def test_live_running_state_rejects_duplicate_run(tmp_path: Path, monkeypatch):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    state = RunState(
        workspace_path=str(ws),
        budget_mode="fast-and-dirty",
        run_id="run-1",
        status=ThreadStatus.RUNNING.value,
    )
    state.save(ws / "state.json")
    runtime.init_runtime(ws, run_id="run-1", status=ThreadStatus.RUNNING.value)
    monkeypatch.setenv("AUTO_RESEARCH_SKIP_PLUGIN_HEALTH", "1")

    with pytest.raises(RuntimeError, match="live run"):
        orchestrator_module.run(ws, "fast-and-dirty", claude_bin="unused")
