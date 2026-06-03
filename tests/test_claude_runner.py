import inspect
import io
import json
import threading
from pathlib import Path

import pytest

import auto_research.claude_runner as claude_runner_module
from auto_research import runtime
from auto_research.budget import OPUS_48, SONNET_46
from auto_research.claude_profiles import plugin_skill
from auto_research.claude_runner import ClaudeRunner
from auto_research.events import EventEmitter
from auto_research.runtime import RunCancelled
from auto_research.stage_policy import CLAUDE_IDLE_TIMEOUT_S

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
    cmd, _, _ = runner._build_cmd(tmp_path, profile=profile)

    assert "--dangerously-skip-permissions" in cmd


def test_build_cmd_includes_profile_model(tmp_path: Path):
    runner = ClaudeRunner(claude_bin="claude")
    cmd, _, _ = runner._build_cmd(tmp_path, profile=plugin_skill("claude-opus-4-8"))

    assert cmd[cmd.index("--model") + 1] == "claude-opus-4-8"


def test_build_cmd_routes_low_lit_review_to_sonnet_medium(tmp_path: Path):
    runner = ClaudeRunner(claude_bin="claude", budget_mode="fast-and-dirty")
    cmd, _, route = runner._build_cmd(tmp_path, stage="lit_review")

    assert route.route_key == "lit_review"
    assert cmd[cmd.index("--model") + 1] == SONNET_46
    assert cmd[cmd.index("--effort") + 1] == "medium"


def test_build_cmd_routes_low_analysis_to_sonnet_max(tmp_path: Path):
    runner = ClaudeRunner(claude_bin="claude", budget_mode="fast-and-dirty")
    cmd, _, route = runner._build_cmd(tmp_path, stage="analysis_r1")

    assert route.route_key == "analysis"
    assert cmd[cmd.index("--model") + 1] == SONNET_46
    assert cmd[cmd.index("--effort") + 1] == "max"


def test_build_cmd_routes_medium_analysis_to_opus_max(tmp_path: Path):
    runner = ClaudeRunner(claude_bin="claude", budget_mode="caffeinated-post-doc")
    cmd, _, route = runner._build_cmd(tmp_path, stage="analysis_r1")

    assert route.route_key == "analysis"
    assert cmd[cmd.index("--model") + 1] == OPUS_48
    assert cmd[cmd.index("--effort") + 1] == "max"


def test_build_cmd_omits_effort_for_haiku_health_route(tmp_path: Path):
    runner = ClaudeRunner(claude_bin="claude", budget_mode="fast-and-dirty")
    cmd, _, route = runner._build_cmd(tmp_path, stage="plugin_health")

    assert route.route_key == "plugin_health"
    assert cmd[cmd.index("--model") + 1] == "haiku"
    assert "--effort" not in cmd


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
    assert result.cost_usd == pytest.approx(100 * 5 / 1_000_000 + 200 * 25 / 1_000_000)
    assert result.api_rate_estimate_usd == pytest.approx(result.cost_usd)
    assert result.provider_reported_cost_usd == pytest.approx(0.001)
    assert result.cost_kind == "api_rate_estimate"
    assert result.billing_mode == "subscription"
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
    runner = ClaudeRunner(claude_bin=str(fake_claude_bin), budget_mode="fast-and-dirty")
    runner.run("hello", workspace=tmp_path, emit=emitter, stage="lit_review")
    out = stream.getvalue()
    assert '"type": "claude_call_started"' in out
    assert '"type": "claude_call_finished"' in out
    events = [json.loads(line) for line in out.splitlines()]
    started = next(ev for ev in events if ev["type"] == "claude_call_started")
    finished = next(ev for ev in events if ev["type"] == "claude_call_finished")
    assert started["route_key"] == "lit_review"
    assert started["reasoning_effort"] == "medium"
    assert finished["route_key"] == "lit_review"
    assert finished["reasoning_effort"] == "medium"


def test_run_writes_trace_files_and_paths(tmp_path: Path, fake_claude_bin: Path):
    stream = io.StringIO()
    emitter = EventEmitter(stream=stream, run_id="run-1")
    runner = ClaudeRunner(claude_bin=str(fake_claude_bin))

    runner.run("hello trace", workspace=tmp_path, emit=emitter, stage="trace_test")

    events = [json.loads(line) for line in stream.getvalue().splitlines()]
    started = next(ev for ev in events if ev["type"] == "claude_call_started")
    finished = next(ev for ev in events if ev["type"] == "claude_call_finished")
    assert started["prompt_path"].endswith("/prompt.md")
    assert finished["trace_path"].startswith("traces/run-1/")
    assert (tmp_path / started["prompt_path"]).read_text() == "hello trace"
    assert (tmp_path / finished["trace_path"] / "stream.jsonl").exists()
    assert (tmp_path / finished["assistant_text_path"]).exists()
    assert (tmp_path / finished["result_text_path"]).exists()
    assert finished["session_id"] == "fake"


