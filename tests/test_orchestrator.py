"""Integration test: full orchestrator run against the fake-claude binary.

Skips the real `ingest` stage because pymupdf needs real PDFs. Instead, we pre-populate
the workspace as if ingest had already run.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

import auto_research.orchestrator as orchestrator_module
from auto_research import runtime
from auto_research.budget import OPUS_48, SONNET_46
from auto_research.budget import get as get_budget
from auto_research.control import request_cancel, request_pause
from auto_research.credentials import IPUMS_CREDENTIAL, CredentialRequired
from auto_research.orchestrator import run as orchestrator_run
from auto_research.reporters import final_report
from auto_research.runners.base import ProviderMode
from auto_research.state import RunState, ThreadStatus
from auto_research.workspace import create_workspace

FAKE_CLAUDE = (Path(__file__).parent / "fixtures" / "fake_claude.py").resolve()


@pytest.fixture
def fake_claude_bin(tmp_path: Path) -> Path:
    shim = tmp_path / "fake-claude"
    shim.write_text(f"#!/bin/bash\nexec python3 {FAKE_CLAUDE} \"$@\"\n")
    shim.chmod(0o755)
    return shim


@pytest.fixture(autouse=True)
def isolate_cost_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTO_RESEARCH_COST_HISTORY_PATH", str(tmp_path / "cost-history.jsonl"))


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
    assert orchestrator_module._model_or_budget_default("", budget.plugin_model) == SONNET_46
    assert orchestrator_module._model_or_budget_default("", budget.analysis_model) == OPUS_48
    assert orchestrator_module._model_or_budget_default("", budget.writing_model) == OPUS_48
    assert orchestrator_module._model_or_budget_default("custom-model", budget.plugin_model) == "custom-model"


def test_provider_model_defaults_match_effort_shape():
    budget = get_budget("caffeinated-post-doc")

    claude_defaults = orchestrator_module._provider_model_defaults(ProviderMode.CLAUDE_CODE_CLI, budget)
    anthropic_defaults = orchestrator_module._provider_model_defaults(ProviderMode.ANTHROPIC_API, budget)
    openai_defaults = orchestrator_module._provider_model_defaults(ProviderMode.OPENAI_API, budget)
    codex_defaults = orchestrator_module._provider_model_defaults(ProviderMode.CODEX_CLI, budget)
    codex_override = orchestrator_module._provider_model_defaults(
        ProviderMode.CODEX_CLI,
        budget,
        codex_model="custom-codex-model",
    )

    expected_claude = {
        "ingest_model": SONNET_46,
        "reasoning_model": SONNET_46,
        "plugin_model": SONNET_46,
        "analysis_model": OPUS_48,
        "writing_model": OPUS_48,
    }
    assert claude_defaults == expected_claude
    assert anthropic_defaults == expected_claude
    assert set(openai_defaults.values()) == {"gpt-5.5"}
    assert set(codex_defaults.values()) == {"gpt-5.5"}
    assert set(codex_override.values()) == {"custom-codex-model"}


def test_provider_reasoning_efforts_are_role_aware_for_openai_family():
    assert orchestrator_module._provider_reasoning_efforts(
        ProviderMode.CLAUDE_CODE_CLI,
        "caffeinated-post-doc",
    ) == {}

    low = orchestrator_module._provider_reasoning_efforts(ProviderMode.OPENAI_API, "fast-and-dirty")
    assert set(low.values()) == {"low"}

    medium = orchestrator_module._provider_reasoning_efforts(ProviderMode.CODEX_CLI, "caffeinated-post-doc")
    assert medium["structured_ingest"] == "medium"
    assert medium["structured_reasoning"] == "medium"
    assert medium["plugin_skill"] == "medium"
    assert medium["plugin_analysis"] == "high"
    assert medium["plugin_writing"] == "high"

    high = orchestrator_module._provider_reasoning_efforts(ProviderMode.OPENAI_API, "tenure-track-professor")
    assert set(high.values()) == {"high"}


def test_cli_runner_construction_preserves_routing_inputs():
    runner = orchestrator_module.create_runner(
        ProviderMode.CODEX_CLI,
        budget_mode="fast-and-dirty",
        model_overrides={"codex_model": "custom-codex"},
    )

    assert runner.budget_mode == "fast-and-dirty"
    assert runner.model_overrides == {"codex_model": "custom-codex"}


def test_orchestrator_run_analysis_language_override_persists(
    tmp_path: Path, fake_claude_bin: Path, monkeypatch: pytest.MonkeyPatch
):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    RunState(workspace_path=str(ws), budget_mode="fast-and-dirty").save(ws / "state.json")

    class DummyRunner:
        provider_label = "dummy"

    monkeypatch.setenv("AUTO_RESEARCH_SKIP_PLUGIN_HEALTH", "1")
    monkeypatch.setattr(orchestrator_module, "create_runner", lambda *args, **kwargs: DummyRunner())
    monkeypatch.setattr(orchestrator_module, "STAGES", [])
    monkeypatch.setattr(final_report, "run", lambda state, runner, budget, emit: state)

    rc = orchestrator_run(
        ws,
        "fast-and-dirty",
        claude_bin=str(fake_claude_bin),
        analysis_language="python",
    )

    assert rc == 0
    assert RunState.load(ws / "state.json").analysis_language == "python"
    events = [json.loads(line) for line in (ws / "events.jsonl").read_text().splitlines()]
    start = next(event for event in events if event["type"] == "engine_start")
    assert start["analysis_language"] == "python"
    assert start["analysis_language_label"] == "Python"


def test_orchestrator_restart_preserves_persisted_analysis_language(
    tmp_path: Path, fake_claude_bin: Path, monkeypatch: pytest.MonkeyPatch
):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    RunState(
        workspace_path=str(ws),
        budget_mode="fast-and-dirty",
        status=ThreadStatus.DONE.value,
        analysis_language="python",
    ).save(ws / "state.json")

    class DummyRunner:
        provider_label = "dummy"

    monkeypatch.setenv("AUTO_RESEARCH_SKIP_PLUGIN_HEALTH", "1")
    monkeypatch.setattr(orchestrator_module, "create_runner", lambda *args, **kwargs: DummyRunner())
    monkeypatch.setattr(orchestrator_module, "STAGES", [])
    monkeypatch.setattr(final_report, "run", lambda state, runner, budget, emit: state)

    rc = orchestrator_run(
        ws,
        "fast-and-dirty",
        claude_bin=str(fake_claude_bin),
        restart=True,
    )

    assert rc == 0
    assert RunState.load(ws / "state.json").analysis_language == "python"


def test_main_stage_list_runs_pdf_verification_inside_final_polish():
    stage_names = [name for name, _ in orchestrator_module.STAGES]

    assert "final_polish" in stage_names
    assert "render_pdf" not in stage_names


def test_resumed_empirical_data_stage_reenters_real_data_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    ws = tmp_path / "ws"
    ws.mkdir()
    state = RunState(
        workspace_path=str(ws),
        budget_mode="fast-and-dirty",
        research_track="empirical",
        stages_completed=["data_finder"],
        run_id="resume-test",
    )
    state.save(ws / "state.json")
    calls: list[str] = []

    class DummyRunner:
        provider_label = "dummy"

    def fake_loop(workspace, state, state_path, runner, budget, emit, cancel_event):
        calls.append("loop")
        state.real_data_verified = True
        state.analysis_rounds_run = 1
        sidecars = workspace / "quality_reports" / "sidecars"
        sidecars.mkdir(parents=True, exist_ok=True)
        (sidecars / "analysis_manifest.json").write_text(json.dumps({"status": "ok"}))
        for stage_name in ("data_finder", "data_resolver", "analysis_loop"):
            if stage_name not in state.stages_completed:
                state.stages_completed.append(stage_name)
        state.save(state_path)
        return state, False

    monkeypatch.setenv("AUTO_RESEARCH_SKIP_PLUGIN_HEALTH", "1")
    monkeypatch.setattr(orchestrator_module, "create_runner", lambda *args, **kwargs: DummyRunner())
    monkeypatch.setattr(
        orchestrator_module,
        "STAGES",
        [
            ("data_finder", lambda s, r, b, e: s),
            ("data_resolver", lambda s, r, b, e: s),
            ("analysis_loop", lambda s, r, b, e: s),
        ],
    )
    monkeypatch.setattr(orchestrator_module, "_run_empirical_real_data_loop", fake_loop)
    monkeypatch.setattr(final_report, "run", lambda state, runner, budget, emit: state)

    rc = orchestrator_run(ws, "fast-and-dirty")

    assert rc == 0
    assert calls == ["loop"]


def test_empirical_retry_classifier_keeps_analysis_failures_in_analysis_loop(tmp_path: Path):
    ws = tmp_path / "ws"
    sidecars = ws / "quality_reports" / "sidecars"
    sidecars.mkdir(parents=True)
    (sidecars / "analysis_manifest.json").write_text(
        json.dumps(
            {
                "status": "blocked",
                "caveats": ["analysis did not write output/analysis/data_provenance.json"],
                "payload": {"limitations": ["analysis did not write output/analysis/data_provenance.json"]},
            }
        )
        + "\n"
    )
    state = RunState(
        workspace_path=str(ws),
        budget_mode="fast-and-dirty",
        research_track="empirical",
        real_data_verified=True,
    )

    assert (
        orchestrator_module._empirical_retry_decision(state, ws)
        is orchestrator_module.EmpiricalRetryDecision.RERUN_ANALYSIS
    )


def test_empirical_retry_classifier_stops_on_substantive_identification_blocker(tmp_path: Path):
    ws = tmp_path / "ws"
    sidecars = ws / "quality_reports" / "sidecars"
    sidecars.mkdir(parents=True)
    (sidecars / "analysis_manifest.json").write_text(
        json.dumps(
            {
                "status": "degraded",
                "caveats": ["R review still has severe findings after repair budget."],
                "payload": {
                    "failure_class": "substantive_identification_blocker",
                    "draft_disposition": "degraded_empirical",
                    "allows_draft": True,
                    "limitations": ["failed pretrend and placebo checks"],
                },
            }
        )
        + "\n"
    )
    state = RunState(
        workspace_path=str(ws),
        budget_mode="fast-and-dirty",
        research_track="empirical",
        real_data_verified=True,
        analysis_rounds_run=1,
    )

    assert orchestrator_module._analysis_failure_class(ws) == "substantive_identification_blocker"
    assert (
        orchestrator_module._empirical_retry_decision(state, ws)
        is orchestrator_module.EmpiricalRetryDecision.NEEDS_ATTENTION
    )


def test_medium_routes_use_stage_aware_opus_efforts(
    tmp_path: Path, fake_claude_bin: Path
):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    _prime_workspace_post_ingest(ws)
    state = RunState(workspace_path=str(ws), budget_mode="caffeinated-post-doc", stages_completed=["ingest"])
    state.save(ws / "state.json")

    rc = orchestrator_run(ws, "caffeinated-post-doc", claude_bin=str(fake_claude_bin))

    assert rc == 0
    events = [json.loads(line) for line in (ws / "events.jsonl").read_text().splitlines()]
    routes = {
        e["stage"]: (e.get("model"), e.get("reasoning_effort"), e.get("route_key"))
        for e in events
        if e["type"] == "claude_call_started" and e.get("stage") not in {"plugin_health"}
    }
    assert routes["lit_review"] == (OPUS_48, "medium", "lit_review")
    assert routes["data_finder"] == (OPUS_48, "medium", "data_finder")
    assert routes["analysis_r1"] == (OPUS_48, "max", "analysis")
    assert routes["review_r_r1"] == (OPUS_48, "high", "review_r")
    assert routes["draft"] == (OPUS_48, "max", "draft")
    assert routes["proofread_initial"] == (OPUS_48, "medium", "proofread")
    assert routes["revise_proofread"] == (OPUS_48, "high", "revise_paper")
    assert routes["quality_gate_r1"] == (OPUS_48, "high", "quality_gate")
    assert routes["review_paper_r1"] == (OPUS_48, "high", "review_paper")


def test_plugin_model_override_flows_to_analysis_and_writing_by_default(
    tmp_path: Path, fake_claude_bin: Path, monkeypatch
):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    state = RunState(workspace_path=str(ws), budget_mode="caffeinated-post-doc")
    state.save(ws / "state.json")
    captured: dict[str, str | None] = {}

    def capture_stage(state, runner, budget, emit):
        captured["plugin"] = runner.profile("plugin_skill").model
        captured["analysis"] = runner.profile("plugin_analysis").model
        captured["writing"] = runner.profile("plugin_writing").model
        return state

    monkeypatch.setenv("AUTO_RESEARCH_SKIP_PLUGIN_HEALTH", "1")
    monkeypatch.setattr(orchestrator_module, "STAGES", [("capture", capture_stage)])

    rc = orchestrator_run(
        ws,
        "caffeinated-post-doc",
        claude_bin=str(fake_claude_bin),
        plugin_model="custom-plugin",
    )

    assert rc == 0
    assert captured == {
        "plugin": "custom-plugin",
        "analysis": "custom-plugin",
        "writing": "custom-plugin",
    }


def test_orchestrator_writes_live_artifacts_and_summary(
    tmp_path: Path,
    fake_claude_bin: Path,
    monkeypatch,
):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    state = RunState(workspace_path=str(ws), budget_mode="fast-and-dirty")
    state.save(ws / "state.json")

    real_monitor = orchestrator_module.artifacts.LiveArtifactMonitor

    class FastMonitor(real_monitor):
        def __init__(self, *args, **kwargs):
            kwargs["poll_interval_s"] = 0.05
            super().__init__(*args, **kwargs)

    def live_stage(state, runner, budget, emit):
        path = Path(state.workspace_path) / "quality_reports" / "live-progress.md"
        path.write_text("created while the stage is still running\n")
        deadline = time.time() + 2
        live_path = Path(state.workspace_path) / "control" / "live_artifacts.json"
        while time.time() < deadline:
            if live_path.exists():
                live = json.loads(live_path.read_text())
                if live.get("latest_path") == "quality_reports/live-progress.md":
                    break
            time.sleep(0.05)
        else:
            raise AssertionError("live artifact status did not update before stage returned")
        while time.time() < deadline:
            if live_path.exists() and json.loads(live_path.read_text()).get("active") is True:
                break
            time.sleep(0.05)
        return state

    monkeypatch.setenv("AUTO_RESEARCH_SKIP_PLUGIN_HEALTH", "1")
    monkeypatch.setattr(orchestrator_module.artifacts, "LiveArtifactMonitor", FastMonitor)
    monkeypatch.setattr(orchestrator_module, "STAGES", [("analysis_loop", live_stage)])

    rc = orchestrator_run(ws, "fast-and-dirty", claude_bin=str(fake_claude_bin))

    assert rc == 0
    events = [json.loads(line) for line in (ws / "events.jsonl").read_text().splitlines()]
    types = [event["type"] for event in events]
    assert "artifact_summary" in types
    assert types.index("artifact_summary") < types.index("stage_end")
    summary = next(event for event in events if event["type"] == "artifact_summary")
    assert summary["stage"] == "analysis_loop"
    assert summary["latest_path"] == "quality_reports/live-progress.md"
    assert (ws / summary["summary_path"]).exists()


def test_specific_analysis_and_writing_overrides_win_over_plugin_model(
    tmp_path: Path, fake_claude_bin: Path, monkeypatch
):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    state = RunState(workspace_path=str(ws), budget_mode="caffeinated-post-doc")
    state.save(ws / "state.json")
    captured: dict[str, str | None] = {}

    def capture_stage(state, runner, budget, emit):
        captured["plugin"] = runner.profile("plugin_skill").model
        captured["analysis"] = runner.profile("plugin_analysis").model
        captured["writing"] = runner.profile("plugin_writing").model
        return state

    monkeypatch.setenv("AUTO_RESEARCH_SKIP_PLUGIN_HEALTH", "1")
    monkeypatch.setattr(orchestrator_module, "STAGES", [("capture", capture_stage)])

    rc = orchestrator_run(
        ws,
        "caffeinated-post-doc",
        claude_bin=str(fake_claude_bin),
        plugin_model="custom-plugin",
        analysis_model="custom-analysis",
        writing_model="custom-writing",
    )

    assert rc == 0
    assert captured == {
        "plugin": "custom-plugin",
        "analysis": "custom-analysis",
        "writing": "custom-writing",
    }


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
    expected_sidecars = {
        "topic_manifest.json",
        "spec_manifest.json",
        "lit_review_manifest.json",
        "paper_download_manifest.json",
        "research_design_manifest.json",
        "data_selection_manifest.json",
        "data_access_manifest.json",
        "analysis_manifest.json",
        "analysis_review_manifest_round_1.json",
        "r_review_manifest_round_1.json",
        "draft_manifest.json",
        "proofread_manifest.json",
        "review_manifest_round_1.json",
        "final_manifest.json",
        "qa_state.json",
    }
    actual_sidecars = {path.name for path in (ws / "quality_reports" / "sidecars").glob("*.json")}
    assert expected_sidecars <= actual_sidecars

    # Events log
    events = (ws / "events.jsonl").read_text().splitlines()
    assert len(events) > 0
    parsed_events = [json.loads(e) for e in events]
    types = {e["type"] for e in parsed_events}
    assert "engine_start" in types
    assert "engine_done" in types
    assert "stage_start" in types
    assert "claude_call_started" in types
    assert "claude_call_finished" in types
    assert "artifact_summary" in types
    assert "sidecar_validated" in types
    assert "cost_forecast" not in types
    assert "claude_tool_call" not in types
    assert "claude_tool_result" not in types
    assert "claude_text" not in types
    assert any(e.get("prompt_chars", 0) > 0 for e in parsed_events if e["type"] == "claude_call_started")
    assert len(parsed_events) < 500
    assert "artifact_activity" not in types
    assert "file_created" not in types
    assert "file_modified" not in types
    assert (ws / "control" / "cost_forecast.json").exists()
    assert (ws / "control" / "live_artifacts.json").exists()
    report_text = (ws / "run-report.md").read_text()
    assert "Prompt chars" in report_text
    assert "stop_reason: quality_converged" in report_text
    assert "## Hotspots" in report_text
    stage_starts = [e["stage"] for e in parsed_events if e["type"] == "stage_start"]
    assert stage_starts[:6] == [
        "topic_seed",
        "spec_seed",
        "lit_review",
        "research_design",
        "data_finder",
        "data_resolver",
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
    # state.cost_usd should accumulate live from claude_call_finished events,
    # not stay at the dataclass default of 0.0. The fake emits $0.001 per call;
    # an end-to-end run touches many calls.
    assert final.cost_usd > 0
    assert final.tokens_in > 0 or final.tokens_out > 0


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


def test_restricted_data_selection_never_falls_back_to_theoretical(
    tmp_path: Path, fake_claude_bin: Path, monkeypatch
):
    """Empirical projects must NEVER silently switch to a theoretical fallback.

    Previously, when /data-finder returned a restricted selection the engine
    rewrote the spec as theoretical and continued. Per plan §A3, empirical
    projects keep retrying until real data is verified or the user cancels.
    The test sets a retry-loop limit to keep the fixture bounded and verifies:

    - `used_theoretical_fallback` stays False
    - `research_track` stays "empirical"
    - `data_access_status` ends as "failed" (bounded fixture limit) rather than the
      legacy "skipped"-then-theoretical path
    """
    monkeypatch.setenv("FAKE_CLAUDE_DATA_SELECTION", "restricted")
    monkeypatch.setenv("AUTO_RESEARCH_DATA_RETRY_MAX_LOOPS", "1")

    # Short-circuit the HTTP probe so it doesn't actually hit example.com.
    from auto_research.stages import data_resolver as _data_resolver

    monkeypatch.setattr(
        _data_resolver,
        "_probe_http",
        lambda url, *, access_type: _data_resolver.ProbeResult(False, "test stub: refused", 403),
    )

    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    _prime_workspace_post_ingest(ws)
    state = RunState(workspace_path=str(ws), budget_mode="fast-and-dirty", stages_completed=["ingest"])
    state.save(ws / "state.json")

    rc = orchestrator_run(ws, "fast-and-dirty", claude_bin=str(fake_claude_bin))

    final = RunState.load(ws / "state.json")
    assert rc == 0
    assert final.status == ThreadStatus.DONE.value
    assert final.used_theoretical_fallback is False, (
        "empirical projects must not silently rewrite as theoretical"
    )
    assert final.research_track == "empirical"
    assert final.data_access_status == "failed"
    assert final.real_data_verified is False
    # No theoretical-fallback artifact written for the empirical track.
    assert not list((ws / "quality_reports").glob("data_fallback_*.md"))
    # Data acquisition attempts were recorded (engine did try).
    assert final.data_acquisition_attempts >= 1
    assert "draft" in final.stages_completed
    assert final.manuscript_path is not None
    analysis_manifest = json.loads((ws / "quality_reports" / "sidecars" / "analysis_manifest.json").read_text())
    assert analysis_manifest["payload"]["draft_disposition"] == "proposal_only"
    assert analysis_manifest["payload"]["failure_class"] == "data_unverified"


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


def test_unresolved_r_review_issues_continue_to_caveated_draft(
    tmp_path: Path, fake_claude_bin: Path, monkeypatch
):
    monkeypatch.setenv("FAKE_CLAUDE_R_REVIEW", "critical")
    monkeypatch.setenv("AUTO_RESEARCH_DATA_RETRY_MAX_LOOPS", "1")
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
    analysis_manifest = json.loads((ws / "quality_reports" / "sidecars" / "analysis_manifest.json").read_text())
    assert analysis_manifest["status"] == "degraded"
    assert analysis_manifest["payload"]["draft_disposition"] == "degraded_empirical"
    assert analysis_manifest["payload"]["allows_draft"] is True
    draft_manifest = json.loads((ws / "quality_reports" / "sidecars" / "draft_manifest.json").read_text())
    assert draft_manifest["payload"]["empirical_claims_allowed"] is False
    events = [json.loads(line) for line in (ws / "events.jsonl").read_text().splitlines()]
    assert any(e["type"] == "analysis_review_unresolved" for e in events)
    assert any(
        e["type"] == "stage_degraded"
        and e.get("degradation_reason") == "empirical_review_blocker_continuing_with_caveats"
        for e in events
    )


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
    assert final.stages_completed == ["dummy"]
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


def test_credential_required_pauses_without_completing_stage(tmp_path: Path, monkeypatch):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    monkeypatch.setenv("AUTO_RESEARCH_SKIP_PLUGIN_HEALTH", "1")

    def needs_ipums(state, runner, budget, emit):
        raise CredentialRequired(IPUMS_CREDENTIAL, stage="data_resolver")

    monkeypatch.setattr(orchestrator_module, "STAGES", [("data_resolver", needs_ipums)])

    rc = orchestrator_module.run(ws, "fast-and-dirty", claude_bin="unused")

    final = RunState.load(ws / "state.json")
    assert rc == 0
    assert final.status == ThreadStatus.PAUSED.value
    assert final.stages_completed == []
    requests = list((ws / "control" / "credential_requests").glob("*.json"))
    assert len(requests) == 1
    payload = json.loads(requests[0].read_text())
    assert payload["provider"] == "ipums"
    assert payload["env_var"] == "IPUMS_API_KEY"
    events = [json.loads(line) for line in (ws / "events.jsonl").read_text().splitlines()]
    assert any(e["type"] == "credential_required" and e["provider"] == "ipums" for e in events)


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
    assert engine_done["last_completed_stage"] == "one"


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
