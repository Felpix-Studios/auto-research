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
    assert state.plugin_source_mode == "bundled"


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
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    payload = provider_availability(
        claude_bin=str(fake_claude),
        codex_bin=str(fake_codex),
    )
    rows = {row["mode"]: row for row in payload["providers"]}
    assert rows["claude_code_cli"]["enabled"]
    assert rows["codex_cli"]["enabled"]
    assert rows["openai_api"]["enabled"]
    assert not rows["anthropic_api"]["enabled"]
    assert payload["plugin_source_mode"] == "bundled"
    assert payload["plugin_version"] == "1.0.4"


def test_workspace_materializes_bundled_plugin_wiring(tmp_path: Path):
    ws = tmp_path / "ws"
    create_workspace(
        ws,
        field="econ",
        author="A",
        project_name="P",
    )
    marketplace = json.loads((ws / ".agents" / "plugins" / "marketplace.json").read_text())
    assert marketplace["plugins"][0]["name"] == "social-science-research"
    assert marketplace["plugins"][0]["source"]["path"] == "./.auto_research/plugin/social-science-research"
    assert (ws / ".codex" / "hooks.json").exists()
    assert (ws / ".auto_research" / "plugin" / "social-science-research" / ".claude-plugin" / "plugin.json").exists()
    assert (ws / ".auto_research" / "plugin" / "social-science-research" / ".codex-plugin" / "plugin.json").exists()
    manifest = json.loads((ws / ".auto_research" / "plugin" / "manifest.json").read_text())
    assert manifest["source_mode"] == "bundled"
