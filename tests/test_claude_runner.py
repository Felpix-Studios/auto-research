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


@pytest.mark.parametrize("profile", [None, "structured_ingest", "structured_reasoning"])
def test_build_cmd_always_skips_claude_permissions(tmp_path: Path, profile: str | None):
    runner = ClaudeRunner(claude_bin="claude")
    cmd, _ = runner._build_cmd(tmp_path, profile=profile)

    assert "--dangerously-skip-permissions" in cmd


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


def test_run_detects_local_idle_timeout(tmp_path: Path):
    """When stdout goes silent past idle_timeout_s, runner kills the process and
    marks transient_class=idle_timeout_local."""
    sleepy = tmp_path / "idle-claude"
    sleepy.write_text(
        "#!/bin/bash\n"
        # emit one init event, then sleep without further output
        'printf \'{"type":"system","subtype":"init","session_id":"x","claude_code_version":"x","slash_commands":[]}\\n\'\n'
        "sleep 30\n"
    )
    sleepy.chmod(0o755)
    runner = ClaudeRunner(claude_bin=str(sleepy), min_interval_s=0)
    result = runner.run(
        "hello",
        workspace=tmp_path,
        timeout_s=30,
        idle_timeout_s=1.0,
        max_retries=0,
    )
    assert result.exit_code == -1
    assert result.transient_class == "idle_timeout_local"
    assert result.duration_s < 10


def test_run_classifies_api_stream_idle_in_result(tmp_path: Path):
    """A non-zero exit with 'Stream idle timeout' in the result text classifies as idle_timeout."""
    flaky = tmp_path / "flaky-claude"
    flaky.write_text(
        "#!/bin/bash\n"
        'printf \'{"type":"system","subtype":"init","session_id":"x","claude_code_version":"x","slash_commands":[]}\\n\'\n'
        'printf \'{"type":"result","subtype":"error","is_error":true,"result":"API Error: Stream idle timeout - partial response received"}\\n\'\n'
        "exit 1\n"
    )
    flaky.chmod(0o755)
    runner = ClaudeRunner(claude_bin=str(flaky), min_interval_s=0)
    result = runner.run("hello", workspace=tmp_path, max_retries=0)
    assert result.exit_code == 1
    assert result.transient_class == "idle_timeout"


def test_run_does_not_retry_on_semantic_failure(tmp_path: Path):
    """A non-zero exit with no recognized transient marker must not trigger retries."""
    semantic = tmp_path / "semantic-fail-claude"
    semantic.write_text(
        "#!/bin/bash\n"
        'printf \'{"type":"system","subtype":"init","session_id":"x","claude_code_version":"x","slash_commands":[]}\\n\'\n'
        'printf \'{"type":"result","subtype":"error","is_error":true,"result":"Schema validation failed: missing required field bar"}\\n\'\n'
        "exit 1\n"
    )
    semantic.chmod(0o755)
    runner = ClaudeRunner(claude_bin=str(semantic), min_interval_s=0)

    import io
    stream = io.StringIO()
    emitter = EventEmitter(stream=stream, run_id="run-sem")
    result = runner.run("hello", workspace=tmp_path, emit=emitter, stage="sem_test", max_retries=2)
    assert result.exit_code == 1
    assert result.transient_class is None

    events = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert not any(ev["type"] == "claude_retry" for ev in events)


def test_run_emits_mid_call_events_for_tool_use_and_text(tmp_path: Path):
    """Stream that contains tool_use, tool_result, and assistant text blocks emits
    claude_tool_call, claude_tool_result, and claude_text events."""
    fake = tmp_path / "tools-claude"
    fake.write_text(
        "#!/bin/bash\n"
        'printf \'{"type":"system","subtype":"init","session_id":"x","claude_code_version":"x","slash_commands":[]}\\n\'\n'
        # Assistant message with text + tool_use blocks
        'printf \'{"type":"assistant","message":{"content":[{"type":"text","text":"Looking up files"},{"type":"tool_use","id":"tu_1","name":"Read","input":{"file_path":"/tmp/example.md"}}]}}\\n\'\n'
        # Tool result
        'printf \'{"type":"user","message":{"content":[{"type":"tool_result","tool_use_id":"tu_1","content":"contents","is_error":false}]}}\\n\'\n'
        # Final result
        'printf \'{"type":"result","subtype":"success","result":"All good","total_cost_usd":0.001,"usage":{"input_tokens":1,"output_tokens":1}}\\n\'\n'
        "exit 0\n"
    )
    fake.chmod(0o755)

    import io
    stream = io.StringIO()
    emitter = EventEmitter(stream=stream, run_id="run-tools")
    runner = ClaudeRunner(claude_bin=str(fake), min_interval_s=0)
    result = runner.run("hello", workspace=tmp_path, emit=emitter, stage="tools_test", max_retries=0)
    assert result.exit_code == 0

    events = [json.loads(line) for line in stream.getvalue().splitlines()]
    types = [ev["type"] for ev in events]
    assert "claude_text" in types
    assert "claude_tool_call" in types
    assert "claude_tool_result" in types

    tool_call = next(ev for ev in events if ev["type"] == "claude_tool_call")
    assert tool_call["tool_name"] == "Read"
    assert "/tmp/example.md" in (tool_call.get("input_preview") or "")

    tool_result = next(ev for ev in events if ev["type"] == "claude_tool_result")
    assert tool_result["ok"] is True
    assert tool_result["tool_name"] == "Read"  # correlated via tool_use_id

    text_event = next(ev for ev in events if ev["type"] == "claude_text")
    assert "Looking up files" in (text_event.get("excerpt") or "")


