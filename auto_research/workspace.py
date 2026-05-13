"""Workspace setup. Creates the directory layout the social-science-research plugin expects."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_ROOT.parent
TEMPLATES_DIR = REPO_ROOT / "templates"

# Per-workspace settings that enable the social-science-research plugin scoped to that folder.
PLUGIN_SETTINGS = {
    "enabledPlugins": {
        "social-science-research@felpix-research": True,
        "social-science-research@kevinli": True,
    }
}


def create_workspace(
    path: Path,
    field: str,
    author: str,
    project_name: str,
    institution: str = "",
) -> None:
    """Create a workspace directory ready to be driven by the plugin.

    Idempotent: re-running is safe and only creates missing pieces.
    """
    path = Path(path)
    if field not in ("econ", "polisci"):
        raise ValueError(f"field must be 'econ' or 'polisci', got {field!r}")

    # Directory skeleton
    for sub in (
        "references/papers",
        "quality_reports",
        "manuscripts",
        "scripts",
        "output/tables",
        "output/figures",
        "output/analysis",
        "output/diagnostics",
        ".claude",
    ):
        (path / sub).mkdir(parents=True, exist_ok=True)

    # Seed domain-profile.md from the matching template
    profile_dst = path / "references" / "domain-profile.md"
    if not profile_dst.exists():
        profile_src = TEMPLATES_DIR / f"domain-profile-{field}.md"
        if profile_src.exists():
            shutil.copy2(profile_src, profile_dst)
        else:
            profile_dst.write_text(f"# Domain Profile\n\n## Field\n{field}\n")

    # Seed CLAUDE.md
    claude_md = path / "CLAUDE.md"
    if not claude_md.exists():
        template = TEMPLATES_DIR / "project-claude-md.md"
        body = (
            template.read_text().format(
                project_name=project_name, author=author, institution=institution
            )
            if template.exists()
            else f"# {project_name}\n\n**Author:** {author}\n**Institution:** {institution}\n"
        )
        claude_md.write_text(body)

    # Empty bibliography (plugin's protect-files.sh prevents the model from editing it directly;
    # the engine will append to it from outside)
    bib = path / "Bibliography_base.bib"
    if not bib.exists():
        bib.touch()

    # Plugin enablement scoped to this workspace
    ensure_plugin_settings(path)


def ensure_plugin_settings(path: Path) -> None:
    """Merge required plugin enablement into a workspace settings.json."""
    settings_path = Path(path) / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    data: dict = {}
    if settings_path.exists():
        try:
            data = json.loads(settings_path.read_text())
        except json.JSONDecodeError:
            data = {}
    enabled = data.get("enabledPlugins")
    if not isinstance(enabled, dict):
        enabled = {}
    for plugin_id, value in PLUGIN_SETTINGS["enabledPlugins"].items():
        enabled[plugin_id] = value
    data["enabledPlugins"] = enabled
    settings_path.write_text(json.dumps(data, indent=2))


def write_state_initial(path: Path, budget_mode: str) -> None:
    """Convenience for the engine init step — defer to RunState if available."""
    from auto_research.state import RunState  # local import to avoid cycle

    state = RunState(workspace_path=str(path), budget_mode=budget_mode)
    state.save(path / "state.json")
