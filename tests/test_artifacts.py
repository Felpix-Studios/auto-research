import io
import json
import time
from pathlib import Path

from auto_research import artifacts
from auto_research.events import EventEmitter


def test_artifact_diff_detects_created_and_modified_files(tmp_path: Path):
    before = artifacts.snapshot(tmp_path)

    created = tmp_path / "quality_reports" / "new.md"
    created.parent.mkdir()
    created.write_text("first")
    (tmp_path / "state.json").write_text("{}")
    (tmp_path / "events.jsonl").write_text("")
    (tmp_path / "control").mkdir()
    (tmp_path / "control" / "pause_requested.json").write_text("{}")
    (tmp_path / "traces").mkdir()
    (tmp_path / "traces" / "trace.txt").write_text("hidden")

    after_create = artifacts.snapshot(tmp_path)
    created.write_text("second")
    after_modify = artifacts.snapshot(tmp_path)

    stream = io.StringIO()
    emit = EventEmitter(stream=stream)
    artifacts.emit_changes(tmp_path, before, after_create, "stage_x", emit)
    first_summary = json.loads((tmp_path / "quality_reports/sidecars/artifact_summary_stage_x.json").read_text())
    artifacts.emit_changes(tmp_path, after_create, after_modify, "stage_x", emit)

    events = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert [event["type"] for event in events] == [
        "artifact_summary",
        "artifact_summary",
    ]
    assert events[0]["created_count"] == 1
    assert events[0]["latest_path"] == "quality_reports/new.md"
    assert events[0]["summary_path"] == "quality_reports/sidecars/artifact_summary_stage_x.json"
    assert first_summary["created_paths"] == ["quality_reports/new.md"]
    assert "state.json" not in after_create
    assert "events.jsonl" not in after_create
    assert "control/pause_requested.json" not in after_create
    assert "traces/trace.txt" not in after_create


def test_live_artifact_monitor_writes_live_status_not_event_spam(tmp_path: Path):
    stream = io.StringIO()
    emit = EventEmitter(jsonl_path=tmp_path / "events.jsonl", stream=stream)
    monitor = artifacts.LiveArtifactMonitor(tmp_path, "analysis_loop", emit, poll_interval_s=0.05)

    monitor.start()
    created = tmp_path / "scripts" / "R" / "01_prepare.R"
    created.parent.mkdir(parents=True)
    created.write_text("print('hello')\n")

    try:
        status: dict = {}
        deadline = time.time() + 2
        live_path = tmp_path / "control" / "live_artifacts.json"
        while time.time() < deadline:
            if live_path.exists():
                status = json.loads(live_path.read_text())
            if status.get("latest_path") == "scripts/R/01_prepare.R":
                break
            time.sleep(0.05)
    finally:
        monitor.stop()

    assert status["stage"] == "analysis_loop"
    assert status["created_count"] == 1
    assert status["latest_path"] == "scripts/R/01_prepare.R"
    events = [
        json.loads(line)
        for line in (tmp_path / "events.jsonl").read_text().splitlines()
        if line.strip()
    ]
    assert [event["type"] for event in events] == ["artifact_summary"]
    assert events[0]["created_count"] == 1


def test_live_artifact_monitor_writes_one_stage_summary(tmp_path: Path):
    stream = io.StringIO()
    emit = EventEmitter(jsonl_path=tmp_path / "events.jsonl", stream=stream)
    monitor = artifacts.LiveArtifactMonitor(tmp_path, "analysis_loop", emit)
    log = tmp_path / "output" / "diagnostics" / "analysis_exec.log"
    log.parent.mkdir(parents=True)
    log.write_text("first\n")
    monitor.scan_once()

    log.write_text("second\n")
    monitor.scan_once()
    log.write_text("third\n")
    monitor.scan_once()
    monitor.stop(flush=True)

    events = [
        json.loads(line)
        for line in (tmp_path / "events.jsonl").read_text().splitlines()
        if line.strip()
    ]
    assert [event["type"] for event in events] == ["artifact_summary"]
    assert events[0]["created_count"] == 1
    assert events[0]["modified_count"] == 2
    summary = json.loads((tmp_path / events[0]["summary_path"]).read_text())
    assert summary["created_paths"] == ["output/diagnostics/analysis_exec.log"]
    assert summary["modified_count"] == 2


def test_file_events_require_verbose_mode(tmp_path: Path):
    stream = io.StringIO()
    emit = EventEmitter(stream=stream)
    monitor = artifacts.LiveArtifactMonitor(
        tmp_path,
        "analysis_loop",
        emit,
        modified_detail_interval_s=60,
        persist_file_events=True,
    )
    log = tmp_path / "output" / "diagnostics" / "analysis_exec.log"
    log.parent.mkdir(parents=True)
    log.write_text("first\n")
    monitor.scan_once()

    log.write_text("second\n")
    monitor.scan_once()
    log.write_text("third\n")
    monitor.scan_once()
    monitor.stop(flush=True)

    events = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert [event["type"] for event in events].count("file_created") == 1
    assert [event["type"] for event in events].count("file_modified") == 2
    assert [event["type"] for event in events].count("artifact_summary") == 1


def test_analysis_like_artifact_churn_stays_under_event_budget(tmp_path: Path):
    stream = io.StringIO()
    emit = EventEmitter(jsonl_path=tmp_path / "events.jsonl", stream=stream)
    monitor = artifacts.LiveArtifactMonitor(tmp_path, "analysis_loop", emit, recent_limit=8)
    out = tmp_path / "output" / "analysis" / "robustness_results.rds"
    out.parent.mkdir(parents=True)
    for idx in range(1000):
        out.write_text("x" * (idx + 1))
        monitor.scan_once()
    monitor.stop(flush=True)

    events = [
        json.loads(line)
        for line in (tmp_path / "events.jsonl").read_text().splitlines()
        if line.strip()
    ]
    assert len(events) < 50
    assert [event["type"] for event in events] == ["artifact_summary"]
    assert events[0]["modified_count"] == 999


def test_artifact_snapshot_excludes_ui_and_temp_noise(tmp_path: Path):
    (tmp_path / ".DS_Store").write_text("finder")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "x.pyc").write_text("cache")
    (tmp_path / ".Rproj.user").mkdir()
    (tmp_path / ".Rproj.user" / "state").write_text("state")
    (tmp_path / "notes.tmp").write_text("tmp")
    (tmp_path / "keep.md").write_text("keep")

    snap = artifacts.snapshot(tmp_path)

    assert "keep.md" in snap
    assert ".DS_Store" not in snap
    assert "__pycache__/x.pyc" not in snap
    assert ".Rproj.user/state" not in snap
    assert "notes.tmp" not in snap
