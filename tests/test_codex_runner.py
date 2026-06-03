import json
from pathlib import Path

from auto_research.agent_routing import CODEX_54, CODEX_55
from auto_research.budget import SONNET_46
from auto_research.claude_profiles import plugin_skill
from auto_research.events import EventEmitter
from auto_research.plugin_bundle import resolve_plugin_bundle
from auto_research.runners.codex_cli import CodexCLIRunner


def _fake_codex(tmp_path: Path) -> Path:
    fake = tmp_path / "codex"
    fake.write_text(
        """#!/usr/bin/env python3
import json
import pathlib
import sys

args = sys.argv[1:]
prompt = sys.stdin.read()
pathlib.Path("seen_args.json").write_text(json.dumps(args))
pathlib.Path("seen_prompt.txt").write_text(prompt)
if "--output-last-message" in args:
    out = pathlib.Path(args[args.index("--output-last-message") + 1])
    out.write_text("done from codex")
print(json.dumps({"type": "item.completed", "item": {"id": "ws_1", "type": "web_search", "query": "example"}}))
print(json.dumps({"type": "item.completed", "item": {"id": "ws_1", "type": "web_search", "query": "example"}}))
print(json.dumps({"type": "turn.completed", "msg": {"content": "stream text"}, "usage": {"input_tokens": 1000, "cached_input_tokens": 200, "output_tokens": 20, "reasoning_output_tokens": 5}}))
        """
    )
    fake.chmod(0o755)
    return fake


def _fake_codex_with_live_events(tmp_path: Path) -> Path:
    fake = tmp_path / "codex-live"
    fake.write_text(
        """#!/usr/bin/env python3
import json
import pathlib
import sys

args = sys.argv[1:]
sys.stdin.read()
if "--output-last-message" in args:
    out = pathlib.Path(args[args.index("--output-last-message") + 1])
    out.write_text("done from live codex")
events = [
    {"type": "item.completed", "item": {"id": "msg_1", "type": "agent_message", "text": "Reading workspace"}},
    {"type": "item.completed", "item": {"id": "call_1", "type": "function_call", "name": "Read", "arguments": {"file_path": "notes.md"}}},
    {"type": "item.completed", "item": {"id": "out_1", "type": "function_call_output", "output": "ok"}},
    {"type": "item.completed", "item": {"id": "search_1", "type": "web_search", "query": "example data"}},
    {"type": "turn.completed", "msg": {"content": "finished"}, "usage": {"input_tokens": 50, "output_tokens": 5}},
]
for event in events:
    print(json.dumps(event), flush=True)
"""
    )
    fake.chmod(0o755)
    return fake


def test_codex_runner_rewrites_slash_prompt_and_reads_last_message(tmp_path: Path):
    fake = _fake_codex(tmp_path)
    runner = CodexCLIRunner(
        codex_bin=str(fake),
        budget_mode="fast-and-dirty",
        plugin_bundle_info=resolve_plugin_bundle("bundled"),
    )
    result = runner.run("/lit-review from spec", workspace=tmp_path, stage="lit_review", max_retries=0)
    assert result.exit_code == 0
    assert result.final_text == "done from codex"
    seen = (tmp_path / "seen_prompt.txt").read_text()
    assert "skills/lit-review/SKILL.md" in seen
    assert "Run the bundled Social Science Research skill `lit-review`" in seen
    assert "Arguments:" in seen
    args = json.loads((tmp_path / "seen_args.json").read_text())
    assert "--dangerously-bypass-approvals-and-sandbox" in args
    assert "--ask-for-approval" not in args
    assert args[args.index("--model") + 1] == CODEX_54
    assert args[args.index("--config") + 1] == 'model_reasoning_effort="medium"'
    assert result.tokens_in == 1000
    assert result.tokens_out == 20
    assert result.cache_read_tokens == 200
    assert result.reasoning_output_tokens == 5
    assert result.web_search_requests == 1
    assert result.cost_usd > 0
    assert result.cost_kind == "api_rate_estimate"
    assert result.billing_mode == "subscription"
    assert result.model_usage[CODEX_54]["inputTokens"] == 1000
    assert result.raw_model_usage["cached_input_tokens"] == 200


