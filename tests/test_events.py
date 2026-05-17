import io
import json
import threading
from pathlib import Path

from auto_research.events import EventDetail, EventEmitter


def test_emit_to_stdout(tmp_path: Path, capsys):
    stream = io.StringIO()
    emitter = EventEmitter(stream=stream)
    emitter.emit("info", stage="x", message="hello")
    line = stream.getvalue().strip()
    ev = json.loads(line)
    assert ev["type"] == "info"
    assert ev["stage"] == "x"
    assert ev["message"] == "hello"
    assert "ts" in ev


def test_emit_appends_to_jsonl(tmp_path: Path):
    p = tmp_path / "events.jsonl"
    e = EventEmitter(jsonl_path=p, stream=io.StringIO())
    e.emit("a", k=1)
    e.emit("b", k=2)
    lines = p.read_text().strip().splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["type"] == "a"
    assert json.loads(lines[1])["type"] == "b"


def test_trace_only_events_do_not_persist_or_print(tmp_path: Path):
    p = tmp_path / "events.jsonl"
    stream = io.StringIO()
    e = EventEmitter(jsonl_path=p, stream=stream, run_id="run-1")

    e.emit("claude_tool_call", detail=EventDetail.TRACE_ONLY, tool_name="Read")

    assert stream.getvalue() == ""
    assert not p.exists() or p.read_text() == ""


def test_persist_override_can_store_detailed_event(tmp_path: Path):
    p = tmp_path / "events.jsonl"
    stream = io.StringIO()
    e = EventEmitter(jsonl_path=p, stream=stream, run_id="run-1")

    e.emit("debug_summary", detail=EventDetail.DETAILED, persist=True, k=1)

    lines = p.read_text().splitlines()
    assert len(lines) == 1
    ev = json.loads(lines[0])
    assert ev["type"] == "debug_summary"
    assert ev["run_id"] == "run-1"


def test_event_emitter_writes_valid_json_from_multiple_threads(tmp_path: Path):
    p = tmp_path / "events.jsonl"
    e = EventEmitter(jsonl_path=p, stream=io.StringIO(), run_id="run-1")

    def worker(idx: int) -> None:
        for n in range(25):
            e.emit("thread_event", worker=idx, n=n)

    threads = [threading.Thread(target=worker, args=(idx,)) for idx in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    lines = p.read_text().splitlines()
    assert len(lines) == 100
    events = [json.loads(line) for line in lines]
    assert {event["worker"] for event in events} == {0, 1, 2, 3}
    assert all(event["run_id"] == "run-1" for event in events)
