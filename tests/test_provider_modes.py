import json
from pathlib import Path

from auto_research.engine import main
from auto_research.runners.base import ProviderMode
from auto_research.runners.factory import provider_availability
from auto_research.state import RunState
from auto_research.workspace import create_workspace


def test_state_defaults_to_claude_code_cli_for_legacy_dict():
    state = RunState.from_dict({"workspace_path": "/tmp/ws", "budget_mode": "fast-and-dirty"})
    assert state.provider_mode == ProviderMode.CLAUDE_CODE_CLI.value
    assert state.provider_model_overrides == {}


def test_init_persists_provider_mode(tmp_path: Path):
    ws = tmp_path / "ws"
    rc = main(
        [
            "init",
            "--workspace",
            str(ws),
            "--field",
            "econ",
            "--author",
            "A",
            "--project-name",
            "P",
            "--mode",
            "fast-and-dirty",
            "--provider-mode",
            "openai_api",
        ]
    )
    assert rc == 0
    state = json.loads((ws / "state.json").read_text())
    assert state["provider_mode"] == "openai_api"


def test_provider_availability_reports_env_keys(tmp_path: Path, monkeypatch):
    fake_claude = tmp_path / "claude"
    fake_claude.write_text("#!/bin/sh\nexit 0\n")
    fake_claude.chmod(0o755)
    fake_codex = tmp_path / "codex"
    fake_codex.write_text("#!/bin/sh\nexit 0\n")
    fake_codex.chmod(0o755)
    plugin = tmp_path / "plugin"
    (plugin / ".codex-plugin").mkdir(parents=True)
    (plugin / ".codex-plugin" / "plugin.json").write_text("{}")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    payload = provider_availability(
        claude_bin=str(fake_claude),
        codex_bin=str(fake_codex),
        codex_plugin_source_path=str(plugin),
    )
    rows = {row["mode"]: row for row in payload["providers"]}
    assert rows["claude_code_cli"]["enabled"]
    assert rows["codex_cli"]["enabled"]
    assert rows["openai_api"]["enabled"]
    assert not rows["anthropic_api"]["enabled"]


def test_workspace_creates_codex_plugin_wiring(tmp_path: Path):
    plugin = tmp_path / "social-science-research-codex"
    (plugin / ".codex-plugin").mkdir(parents=True)
    (plugin / ".codex-plugin" / "plugin.json").write_text("{}")
    (plugin / ".codex").mkdir()
    (plugin / ".codex" / "hooks.json").write_text('{"hooks": {"SessionStart": []}}')
    ws = tmp_path / "ws"
    create_workspace(
        ws,
        field="econ",
        author="A",
        project_name="P",
        codex_plugin_source_path=plugin,
    )
    marketplace = json.loads((ws / ".agents" / "plugins" / "marketplace.json").read_text())
    assert marketplace["plugins"][0]["name"] == "social-science-research"
    assert (ws / ".codex" / "hooks.json").exists()
