"""Stage 2 — gap_finder: identify literature gaps from the paper summaries."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from auto_research.context_builder import PromptBuilder
from auto_research.json_utils import extract_first_json_object
from auto_research.schemas import GAP_SCHEMA
from auto_research.sidecars import ArtifactRef, SidecarEnvelope
from auto_research.validators import write_validated_sidecar

if TYPE_CHECKING:
    from auto_research.budget import BudgetConfig
    from auto_research.claude_runner import ClaudeRunner
    from auto_research.events import EventEmitter
    from auto_research.state import RunState


PROMPT = """You are reading summaries of {n_papers} academic papers in the same area.
Identify {n_gaps} *unaddressed* gaps in this literature — questions the field has
not adequately answered yet. For each gap, return:
  - gap_description (1-2 sentences)
  - why_unaddressed (1-2 sentences)
  - why_important (1-2 sentences)
  - suggested_method (1 sentence; what kind of paper would fill it?)

Also include a top-level "chosen_index" (integer, 0-indexed) flagging which gap
is the most tractable to address in a single paper. Use the structured output schema.
{rigor_hint}.
{research_idea_seed}

PAPER SUMMARIES BEGIN
---
{summaries}
---
PAPER SUMMARIES END
"""

PAPER_SUMMARIES_DIGEST_CHARS = 24_000
PAPER_SUMMARY_MIN_CHARS = 350


def _slugify(s: str) -> str:
    s = re.sub(r"[^a-z0-9\s-]+", "", s.lower())
    s = re.sub(r"\s+", "-", s.strip())
    return s[:40].strip("-")


def run(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
) -> RunState:
    workspace = Path(state.workspace_path)
    summaries_path = workspace / "quality_reports" / "paper_summaries.md"
    if not summaries_path.exists():
        if state.research_idea:
            return _use_research_idea_as_topic(state, workspace, emit)
        raise RuntimeError("paper_summaries.md missing; ingest stage did not complete")
    summaries_text = summaries_path.read_text()
    valid_summaries = _valid_summary_sections(summaries_text)
    n_papers = len(valid_summaries)
    if n_papers == 0:
        if state.research_idea:
            return _use_research_idea_as_topic(state, workspace, emit)
        raise RuntimeError("no usable paper summaries; refusing to produce empty gap report")

    builder = PromptBuilder(stage="gap_finder", workspace=workspace, emit=emit)
    builder.add_instruction(
        "gap_finder_contract",
        PROMPT.format(
            n_papers=n_papers,
            n_gaps=3,
            summaries="Use the paper summaries digest below.",
            rigor_hint=budget.rigor_hint,
            research_idea_seed=_research_idea_seed(state.research_idea),
        ),
        required=True,
    )
    builder.add_context_section(
        "Paper Summaries Digest",
        _paper_summaries_digest(valid_summaries),
        source_path="quality_reports/paper_summaries.md",
        reason="balanced input paper summaries digest for gap selection",
        priority=20,
        required=True,
    )
    builder.add_user_context()
    prompt = builder.render()
    data = runner.run_json(
        prompt,
        workspace,
        schema=GAP_SCHEMA,
        emit=emit,
        stage="gap_finder",
        profile="structured_reasoning",
    )
    gaps = data.get("gaps", []) or []
    gaps = [g for g in gaps if isinstance(g, dict) and str(g.get("gap_description", "")).strip()]
    if not gaps:
        raise RuntimeError("gap_finder returned no non-empty gaps")
    chosen_index = int(data.get("chosen_index", 0) or 0)
    chosen_index = max(0, min(chosen_index, len(gaps) - 1)) if gaps else 0

    data["gaps"] = gaps
    chosen = gaps[chosen_index]
    topic = chosen.get("gap_description", "untitled gap")
    if not str(topic).strip() or str(topic).strip() == "[empty]":
        raise RuntimeError("gap_finder chose an empty topic")
    state.gap_topic = topic
    state.gap_topic_slug = _slugify(topic) or "gap"

    target = workspace / "quality_reports" / "identified_gaps.md"
    target.write_text(_render(data, chosen_index))
    _write_topic_manifest(state, workspace, emit, target, data, chosen_index, source_mode="papers")
    emit.emit("info", message=f"chose gap #{chosen_index}: {topic[:80]}")
    return state


def _research_idea_seed(research_idea: str | None) -> str:
    idea = (research_idea or "").strip()
    if not idea:
        return ""
    return f"""USER RESEARCH IDEA BEGIN
The user supplied this initial research idea at project creation:
{idea}
USER RESEARCH IDEA END