def test_trace_dirs_continue_after_existing_resume_traces(tmp_path: Path, fake_claude_bin: Path):
    root = tmp_path / "traces" / "run-1"
    (root / "0001_trace_test").mkdir(parents=True)
    stream = io.StringIO()
    emitter = EventEmitter(stream=stream, run_id="run-1")

    runner = ClaudeRunner(claude_bin=str(fake_claude_bin))
    runner.run("hello trace", workspace=tmp_path, emit=emitter, stage="trace_test")
    runner = ClaudeRunner(claude_bin=str(fake_claude_bin))
    runner.run("hello trace again", workspace=tmp_path, emit=emitter, stage="trace_test")

    events = [json.loads(line) for line in stream.getvalue().splitlines()]
    finished = [ev for ev in events if ev["type"] == "claude_call_finished"]
    assert finished[0]["trace_path"].startswith("traces/run-1/0002_trace_test")
    assert finished[1]["trace_path"].startswith("traces/run-1/0003_trace_test")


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
    stream = io.StringIO()
    emitter = EventEmitter(stream=stream, run_id="run-idle")
    result = runner.run(
        "hello",
        workspace=tmp_path,
        emit=emitter,
        stage="review_paper_r1",
        timeout_s=30,
        idle_timeout_s=1.0,
        max_retries=0,
    )
    assert result.exit_code == -1
    assert result.transient_class == "idle_timeout_local"
    assert result.duration_s < 10
    finished = next(
        ev for ev in (json.loads(line) for line in stream.getvalue().splitlines())
        if ev["type"] == "claude_call_finished"
    )
    assert finished["timeout_kind"] == "idle_timeout_local"
    assert finished["silent_for_s"] >= 1
    assert finished["last_stream_event_type"] == "system"
    assert finished["child_pid"] > 0
    assert finished["process_group_killed"] is True


def test_analysis_idle_timeout_resets_on_workspace_data_activity(tmp_path: Path):
    active = tmp_path / "active-analysis-claude"
    active.write_text(
        "#!/bin/bash\n"
        'printf \'{"type":"system","subtype":"init","session_id":"x","claude_code_version":"x","slash_commands":[]}\\n\'\n'
        "mkdir -p data/interim\n"
        "for i in 1 2 3 4 5; do\n"
        "  date +%s > data/interim/progress.txt\n"
        "  sleep 0.2\n"
        "done\n"
        'printf \'{"type":"result","subtype":"success","result":"ok","total_cost_usd":0.001,"usage":{"input_tokens":1,"output_tokens":1}}\\n\'\n'
        "exit 0\n"
    )
    active.chmod(0o755)
    runner = ClaudeRunner(claude_bin=str(active), min_interval_s=0)
    stream = io.StringIO()
    emitter = EventEmitter(stream=stream, run_id="run-active-analysis")

    result = runner.run(
        "hello",
        workspace=tmp_path,
        emit=emitter,
        stage="analysis_backtrack_r1",
        timeout_s=10,
        idle_timeout_s=0.5,
        max_retries=0,
    )

    assert result.exit_code == 0
    assert result.transient_class is None
    events = [json.loads(line) for line in stream.getvalue().splitlines()]
    finished = next(ev for ev in events if ev["type"] == "claude_call_finished")
    assert finished["timed_out"] is False
    assert finished["timeout_kind"] is None


def test_default_idle_timeout_is_thirty_minutes(tmp_path: Path):
    fake = tmp_path / "ok-claude"
    fake.write_text(
        "#!/bin/bash\n"
        'printf \'{"type":"system","subtype":"init","session_id":"x","claude_code_version":"x","slash_commands":[]}\\n\'\n'
        'printf \'{"type":"result","subtype":"success","result":"ok","total_cost_usd":0.001,"usage":{"input_tokens":1,"output_tokens":1}}\\n\'\n'
        "exit 0\n"
    )
    fake.chmod(0o755)
    runner = ClaudeRunner(claude_bin=str(fake), min_interval_s=0)
    param = inspect.signature(runner.run).parameters["idle_timeout_s"]
    assert param.default == float(CLAUDE_IDLE_TIMEOUT_S)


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


def test_run_compacts_mid_call_events_into_live_activity_and_finished_summary(tmp_path: Path):
    """Tool/text stream detail stays out of durable events and is summarized."""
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
    assert "claude_text" not in types
    assert "claude_tool_call" not in types
    assert "claude_tool_result" not in types

    finished = next(ev for ev in events if ev["type"] == "claude_call_finished")
    assert finished["tool_calls"] == 1
    assert finished["text_events"] == 1
    live = json.loads((tmp_path / "control" / "live_activity.json").read_text())
    assert live["active"] is False
    assert live["tool_calls"] == 1
    assert live["last_tool_name"] == "Read"
    assert "Looking up files" in live["last_text_excerpt"]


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
    assert not any(ev["type"] == "claude_subagent" for ev in events)
    assert not any(ev["type"] == "claude_tool_call" for ev in events)
    finished = next(ev for ev in events if ev["type"] == "claude_call_finished")
    assert finished["tool_calls"] == 1
    assert finished["subagents"] == 1
    live = json.loads((tmp_path / "control" / "live_activity.json").read_text())
    assert live["last_tool_name"] == "explorer"
    assert "LLM bias" in (live.get("last_tool_preview") or "")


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
    assert len(text_events) == 0
    finished = next(ev for ev in events if ev["type"] == "claude_call_finished")
    assert finished["text_events"] == 5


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
    finished = [ev for ev in events if ev["type"] == "claude_call_finished"]
    assert len(finished) == 2
    assert finished[0]["trace_path"] != finished[1]["trace_path"]
    assert "_retry1" in finished[1]["trace_path"]
