"""Load canonical Social Science Research plugin instructions for runners."""

from __future__ import annotations

from pathlib import Path

from auto_research.plugin_bundle import (
    DEFAULT_INSTALLED_PLUGIN_SOURCE,
    PluginBundleInfo,
    PluginSourceMode,
    canonical_stage,
    compute_plugin_tree_hash,
    load_stage_plugin_context,
    resolve_plugin_bundle,
)
from auto_research.plugin_bundle import (
    STAGE_PLUGIN_MAP as _STAGE_PLUGIN_MAP,
)

DEFAULT_CODEX_PLUGIN_SOURCE = DEFAULT_INSTALLED_PLUGIN_SOURCE
STAGE_SKILL_MAP = {stage: paths[:] for stage, paths in _STAGE_PLUGIN_MAP.items()}


class SkillLibrary:
    def __init__(
        self,
        plugin_root: Path | str | None = None,
        *,
        bundle: PluginBundleInfo | None = None,
        provider_mode: str | None = None,
    ) -> None:
        self.provider_mode = provider_mode
        if bundle is not None:
            self.bundle = bundle
        elif plugin_root is not None:
            root = Path(plugin_root).expanduser().resolve()
            self.bundle = PluginBundleInfo(
                name="social-science-research",
                version="unknown",
                root=root,
                source_mode=PluginSourceMode.INSTALLED,
                tree_hash=compute_plugin_tree_hash(root) if root.exists() else "",
                manifest_path=root / ".claude-plugin" / "plugin.json",
                canonical_provider="claude",
            )
        else:
            self.bundle = resolve_plugin_bundle(PluginSourceMode.BUNDLED)
        self.plugin_root = self.bundle.root

    def exists(self) -> bool:
        return (self.plugin_root / ".claude-plugin" / "plugin.json").exists() or (
            self.plugin_root / ".codex-plugin" / "plugin.json"
        ).exists()

    def stage_context(self, stage: str | None, provider_mode: str | None = None) -> str:
        if not self.exists():
            return ""
        return load_stage_plugin_context(
            self.bundle,
            stage,
            provider_mode=provider_mode or self.provider_mode,
        ).prompt_text


def _canonical_stage(stage: str | None) -> str:
    return canonical_stage(stage)
