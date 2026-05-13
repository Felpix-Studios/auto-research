import io
import json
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
    artifacts.emit_changes(tmp_path, after_create, after_modify, "stage_x", emit)

    events = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert [event["type"] for event in events] == ["file_created", "file_modified"]
    assert events[0]["path"] == "quality_reports/new.md"
    assert events[0]["absolute_path"] == str(created)
    assert events[0]["extension"] == "md"
    assert "state.json" not in after_create
    assert "events.jsonl" not in after_create
    assert "control/pause_requested.json" not in after_create
    assert "traces/trace.txt" not in after_create