def test_codex_runner_streams_trace_and_live_activity(tmp_path: Path):
    fake = _fake_codex_with_live_events(tmp_path)
    emitter = EventEmitter(tmp_path / "events.jsonl", run_id="run-codex")
    runner = CodexCLIRunner(codex_bin=str(fake), budget_mode="fast-and-dirty")

    result = runner.run("hello", workspace=tmp_path, emit=emitter, stage="codex_live", max_retries=0)

    assert result.exit_code == 0
    assert result.final_text == "done from live codex"
    live = json.loads((tmp_path / "control" / "live_activity.json").read_text())
    assert live["active"] is False
    assert live["tool_calls"] == 2
    assert live["last_tool_name"] == "web_search"
    assert live["last_text_excerpt"] == "finished"

    streams = list((tmp_path / "traces" / "run-codex").glob("*/codex_stream.jsonl"))
    assert len(streams) == 1
    stream_lines = streams[0].read_text().splitlines()
    assert len(stream_lines) == 5
    assert any('"function_call"' in line for line in stream_lines)

    durable_events = [
        json.loads(line)
        for line in (tmp_path / "events.jsonl").read_text().splitlines()
    ]
    types = [event["type"] for event in durable_events]
    assert "claude_call_started" in types
    assert "claude_call_finished" in types
    assert "claude_progress" not in types
    finished = next(event for event in durable_events if event["type"] == "claude_call_finished")
    assert finished["tool_calls"] == 2
    assert finished["stream_path"].endswith("codex_stream.jsonl")


def test_codex_runner_routes_low_analysis_to_gpt54_xhigh(tmp_path: Path):
    fake = _fake_codex(tmp_path)
    runner = CodexCLIRunner(
        codex_bin=str(fake),
        budget_mode="fast-and-dirty",
    )
    result = runner.run("analyze", workspace=tmp_path, stage="analysis_r1", profile="plugin_analysis", max_retries=0)
    assert result.exit_code == 0
    args = json.loads((tmp_path / "seen_args.json").read_text())
    assert args[args.index("--model") + 1] == CODEX_54
    assert args[args.index("--config") + 1] == 'model_reasoning_effort="xhigh"'


def test_codex_runner_routes_medium_analysis_to_gpt55_xhigh(tmp_path: Path):
    fake = _fake_codex(tmp_path)
    runner = CodexCLIRunner(
        codex_bin=str(fake),
        budget_mode="caffeinated-post-doc",
    )
    result = runner.run("analyze", workspace=tmp_path, stage="analysis_r1", profile="plugin_analysis", max_retries=0)
    assert result.exit_code == 0
    args = json.loads((tmp_path / "seen_args.json").read_text())
    assert args[args.index("--model") + 1] == CODEX_55
    assert args[args.index("--config") + 1] == 'model_reasoning_effort="xhigh"'


def test_codex_runner_model_override_keeps_route_effort(tmp_path: Path):
    fake = _fake_codex(tmp_path)
    runner = CodexCLIRunner(
        codex_bin=str(fake),
        budget_mode="fast-and-dirty",
        model_overrides={"codex_model": "custom-codex"},
    )
    result = runner.run("analyze", workspace=tmp_path, stage="analysis_r1", profile="plugin_analysis", max_retries=0)
    assert result.exit_code == 0
    args = json.loads((tmp_path / "seen_args.json").read_text())
    assert args[args.index("--model") + 1] == "custom-codex"
    assert args[args.index("--config") + 1] == 'model_reasoning_effort="xhigh"'


def test_codex_runner_normalizes_claude_profile_models_to_codex_defaults():
    runner = CodexCLIRunner(
        plugin_model="gpt-5.5",
        reasoning_efforts={"plugin_skill": "medium"},
    )
    profile = runner.profile(plugin_skill(SONNET_46))
    assert profile.name == "plugin_skill"
    assert profile.model == "gpt-5.5"
    assert profile.reasoning_effort == "medium"


def test_codex_inspect_startup_requires_workspace_plugin(tmp_path: Path):
    fake = _fake_codex(tmp_path)
    runner = CodexCLIRunner(codex_bin=str(fake))
    missing = runner.inspect_startup(tmp_path)
    assert missing.exit_code == 1
    manifest = tmp_path / ".auto_research" / "plugin" / "social-science-research" / ".codex-plugin"
    manifest.mkdir(parents=True)
    (manifest / "plugin.json").write_text("{}")
    ok = runner.inspect_startup(tmp_path)
    assert ok.exit_code == 0
    assert "social-science-research:lit-review" in (ok.slash_commands or [])
