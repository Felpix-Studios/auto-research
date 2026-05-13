import io
import json
from pathlib import Path

from auto_research.budget import get as get_budget
from auto_research.control import (
    PAUSE_REQUEST,
    PENDING_DIR,
    process_pending_inputs,
    queue_input,
    request_pause,
)
from auto_research.events import EventEmitter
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
