"""Stage 2 — gap_finder: identify literature gaps from the paper summaries."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from auto_research.json_utils import extract_first_json_object
from auto_research.schemas import GAP_SCHEMA
from auto_research.user_context import append_context_to_prompt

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

PAPER SUMMARIES BEGIN
---
{summaries}
---
PAPER SUMMARIES END
"""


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
        raise RuntimeError("paper_summaries.md missing; ingest stage did not complete")
    summaries_text = summaries_path.read_text()
    valid_summaries = _valid_summary_sections(summaries_text)
    n_papers = len(valid_summaries)
    if n_papers == 0:
        raise RuntimeError("no usable paper summaries; refusing to produce empty gap report")

    prompt = PROMPT.format(
        n_papers=n_papers,
        n_gaps=3,
        summaries="\n\n".join(valid_summaries)[:60_000],
        rigor_hint=budget.rigor_hint,
    )
    prompt = append_context_to_prompt(prompt, workspace)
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
    emit.emit("info", message=f"chose gap #{chosen_index}: {topic[:80]}")
    return state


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
