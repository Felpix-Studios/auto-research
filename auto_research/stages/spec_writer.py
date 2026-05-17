"""Stage 3 — spec_writer: write and rewrite project specs directly.

Bypasses the plugin's interactive /new-project skill by writing the artifact the
skill would have produced. The writer keeps both legacy top-level specs and the
plugin-preferred quality_reports/specs/ copy in sync.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from auto_research.sidecars import ArtifactRef, SidecarEnvelope
from auto_research.user_context import context_text
from auto_research.validators import write_validated_sidecar

if TYPE_CHECKING:
    from auto_research.budget import BudgetConfig
    from auto_research.claude_runner import ClaudeRunner
    from auto_research.events import EventEmitter
    from auto_research.state import RunState


SPEC_TEMPLATE = """# Research Project: {title}

**Date:** {date}
**Researcher:** {researcher}
**Spec Mode:** {spec_mode}

---

## Research Question

{question}

## Research Track

{research_track}

## Motivation

{motivation}

## Core Design

- **Primary question:** {rq1_text}
- **Type:** {rq_type}
- **Hypothesis or claim:** {hypothesis}

## Empirical Strategy

- **Method:** {method}
- **Treatment / exposure:** {treatment}
- **Outcome:** {outcome}
- **Controls:** {controls}
- **Geography:** {geography}
- **Time period:** {time_period}
- **Unit of analysis:** {unit_of_analysis}
- **Key assumption:** {key_assumption}
- **Robustness:** {robustness}

## Data Requirements

{data_requirements}

## Theoretical Contribution

{theoretical_contribution}

## Key Pitfalls

1. {pitfall_1}
2. {pitfall_2}

## Related Work

Draw from uploaded papers, `quality_reports/paper_summaries.md` when present,
`quality_reports/lit_review_*.md`, and `Bibliography_base.bib`.

## Analysis Plan

{strategy}

## Open Questions

- Whether a future revision should target an empirical follow-up once data is acquired.
- Whether the chosen gap survives a more adversarial reading of the input literature.

{user_steering_section}

---

## Suggested Next Steps

