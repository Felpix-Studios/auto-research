"""Stage 3 — data_acquirer: decide whether to do empirical work or fall back to a theoretical paper.

For v0 the engine doesn't actually fetch data. This stage produces a written data plan
(saved as a data_exploration report). The downstream stages read it and act accordingly.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from auto_research.json_utils import extract_first_json_object
from auto_research.schemas import DATA_DECISION_SCHEMA
from auto_research.user_context import append_context_to_prompt

if TYPE_CHECKING:
    from auto_research.budget import BudgetConfig
    from auto_research.claude_runner import ClaudeRunner
    from auto_research.events import EventEmitter
    from auto_research.state import RunState


PROMPT = """You are deciding how to address this research gap:

GAP: {gap}

Field: {field}

Return a JSON object with these keys:
  decision: one of "public_api", "replication_archive", "theoretical_fallback"
  reasoning: 2-3 sentences explaining the choice
  dataset_candidates: array of objects, each with:
    name (string), provider (string), access (string: "public" | "restricted"),
    url (string, optional), why_relevant (1 sentence)
    — at most 5 entries. Empty array OK if "theoretical_fallback".
  fetch_plan: short paragraph describing what data you'd retrieve / how the analysis would
    proceed if data were available. For "theoretical_fallback", describe the synthesis approach.

Use the structured output schema. {rigor_hint}.
"""


def run(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
) -> RunState:
    workspace = Path(state.workspace_path)
    field = _detect_field(workspace)
    prompt = PROMPT.format(
        gap=state.gap_topic or "(no gap recorded)",
        field=field,
        rigor_hint=budget.rigor_hint,
    )
    prompt = append_context_to_prompt(prompt, workspace)
    try:
        data = runner.run_json(
            prompt,
            workspace,
            schema=DATA_DECISION_SCHEMA,
            emit=emit,
            stage="data_acquirer",
            profile="structured_reasoning",
        )
    except Exception as e:
        emit.emit("info", stage="data_acquirer", message=f"structured data decision failed: {e}")
        data = {
            "decision": "theoretical_fallback",
            "reasoning": (
                "The automated data-decision step did not return valid structured output. "
                "The engine is proceeding conservatively with a theoretical synthesis."
            ),
            "dataset_candidates": [],
            "fetch_plan": "Synthesize the input literature and defer empirical data acquisition.",
        }
    decision = data.get("decision", "theoretical_fallback")
    if decision not in ("public_api", "replication_archive", "theoretical_fallback"):
        decision = "theoretical_fallback"
    if not str(data.get("reasoning", "")).strip():
        data["reasoning"] = (
            "No reliable public data plan was returned, so the engine is proceeding "
            "with the v0 theoretical fallback."
        )
    if not str(data.get("fetch_plan", "")).strip():
        data["fetch_plan"] = "Synthesize the input papers and state data needs for a future revision."

    # v0: even if the model claims a public API, we don't actually fetch it.
    # Treat anything other than the model explicitly choosing theoretical_fallback as a planned
    # empirical approach, but we still skip /data-analysis in v0 because nothing has been
    # downloaded. Setting `used_theoretical_fallback = True` regardless makes the rest of the
    # pipeline behave correctly. The decision is preserved in the report for honesty.
    state.used_theoretical_fallback = True

    slug = state.gap_topic_slug or "topic"
    target = workspace / "quality_reports" / f"data_exploration_{slug}.md"
    target.write_text(_render(data, decision))
    emit.emit("info", message=f"data decision: {decision} (v0: pipeline proceeds as theoretical)")
    return state


def _detect_field(workspace: Path) -> str:
    profile = workspace / "references" / "domain-profile.md"
    if not profile.exists():
        return "unknown"
    raw_text = profile.read_text()
    lines = raw_text.splitlines()
    for idx, line in enumerate(lines):
        if line.strip().lower() == "## field":
            for value in lines[idx + 1 :]:
                value = value.strip()
                if value:
                    return value
    text = raw_text.lower()
    if "political science" in text:
        return "political science"
    if "economics" in text:
        return "economics"
    if "sociology" in text:
        return "sociology"
    return "unknown"


def _parse_json(text: str) -> dict:
    try:
        return extract_first_json_object(text)
    except ValueError:
        return {"decision": "theoretical_fallback"}


def _render(data: dict, decision: str) -> str:
    lines = ["# Data Exploration\n"]
    lines.append(f"**Decision.** `{decision}`\n")
    lines.append(f"**Reasoning.** {data.get('reasoning', '')}\n")
    candidates = data.get("dataset_candidates", []) or []
    if candidates:
        lines.append("## Candidate Datasets\n")
        for c in candidates:
            name = c.get("name", "")
            provider = c.get("provider", "")
            access = c.get("access", "")
            url = c.get("url", "")
            why = c.get("why_relevant", "")
            line = f"- **{name}** ({provider}, {access})"
            if url:
                line += f" — {url}"
            if why:
                line += f"\n  - {why}"
            lines.append(line)
    plan = data.get("fetch_plan", "")
    if plan:
        lines.append("\n## Fetch Plan / Synthesis Approach\n")
        lines.append(plan)
    lines.append(
        "\n---\n"
        "_Note (v0 engine): data acquisition is not yet automated. The pipeline proceeds as a "
        "theoretical / synthesis paper regardless of `decision` above. The decision is recorded for honesty._"
    )
    return "\n".join(lines)
