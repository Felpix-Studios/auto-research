import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from auto_research import runtime
from auto_research.state import RunState, ThreadStatus


def test_runtime_json_roundtrip(tmp_path: Path):
    record = runtime.init_runtime(tmp_path, run_id="run-1")

    loaded = runtime.load_runtime(tmp_path)

    assert loaded == record
    assert loaded is not None
    assert loaded["schema_version"] == 1
    assert loaded["run_id"] == "run-1"
    assert loaded["status"] == ThreadStatus.STARTING.value


def test_runtime_liveness_requires_fresh_live_pid(monkeypatch):
    now = datetime.now(UTC)
    record = {
        "engine_pid": 123,
        "last_heartbeat_at": now.isoformat(),
    }

    monkeypatch.setattr(runtime, "pid_is_live", lambda pid: pid == 123)

    assert runtime.runtime_is_live(record)
    record["engine_pid"] = 456
    assert not runtime.runtime_is_live(record)


def test_runtime_heartbeat_staleness(monkeypatch):
    old = datetime.now(UTC) - timedelta(seconds=120)
    record = {
        "engine_pid": 123,
        "last_heartbeat_at": old.isoformat(),
    }
    monkeypatch.setattr(runtime, "pid_is_live", lambda _pid: True)

    assert runtime.heartbeat_age_s(record) is not None
    assert not runtime.runtime_is_live(record, heartbeat_stale_after_s=30)
    assert runtime.runtime_is_live(record, heartbeat_stale_after_s=None)


def test_reconcile_stale_running_state_preserves_completed_stages(tmp_path: Path):
    state = RunState(
        workspace_path=str(tmp_path),
        budget_mode="fast-and-dirty",
        status=ThreadStatus.RUNNING.value,
        current_stage="lit_review",
        stages_completed=["ingest", "gap_finder"],
    )
    state.save(tmp_path / "state.json")

    reconciled, changed = runtime.reconcile_stale_state(tmp_path, state)

    assert changed
    assert reconciled.status == ThreadStatus.INTERRUPTED.value
    assert reconciled.current_stage is None
    assert reconciled.stages_completed == ["ingest", "gap_finder"]
    saved = RunState.load(tmp_path / "state.json")
    assert saved.status == ThreadStatus.INTERRUPTED.value
    assert saved.stages_completed == ["ingest", "gap_finder"]


def test_atomic_write_json_leaves_valid_json_and_no_named_tmp(tmp_path: Path):
    target = tmp_path / "control" / "runtime.json"

    runtime.atomic_write_json(target, {"run_id": "one"})
    runtime.atomic_write_json(target, {"run_id": "two", "value": 2})

    assert json.loads(target.read_text()) == {"run_id": "two", "value": 2}
    assert list(target.parent.glob("runtime.json.tmp")) == []
