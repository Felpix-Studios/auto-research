"""Resolve and materialize the bundled Social Science Research plugin."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

PACKAGE_ROOT = Path(__file__).resolve().parent
BUNDLED_PLUGIN_NAME = "social-science-research"
BUNDLED_PLUGIN_DIR = PACKAGE_ROOT / "bundled_plugins" / BUNDLED_PLUGIN_NAME
DEFAULT_INSTALLED_PLUGIN_SOURCE = Path.home() / "Developer/2026/social-science-research"
MANAGED_WORKSPACE_PLUGIN_ROOT = Path(".auto_research/plugin/social-science-research")
WORKSPACE_PLUGIN_MANIFEST = Path(".auto_research/plugin/manifest.json")


class PluginSourceMode(StrEnum):
    BUNDLED = "bundled"
    INSTALLED = "installed"


@dataclass(frozen=True)
class PluginBundleIssue:
    severity: str
    code: str
    message: str
    path: str | None = None


@dataclass(frozen=True)
class PluginBundleInfo:
    name: str
    version: str
    root: Path
    source_mode: PluginSourceMode
    tree_hash: str
    manifest_path: Path
    canonical_provider: str
    requested_source_mode: PluginSourceMode | None = None
    fallback_reason: str | None = None


@dataclass(frozen=True)
class StagePluginContext:
    stage: str
    skill_paths: list[str]
    agent_paths: list[str]
    rule_paths: list[str]
    reference_paths: list[str]
    template_paths: list[str]
    prompt_text: str


STAGE_PLUGIN_MAP: dict[str, list[str]] = {
    "lit_review": ["skills/lit-review/SKILL.md", "agents/librarian.md"],
    "data_finder": [
        "skills/data-finder/SKILL.md",
        "agents/explorer.md",
        "agents/explorer-critic.md",
    ],
    "data_finder_backtrack": [
        "skills/data-finder/SKILL.md",
        "agents/explorer.md",
        "agents/explorer-critic.md",
    ],
    "analysis_loop": [
        "skills/data-analysis/SKILL.md",
        "skills/data-analysis/references/ingest-recipes.md",
        "skills/data-analysis/references/identification-r.md",
        "skills/data-analysis/references/identification-py.md",
        "skills/data-analysis/templates/analysis-script.R",
        "skills/data-analysis/templates/analysis-script.py",
        "skills/review-r/SKILL.md",
        "rules/r-code-conventions.md",
        "rules/analysis-verification.md",
        "agents/r-reviewer.md",
        "agents/verifier.md",
    ],
    "review_r": [
        "skills/review-r/SKILL.md",
        "rules/r-code-conventions.md",
        "rules/analysis-verification.md",
        "agents/r-reviewer.md",
        "agents/verifier.md",
    ],
    "review_py": [
        "skills/data-analysis/SKILL.md",
        "skills/data-analysis/references/identification-py.md",
        "skills/data-analysis/templates/analysis-script.py",
        "rules/analysis-verification.md",
        "rules/quality-gates.md",
        "agents/verifier.md",
    ],
    "draft": ["skills/write-paper/SKILL.md", "rules/quality-gates.md"],
    "quality_gate": ["skills/quality-gate/SKILL.md", "agents/verifier.md"],
    "review_paper": [
        "skills/review-paper/SKILL.md",
        "agents/domain-reviewer.md",
        "agents/adversarial-reviewer.md",
        "agents/fresh-eyes-reviewer.md",
    ],
    "revise_paper": ["skills/revise-paper/SKILL.md"],
    "proofread": ["skills/proofread/SKILL.md", "agents/proofreader.md"],
    "validate_bib": ["skills/validate-bib/SKILL.md"],
}

REQUIRED_BUNDLE_PATHS = (
    ".claude-plugin/plugin.json",
    ".claude-plugin/marketplace.json",
    "skills/data-finder/SKILL.md",
    "skills/data-analysis/SKILL.md",
    "skills/data-analysis/references/ingest-recipes.md",
    "skills/data-analysis/references/identification-r.md",
    "skills/data-analysis/references/identification-py.md",
    "skills/data-analysis/templates/analysis-script.R",
    "skills/data-analysis/templates/analysis-script.py",
    "skills/review-r/SKILL.md",
    "skills/write-paper/SKILL.md",
    "agents/librarian.md",
    "agents/explorer.md",
    "agents/r-reviewer.md",
    "agents/verifier.md",
    "rules/r-code-conventions.md",
    "rules/analysis-verification.md",
    "hooks/hooks.json",
    "templates/session-log.md",
    "README.md",
    "LICENSE",
)

_HASH_EXCLUDED_NAMES = {".DS_Store", "auto_research_bundle.json"}
_COPY_EXCLUDED_NAMES = {
    ".git",
    ".DS_Store",
    "quality_reports",
    "manuscripts",
    "output",
    "scripts",
    "skills-eval-workspace",
    "__pycache__",
}


def bundled_plugin_root() -> Path:
    override = os.environ.get("AUTO_RESEARCH_PLUGIN_BUNDLE_ROOT", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return BUNDLED_PLUGIN_DIR.resolve()


def installed_plugin_default_path() -> Path:
    override = os.environ.get("AUTO_RESEARCH_INSTALLED_PLUGIN_PATH", "").strip()
    if override:
        return Path(override).expanduser()
    deprecated = os.environ.get("AUTO_RESEARCH_CODEX_PLUGIN_PATH", "").strip()
    if deprecated:
        return Path(deprecated).expanduser()
    return DEFAULT_INSTALLED_PLUGIN_SOURCE


def resolve_plugin_bundle(
    mode: str | PluginSourceMode | None = PluginSourceMode.BUNDLED,
    installed_path: str | Path | None = None,
) -> PluginBundleInfo:
    requested = _normalize_mode(mode)
    if requested == PluginSourceMode.INSTALLED:
        candidate = Path(installed_path or installed_plugin_default_path()).expanduser()
        if _looks_like_plugin_root(candidate):
            return _bundle_info(candidate, PluginSourceMode.INSTALLED, requested)
        fallback = _bundle_info(
            bundled_plugin_root(),
            PluginSourceMode.BUNDLED,
            requested,
            fallback_reason=f"installed plugin missing: {candidate}",
        )
        return fallback
    return _bundle_info(bundled_plugin_root(), PluginSourceMode.BUNDLED, requested)


def compute_plugin_tree_hash(root: str | Path) -> str:
    root = Path(root).expanduser().resolve()
    h = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        rel_path = path.relative_to(root)
        rel = rel_path.as_posix()
        if path.name in _HASH_EXCLUDED_NAMES or any(part in _COPY_EXCLUDED_NAMES for part in rel_path.parts):
            continue
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update(path.read_bytes())
        h.update(b"\0")
    return h.hexdigest()


def validate_plugin_bundle(root: str | Path) -> list[PluginBundleIssue]:
    root = Path(root).expanduser()
    issues: list[PluginBundleIssue] = []
    if not root.exists():
        return [
            PluginBundleIssue(
                "error",
                "missing_root",
                f"plugin bundle root does not exist: {root}",
                str(root),
            )
        ]
    for rel in REQUIRED_BUNDLE_PATHS:
        if not (root / rel).exists():
            issues.append(
                PluginBundleIssue(
                    "error",
                    "missing_required_path",
                    f"missing required plugin path: {rel}",
                    rel,
                )
            )
    manifest = _read_json(root / ".claude-plugin" / "plugin.json")
    if not isinstance(manifest, dict):
        issues.append(
            PluginBundleIssue(
                "error",
                "invalid_manifest",
                "plugin manifest is missing or is not a JSON object",
                ".claude-plugin/plugin.json",
            )
        )
    elif manifest.get("name") != BUNDLED_PLUGIN_NAME:
        issues.append(
            PluginBundleIssue(
                "error",
                "unexpected_plugin_name",
                f"expected plugin name {BUNDLED_PLUGIN_NAME!r}, got {manifest.get('name')!r}",
                ".claude-plugin/plugin.json",
            )
        )
    return issues


def materialize_plugin_for_workspace(workspace: str | Path, bundle: PluginBundleInfo) -> Path:
    workspace = Path(workspace).expanduser().resolve()
    target = workspace / MANAGED_WORKSPACE_PLUGIN_ROOT
    manifest_path = workspace / WORKSPACE_PLUGIN_MANIFEST
    manifest = _read_json(manifest_path)
    existing_hash = manifest.get("tree_hash") if isinstance(manifest, dict) else None
    existing_source = manifest.get("source_root") if isinstance(manifest, dict) else None
    should_refresh = (
        not target.exists()
        or existing_hash != bundle.tree_hash
        or existing_source != str(bundle.root)
        or not (target / ".claude-plugin" / "plugin.json").exists()
    )
    if should_refresh:
        if target.exists() or target.is_symlink():
            if target.is_symlink() or target.is_file():
                target.unlink()
            else:
                shutil.rmtree(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(
            bundle.root,
            target,
            ignore=lambda _src, names: [name for name in names if name in _COPY_EXCLUDED_NAMES],
        )
    _write_codex_compatibility_files(workspace, target)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_payload = {
        "schema_version": 1,
        "name": bundle.name,
        "version": bundle.version,
        "source_mode": bundle.source_mode.value,
        "requested_source_mode": (bundle.requested_source_mode or bundle.source_mode).value,
        "fallback_reason": bundle.fallback_reason,
        "source_root": str(bundle.root),
        "materialized_root": str(target),
        "tree_hash": bundle.tree_hash,
        "canonical_provider": bundle.canonical_provider,
        "materialized_at": _utcnow_iso(),
    }
    manifest_path.write_text(json.dumps(manifest_payload, indent=2, sort_keys=True) + "\n")
    return target


def load_stage_plugin_context(
    bundle: PluginBundleInfo,
    stage: str | None,
    provider_mode: str | None = None,
    *,
    context_mode: str | None = None,
) -> StagePluginContext:
    raw_stage = (stage or "").strip()
    canonical = canonical_stage(stage)
    rel_paths = _filter_stage_plugin_paths(
        STAGE_PLUGIN_MAP.get(canonical, []),
        canonical,
        _analysis_language_hint(raw_stage),
    )
    skills = [p for p in rel_paths if p.startswith("skills/") and p.endswith("/SKILL.md")]
    agents = [p for p in rel_paths if p.startswith("agents/")]
    rules = [p for p in rel_paths if p.startswith("rules/")]
    references = [p for p in rel_paths if "/references/" in p]
    templates = [p for p in rel_paths if p.startswith("templates/") or "/templates/" in p]
    mode = (context_mode or os.environ.get("AUTO_RESEARCH_PLUGIN_CONTEXT_MODE") or "digest").strip().lower()
    sections: list[str] = [_noninteractive_adapter(provider_mode)]
    if mode == "full":
        for rel in rel_paths:
            path = bundle.root / rel
            if not path.exists():
                continue
            sections.append(f"## {rel}\n\n{path.read_text(errors='replace').strip()}")
    else:
        sections.append(
            "## Compact Plugin Contract Digest\n\n"
            + json.dumps(
                _plugin_contract_digest(bundle, canonical, rel_paths),
                indent=2,
                sort_keys=True,
            )
        )
    prompt_text = (
        "Use the canonical bundled Social Science Research plugin as the workflow "
        "contract for this AutoResearch stage. Artifact paths and required outputs "
        "from these instructions are authoritative.\n\n"
        + "\n\n---\n\n".join(section for section in sections if section.strip())
    )
    return StagePluginContext(
        stage=canonical,
        skill_paths=skills,
        agent_paths=agents,
        rule_paths=rules,
        reference_paths=references,
        template_paths=templates,
        prompt_text=prompt_text,
    )


def _analysis_language_hint(stage: str) -> str | None:
    if re.match(r"^analysis(?:_backtrack)?_py\d+$", stage):
        return "python"
    if re.match(r"^analysis(?:_backtrack)?_r\d+$", stage):
        return "r"
    return None


def _filter_stage_plugin_paths(
    rel_paths: list[str],
    canonical_stage_name: str,
    analysis_language: str | None,
) -> list[str]:
    if canonical_stage_name not in {"analysis_loop", "analysis_backtrack"} or analysis_language is None:
        return rel_paths[:]
    if analysis_language == "python":
        excluded = {
            "skills/data-analysis/references/identification-r.md",
            "skills/data-analysis/templates/analysis-script.R",
            "skills/review-r/SKILL.md",
            "rules/r-code-conventions.md",
            "agents/r-reviewer.md",
        }
    else:
        excluded = {
            "skills/data-analysis/references/identification-py.md",
            "skills/data-analysis/templates/analysis-script.py",
        }
    return [rel for rel in rel_paths if rel not in excluded]


def _plugin_contract_digest(bundle: PluginBundleInfo, stage: str, rel_paths: list[str]) -> dict[str, Any]:
    docs: list[dict[str, Any]] = []
    allowed_reads: set[str] = set()
    allowed_writes: set[str] = set()
    required_outputs: set[str] = set()
    forbidden_behaviors: set[str] = set()
    for rel in rel_paths:
        path = bundle.root / rel
        if not path.exists():
            continue
        text = path.read_text(errors="replace")
        facts = _extract_contract_facts(text)
        docs.append(
            {
                "path": rel,
                "sha256": _hash_file(path),
                "summary": facts["summary"],
                **_digest_inline_content(rel, text),
            }
        )
        allowed_reads.update(facts["reads"])
        allowed_writes.update(facts["writes"])
        required_outputs.update(facts["outputs"])
        forbidden_behaviors.update(facts["forbidden"])
    return {
        "schema_version": 1,
        "stage": stage,
        "tree_hash": bundle.tree_hash,
        "context_mode": "digest",
        "documents": docs,
        "allowed_reads": sorted(allowed_reads),
        "allowed_writes": sorted(allowed_writes),
        "required_outputs": sorted(required_outputs),
        "forbidden_behaviors": sorted(forbidden_behaviors),
        "debug_full_context": "Set AUTO_RESEARCH_PLUGIN_CONTEXT_MODE=full to inject complete skill/agent/rule text.",
    }


def _digest_inline_content(rel: str, text: str) -> dict[str, Any]:
    if "/references/" not in rel and "/templates/" not in rel and not rel.startswith("templates/"):
        return {}
    limit = 12_000
    stripped = text.strip()
    return {
        "content": stripped[:limit],
        "content_truncated": len(stripped) > limit,
    }


def _extract_contract_facts(text: str) -> dict[str, Any]:
    reads: set[str] = set()
    writes: set[str] = set()
    outputs: set[str] = set()
    forbidden: set[str] = set()
    summary: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        lower = line.lower()
        if not line:
            continue
        if len(summary) < 8 and (
            line.startswith("#")
            or lower.startswith((
                "description:",
                "when_to_use:",
                "save",
                "write",
                "reads:",
                "writes:",
                "input:",
                "output:",
            ))
        ):
            summary.append(line[:300])
        paths = re.findall(
            r"`([^`]*(?:quality_reports|output|scripts|data|manuscripts|references|Bibliography_base\.bib)[^`]*)`",
            line,
        )
        if "read" in lower or "input" in lower:
            reads.update(paths)
        if "write" in lower or "save" in lower or "output" in lower:
            writes.update(paths)
            outputs.update(paths)
        if "do not" in lower or "never" in lower or "must not" in lower:
            forbidden.add(line[:300])
    return {
        "summary": summary,
        "reads": reads,
        "writes": writes,
        "outputs": outputs,
        "forbidden": forbidden,
    }


def canonical_stage(stage: str | None) -> str:
    raw = stage or ""
    if raw.startswith("data_finder_backtrack"):
        return "data_finder_backtrack"
    if raw.startswith("data_finder"):
        return "data_finder"
    if raw.startswith("analysis"):
        return "analysis_loop"
    if raw.startswith("review_r"):
        return "review_r"
    if raw.startswith("review_py"):
        return "review_py"
    if raw.startswith("lit_review"):
        return "lit_review"
    if raw.startswith("quality_gate"):
        return "quality_gate"
    if raw.startswith("review_paper"):
        return "review_paper"
    if raw.startswith("revise_paper") or raw == "revise_proofread":
        return "revise_paper"
    if raw.startswith("proofread"):
        return "proofread"
    if raw == "validate_bib":
        return "validate_bib"
    return raw


def _write_codex_compatibility_files(workspace: Path, target: Path) -> None:
    claude_manifest = _read_json(target / ".claude-plugin" / "plugin.json")
    if not isinstance(claude_manifest, dict):
        claude_manifest = {"name": BUNDLED_PLUGIN_NAME, "version": "unknown"}
    codex_manifest = dict(claude_manifest)
    codex_manifest.setdefault("displayName", "Social Science Research")
    codex_manifest["adapter"] = "auto_research_bundled_claude_plugin"
    codex_manifest_dir = target / ".codex-plugin"
    codex_manifest_dir.mkdir(parents=True, exist_ok=True)
    (codex_manifest_dir / "plugin.json").write_text(
        json.dumps(codex_manifest, indent=2, sort_keys=True) + "\n"
    )

    marketplace_path = workspace / ".agents" / "plugins" / "marketplace.json"
    marketplace_path.parent.mkdir(parents=True, exist_ok=True)
    marketplace = _read_json(marketplace_path)
    if not isinstance(marketplace, dict):
        marketplace = {
            "name": "auto-research-workspace",
            "interface": {"displayName": "AutoResearch Workspace"},
            "plugins": [],
        }
    marketplace.setdefault("name", "auto-research-workspace")
    interface = marketplace.get("interface")
    if not isinstance(interface, dict):
        interface = {}
    interface.setdefault("displayName", "AutoResearch Workspace")
    marketplace["interface"] = interface
    plugins = marketplace.get("plugins")
    if not isinstance(plugins, list):
        plugins = []
    entry = {
        "name": BUNDLED_PLUGIN_NAME,
        "source": {"source": "local", "path": "./.auto_research/plugin/social-science-research"},
        "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
        "category": "Productivity",
    }
    plugins = [p for p in plugins if not (isinstance(p, dict) and p.get("name") == entry["name"])]
    plugins.append(entry)
    marketplace["plugins"] = plugins
    marketplace_path.write_text(json.dumps(marketplace, indent=2, sort_keys=True) + "\n")

    hooks_path = workspace / ".codex" / "hooks.json"
    hooks_path.parent.mkdir(parents=True, exist_ok=True)
    if not hooks_path.exists():
        hooks_path.write_text(json.dumps({"hooks": {}}, indent=2, sort_keys=True) + "\n")


def _bundle_info(
    root: Path,
    source_mode: PluginSourceMode,
    requested_source_mode: PluginSourceMode | None,
    fallback_reason: str | None = None,
) -> PluginBundleInfo:
    root = root.expanduser().resolve()
    claude_manifest_path = root / ".claude-plugin" / "plugin.json"
    bundle_manifest_path = root / "auto_research_bundle.json"
    claude_manifest = _read_json(claude_manifest_path)
    bundle_manifest = _read_json(bundle_manifest_path)
    if not isinstance(claude_manifest, dict):
        claude_manifest = {}
    if not isinstance(bundle_manifest, dict):
        bundle_manifest = {}
    return PluginBundleInfo(
        name=str(claude_manifest.get("name") or bundle_manifest.get("name") or BUNDLED_PLUGIN_NAME),
        version=str(claude_manifest.get("version") or bundle_manifest.get("plugin_version") or "unknown"),
        root=root,
        source_mode=source_mode,
        requested_source_mode=requested_source_mode,
        fallback_reason=fallback_reason,
        tree_hash=compute_plugin_tree_hash(root) if root.exists() else "",
        manifest_path=claude_manifest_path if claude_manifest_path.exists() else bundle_manifest_path,
        canonical_provider=str(bundle_manifest.get("canonical_provider") or "claude"),
    )


def _looks_like_plugin_root(path: Path) -> bool:
    return (path / ".claude-plugin" / "plugin.json").exists() or (
        path / ".codex-plugin" / "plugin.json"
    ).exists()


def _normalize_mode(mode: str | PluginSourceMode | None) -> PluginSourceMode:
    if isinstance(mode, PluginSourceMode):
        return mode
    value = (mode or PluginSourceMode.BUNDLED.value).strip().lower()
    if value == PluginSourceMode.INSTALLED.value:
        return PluginSourceMode.INSTALLED
    return PluginSourceMode.BUNDLED


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None


def _hash_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _noninteractive_adapter(provider_mode: str | None) -> str:
    return f"""## AutoResearch Noninteractive Adapter

- Provider mode: {provider_mode or "unknown"}.
- Do not ask the user questions during engine runs.
- If a skill asks to call AskUserQuestion, infer from workspace state when possible.
- If ambiguity remains, choose conservative defaults and document assumptions in the relevant output artifact.
- `${{CLAUDE_PLUGIN_ROOT}}` maps to `.auto_research/plugin/social-science-research` in materialized workspaces.
- `${{CLAUDE_SKILL_DIR}}` maps to `.auto_research/plugin/social-science-research/skills/<skill-name>`.
- Read skill-referenced sibling files from the materialized workspace plugin copy.
- If named agents or provider-native subagents are unavailable, run the same role inline using the bundled agent instructions.
- Apply permitted workspace edits directly and preserve required artifacts at the paths specified by the stage contract.
"""


def _utcnow_iso() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat().replace("+00:00", "Z")
