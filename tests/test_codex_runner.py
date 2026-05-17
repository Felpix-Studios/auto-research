import json
from pathlib import Path

from auto_research.budget import SONNET_46
from auto_research.claude_profiles import plugin_skill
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
print(json.dumps({"msg": {"content": "stream text"}, "usage": {"input_tokens": 1, "output_tokens": 2}}))
"""
    )
    fake.chmod(0o755)
    return fake


def test_codex_runner_rewrites_slash_prompt_and_reads_last_message(tmp_path: Path):
    fake = _fake_codex(tmp_path)
    runner = CodexCLIRunner(
        codex_bin=str(fake),
        plugin_model="gpt-5.5",
        reasoning_efforts={"plugin_skill": "low"},
    )
    result = runner.run("/lit-review from spec", workspace=tmp_path, max_retries=0)
    assert result.exit_code == 0
    assert result.final_text == "done from codex"
    seen = (tmp_path / "seen_prompt.txt").read_text()
    assert "$lit-review" in seen
    assert "Arguments:" in seen
    args = json.loads((tmp_path / "seen_args.json").read_text())
    assert args[args.index("--model") + 1] == "gpt-5.5"
    assert args[args.index("--config") + 1] == 'model_reasoning_effort="low"'


def test_codex_runner_passes_analysis_reasoning_effort(tmp_path: Path):
    fake = _fake_codex(tmp_path)
    runner = CodexCLIRunner(
        codex_bin=str(fake),
        analysis_model="gpt-5.5",
        reasoning_efforts={"plugin_skill": "medium", "plugin_analysis": "high"},
    )
    result = runner.run("analyze", workspace=tmp_path, profile="plugin_analysis", max_retries=0)
    assert result.exit_code == 0
    args = json.loads((tmp_path / "seen_args.json").read_text())
    assert args[args.index("--model") + 1] == "gpt-5.5"
    assert args[args.index("--config") + 1] == 'model_reasoning_effort="high"'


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
    runner = CodexCLIRunner(codex_bin="unused")
    missing = runner.inspect_startup(tmp_path)
    assert missing.exit_code == 1
    manifest = tmp_path / "plugins" / "social-science-research" / ".codex-plugin"
    manifest.mkdir(parents=True)
    (manifest / "plugin.json").write_text("{}")
    ok = runner.inspect_startup(tmp_path)
    assert ok.exit_code == 0
    assert "social-science-research:lit-review" in (ok.slash_commands or [])
