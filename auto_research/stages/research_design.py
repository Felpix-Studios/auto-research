"""Stage 5 — research_design: refine the project track after lit review."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

from auto_research.context_builder import PromptBuilder, build_context_packet
from auto_research.schemas import RESEARCH_DESIGN_SCHEMA
from auto_research.sidecars import ArtifactRef, SidecarEnvelope
from auto_research.stages import spec_writer
from auto_research.validators import write_validated_sidecar

if TYPE_CHECKING:
    from auto_research.budget import BudgetConfig
    from auto_research.claude_runner import ClaudeRunner
    from auto_research.events import EventEmitter
    from auto_research.state import RunState


PROMPT = """You are refining an automatic social-science research project after the lit-review stage.

Decide whether the project should be empirical or theoretical/literature-synthesis.

Use the structured output schema. Be conservative: choose `empirical` only if the
research question can plausibly be answered with public, automatable data and a
clear empirical strategy. Choose `theoretical` if the contribution is conceptual,
normative, interpretive, or if the empirical design would require restricted or
manual-access data.

For empirical designs, classify identification risk before committing to the
track. Prefer a descriptive or exploratory empirical framing over a causal one
when public automatable data are unlikely to support the required comparison,
pre-period, placebo, balance, or instrument diagnostics. State what diagnostics
would have to pass and how the claim should be demoted if they fail.

Return:
- final_research_question
- research_track: empirical or theoretical
- proposed_empirical_strategy, if empirical
- treatment, outcome, controls, geography, time_period, unit_of_analysis when known
- data_requirements
- theoretical_contribution
- identification_risk: low, medium, high, or not_applicable
- claim_strength: causal, descriptive, exploratory, proposal, or theoretical
- diagnostic_plan
- fallback_framing
- reasoning

Budget guidance: {rigor_hint}

