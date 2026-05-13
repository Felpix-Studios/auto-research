import io
import json
from pathlib import Path

from auto_research.budget import get as get_budget
from auto_research.control import (
    CANCEL_REQUEST,
    PAUSE_REQUEST,
    PENDING_DIR,
    process_pending_inputs,
    queue_input,
    request_cancel,
    request_pause,
)
from auto_research.events import EventEmitter
from auto_research.runtime import atomic_write_json
from auto_research.state import RunState, ThreadStatus
from auto_research.workspace import create_workspace


class UnusedRunner:
    pass


def test_pause_request_updates_state_and_writes_control_file(tmp_path: Path):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    state = RunState(workspace_path=str(ws), budget_mode="fast-and-dirty", run_id="run-1")
    state.save(ws / "state.json")

    request = request_pause(ws)

    assert (ws / PAUSE_REQUEST).exists()
    saved = RunState.load(ws / "state.json")
    assert saved.status == ThreadStatus.PAUSING.value
    assert saved.pause_requested_at == request["requested_at"]
    events = [json.loads(line) for line in (ws / "events.jsonl").read_text().splitlines()]
    assert events[-1]["type"] == "pause_requested"


def test_cancel_request_updates_state_writes_event_and_signals_runtime(
    tmp_path: Path, monkeypatch
):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    state = RunState(
        workspace_path=str(ws),
        budget_mode="fast-and-dirty",
        run_id="run-1",
        status=ThreadStatus.RUNNING.value,
        current_stage="lit_review",
    )
    state.save(ws / "state.json")
    atomic_write_json(
        ws / "control" / "runtime.json",
        {
            "schema_version": 1,
            "run_id": "run-1",
            "engine_pid": 9001,
            "engine_pgid": 9001,
            "active_child_pid": 9002,
            "active_child_pgid": 9002,
            "active_stage": "lit_review",
            "status": ThreadStatus.RUNNING.value,
            "started_at": "2026-01-01T00:00:00+00:00",
            "last_heartbeat_at": "2026-01-01T00:00:00+00:00",
            "exit_code": None,
            "last_error": None,
        },
    )
    signals: list[tuple[str, int, int]] = []
    monkeypatch.setattr(
        "auto_research.control._killpg",
        lambda pgid, sig: signals.append(("pg", pgid, sig)),
    )
    monkeypatch.setattr(
        "auto_research.control._kill",
        lambda pid, sig: signals.append(("pid", pid, sig)),
    )

    request = request_cancel(ws)

    assert (ws / CANCEL_REQUEST).exists()
    assert request["current_stage"] == "lit_review"
    saved = RunState.load(ws / "state.json")
    assert saved.status == ThreadStatus.CANCELLING.value
    events = [json.loads(line) for line in (ws / "events.jsonl").read_text().splitlines()]
    assert events[-1]["type"] == "cancel_requested"
    assert events[-1]["current_stage"] == "lit_review"
    assert ("pg", 9002, 15) in signals
    assert ("pid", 9001, 15) in signals


def test_queue_input_copies_pdf_and_writes_pending_record(tmp_path: Path):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    pdf = tmp_path / "Paper One.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")

    record = queue_input(ws, message="follow this angle", attachments=[pdf])

    pending = ws / PENDING_DIR / f"{record['id']}.json"
    assert pending.exists()
    saved = json.loads(pending.read_text())
    assert saved["message"] == "follow this angle"
    copied = ws / saved["attachments"][0]["stored_path"]
    assert copied.exists()
    assert copied.name == "Paper-One.pdf"


def test_process_pending_message_appends_claude_md_and_user_context(tmp_path: Path):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    state = RunState(workspace_path=str(ws), budget_mode="fast-and-dirty", run_id="run-1")
    state.save(ws / "state.json")
    queue_input(ws, message="prioritize identification threats", attachments=[])

    stream = io.StringIO()
    emit = EventEmitter(stream=stream, run_id="run-1")
    updated = process_pending_inputs(ws, UnusedRunner(), get_budget("fast-and-dirty"), emit, state)

    assert "## User Steering Notes" in (ws / "CLAUDE.md").read_text()
    assert "prioritize identification threats" in (ws / "CLAUDE.md").read_text()
    assert "prioritize identification threats" in (ws / "quality_reports/user_context.md").read_text()
    assert updated.user_context_revision == 1
    assert '"type": "user_input_applied"' in stream.getvalue()
