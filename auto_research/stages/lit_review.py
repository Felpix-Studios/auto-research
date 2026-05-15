"""Stage 4 — lit_review: invoke /lit-review and merge BibTeX entries."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from auto_research.claude_profiles import plugin_skill
from auto_research.claude_runner import require_clean_exit
from auto_research.prompt_policy import ARTIFACT_FIRST_SUFFIX
from auto_research.user_context import append_context_to_prompt

if TYPE_CHECKING:
    from auto_research.budget import BudgetConfig
    from auto_research.claude_runner import ClaudeRunner
    from auto_research.events import EventEmitter
    from auto_research.state import RunState


def run(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
) -> RunState:
    workspace = Path(state.workspace_path)
    topic = state.gap_topic or "the project topic in quality_reports/project_spec_*.md"
    prompt = (
        f"/lit-review {topic}\n\n"
        f"Use roughly {budget.lit_review_fanout} librarian agents in parallel and follow citation chains. "
        f"{budget.rigor_hint}. Save the report to "
        f"quality_reports/lit_review_<sanitized_topic>.md as usual.\n\n"
        f"{ARTIFACT_FIRST_SUFFIX}"
    )
    prompt = append_context_to_prompt(prompt, workspace)
    before = _snapshot(workspace, "quality_reports/lit_review_*.md")
    result = runner.run(
        prompt,
        workspace,
        emit=emit,
        stage="lit_review",
        profile=plugin_skill(budget.librarian_model),
    )
    require_clean_exit(result, "lit_review")
    if result.slash_commands is not None and "social-science-research:lit-review" not in result.slash_commands:
        raise RuntimeError("social-science-research plugin not loaded for /lit-review")

    matches = _new_files(workspace, "quality_reports/lit_review_*.md", before)
    if not matches:
        raise RuntimeError("lit_review produced no new lit_review_*.md report")
    report = matches[-1]
    state.lit_review_report_path = str(report.relative_to(workspace))
    appended = _merge_bibtex_entries(workspace, report)
    emit.emit(
        "info",
        message=f"lit_review wrote {report.name}; merged {appended} bib entries",
        output_files=[str(report.relative_to(workspace)), "Bibliography_base.bib"],
    )
    return state


def _snapshot(workspace: Path, glob: str) -> dict[Path, int]:
    return {p: p.stat().st_mtime_ns for p in workspace.glob(glob)}


def _new_files(workspace: Path, glob: str, before: dict[Path, int]) -> list[Path]:
    files = [
        p
        for p in workspace.glob(glob)
        if p not in before or p.stat().st_mtime_ns > before[p]
    ]
    return sorted(files, key=lambda p: p.stat().st_mtime_ns)


_BIB_ENTRY_START_RE = re.compile(r"@([A-Za-z]+)\s*\{\s*([^,\s]+)\s*,", re.MULTILINE)
_BIB_KEY_RE = re.compile(r"@\w+\s*\{\s*([^,\s]+)\s*,")


def _merge_bibtex_entries(workspace: Path, report: Path) -> int:
    bib_path = workspace / "Bibliography_base.bib"
    bib_path.touch()
    existing = bib_path.read_text(errors="replace")
    existing_keys = {
        m.group(1).strip()
        for m in _BIB_KEY_RE.finditer(existing)
        if m.group(1).strip()
    }
    entries = _extract_bibtex_entries(report.read_text(errors="replace"))
    new_entries: list[str] = []
    for entry in entries:
        key_match = _BIB_KEY_RE.search(entry)
        if not key_match:
            continue
        key = key_match.group(1).strip()
        if not key or key in existing_keys:
            continue
        existing_keys.add(key)
        new_entries.append(entry.strip())

    if not new_entries:
        return 0
    prefix = "" if not existing.strip() else "\n\n"
    bib_path.write_text(existing.rstrip() + prefix + "\n\n".join(new_entries) + "\n")
    return len(new_entries)


def _extract_bibtex_entries(text: str) -> list[str]:
    entries: list[str] = []
    for match in _BIB_ENTRY_START_RE.finditer(text):
        entry_type = match.group(1).lower()
        if entry_type in {"comment", "preamble", "string"}:
            continue
        start = match.start()
        open_brace = text.find("{", match.start(), match.end())
        if open_brace < 0:
            continue
        end = _balanced_entry_end(text, open_brace)
        if end is None:
            continue
        entry = text[start:end].strip()
        if _valid_bibtex_entry(entry):
            entries.append(entry)
    return entries


def _balanced_entry_end(text: str, open_brace_idx: int) -> int | None:
    depth = 0
    in_quote = False
    escaped = False
    for idx in range(open_brace_idx, len(text)):
        ch = text[idx]
        if escaped:
            escaped = False
            continue
        if ch == "\\":
            escaped = True
            continue
        if ch == '"':
            in_quote = not in_quote
            continue
        if in_quote:
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return idx + 1
    return None


def _valid_bibtex_entry(entry: str) -> bool:
    if not _BIB_KEY_RE.search(entry):
        return False
    return entry.count("{") == entry.count("}")
