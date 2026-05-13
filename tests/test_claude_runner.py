import io
import json
import threading
from pathlib import Path

import pytest

import auto_research.claude_runner as claude_runner_module
from auto_research import runtime
from auto_research.claude_runner import ClaudeRunner
from auto_research.events import EventEmitter
from auto_research.runtime import RunCancelled

FAKE_CLAUDE = (Path(__file__).parent / "fixtures" / "fake_claude.py").resolve()


@pytest.fixture
def fake_claude_bin(tmp_path: Path) -> Path:
    # Wrap the python script in a tiny shim so it can be invoked like a CLI
    shim = tmp_path / "fake-claude"
    shim.write_text(f"#!/bin/bash\nexec python3 {FAKE_CLAUDE} \"$@\"\n")
    shim.chmod(0o755)
    return shim


def test_run_returns_text(tmp_path: Path, fake_claude_bin: Path):
    runner = ClaudeRunner(claude_bin=str(fake_claude_bin))
    result = runner.run("hello", workspace=tmp_path)
    assert result.exit_code == 0
    assert "OK" in result.final_text or len(result.final_text) > 0


def test_run_strips_embedded_null_bytes(tmp_path: Path, fake_claude_bin: Path):
    runner = ClaudeRunner(claude_bin=str(fake_claude_bin))
    result = runner.run("hello\x00world", workspace=tmp_path)
    assert result.exit_code == 0


def test_run_sends_prompt_on_stdin(tmp_path: Path, fake_claude_bin: Path, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_ECHO_PROMPT", "1")
    runner = ClaudeRunner(claude_bin=str(fake_claude_bin))
    result = runner.run("stdin prompt", workspace=tmp_path)
    assert result.exit_code == 0
    assert "stdin prompt" in result.final_text


def test_run_waits_between_rapid_invocations(tmp_path: Path, fake_claude_bin: Path, monkeypatch):
    now = 100.0
    slept: list[float] = []

    def fake_time() -> float:
        return now

    def fake_sleep(delay_s: float) -> None:
        nonlocal now
        slept.append(delay_s)
        now += delay_s

    monkeypatch.setattr(claude_runner_module.time, "time", fake_time)
    monkeypatch.setattr(claude_runner_module.time, "sleep", fake_sleep)

    runner = ClaudeRunner(claude_bin=str(fake_claude_bin), min_interval_s=2.0)
    runner.run("first", workspace=tmp_path)
    now += 0.5
    runner.run("second", workspace=tmp_path)

    assert slept == [pytest.approx(1.5)]


def test_run_parses_result_event(tmp_path: Path, fake_claude_bin: Path):
    runner = ClaudeRunner(claude_bin=str(fake_claude_bin))
    result = runner.run("hello", workspace=tmp_path)
    assert result.cost_usd == pytest.approx(0.001)
    assert result.tokens_in == 100
    assert result.tokens_out == 200


def test_run_prefers_result_text_without_duplicate_assistant_text(
    tmp_path: Path, fake_claude_bin: Path
):
    runner = ClaudeRunner(claude_bin=str(fake_claude_bin))
    result = runner.run(
        "You are reading first portions. Return JSON object with these keys: title",
        workspace=tmp_path,
    )
    assert result.final_text == result.result_text
    assert result.final_text.count('"title"') == 1


def test_run_json_uses_structured_output(tmp_path: Path, fake_claude_bin: Path, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_RESPONSE", "Done.")
    monkeypatch.setenv("FAKE_CLAUDE_STRUCTURED_OUTPUT", '{"ok": true}')
    runner = ClaudeRunner(claude_bin=str(fake_claude_bin))
    data = runner.run_json(
        "set ok true",
        workspace=tmp_path,
        schema={
            "type": "object",
            "properties": {"ok": {"type": "boolean"}},
            "required": ["ok"],
            "additionalProperties": False,
        },
    )
    assert data == {"ok": True}


def test_run_timeout_applies_while_waiting_for_stdout(tmp_path: Path):
    sleepy = tmp_path / "sleepy-claude"
    sleepy.write_text("#!/bin/bash\nsleep 30\n")
    sleepy.chmod(0o755)
    runner = ClaudeRunner(claude_bin=str(sleepy), min_interval_s=0)

    result = runner.run("hello", workspace=tmp_path, timeout_s=1)

    assert result.exit_code == -1
    assert result.duration_s < 5


def test_run_cancellation_kills_child_process_group(tmp_path: Path):
    sleepy = tmp_path / "sleepy-claude"
    sleepy.write_text("#!/bin/bash\nsleep 30\n")
    sleepy.chmod(0o755)
    cancel = threading.Event()
    child_pids: list[int] = []
    child_exited = threading.Event()

    runner = ClaudeRunner(
        claude_bin=str(sleepy),
        min_interval_s=0,
        cancellation_requested=cancel.is_set,
        on_child_start=lambda pid, _stage: (child_pids.append(pid), cancel.set()),
        on_child_exit=lambda: child_exited.set(),
    )

    with pytest.raises(RunCancelled):
        runner.run("hello", workspace=tmp_path, timeout_s=30)

    assert child_pids
    assert child_exited.is_set()
    assert runtime.wait_until_dead(child_pids[0], timeout_s=1)


def test_run_emits_events(tmp_path: Path, fake_claude_bin: Path):
    stream = io.StringIO()
    emitter = EventEmitter(stream=stream)
    runner = ClaudeRunner(claude_bin=str(fake_claude_bin))
    runner.run("hello", workspace=tmp_path, emit=emitter, stage="test")
    out = stream.getvalue()
    assert '"type": "claude_invocation"' in out
    assert '"type": "claude_done"' in out


def test_run_writes_trace_files_and_paths(tmp_path: Path, fake_claude_bin: Path):
    stream = io.StringIO()
    emitter = EventEmitter(stream=stream, run_id="run-1")
    runner = ClaudeRunner(claude_bin=str(fake_claude_bin))

    runner.run("hello trace", workspace=tmp_path, emit=emitter, stage="trace_test")

    events = [json.loads(line) for line in stream.getvalue().splitlines()]
    invocation = next(ev for ev in events if ev["type"] == "claude_invocation")
    done = next(ev for ev in events if ev["type"] == "claude_done")
    assert invocation["prompt_path"].endswith("/prompt.md")
    assert done["trace_path"].startswith("traces/run-1/")
    assert (tmp_path / invocation["prompt_path"]).read_text() == "hello trace"
    assert (tmp_path / done["trace_path"] / "stream.jsonl").exists()
    assert (tmp_path / done["assistant_text_path"]).exists()
    assert (tmp_path / done["result_text_path"]).exists()
    assert done["session_id"] == "fake"


def test_lit_review_writes_file(tmp_path: Path, fake_claude_bin: Path):
    (tmp_path / "quality_reports").mkdir()
    runner = ClaudeRunner(claude_bin=str(fake_claude_bin))
    runner.run("/lit-review my topic", workspace=tmp_path)
    assert (tmp_path / "quality_reports" / "lit_review_test.md").exists()
