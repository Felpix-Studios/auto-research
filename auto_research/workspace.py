"""Workspace setup. Creates the directory layout the social-science-research plugin expects."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

PACKAGE_ROOT = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_ROOT.parent
TEMPLATES_DIR = REPO_ROOT / "templates"
DEFAULT_CODEX_PLUGIN_SOURCE = Path("/Users/kevin/Developer/2026/social-science-research-codex")

# Per-workspace settings that enable the social-science-research plugin scoped to that folder.
PLUGIN_SETTINGS = {
    "enabledPlugins": {
        "social-science-research@felpix-research": True,
        "social-science-research@kevinli": True,
    }
}

# Tools the engine's claude subprocesses need granted at the workspace level. plugin_skill
# invocations use --setting-sources project,local, which excludes the user's global file —
# so without these, plugin subagents (Explorer/Librarian/etc.) cannot reach WebSearch.
REQUIRED_PERMISSIONS_ALLOW = ["WebSearch", "WebFetch"]

FIELD_LABELS = {
    "econ": "Economics",
    "polisci": "Political Science",
    "sociology": "Sociology",
}
SUPPORTED_FIELDS = set(FIELD_LABELS) | {"other"}


def create_workspace(
    path: Path,
    field: str,
    author: str,
    project_name: str,
    institution: str = "",
    field_label: str = "",
    research_idea: str = "",
    codex_plugin_source_path: str | Path | None = None,
) -> None:
    """Create a workspace directory ready to be driven by the plugin.

    Idempotent: re-running is safe and only creates missing pieces.
    """
    path = Path(path)
    if field not in SUPPORTED_FIELDS:
        raise ValueError(f"field must be one of econ, polisci, sociology, other; got {field!r}")
    effective_field_label = field_label.strip() if field == "other" else FIELD_LABELS[field]
    if field == "other" and not effective_field_label:
        raise ValueError("field_label is required when field is 'other'")
    research_idea = research_idea.strip()

    # Directory skeleton
    for sub in (
        "references/papers",
        "quality_reports",
        "manuscripts",
        "scripts",
        "scripts/R",
        "scripts/python",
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
        if field == "other":
            profile_dst.write_text(_generic_domain_profile(effective_field_label))
        else:
            profile_src = TEMPLATES_DIR / f"domain-profile-{field}.md"
            if profile_src.exists():
                shutil.copy2(profile_src, profile_dst)
            else:
                profile_dst.write_text(f"# Domain Profile\n\n## Field\n{effective_field_label}\n")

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
    if research_idea:
        _append_once(
            claude_md,
            "## Initial Research Idea",
            research_idea,
        )
        _write_initial_research_idea(path, research_idea)

    # Empty bibliography (plugin's protect-files.sh prevents the model from editing it directly;
    # the engine will append to it from outside)
    bib = path / "Bibliography_base.bib"
    if not bib.exists():
        bib.touch()

    # Plugin enablement scoped to this workspace
    ensure_plugin_settings(path)
    ensure_codex_plugin_settings(path, codex_plugin_source_path)


def ensure_plugin_settings(path: Path) -> None:
    """Merge required plugin enablement and tool permissions into a workspace settings.json."""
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

    permissions = data.get("permissions")
    if not isinstance(permissions, dict):
        permissions = {}
    allow = permissions.get("allow")
    if not isinstance(allow, list):
        allow = []
    existing_allow = [str(x) for x in allow]
    seen = set(existing_allow)
    for entry in REQUIRED_PERMISSIONS_ALLOW:
        if entry not in seen:
            existing_allow.append(entry)
            seen.add(entry)
    permissions["allow"] = existing_allow
    data["permissions"] = permissions

    settings_path.write_text(json.dumps(data, indent=2))


def ensure_codex_plugin_settings(
    path: Path,
    codex_plugin_source_path: str | Path | None = None,
) -> None:
    """Create repo-scoped Codex plugin wiring for the Social Science Research plugin."""
    path = Path(path)
    source = Path(codex_plugin_source_path or DEFAULT_CODEX_PLUGIN_SOURCE).expanduser()
    plugin_link = path / "plugins" / "social-science-research"
    plugin_link.parent.mkdir(parents=True, exist_ok=True)
    if not plugin_link.exists():
        try:
            plugin_link.symlink_to(source, target_is_directory=True)
        except OSError:
            # Filesystems that disallow symlinks can still use the marketplace path
            # if the user has placed the plugin directory manually.
            pass

    marketplace_path = path / ".agents" / "plugins" / "marketplace.json"
    marketplace_path.parent.mkdir(parents=True, exist_ok=True)
    marketplace = _read_json_object(marketplace_path) or {
        "name": "felpix-research-repo",
        "interface": {"displayName": "Felpix Research (Project)"},
        "plugins": [],
    }
    marketplace.setdefault("name", "felpix-research-repo")
    interface = marketplace.get("interface")
    if not isinstance(interface, dict):
        interface = {}
    interface.setdefault("displayName", "Felpix Research (Project)")
    marketplace["interface"] = interface
    plugins = marketplace.get("plugins")
    if not isinstance(plugins, list):
        plugins = []
    entry = {
        "name": "social-science-research",
        "source": {"source": "local", "path": "./plugins/social-science-research"},
        "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
        "category": "Productivity",
    }
    plugins = [p for p in plugins if not (isinstance(p, dict) and p.get("name") == entry["name"])]
    plugins.append(entry)
    marketplace["plugins"] = plugins
    marketplace_path.write_text(json.dumps(marketplace, indent=2, sort_keys=True) + "\n")

    hooks_src = source / ".codex" / "hooks.json"
    hooks_dst = path / ".codex" / "hooks.json"
    hooks_dst.parent.mkdir(parents=True, exist_ok=True)
    if hooks_src.exists():
        src = _read_json_object(hooks_src)
        dst = _read_json_object(hooks_dst) or {}
        merged = _merge_hooks(dst, src or {})
        hooks_dst.write_text(json.dumps(merged, indent=2, sort_keys=True) + "\n")
    elif not hooks_dst.exists():
        hooks_dst.write_text(json.dumps({"hooks": {}}, indent=2, sort_keys=True) + "\n")


def write_state_initial(
    path: Path,
    budget_mode: str,
    research_idea: str | None = None,
    provider_mode: str = "claude_code_cli",
) -> None:
    """Convenience for the engine init step — defer to RunState if available."""
    from auto_research.state import RunState  # local import to avoid cycle

    state = RunState(
        workspace_path=str(path),
        budget_mode=budget_mode,
        research_idea=(research_idea or "").strip() or None,
        provider_mode=provider_mode,
    )
    state.save(path / "state.json")


def _generic_domain_profile(field_label: str) -> str:
    return f"""# Domain Profile

