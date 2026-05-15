"""Stage 6 — data_finder: invoke /data-finder and decide if analysis is automatable."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

from auto_research.claude_runner import require_clean_exit
from auto_research.prompt_policy import ARTIFACT_FIRST_SUFFIX
from auto_research.schemas import DATA_SELECTION_SCHEMA
from auto_research.stages import spec_writer
from auto_research.user_context import append_context_to_prompt

if TYPE_CHECKING:
    from auto_research.budget import BudgetConfig
    from auto_research.claude_runner import ClaudeRunner
    from auto_research.events import EventEmitter
    from auto_research.state import RunState


DATA_FINDER_SUFFIX = """Use the latest project spec, preferring `quality_reports/specs/project_spec_*.md`.
Do not ask the user any questions.
Choose conservative defaults when variables are underspecified.
Include:
- a ranked candidate dataset list,
- the recommended path forward,
- access path with URL or local path,
- and an R ingest recipe.
Only recommend an empirical path if the data are public and automatable in this workspace.
Save the report to `quality_reports/data_exploration_<sanitized_topic>.md`.
Also write the data-selection decision to `quality_reports/data_selection_<sanitized_topic>.json`
with keys matching the structured data-selection schema.
{artifact_suffix}
"""


SELECTION_PROMPT = """Extract the data-selection decision from this `/data-finder` report.

Use the structured output schema. A dataset is usable only if it is both public and
automatable from the current workspace. Restricted, manual-application, email-only,
login-gated, or non-downloadable sources are not automatable for this run.

Return:
- data_available: true if a plausible dataset exists
- automatable: true only if the engine can fetch or read it without manual access
- best_dataset
- access_type
- source_url_or_path
- analysis_goal
- reasoning

PROJECT SPEC
---
{spec}
---

DATA-FINDER REPORT
---
{report}
---