Use the validated context packet as the source of truth. Read the referenced
canonical spec or lit-review report only if the packet lacks a field required
by the structured output schema.
"""


def run(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
) -> RunState:
    workspace = Path(state.workspace_path)
    spec_writer.migrate_duplicate_specs(workspace, emit)
    spec_path = spec_writer.latest_project_spec_path(workspace, state)
    lit_review_path = (
        workspace / state.lit_review_report_path
        if state.lit_review_report_path
        else _latest(workspace, "quality_reports/lit_review_*.md")
    )
    if not spec_path or not spec_path.exists():
        raise RuntimeError("research_design requires an initial project_spec_*.md")
    if not lit_review_path or not lit_review_path.exists():
        raise RuntimeError("research_design requires a lit_review_*.md report")

    builder = PromptBuilder(stage="research_design", workspace=workspace, emit=emit)
    builder.add_instruction(
        "research_design_contract",
        PROMPT.format(
        rigor_hint=budget.rigor_hint,
        ),
        required=True,
    )
    builder.add_context_section(
        "Initial Topic",
        state.gap_topic or state.research_idea or "(unspecified)",
        reason="selected research topic",
        priority=5,
        required=True,
    )
    builder.add_artifact_ref(spec_path.relative_to(workspace).as_posix(), kind="spec", reason="canonical project spec")
    builder.add_artifact_ref(lit_review_path.relative_to(workspace).as_posix(), kind="lit_review", reason="full lit-review report")
    packet = build_context_packet(workspace, "research_design", emit=emit)
    if not packet.sections:
        builder.add_context_section(
            "Fallback Spec Excerpt",
            _read(spec_path, 12_000),
            source_path=spec_path.relative_to(workspace).as_posix(),
            reason="spec manifest missing",
            priority=40,
        )
        builder.add_context_section(
            "Fallback Lit Review Excerpt",
            _read(lit_review_path, 20_000),
            source_path=lit_review_path.relative_to(workspace).as_posix(),
            reason="lit review manifest missing",
            priority=45,
        )
    else:
        builder.add_context_packet(packet)
    summaries = _read(workspace / "quality_reports" / "paper_summaries.md", 8_000)
    if summaries:
        builder.add_context_section("Paper Summaries Digest", summaries, source_path="quality_reports/paper_summaries.md", priority=50)
    builder.add_user_context()
    prompt = builder.render()

    try:
        design = runner.run_json(
            prompt,
            workspace,
            schema=RESEARCH_DESIGN_SCHEMA,
            emit=emit,
            stage="research_design",
            profile="structured_reasoning",
        )
    except Exception as e:
        emit.emit("info", stage="research_design", message=f"structured design failed: {e}")
        design = _fallback_design(state, reason=str(e))

    track = str(design.get("research_track") or "theoretical").strip().lower()
    if track not in {"empirical", "theoretical"}:
        track = "theoretical"
        design["research_track"] = track

    state.research_track = track
    state.used_theoretical_fallback = track == "theoretical"
    if str(design.get("final_research_question") or "").strip():
        state.gap_topic = str(design["final_research_question"]).strip()

    target = workspace / "quality_reports" / f"research_design_{state.gap_topic_slug or 'topic'}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(design, indent=2) + "\n")
    _write_research_design_manifest(state, workspace, emit, target, design)

    state = spec_writer.write_spec(
        state,
        workspace,
        design,
        emit,
        spec_mode="refined_research_design",
    )
    emit.emit(
        "info",
        stage="research_design",
        message=f"research track selected: {track}",
        output_files=[str(target.relative_to(workspace))],
    )
    return state


def _write_research_design_manifest(
    state: RunState,
    workspace: Path,
    emit: EventEmitter,
    target: Path,
    design: dict,
) -> None:
    rel = target.relative_to(workspace).as_posix()
    sidecar = SidecarEnvelope(
        sidecar_type="research_design_manifest",
        stage="research_design",
        source_markdown=None,
        summary=str(design.get("final_research_question") or state.gap_topic or "")[:500],
        artifacts=[ArtifactRef(path=rel, kind="json", required=True)],
        payload={
            "final_research_question": design.get("final_research_question"),
            "research_track": design.get("research_track"),
            "proposed_empirical_strategy": design.get("proposed_empirical_strategy"),
            "treatment": design.get("treatment"),
            "outcome": design.get("outcome"),
            "controls": design.get("controls"),
            "geography": design.get("geography"),
            "time_period": design.get("time_period"),
            "unit_of_analysis": design.get("unit_of_analysis"),
            "data_requirements": design.get("data_requirements"),
            "theoretical_contribution": design.get("theoretical_contribution"),
            "identification_risk": design.get("identification_risk"),
            "claim_strength": design.get("claim_strength"),
            "diagnostic_plan": design.get("diagnostic_plan"),
            "fallback_framing": design.get("fallback_framing"),
            "reasoning": design.get("reasoning"),
        },
    )
    path = write_validated_sidecar(workspace, sidecar, emit=emit)
    state.sidecar_paths["research_design_manifest"] = str(path.relative_to(workspace))
    state.validation_status = sidecar.validation.get("status")


def _fallback_design(state: RunState, reason: str) -> dict:
    topic = state.gap_topic or state.research_idea or "Untitled project"
    return {
        "final_research_question": topic,
        "research_track": "theoretical",
        "proposed_empirical_strategy": "",
        "treatment": "Not applicable.",
        "outcome": "Not applicable.",
        "controls": "Not applicable.",
        "geography": "Not specified.",
        "time_period": "Not specified.",
        "unit_of_analysis": "Conceptual / literature units.",
        "data_requirements": "No empirical analysis will be claimed.",
        "theoretical_contribution": "Proceed as a conservative literature-synthesis paper.",
        "identification_risk": "not_applicable",
        "claim_strength": "theoretical",
        "diagnostic_plan": "No original empirical diagnostics are required for the theoretical fallback.",
        "fallback_framing": "Literature-synthesis only; no original estimates.",
        "reasoning": (
            "The structured research-design step failed, so the engine chose the "
            f"safer theoretical track. Error: {reason}"
        ),
    }


def _latest(workspace: Path, glob: str) -> Path | None:
    files = sorted(workspace.glob(glob), key=lambda p: p.stat().st_mtime_ns)
    return files[-1] if files else None


def _read(path: Path, limit: int) -> str:
    if not path.exists():
        return ""
    return path.read_text(errors="replace")[:limit]
