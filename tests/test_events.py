import io
import json
from pathlib import Path

from auto_research.events import EventEmitter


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