EXTRA CONTEXT
---
{extra_context}
---
"""


def run(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
    *,
    extra_context: str | None = None,
    backtrack: bool = False,
) -> RunState:
    workspace = Path(state.workspace_path)
    if state.used_theoretical_fallback or state.research_track == "theoretical":
        emit.emit("info", stage="data_finder", message="skipping /data-finder: theoretical track")
        return state
    if state.research_track and state.research_track != "empirical":
        emit.emit("info", stage="data_finder", message=f"skipping /data-finder: track={state.research_track}")
        return state

    prompt = "/data-finder from spec\n\n" + DATA_FINDER_SUFFIX.format(
        artifact_suffix=ARTIFACT_FIRST_SUFFIX
    )
    if extra_context:
        prompt += "\nReviewer/backtrack context:\n---\n" + extra_context[:30_000] + "\n---\n"
    prompt += "\n" + budget.rigor_hint + "."
    prompt = append_context_to_prompt(prompt, workspace)

    before = _snapshot(workspace, "quality_reports/data_exploration_*.md")
    result = runner.run(
        prompt,
        workspace,
        emit=emit,
        stage="data_finder_backtrack" if backtrack else "data_finder",
    )
    require_clean_exit(result, "data_finder")
    if (
        result.slash_commands is not None
        and "social-science-research:data-finder" not in result.slash_commands
    ):
        raise RuntimeError("social-science-research plugin not loaded for /data-finder")

    report = _newest_after(workspace, "quality_reports/data_exploration_*.md", before)
    if report is None:
        raise RuntimeError("data_finder produced no new data_exploration_*.md report")
    state.data_finder_report_path = str(report.relative_to(workspace))

    selection = _select_data(state, runner, budget, emit, workspace, report, extra_context)
    selection_path = _write_selection(workspace, state.gap_topic_slug or "topic", selection)
    state.data_selection_path = str(selection_path.relative_to(workspace))
    state.data_available = bool(selection.get("data_available"))
    state.data_automatable = bool(selection.get("automatable"))
    state.data_source = str(selection.get("source_url_or_path") or selection.get("best_dataset") or "").strip() or None

    if not _is_public_automatable(selection):
        reason = str(selection.get("reasoning") or "No public, automatable dataset was selected.")
        fallback = workspace / "quality_reports" / f"data_fallback_{state.gap_topic_slug or 'topic'}.md"
        fallback.write_text(_render_fallback(selection, reason))
        state = spec_writer.write_fallback_spec(state, workspace, reason, emit)
        emit.emit(
            "info",
            stage="data_finder",
            message="no public automatable dataset; switching to theoretical fallback",
            output_files=[str(fallback.relative_to(workspace)), str(selection_path.relative_to(workspace))],
        )
        return state

    state.research_track = "empirical"
    state.used_theoretical_fallback = False
    emit.emit(
        "info",
        stage="data_finder",
        message=f"selected dataset: {selection.get('best_dataset')}",
        output_files=[str(report.relative_to(workspace)), str(selection_path.relative_to(workspace))],
    )
    return state


def _select_data(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
    workspace: Path,
    report: Path,
    extra_context: str | None,
) -> dict:
    sidecar = _newest_data_selection_sidecar(workspace, report)
    if sidecar is not None:
        try:
            data = json.loads(sidecar.read_text(errors="replace"))
            if _valid_data_selection(data):
                emit.emit(
                    "info",
                    stage="data_selection",
                    message=f"used sidecar selection {sidecar.name}",
                )
                return _normalize_selection(data, state)
        except json.JSONDecodeError:
            pass
    spec_path = _latest(workspace, "quality_reports/specs/project_spec_*.md") or _latest(
        workspace, "quality_reports/project_spec_*.md"
    )
    prompt = SELECTION_PROMPT.format(
        spec=_read(spec_path, 30_000) if spec_path else "",
        report=_read(report, 60_000),
        extra_context=(extra_context or "")[:20_000],
    )
    prompt += "\n" + budget.rigor_hint + "."
    prompt = append_context_to_prompt(prompt, workspace)
    try:
        data = runner.run_json(
            prompt,
            workspace,
            schema=DATA_SELECTION_SCHEMA,
            emit=emit,
            stage="data_selection",
            profile="structured_reasoning",
        )
    except Exception as e:
        emit.emit("info", stage="data_selection", message=f"structured selection failed: {e}")
        data = _heuristic_selection(report.read_text(errors="replace"))
    return _normalize_selection(data, state)


def _newest_data_selection_sidecar(workspace: Path, report: Path) -> Path | None:
    candidates = sorted(
        (workspace / "quality_reports").glob("data_selection_*.json"),
        key=lambda p: p.stat().st_mtime_ns,
    )
    after_report = [p for p in candidates if p.stat().st_mtime_ns >= report.stat().st_mtime_ns]
    return after_report[-1] if after_report else None


def _valid_data_selection(data: object) -> bool:
    if not isinstance(data, dict):
        return False
    required = {
        "data_available",
        "automatable",
        "best_dataset",
        "access_type",
        "source_url_or_path",
        "analysis_goal",
        "reasoning",
    }
    if not required.issubset(data):
        return False
    return isinstance(data["data_available"], bool) and isinstance(data["automatable"], bool)


def _normalize_selection(data: dict, state: RunState) -> dict:
    access = str(data.get("access_type") or "unknown").strip().lower()
    allowed = {
        "public_api",
        "public_download",
        "replication_archive",
        "local_file",
        "restricted",
        "manual",
        "none",
        "unknown",
    }
    if access not in allowed:
        access = "unknown"
    best = str(data.get("best_dataset") or "").strip()
    source = str(data.get("source_url_or_path") or "").strip()
    analysis_goal = str(data.get("analysis_goal") or "").strip()
    return {
        "data_available": bool(data.get("data_available")),
        "automatable": bool(data.get("automatable")),
        "best_dataset": best or "No usable public dataset selected",
        "access_type": access,
        "source_url_or_path": source,
        "analysis_goal": analysis_goal or state.gap_topic or "Analyze the selected research question.",
        "reasoning": str(data.get("reasoning") or "").strip()
        or "No structured reasoning was returned.",
    }


def _heuristic_selection(text: str) -> dict:
    lower = text.lower()
    restricted = any(
        term in lower
        for term in ("restricted", "manual", "application required", "email", "login", "not public")
    )
    public = any(term in lower for term in ("public", "api", "download", "replication archive"))
    url_match = re.search(r"https?://\S+", text)
    has_recipe = "r ingest" in lower or "read_" in lower or "download.file" in lower
    automatable = public and not restricted and (has_recipe or bool(url_match))
    return {
        "data_available": public or bool(url_match),
        "automatable": automatable,
        "best_dataset": _first_heading_or_dataset(text),
        "access_type": "public_download" if automatable else ("restricted" if restricted else "unknown"),
        "source_url_or_path": url_match.group(0).rstrip(").,") if url_match else "",
        "analysis_goal": "Run the empirical analysis recommended by `/data-finder`.",
        "reasoning": (
            "Heuristic extraction found a public automatable access path."
            if automatable
            else "Heuristic extraction did not find a public, automatable access path."
        ),
    }


def _is_public_automatable(selection: dict) -> bool:
    if not bool(selection.get("data_available")) or not bool(selection.get("automatable")):
        return False
    return str(selection.get("access_type") or "").lower() in {
        "public_api",
        "public_download",
        "replication_archive",
        "local_file",
    }


def _write_selection(workspace: Path, slug: str, selection: dict) -> Path:
    target = workspace / "quality_reports" / f"data_selection_{slug}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(selection, indent=2) + "\n")
    return target


def _render_fallback(selection: dict, reason: str) -> str:
    return "\n".join(
        [
            "# Data Fallback",
            "",
            "The run is continuing autonomously as a theoretical/literature-synthesis paper.",
            "",
            f"- **Best dataset considered:** {selection.get('best_dataset')}",
            f"- **Access type:** {selection.get('access_type')}",
            f"- **Source:** {selection.get('source_url_or_path') or 'N/A'}",
            f"- **Reason:** {reason}",
            "",
            "Unsupported empirical claims should be removed from the project spec and manuscript.",
        ]
    )


def _first_heading_or_dataset(text: str) -> str:
    for line in text.splitlines():
        stripped = line.strip(" #*-")
        if stripped and any(word in stripped.lower() for word in ("dataset", "data", "archive")):
            return stripped[:160]
    return "No usable public dataset selected"


def _snapshot(workspace: Path, glob: str) -> dict[Path, int]:
    return {p: p.stat().st_mtime_ns for p in workspace.glob(glob)}


def _newest_after(workspace: Path, glob: str, before: dict[Path, int]) -> Path | None:
    files = sorted(
        [p for p in workspace.glob(glob) if p not in before or p.stat().st_mtime_ns > before[p]],
        key=lambda p: p.stat().st_mtime_ns,
    )
    return files[-1] if files else None


def _latest(workspace: Path, glob: str) -> Path | None:
    files = sorted(workspace.glob(glob), key=lambda p: p.stat().st_mtime_ns)
    return files[-1] if files else None


def _read(path: Path | None, limit: int) -> str:
    if path is None or not path.exists():
        return ""
    return path.read_text(errors="replace")[:limit]
