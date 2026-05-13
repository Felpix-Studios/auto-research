"""Stage 4 — spec_writer: write quality_reports/project_spec_<slug>.md directly.

Bypasses the plugin's interactive /new-project skill by writing the artifact the
skill would have produced. Schema follows plugin-contract.md.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from auto_research.user_context import context_text

if TYPE_CHECKING:
    from auto_research.budget import BudgetConfig
    from auto_research.claude_runner import ClaudeRunner
    from auto_research.events import EventEmitter
    from auto_research.state import RunState


SPEC_TEMPLATE = """# Research Project: {title}

**Date:** {date}
**Researcher:** {researcher}

---

## Research Question

{question}

## Motivation

{motivation}

## Research Questions

### RQ1: {rq1_text} — Priority: ★★★ (Feasibility: {feasibility} / Contribution: High)

**Type:** {rq_type}

**Hypothesis:** {hypothesis}

**Identification Strategy:**
- **Method:** {method}
- **Key assumption:** {key_assumption}
- **Robustness:** Theoretical synthesis cross-checked against the input literature.

**Data Requirements:**
- {data_requirements}

**Key Pitfalls:**
1. {pitfall_1}
2. {pitfall_2}

**Related Work:** Drawn from the input PDFs in `references/papers/`.

---

## Priority Empirical Strategy

{strategy}

## Open Questions

- Whether a future revision should target an empirical follow-up once data is acquired.
- Whether the chosen gap survives a more adversarial reading of the input literature.

{user_steering_section}

---

## Suggested Next Steps

1. `/lit-review {topic}` — survey adjacent work
2. `/write-paper from spec` — draft from this spec
3. `/quality-gate` + `/review-paper` — iterate to convergence
"""


def run(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
) -> RunState:
    workspace = Path(state.workspace_path)
    slug = state.gap_topic_slug or "topic"
    topic = state.gap_topic or "(unspecified)"
    if not topic.strip() or topic.strip() in {"[empty]", "(unspecified)"}:
        raise RuntimeError("cannot write project spec for empty gap topic")

    is_theoretical = state.used_theoretical_fallback
    rq_type = "Theoretical / Synthesis" if is_theoretical else "Empirical / Causal"
    method = "Theoretical synthesis" if is_theoretical else "Empirical analysis (TBD)"

    title = topic[:80] if topic else "Untitled project"
    body = SPEC_TEMPLATE.format(
        title=title,
        date=datetime.now(UTC).date().isoformat(),
        researcher=_researcher_from_claude_md(workspace),
        question=topic,
        motivation=(
            f"The input literature points to the following open question: {topic}. "
            f"This project addresses it through a {rq_type.lower()} approach."
        ),
        rq1_text=topic[:120],
        feasibility="Medium" if is_theoretical else "High",
        rq_type=rq_type,
        hypothesis=(
            "A coherent account of the gap, drawing on the input papers, exists and can be articulated."
            if is_theoretical
            else "There is a measurable effect to be estimated; sign and magnitude to be determined."
        ),
        method=method,
        key_assumption=(
            "The input literature is representative of the field's frontier."
            if is_theoretical
            else "Identifying variation is available in the (TBD) data."
        ),
        data_requirements=(
            "None (theoretical synthesis paper)."
            if is_theoretical
            else "See `quality_reports/data_exploration_*.md`."
        ),
        pitfall_1=(
            "Synthesis may simply restate consensus rather than identifying a tractable gap."
            if is_theoretical
            else "Identification threats need careful articulation."
        ),
        pitfall_2="Adversarial-reviewer may flag the contribution as incremental.",
        strategy=(
            "Theoretical synthesis paper. Section structure: motivation, mapping of the literature, "
            "articulation of the gap, proposed framework, implications, limitations."
            if is_theoretical
            else "Empirical paper using the data plan described in `quality_reports/data_exploration_*.md`."
        ),
        user_steering_section=_user_steering_section(workspace),
        topic=topic,
    )

    target = workspace / "quality_reports" / f"project_spec_{slug}.md"
    target.write_text(body)
    state.project_spec_path = str(target.relative_to(workspace))
    emit.emit("info", message=f"spec written to {target.name}")
    return state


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
