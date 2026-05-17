"""Load Social Science Research Codex plugin instructions for non-Codex runners."""

from __future__ import annotations

import os
from pathlib import Path

DEFAULT_CODEX_PLUGIN_SOURCE = Path(
    os.environ.get(
        "AUTO_RESEARCH_CODEX_PLUGIN_PATH",
        "/Users/kevin/Developer/2026/social-science-research-codex",
    )
)

STAGE_SKILL_MAP: dict[str, list[str]] = {
    "lit_review": [
        "skills/lit-review/SKILL.md",
        "agents/librarian.md",
    ],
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
        "skills/review-r/SKILL.md",
        "rules/r-code-conventions.md",
        "rules/analysis-verification.md",
        "agents/r-reviewer.md",
    ],
    "draft": [
        "skills/write-paper/SKILL.md",
        "rules/quality-gates.md",
    ],
    "review_r": [
        "skills/review-r/SKILL.md",
        "agents/r-reviewer.md",
    ],
    "quality_gate": [
        "skills/quality-gate/SKILL.md",
        "agents/verifier.md",
    ],
    "review_paper": [
        "skills/review-paper/SKILL.md",
        "agents/domain-reviewer.md",
        "agents/adversarial-reviewer.md",
        "agents/fresh-eyes-reviewer.md",
    ],
    "revise_paper": [
        "skills/revise-paper/SKILL.md",
    ],
    "proofread": [
        "skills/proofread/SKILL.md",
        "agents/proofreader.md",
    ],
    "validate_bib": [
        "skills/validate-bib/SKILL.md",
    ],
}


class SkillLibrary:
    def __init__(self, plugin_root: Path | str | None = None) -> None:
        self.plugin_root = Path(plugin_root or DEFAULT_CODEX_PLUGIN_SOURCE).expanduser()

    def exists(self) -> bool:
        return (self.plugin_root / ".codex-plugin" / "plugin.json").exists()

    def stage_context(self, stage: str | None) -> str:
        stage = _canonical_stage(stage)
        rel_paths = STAGE_SKILL_MAP.get(stage, [])
        parts: list[str] = []
        for rel in rel_paths:
            path = self.plugin_root / rel
            if not path.exists():
                continue
            parts.append(f"## {rel}\n\n{path.read_text(errors='replace').strip()}")
        if not parts:
            return ""
        return (
            "Use the following Social Science Research plugin instructions as the "
            "workflow contract for this AutoResearch stage. Follow the artifact "
            "paths and output requirements exactly.\n\n"
            + "\n\n---\n\n".join(parts)
        )


def _canonical_stage(stage: str | None) -> str:
    raw = stage or ""
    if raw.startswith("data_finder_backtrack"):
        return "data_finder_backtrack"
    if raw.startswith("data_finder"):
        return "data_finder"
    if raw.startswith("analysis") or raw.startswith("review_r"):
        return "analysis_loop" if raw.startswith("analysis") else "review_r"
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