1. `/lit-review {topic}` — survey adjacent work
2. `/data-finder from spec` if this remains empirical after research design
3. `/data-analysis` in R if a public, automatable dataset is selected
4. `/write-paper from spec` — draft from this spec
5. `/quality-gate` + `/review-paper` — iterate to convergence
"""


def run(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
) -> RunState:
    """Write the initial seed spec before the lit-review stage."""
    workspace = Path(state.workspace_path)
    topic = state.gap_topic or "(unspecified)"
    if not topic.strip() or topic.strip() in {"[empty]", "(unspecified)"}:
        raise RuntimeError("cannot write project spec for empty gap topic")

    data = {
        "final_research_question": topic,
        "research_track": "pending",
        "proposed_empirical_strategy": (
            "To be finalized after `/lit-review`; do not assume data availability yet."
        ),
        "treatment": "TBD after research design.",
        "outcome": "TBD after research design.",
        "controls": "TBD after research design.",
        "geography": "TBD after research design.",
        "time_period": "TBD after research design.",
        "unit_of_analysis": "TBD after research design.",
        "data_requirements": (
            "Initial seed only. The research-design stage will decide whether public, "
            "automatable data are required."
        ),
        "theoretical_contribution": (
            "Clarify the literature gap and possible contribution after the lit review."
        ),
        "reasoning": "Seed spec generated from the selected topic before data decisions.",
    }
    return write_spec(
        state,
        workspace,
        data,
        emit,
        spec_mode="seed",
        fallback_reason=None,
    )


def write_spec(
    state: RunState,
    workspace: Path,
    design: dict,
    emit: EventEmitter | None = None,
    *,
    spec_mode: str,
    fallback_reason: str | None = None,
) -> RunState:
    """Write the canonical project spec and its quality_reports/specs/ copy."""
    topic = str(
        design.get("final_research_question")
        or state.gap_topic
        or state.research_idea
        or "Untitled project"
    ).strip()
    if topic:
        state.gap_topic = topic
    if not state.gap_topic_slug:
        state.gap_topic_slug = _slugify(topic) or "topic"
    slug = state.gap_topic_slug or "topic"

    track = str(design.get("research_track") or "pending").strip().lower()
    if track in {"empirical", "theoretical"}:
        state.research_track = track
    is_theoretical = track == "theoretical" or state.used_theoretical_fallback
    rq_type = "Theoretical / Synthesis" if is_theoretical else (
        "Empirical / Causal or Descriptive" if track == "empirical" else "Pending"
    )
    method = (
        "Theoretical synthesis"
        if is_theoretical
        else str(design.get("proposed_empirical_strategy") or "Empirical strategy TBD.")
    )

    body = SPEC_TEMPLATE.format(
        title=topic[:80] if topic else "Untitled project",
        date=datetime.now(UTC).date().isoformat(),
        researcher=_researcher_from_claude_md(workspace),
        spec_mode=spec_mode,
        question=topic,
        research_track=_track_text(track, fallback_reason),
        motivation=_motivation(topic, track, design),
        rq1_text=topic[:160],
        rq_type=rq_type,
        hypothesis=_hypothesis(track, design),
        method=method,
        treatment=str(design.get("treatment") or "Not applicable / TBD."),
        outcome=str(design.get("outcome") or "Not applicable / TBD."),
        controls=str(design.get("controls") or "Not applicable / TBD."),
        geography=str(design.get("geography") or "Not specified."),
        time_period=str(design.get("time_period") or "Not specified."),
        unit_of_analysis=str(design.get("unit_of_analysis") or "Not specified."),
        key_assumption=_key_assumption(track),
        robustness=_robustness(track),
        data_requirements=_data_requirements(track, design, fallback_reason),
        theoretical_contribution=str(
            design.get("theoretical_contribution")
            or "Develop the contribution through the literature synthesis."
        ),
        pitfall_1=_pitfall_one(track),
        pitfall_2="Adversarial review may flag the contribution as incremental or under-scoped.",
        strategy=_strategy(track, design, fallback_reason),
        user_steering_section=_user_steering_section(workspace),
        topic=topic,
    )

    quality_dir = workspace / "quality_reports"
    specs_dir = quality_dir / "specs"
    specs_dir.mkdir(parents=True, exist_ok=True)
    target = quality_dir / f"project_spec_{slug}.md"
    spec_copy = specs_dir / f"project_spec_{slug}.md"
    target.write_text(body)
    spec_copy.write_text(body)
    state.project_spec_path = str(target.relative_to(workspace))
    sidecar = SidecarEnvelope(
        sidecar_type="spec_manifest",
        stage="spec_seed" if spec_mode == "seed" else "research_design",
        source_markdown=state.project_spec_path,
        summary=f"{spec_mode}: {topic[:240]}",
        artifacts=[
            ArtifactRef(path=state.project_spec_path, kind="spec", required=True),
            ArtifactRef(path=str(spec_copy.relative_to(workspace)), kind="spec", required=True),
        ],
        caveats=[fallback_reason] if fallback_reason else [],
        payload={
            "spec_mode": spec_mode,
            "research_question": topic,
            "research_track": track,
            "scope_constraints": {
                "geography": str(design.get("geography") or ""),
                "time_period": str(design.get("time_period") or ""),
                "unit_of_analysis": str(design.get("unit_of_analysis") or ""),
            },
            "required_outputs": [
                "lit_review_report",
                "research_design_manifest",
                "manuscript",
            ],
        },
    )
    sidecar_path = write_validated_sidecar(workspace, sidecar, emit=emit)
    state.sidecar_paths["spec_manifest"] = str(sidecar_path.relative_to(workspace))
    state.validation_status = sidecar.validation.get("status")
    if emit is not None:
        emit.emit(
            "info",
            message=f"spec written to {target.name} and specs/{spec_copy.name}",
            output_files=[str(target.relative_to(workspace)), str(spec_copy.relative_to(workspace))],
        )
    return state


def write_fallback_spec(
    state: RunState,
    workspace: Path,
    reason: str,
    emit: EventEmitter | None = None,
) -> RunState:
    """Rewrite the current spec as an honest theory/lit-synthesis paper."""
    state.research_track = "theoretical"
    state.used_theoretical_fallback = True
    data = {
        "final_research_question": state.gap_topic or state.research_idea or "Untitled project",
        "research_track": "theoretical",
        "proposed_empirical_strategy": "",
        "treatment": "Not applicable after fallback.",
        "outcome": "Not applicable after fallback.",
        "controls": "Not applicable after fallback.",
        "geography": "Scope conditions should be stated from the literature.",
        "time_period": "Scope conditions should be stated from the literature.",
        "unit_of_analysis": "Conceptual / literature units.",
        "data_requirements": (
            "No empirical analysis will be claimed. The manuscript should synthesize the "
            "literature, identify the gap, and present a theoretical framework or agenda."
        ),
        "theoretical_contribution": (
            "Reframe the project as a literature-grounded theoretical or synthesis paper."
        ),
        "reasoning": reason,
    }
    return write_spec(
        state,
        workspace,
        data,
        emit,
        spec_mode="fallback_theoretical",
        fallback_reason=reason,
    )


def _researcher_from_claude_md(workspace: Path) -> str:
    claude_md = workspace / "CLAUDE.md"
    if not claude_md.exists():
        return "unknown"
    for line in claude_md.read_text().splitlines():
        if line.lower().startswith("**author:**"):
            return line.split("**", 2)[-1].strip(": ").strip()
    return "unknown"


def _user_steering_section(workspace: Path) -> str:
    text = context_text(workspace)
    if not text:
        return ""
    return "## User Steering\n\n" + text[:8_000].strip() + "\n"


def _slugify(s: str) -> str:
    limit = 80
    s = re.sub(r"[^a-z0-9\s-]+", "", s.lower())
    s = re.sub(r"[\s-]+", "-", s.strip())
    if len(s) <= limit:
        return s.strip("-")
    boundary = s.rfind("-", 0, limit + 1)
    if boundary >= 24:
        s = s[:boundary]
    else:
        s = s[:limit]
    return s.strip("-")


def _track_text(track: str, fallback_reason: str | None) -> str:
    if track == "empirical":
        return (
            "`empirical`. Proceed only if `/data-finder` identifies public, automatable data. "
            "If not, rewrite as a theoretical/lit-synthesis paper."
        )
    if track == "theoretical":
        base = "`theoretical`. Do not make empirical estimates or data-backed causal claims."
        if fallback_reason:
            base += f"\n\n**Fallback reason:** {fallback_reason}"
        return base
    return "`pending`. The research-design stage will choose empirical or theoretical."


def _motivation(topic: str, track: str, design: dict) -> str:
    reason = str(design.get("reasoning") or "").strip()
    if reason:
        return f"The project addresses this question: {topic}\n\nDesign rationale: {reason}"
    return f"The project addresses this question: {topic}"


def _hypothesis(track: str, design: dict) -> str:
    if track == "theoretical":
        return "The manuscript will articulate a defensible conceptual contribution, not estimate an effect."
    if track == "empirical":
        return "There is an empirically testable relationship; sign and magnitude must come from actual analysis outputs."
    return "TBD after lit review and research design."


def _key_assumption(track: str) -> str:
    if track == "theoretical":
        return "The synthesized literature is sufficient to support a conceptual contribution."
    if track == "empirical":
        return "The selected public dataset can credibly measure the constructs and design."
    return "TBD after research design."


def _robustness(track: str) -> str:
    if track == "theoretical":
        return "Cross-check claims against the lit review and mark scope conditions explicitly."
    if track == "empirical":
        return "Use diagnostics and robustness checks generated under `output/diagnostics/` and `output/analysis/`."
    return "TBD."


def _data_requirements(track: str, design: dict, fallback_reason: str | None) -> str:
    if fallback_reason:
        return (
            "No empirical data requirements remain for this run. Unsupported empirical claims "
            f"must be removed because: {fallback_reason}"
        )
    req = str(design.get("data_requirements") or "").strip()
    if track == "empirical":
        return req or "Public, automatable data suitable for the proposed empirical strategy."
    if track == "theoretical":
        return "None for original analysis. Use the literature and bibliography only."
    return req or "TBD after research design."


def _pitfall_one(track: str) -> str:
    if track == "empirical":
        return "Data may be unavailable, restricted, or insufficient for the proposed design."
    if track == "theoretical":
        return "The synthesis may restate consensus rather than advancing a distinct contribution."
    return "The track may be under-specified before lit review."


def _strategy(track: str, design: dict, fallback_reason: str | None) -> str:
    if fallback_reason or track == "theoretical":
        return (
            "Write a theoretical or literature-synthesis manuscript. The paper should map the "
            "literature, define the unresolved question, propose a framework or research agenda, "
            "and state limitations clearly. Do not invent data, estimates, tables, or figures."
        )
    if track == "empirical":
        strategy = str(design.get("proposed_empirical_strategy") or "").strip()
        return (
            (strategy or "Run an empirical analysis using the selected public dataset.")
            + "\n\nUse only scripts and outputs actually produced under `scripts/R/` and `output/`."
        )
    return "Use `/lit-review` and research design to decide the final track before drafting."