def test_run_emits_subagent_event_for_task_tool(tmp_path: Path):
    """tool_use with name=='Task' becomes a claude_subagent event with subagent_label."""
    fake = tmp_path / "subagent-claude"
    fake.write_text(
        "#!/bin/bash\n"
        'printf \'{"type":"system","subtype":"init","session_id":"x","claude_code_version":"x","slash_commands":[]}\\n\'\n'
        'printf \'{"type":"assistant","message":{"content":[{"type":"tool_use","id":"tu_2","name":"Task","input":{"subagent_type":"explorer","description":"Search arXiv","prompt":"Find papers about LLM bias"}}]}}\\n\'\n'
        'printf \'{"type":"result","subtype":"success","result":"ok","total_cost_usd":0.001,"usage":{"input_tokens":1,"output_tokens":1}}\\n\'\n'
        "exit 0\n"
    )
    fake.chmod(0o755)

    import io
    stream = io.StringIO()
    emitter = EventEmitter(stream=stream, run_id="run-sub")
    runner = ClaudeRunner(claude_bin=str(fake), min_interval_s=0)
    runner.run("hello", workspace=tmp_path, emit=emitter, stage="sub_test", max_retries=0)

    events = [json.loads(line) for line in stream.getvalue().splitlines()]
    subagents = [ev for ev in events if ev["type"] == "claude_subagent"]
    assert len(subagents) == 1
    assert subagents[0]["subagent_label"] == "explorer"
    assert "LLM bias" in (subagents[0].get("prompt_preview") or "")
    # Should NOT also emit a generic tool_call for Task
    tool_calls = [ev for ev in events if ev["type"] == "claude_tool_call"]
    assert not any(ev.get("tool_name") == "Task" for ev in tool_calls)


def test_run_throttles_claude_text_events(tmp_path: Path, monkeypatch):
    """Many quick assistant text blocks → emit at most one claude_text per text_interval_s."""
    fake = tmp_path / "chatty-claude"
    fake.write_text(
        "#!/bin/bash\n"
        'printf \'{"type":"system","subtype":"init","session_id":"x","claude_code_version":"x","slash_commands":[]}\\n\'\n'
        'for i in $(seq 1 5); do\n'
        '  printf \'{"type":"assistant","message":{"content":[{"type":"text","text":"chunk %d"}]}}\\n\' "$i"\n'
        "done\n"
        'printf \'{"type":"result","subtype":"success","result":"ok","total_cost_usd":0.001,"usage":{"input_tokens":1,"output_tokens":1}}\\n\'\n'
        "exit 0\n"
    )
    fake.chmod(0o755)

    import io
    stream = io.StringIO()
    emitter = EventEmitter(stream=stream, run_id="run-chatty")
    runner = ClaudeRunner(claude_bin=str(fake), min_interval_s=0)
    runner.run("hello", workspace=tmp_path, emit=emitter, stage="chatty_test", max_retries=0)

    events = [json.loads(line) for line in stream.getvalue().splitlines()]
    text_events = [ev for ev in events if ev["type"] == "claude_text"]
    # 5 chunks fired within microseconds; throttle (10s default) should collapse to 1.
    assert len(text_events) == 1


def test_run_retries_idle_timeout_once_then_succeeds(tmp_path: Path):
    """First attempt fails with idle_timeout marker, second attempt succeeds; expect one claude_retry event."""
    counter_path = tmp_path / "attempt_counter"
    counter_path.write_text("0")
    flaky_then_ok = tmp_path / "flaky-then-ok-claude"
    flaky_then_ok.write_text(
        "#!/bin/bash\n"
        f'COUNTER="{counter_path}"\n'
        'N=$(cat "$COUNTER")\n'
        'N=$((N + 1))\n'
        'echo "$N" > "$COUNTER"\n'
        'printf \'{"type":"system","subtype":"init","session_id":"x","claude_code_version":"x","slash_commands":[]}\\n\'\n'
        'if [ "$N" -eq 1 ]; then\n'
        '  printf \'{"type":"result","subtype":"error","is_error":true,"result":"API Error: Stream idle timeout"}\\n\'\n'
        "  exit 1\n"
        "fi\n"
        'printf \'{"type":"result","subtype":"success","result":"All good","total_cost_usd":0.001,"usage":{"input_tokens":1,"output_tokens":1}}\\n\'\n'
        "exit 0\n"
    )
    flaky_then_ok.chmod(0o755)

    import io
    stream = io.StringIO()
    emitter = EventEmitter(stream=stream, run_id="run-retry")
    runner = ClaudeRunner(claude_bin=str(flaky_then_ok), min_interval_s=0)

    # Force backoff to zero so test runs fast
    import auto_research.claude_runner as crm
    original_policy = crm._RETRY_POLICY
    crm._RETRY_POLICY = {**original_policy, "idle_timeout": (1, (0.0,))}
    try:
        result = runner.run("hello", workspace=tmp_path, emit=emitter, stage="retry_test", max_retries=1)
    finally:
        crm._RETRY_POLICY = original_policy

    assert result.exit_code == 0
    assert result.transient_class is None
    assert counter_path.read_text().strip() == "2"

    events = [json.loads(line) for line in stream.getvalue().splitlines()]
    retries = [ev for ev in events if ev["type"] == "claude_retry"]
    assert len(retries) == 1
    assert retries[0]["transient_class"] == "idle_timeout"
    # Each attempt got its own trace dir
    dones = [ev for ev in events if ev["type"] == "claude_done"]
    assert len(dones) == 2
    assert dones[0]["trace_path"] != dones[1]["trace_path"]
    assert "_retry1" in dones[1]["trace_path"]