Treat the user research idea as a strong seed. Use the paper summaries to refine,
validate, or narrowly reframe a topic aligned with the idea unless the summaries
strongly indicate that a nearby framing would be more credible and tractable.
"""


def _use_research_idea_as_topic(
    state: RunState,
    workspace: Path,
    emit: EventEmitter,
) -> RunState:
    idea = (state.research_idea or "").strip()
    if not idea:
        raise RuntimeError("paper_summaries.md missing and no research idea was supplied")

    state.gap_topic = idea
    state.gap_topic_slug = _slugify(idea) or "research-idea"
    target = workspace / "quality_reports" / "identified_gaps.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "\n".join(
            [
                "# Identified Gaps",
                "",
                "## Initial Research Idea \u2190 chosen",
                f"**Description.** {idea}",
                "",
                "**Source.** User supplied this research idea at project creation.",
                "",
                (
                    "**Suggested method.** Proceed directly to data acquisition and project "
                    "specification using this idea as the seed topic."
                ),
                "",
            ]
        )
    )
    _write_topic_manifest(
        state,
        workspace,
        emit,
        target,
        {"gaps": [{"gap_description": idea, "suggested_method": "User-supplied research idea."}], "chosen_index": 0},
        0,
        source_mode="research_idea",
    )
    emit.emit("info", message=f"using initial research idea: {idea[:80]}")
    return state


def _write_topic_manifest(
    state: RunState,
    workspace: Path,
    emit: EventEmitter,
    report: Path,
    data: dict,
    chosen_index: int,
    *,
    source_mode: str,
) -> None:
    gaps = data.get("gaps", []) or []
    chosen = gaps[chosen_index] if 0 <= chosen_index < len(gaps) else {}
    rel = report.relative_to(workspace).as_posix()
    sidecar = SidecarEnvelope(
        sidecar_type="topic_manifest",
        stage="topic_seed",
        source_markdown=rel,
        summary=str(chosen.get("gap_description") or state.gap_topic or "")[:500],
        artifacts=[ArtifactRef(path=rel, kind="report", required=True)],
        payload={
            "selected_topic": state.gap_topic,
            "selected_slug": state.gap_topic_slug,
            "source_mode": source_mode,
            "chosen_index": chosen_index,
            "alternatives": gaps,
        },
    )
    path = write_validated_sidecar(workspace, sidecar, emit=emit)
    state.sidecar_paths["topic_manifest"] = str(path.relative_to(workspace))
    state.validation_status = sidecar.validation.get("status")


def _parse_json(text: str) -> dict:
    try:
        return extract_first_json_object(text)
    except ValueError:
        return {"gaps": [], "chosen_index": 0}


def _valid_summary_sections(markdown: str) -> list[str]:
    sections: list[str] = []
    for raw in re.split(r"(?m)^##\s+", markdown):
        raw = raw.strip()
        if not raw or raw.startswith("#"):
            continue
        if "_Ingest error:_" in raw:
            continue
        if "- **File:**" not in raw:
            continue
        sections.append("## " + raw)
    return sections


def _paper_summaries_digest(
    sections: list[str],
    *,
    max_chars: int = PAPER_SUMMARIES_DIGEST_CHARS,
) -> str:
    if not sections:
        return ""
    joined = "\n\n".join(sections)
    if len(joined) <= max_chars:
        return joined

    header = (
        f"Balanced digest of {len(sections)} paper summaries. Long fields are truncated "
        "per paper; full summaries remain available at quality_reports/paper_summaries.md."
    )
    per_section = max(PAPER_SUMMARY_MIN_CHARS, (max_chars - len(header) - 2 * len(sections)) // len(sections))
    compact = _join_compact_summaries(sections, header, per_section)
    if len(compact) <= max_chars:
        return compact

    per_section = max(120, (max_chars - len(header) - 2 * len(sections)) // len(sections))
    compact = _join_compact_summaries(sections, header, per_section)
    if len(compact) <= max_chars:
        return compact
    return compact[: max(0, max_chars - 80)].rstrip() + "\n\n[paper summaries digest truncated]"


def _join_compact_summaries(sections: list[str], header: str, per_section: int) -> str:
    return header + "\n\n" + "\n\n".join(_compact_summary_section(section, per_section) for section in sections)


def _compact_summary_section(section: str, limit: int) -> str:
    lines = [line.rstrip() for line in section.splitlines() if line.strip()]
    if not lines:
        return ""
    kept = [lines[0]]
    markers = (
        "- **File:**",
        "**Abstract.**",
        "**Methods.**",
        "**Key findings.**",
        "**Identified gaps.**",
    )
    for line in lines[1:]:
        stripped = line.strip()
        if any(stripped.startswith(marker) for marker in markers):
            kept.append(stripped)
    compact = "\n".join(kept) if len(kept) > 1 else section.strip()
    if len(compact) <= limit:
        return compact
    return _truncate_summary_fields(kept, limit)


def _truncate_summary_fields(lines: list[str], limit: int) -> str:
    if not lines:
        return ""
    fixed = lines[:2] if len(lines) > 1 and lines[1].startswith("- **File:**") else lines[:1]
    fields = lines[len(fixed):]
    if not fields:
        text = "\n".join(fixed)
        return text[: max(0, limit - 38)].rstrip() + "\n[summary truncated for prompt budget]"
    fixed_text = "\n".join(fixed)
    remaining = max(80, limit - len(fixed_text) - len(fields) - 45)
    per_field = max(80, remaining // len(fields))
    truncated = fixed + [_truncate_line(line, per_field) for line in fields]
    text = "\n".join(truncated)
    if len(text) <= limit:
        return text + "\n[summary fields truncated for prompt budget]"
    per_field = max(40, (limit - len(fixed_text) - len(fields) - 45) // len(fields))
    truncated = fixed + [_truncate_line(line, per_field) for line in fields]
    return "\n".join(truncated)[: max(0, limit - 45)].rstrip() + "\n[summary fields truncated for prompt budget]"


def _truncate_line(line: str, limit: int) -> str:
    if len(line) <= limit:
        return line
    return line[: max(0, limit - 16)].rstrip() + " [truncated]"


def _render(data: dict, chosen_index: int) -> str:
    gaps = data.get("gaps", []) or []
    lines = ["# Identified Gaps\n"]
    for i, g in enumerate(gaps):
        marker = " ← chosen" if i == chosen_index else ""
        lines.append(f"## Gap {i + 1}{marker}")
        lines.append(f"**Description.** {g.get('gap_description', '')}")
        lines.append(f"**Why unaddressed.** {g.get('why_unaddressed', '')}")
        lines.append(f"**Why important.** {g.get('why_important', '')}")
        lines.append(f"**Suggested method.** {g.get('suggested_method', '')}\n")
    if not gaps:
        lines.append("_No gaps parsed from response._")
    return "\n".join(lines)
