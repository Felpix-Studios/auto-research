import json
from pathlib import Path

import pytest

from auto_research.workspace import create_workspace, ensure_plugin_settings


def test_create_workspace_creates_all_dirs(tmp_path: Path):
    create_workspace(tmp_path / "ws", field="econ", author="Test User", project_name="proj-1")
    ws = tmp_path / "ws"
    for sub in (
        "references/papers",
        "data/raw",
        "data/processed",
        "quality_reports",
        "manuscripts",
        "scripts",
        "scripts/ingest",
        "scripts/R",
        "scripts/python",
        "output/tables",
        "output/figures",
        "output/analysis",
        "output/diagnostics",
        ".claude",
    ):
        assert (ws / sub).is_dir(), sub


def test_create_workspace_seeds_files(tmp_path: Path):
    create_workspace(tmp_path / "ws", field="econ", author="Test", project_name="P", institution="MIT")
    ws = tmp_path / "ws"
    profile = (ws / "references" / "domain-profile.md").read_text()
    assert "Economics" in profile

    cmd = (ws / "CLAUDE.md").read_text()
    assert "P" in cmd
    assert "Test" in cmd
    assert "MIT" in cmd

    assert (ws / "Bibliography_base.bib").exists()
    assert (ws / ".claude" / "settings.json").exists()
    settings = json.loads((ws / ".claude" / "settings.json").read_text())
    assert "enabledPlugins" in settings
    assert settings["enabledPlugins"]["social-science-research@felpix-research"] is True
    assert settings["enabledPlugins"]["social-science-research@kevinli"] is True


def test_create_workspace_polisci(tmp_path: Path):
    create_workspace(tmp_path / "ws", field="polisci", author="A", project_name="P")
    assert "Political Science" in (tmp_path / "ws" / "references" / "domain-profile.md").read_text()


def test_create_workspace_sociology(tmp_path: Path):
    create_workspace(tmp_path / "ws", field="sociology", author="A", project_name="P")
    assert "Sociology" in (tmp_path / "ws" / "references" / "domain-profile.md").read_text()


def test_create_workspace_other_field_uses_generic_profile(tmp_path: Path):
    create_workspace(
        tmp_path / "ws",
        field="other",
        field_label="Urban Studies",
        author="A",
        project_name="P",
    )
    profile = (tmp_path / "ws" / "references" / "domain-profile.md").read_text()
    assert "Urban Studies" in profile
    assert "social-science research" in profile


def test_create_workspace_research_idea_seeds_context(tmp_path: Path):
    idea = "Do transit expansions change neighborhood business churn?"
    create_workspace(tmp_path / "ws", field="econ", author="A", project_name="P", research_idea=idea)
    ws = tmp_path / "ws"
    assert idea in (ws / "quality_reports" / "research_idea.md").read_text()
    assert "## Initial Research Idea" in (ws / "quality_reports" / "user_context.md").read_text()
    assert idea in (ws / "CLAUDE.md").read_text()


def test_create_workspace_rejects_unknown_field(tmp_path: Path):
    with pytest.raises(ValueError):
        create_workspace(tmp_path / "ws", field="biology", author="A", project_name="P")


def test_create_workspace_idempotent(tmp_path: Path):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    # Modify the seeded CLAUDE.md to check it's not overwritten
    cmd = ws / "CLAUDE.md"
    cmd.write_text("# custom\n")
    create_workspace(ws, field="econ", author="A", project_name="P")
    assert cmd.read_text() == "# custom\n"


def test_ensure_plugin_settings_merges_existing_settings(tmp_path: Path):
    ws = tmp_path / "ws"
    settings = ws / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"enabledPlugins": {"other@source": True}, "theme": "dark"}))

    ensure_plugin_settings(ws)

    data = json.loads(settings.read_text())
    assert data["theme"] == "dark"
    assert data["enabledPlugins"]["other@source"] is True
    assert data["enabledPlugins"]["social-science-research@felpix-research"] is True
    assert data["enabledPlugins"]["social-science-research@kevinli"] is True


def test_ensure_plugin_settings_grants_websearch(tmp_path: Path):
    """plugin_skill profile uses --setting-sources project,local, so workspace settings
    are the only place to grant WebSearch/WebFetch to subagents."""
    ws = tmp_path / "ws"
    ensure_plugin_settings(ws)
    data = json.loads((ws / ".claude" / "settings.json").read_text())
    allow = data["permissions"]["allow"]
    assert "WebSearch" in allow
    assert "WebFetch" in allow


def test_ensure_plugin_settings_preserves_user_allows(tmp_path: Path):
    ws = tmp_path / "ws"
    settings = ws / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(
        json.dumps(
            {
                "permissions": {"allow": ["Bash(echo *)"], "defaultMode": "acceptEdits"},
            }
        )
    )

    ensure_plugin_settings(ws)

    data = json.loads(settings.read_text())
    allow = data["permissions"]["allow"]
    assert "Bash(echo *)" in allow
    assert "WebSearch" in allow
    assert "WebFetch" in allow
    # No duplicates from rerunning
    ensure_plugin_settings(ws)
    data2 = json.loads(settings.read_text())
    assert data2["permissions"]["allow"].count("WebSearch") == 1