## Field
{field_label}

## Research Orientation
- Treat the project as social-science research unless the user supplied more specific disciplinary guidance.
- Prioritize clear research questions, transparent assumptions, credible comparison groups, and reproducible evidence.
- Distinguish empirical claims from theoretical or interpretive claims.

## Methods To Consider
- Literature synthesis and gap mapping.
- Descriptive evidence, causal inference, qualitative comparison, survey evidence, or mixed methods as appropriate.
- Robustness checks that directly address alternative explanations.

## Standards
- Define constructs precisely.
- Make scope conditions explicit.
- Report data limitations and identification threats plainly.
"""


def _write_initial_research_idea(path: Path, research_idea: str) -> None:
    idea_path = path / "quality_reports" / "research_idea.md"
    idea_path.parent.mkdir(parents=True, exist_ok=True)
    idea_path.write_text(f"# Research Idea\n\n{research_idea}\n")

    context_path = path / "quality_reports" / "user_context.md"
    _append_once(context_path, "## Initial Research Idea", research_idea, prefix="# User Context\n")


def _append_once(path: Path, heading: str, body: str, prefix: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text() if path.exists() else prefix
    if heading in existing:
        return
    sep = "\n\n" if existing.strip() else ""
    path.write_text(existing.rstrip() + sep + heading + "\n\n" + body.strip() + "\n")


def _read_json_object(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _merge_hooks(dst: dict[str, Any], src: dict[str, Any]) -> dict[str, Any]:
    out = dict(dst)
    src_hooks = src.get("hooks")
    if not isinstance(src_hooks, dict):
        return out
    dst_hooks = out.get("hooks")
    if not isinstance(dst_hooks, dict):
        dst_hooks = {}
    for hook_name, src_entries in src_hooks.items():
        if not isinstance(src_entries, list):
            continue
        current = dst_hooks.get(hook_name)
        if not isinstance(current, list):
            current = []
        current_text = {json.dumps(item, sort_keys=True) for item in current if isinstance(item, dict)}
        for entry in src_entries:
            if not isinstance(entry, dict):
                continue
            key = json.dumps(entry, sort_keys=True)
            if key not in current_text:
                current.append(entry)
                current_text.add(key)
        dst_hooks[hook_name] = current
    out["hooks"] = dst_hooks
    return out
