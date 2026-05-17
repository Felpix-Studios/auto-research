"""Stage 7 — draft: invoke /write-paper with the prose-track bypass suffix."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from auto_research.claude_runner import require_clean_exit
from auto_research.context_builder import build_context
from auto_research.prompt_policy import ARTIFACT_FIRST_SUFFIX
from auto_research.sidecars import ArtifactRef, SidecarEnvelope
from auto_research.stage_policy import runner_kwargs
from auto_research.user_context import append_context_to_prompt
from auto_research.validators import write_validated_sidecar

if TYPE_CHECKING:
    from auto_research.budget import BudgetConfig
    from auto_research.claude_runner import ClaudeRunner
    from auto_research.events import EventEmitter
    from auto_research.state import RunState


BYPASS_SUFFIX = (
    "Do NOT propose an outline first for review. Do NOT pause for confirmation. "
    "Draft the manuscript directly from the spec in one pass and write it to "
    "manuscripts/<project-name>-draft.tex. Apply all editorial choices without asking."
)


def run(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
) -> RunState:
    workspace = Path(state.workspace_path)
    track_suffix = _track_suffix(state)
    compact_context = build_context(workspace, "draft", markdown_excerpt_chars=1500)
    prompt = (
        f"/write-paper from spec\n\n{BYPASS_SUFFIX}\n\n{track_suffix}\n\n"
        f"{budget.rigor_hint}.\n\n{ARTIFACT_FIRST_SUFFIX}"
    )
    if compact_context:
        prompt += (
            "\n\nUse this compact validated context as the source of truth for factual claims. "
            "Use the referenced Markdown paths for nuance only when needed.\n---\n"
            + compact_context
            + "\n---"
        )
    prompt = append_context_to_prompt(prompt, workspace)
    before = _snapshot_manuscripts(workspace)
    result = runner.run(
        prompt,
        workspace,
        emit=emit,
        stage="draft",
        profile="plugin_writing",
        **runner_kwargs("draft"),
    )
    require_clean_exit(result, "draft")

    manuscripts = _new_or_modified_manuscripts(workspace, before)
    if not manuscripts:
        raise RuntimeError("draft stage produced no .tex/.qmd in manuscripts/")
    if manuscripts[-1].stat().st_size < 50:
        raise RuntimeError(f"draft output too small: {manuscripts[-1].name}")
    state.manuscript_path = str(manuscripts[-1].relative_to(workspace))
    _write_draft_manifest(state, workspace, emit, manuscripts[-1])
    emit.emit(
        "info",
        message=f"draft wrote {manuscripts[-1].name}",
        output_files=[state.manuscript_path],
    )
    return state


def _write_draft_manifest(
    state: RunState,
    workspace: Path,
    emit: EventEmitter,
    manuscript: Path,
) -> None:
    rel = manuscript.relative_to(workspace).as_posix()
    text = manuscript.read_text(errors="replace")
    cited_artifacts = _cited_artifact_paths(text)
    sidecar = SidecarEnvelope(
        sidecar_type="draft_manifest",
        stage="draft",
        source_markdown=rel,
        summary=f"Draft manuscript written to {rel}.",
        artifacts=[
            ArtifactRef(path=rel, kind="manuscript", required=True),
            *[ArtifactRef(path=path, kind="cited_artifact", required=True) for path in cited_artifacts],
        ],
        caveats=_draft_caveats(state),
        metrics={
            "word_count": len(text.split()),
            "cited_artifact_count": len(cited_artifacts),
            "citation_key_count": len(_citation_keys(text)),
        },
        payload={
            "manuscript_path": rel,
            "draft_status": "written",
            "empirical_claims_allowed": _empirical_claims_allowed(state),
            "cited_artifact_paths": cited_artifacts,
            "citation_keys": _citation_keys(text),
            "caveats": _draft_caveats(state),
        },
    )
    path = write_validated_sidecar(workspace, sidecar, emit=emit)
    state.sidecar_paths["draft_manifest"] = str(path.relative_to(workspace))
    state.validation_status = sidecar.validation.get("status")


def _track_suffix(state: RunState) -> str:
    if state.used_theoretical_fallback or state.research_track == "theoretical":
        return (
            "This is a theoretical/literature-synthesis paper. Do not invent data, "
            "estimates, tables, figures, p-values, model coefficients, datasets, or "
            "empirical findings. Any tables or figures must be conceptual or explicitly "
            "identified as literature summaries."
        )
    if not state.real_data_verified:
        return (
            "This is an empirical research idea, but real data access was not verified. "
            "Draft the manuscript as a transparent research proposal or literature-grounded "
            "paper idea: describe the question, intended data, and access limitation. "
            "Do not invent estimates, completed tables, completed figures, p-values, "
            "model coefficients, datasets, or empirical findings."
        )
    if int(state.analysis_rounds_run or 0) == 0:
        return (
            "This is an empirical research idea, but the automated analysis did not "
            "complete successfully. Draft the manuscript as a transparent research "
            "proposal or paper idea: describe the question, design, intended data, "
            "and failure diagnostics. Do not invent estimates, completed tables, "
            "completed figures, p-values, model coefficients, or empirical findings."
        )
    review_note = ""
    critical = int(state.r_review_critical_count or 0)
    high = int(state.r_review_high_count or 0)
    if critical > 0 or high > 0:
        review_note = (
            f" The latest R review still reports {critical} Critical and {high} High "
            "issues after the automated repair budget. You may still draft the paper, "
            "but frame empirical results as exploratory, foreground identification and "
            "data limitations, and do not claim publication-ready causal evidence."
        )
    return (
        "This is an empirical paper. Reference only real analysis artifacts that exist "
        "under `output/`; include real table/figure paths from `output/tables/`, "
        "`output/figures/`, `output/diagnostics/`, or `output/analysis/`. Do not invent "
        "estimates or placeholder results."
        + review_note
    )


def _snapshot_manuscripts(workspace: Path) -> dict[Path, int]:
    files = list((workspace / "manuscripts").glob("*.tex")) + list(
        (workspace / "manuscripts").glob("*.qmd")
    )
    return {p: p.stat().st_mtime_ns for p in files}


def _new_or_modified_manuscripts(workspace: Path, before: dict[Path, int]) -> list[Path]:
    files = list((workspace / "manuscripts").glob("*.tex")) + list(
        (workspace / "manuscripts").glob("*.qmd")
    )
    changed = [p for p in files if p not in before or p.stat().st_mtime_ns > before[p]]
    return sorted(changed, key=lambda p: p.stat().st_mtime_ns)


def _cited_artifact_paths(text: str) -> list[str]:
    paths: list[str] = []
    for match in re.finditer(r"(output/(?:tables|figures|diagnostics|analysis)/[A-Za-z0-9_./ -]+)", text):
        path = match.group(1).strip("`'\".,);:] ")
        if path and path not in paths:
            paths.append(path)
    return paths


def _citation_keys(text: str) -> list[str]:
    keys: list[str] = []
    for match in re.finditer(r"\\(?:cite|parencite|textcite|citep|citet)\{([^}]+)\}", text):
        for raw in match.group(1).split(","):
            key = raw.strip()
            if key and key not in keys:
                keys.append(key)
    return keys


def _draft_caveats(state: RunState) -> list[str]:
    caveats: list[str] = []
    if state.used_theoretical_fallback or state.research_track == "theoretical":
        caveats.append("The manuscript should not claim original empirical estimates.")
    elif not state.real_data_verified:
        caveats.append("Empirical real data access was not verified; empirical claims are not allowed.")
    elif int(state.analysis_rounds_run or 0) == 0:
        caveats.append("Empirical track has no completed analysis round; empirical claims require caveats.")
    if (state.r_review_critical_count or 0) > 0 or (state.r_review_high_count or 0) > 0:
        caveats.append("R review still has unresolved Critical or High findings.")
    return caveats


def _empirical_claims_allowed(state: RunState) -> bool:
    return (
        state.research_track == "empirical"
        and state.real_data_verified
        and not state.used_theoretical_fallback
        and int(state.analysis_rounds_run or 0) > 0
    )
