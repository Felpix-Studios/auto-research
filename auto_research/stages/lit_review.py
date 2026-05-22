"""Stage 4 — lit_review: invoke /lit-review and merge BibTeX entries."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from auto_research.claude_runner import require_clean_exit
from auto_research.context_builder import PromptBuilder
from auto_research.literature_downloads import download_lit_review_papers
from auto_research.prompt_policy import ARTIFACT_FIRST_SUFFIX, stage_output_contract
from auto_research.sidecars import ArtifactRef, SidecarEnvelope
from auto_research.stage_policy import runner_kwargs
from auto_research.validators import emit_report_budget_warnings, write_validated_sidecar

if TYPE_CHECKING:
    from auto_research.budget import BudgetConfig
    from auto_research.claude_runner import ClaudeRunner
    from auto_research.events import EventEmitter
    from auto_research.state import RunState


def _effort_lit_review_contract(budget: BudgetConfig) -> str:
    return f"""AutoResearch effort-specific lit-review contract:
- This is a bounded automated run. Preserve the lit-review skill's verification rules, but follow the effort-specific librarian deployment plan below.
- Effort mode: {budget.name}.
- Requested total librarian agents: {budget.lit_review_plan.total_librarian_agents}.
- Anchor-paper target: roughly {budget.lit_review_plan.anchor_papers} most relevant papers before citation-chain browsing.

Librarian deployment plan:
{budget.lit_review_plan.prompt_instruction}

Execution rules:
- Do not dispatch optional exploratory Librarian agents beyond the selected effort-specific plan.
- The first-pass discovery agents should return only final selected papers, not long search logs.
- Citation-chain agents should work from the selected anchor papers, deduplicate against first-pass discovery results, and avoid second-level snowballing unless necessary to fix an obvious coverage gap.
- Use Semantic Scholar API first for citation-chain work when available.
- Verify authors/year/venue/DOI for selected HIGH or MEDIUM papers.
- Retry a failed search/fetch/API call once with a simpler query; if still failing, mark a coverage gap or FLAG and continue.

Pass the following bounded-output instruction verbatim into every Librarian Task prompt:
"Bounded output for AutoResearch: minimize tool calls while preserving verification. Return only final selected papers, not long search logs. Caps: Top Journals 8 papers; Working Papers 6 papers; Secondary/Adjacent 5 papers; Backward citation chain 8 papers; Forward citation chain 8 papers. Verify authors/year/venue/DOI only for selected HIGH or MEDIUM papers. Discard low-relevance hits before fetching. Retry a failed search/fetch/API call once with a simpler query; if still failing, mark a coverage gap or FLAG and continue. Keep Summary to 1 sentence and Relevance to 1 sentence. Include BibTeX only for verified HIGH/MEDIUM papers; never include BibTeX for FLAG papers."

Citation-chain handling:
- Use the roughly {budget.lit_review_plan.anchor_papers} anchor papers selected by the first-pass discovery agents; do not spend time discovering extra anchors outside the selected effort plan.
- Use Semantic Scholar API first.
- Screen returned references/citations by title, venue, year, and abstract; select from combined results, not per-anchor quotas.
- Do not perform second-level snowballing unless the first citation-chain pass yields fewer than 8 HIGH/MEDIUM relevant papers in that direction.
- If snowballing is needed, snowball only the single strongest newly found paper per direction and stop.
- Deduplicate citation-chain papers against journal and working-paper results before writing detailed entries.

Final report contract:
- Write quality_reports/lit_review_<sanitized_topic>.md.
- Include a fenced JSON block labeled `autoresearch-paper-sources` before the BibTeX section. The JSON schema is exactly:
  {{"papers":[{{"citation_key":"","title":"","doi":"","open_pdf_url":"","landing_url":"","access_status":"open|restricted|unknown"}}]}}
  Include one object for every verified HIGH/MEDIUM paper when metadata is available. Use an empty string when DOI or open PDF URL is unknown. Do not invent URLs.
- Target after deduplication: Low 20-24 papers; Medium 24-30 papers; High 30-36 papers. Quality beats filling the upper bound.
- Do not discard relevant papers found within the bounded search merely to hit a count; synthesize compactly.
- Whole Markdown report budget: Low 4000 words, Medium 5000 words, High 6500 words, including BibTeX where feasible.
- If space is tight, keep verified BibTeX and compress prose.
- Use full Key Papers bullet format for only the top 10 Low / 12 Medium / 16 High papers.
- Put remaining verified papers in a compact table.
- Thematic Organization: max 2 short paragraphs per category.
- Gaps: exactly 3 unless there is a strong reason for 4-5.
- Suggested Next Steps: max 3 bullets.
- Chat response must be one sentence with the report path, paper count, and flagged-paper count.

Checkpoint and retry behavior:
- Before web work, read quality_reports/lit_review_checkpoint.md if it exists.
- Reuse angles marked COMPLETE; do not rerun completed searches.
- After each search angle returns, immediately write/update quality_reports/lit_review_checkpoint.md with: angle, COMPLETE/PARTIAL/FAILED, one-line search coverage, selected paper keys, confidence counts, and unresolved gaps.
- On resumed or retried execution, produce the final report from checkpoint plus only missing required angles.
- If a final quality_reports/lit_review_*.md already exists with verified BibTeX, update it instead of relaunching all librarians."""


def run(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
) -> RunState:
    workspace = Path(state.workspace_path)
    topic = state.gap_topic or "the project topic in quality_reports/project_spec_*.md"
    before = _snapshot(workspace, "quality_reports/lit_review_*.md")
    if budget.lit_review_fanout < 3:
        emit.emit(
            "plugin_prompt_warning",
            stage="lit_review",
            message=(
                "requested lit-review fanout is below the plugin-required minimum; "
                "the prompt tells the plugin to obey its required coverage angles"
            ),
            requested_fanout=budget.lit_review_fanout,
            skill_minimum_fanout=3,
        )
    attempt = 1
    while True:
        prompt = _build_lit_review_prompt(state, budget, workspace, topic, emit=emit)
        result = runner.run(
            prompt,
            workspace,
            emit=emit,
            stage="lit_review",
            profile="plugin_skill",
            **runner_kwargs("lit_review"),
        )
        if result.slash_commands is not None and "social-science-research:lit-review" not in result.slash_commands:
            raise RuntimeError("social-science-research plugin not loaded for /lit-review")

        matches = _new_files(workspace, "quality_reports/lit_review_*.md", before)
        report = matches[-1] if matches else _latest(workspace, "quality_reports/lit_review_*.md")
        if report is not None:
            if result.exit_code != 0:
                emit.emit(
                    "stage_recovered",
                    stage="lit_review",
                    message="lit_review invocation exited nonzero but produced a usable report",
                    transient_class=result.transient_class,
                    trace_path=result.trace_path,
                    output_files=[str(report.relative_to(workspace))],
                )
            elif not matches:
                emit.emit(
                    "checkpoint_reused",
                    stage="lit_review",
                    message="reused existing lit_review report instead of relaunching all librarians",
                    output_files=[str(report.relative_to(workspace))],
                )
            break

        if result.exit_code != 0 and result.transient_class is None:
            require_clean_exit(result, "lit_review")

        _emit_stage_retrying(
            emit,
            stage="lit_review",
            attempt=attempt,
            result=result,
            reason="transient_failure" if result.transient_class else "missing_lit_review_report",
        )
        _sleep_between_retries(runner, attempt)
        attempt += 1

    state.lit_review_report_path = str(report.relative_to(workspace))
    appended = _merge_bibtex_entries(workspace, report)
    download_manifest = download_lit_review_papers(workspace, report, emit=emit)
    state.sidecar_paths["paper_download_manifest"] = str(download_manifest.relative_to(workspace))
    emit_report_budget_warnings(workspace, emit, "lit_review", report)
    _write_lit_review_manifest(state, workspace, emit, report, appended)
    emit.emit(
        "info",
        message=f"lit_review wrote {report.name}; merged {appended} bib entries",
        output_files=[str(report.relative_to(workspace)), "Bibliography_base.bib"],
    )
    return state


def _build_lit_review_prompt(
    state: RunState,
    budget: BudgetConfig,
    workspace: Path,
    topic: str | None = None,
    emit: EventEmitter | None = None,
) -> str:
    topic = topic or state.gap_topic or "the project topic in quality_reports/project_spec_*.md"
    builder = PromptBuilder(stage="lit_review", workspace=workspace, emit=emit)
    builder.add_instruction(
        "lit_review_contract",
        f"/lit-review {topic}\n\n"
        f"{_effort_lit_review_contract(budget)}\n\n"
        f"{ARTIFACT_FIRST_SUFFIX}\n"
        f"{stage_output_contract('lit_review')}\n\n"
        f"{budget.rigor_hint}.",
        required=True,
    )
    builder.add_user_context()
    return builder.render()


def _emit_stage_retrying(
    emit: EventEmitter,
    *,
    stage: str,
    attempt: int,
    result,
    reason: str,
) -> None:
    backoff = _retry_backoff_s(attempt)
    emit.emit(
        "stage_retrying",
        stage=stage,
        attempt=attempt,
        reason=reason,
        transient_class=getattr(result, "transient_class", None),
        last_trace_path=getattr(result, "trace_path", None),
        next_backoff_s=backoff,
        message=f"{stage} did not produce required artifacts; retrying",
    )


def _retry_backoff_s(attempt: int) -> float:
    return [30.0, 90.0, 180.0][attempt - 1] if attempt <= 3 else 300.0


def _sleep_between_retries(runner: ClaudeRunner, attempt: int) -> None:
    sleeper = getattr(runner, "_sleep_with_cancel", None)
    if callable(sleeper):
        sleeper(_retry_backoff_s(attempt))


def _write_lit_review_manifest(
    state: RunState,
    workspace: Path,
    emit: EventEmitter,
    report: Path,
    appended_bib_entries: int,
) -> None:
    rel = report.relative_to(workspace).as_posix()
    text = report.read_text(errors="replace")
    bib = workspace / "Bibliography_base.bib"
    citation_count = len(_BIB_KEY_RE.findall(bib.read_text(errors="replace"))) if bib.exists() else 0
    sidecar = SidecarEnvelope(
        sidecar_type="lit_review_manifest",
        stage="lit_review",
        source_markdown=rel,
        summary=_first_nonempty_lines(text, 4),
        artifacts=[
            ArtifactRef(path=rel, kind="report", required=True),
            ArtifactRef(path="Bibliography_base.bib", kind="bibliography", required=False),
        ],
        metrics={
            "citation_count": citation_count,
            "appended_bib_entries": appended_bib_entries,
            "word_count": len(re.findall(r"\S+", text)),
        },
        payload={
            "report_path": rel,
            "bibliography_path": "Bibliography_base.bib",
            "key_claims": _bullet_lines(text, limit=20),
            "evidence_gaps": _lines_containing(text, ("gap", "limitation", "future"), limit=20),
            "important_papers": _bib_keys_from_text(text, limit=80),
            "major_literatures": _lines_containing(text, ("literature", "theme", "strand", "category"), limit=20),
            "leading_identification_strategies": _lines_containing(
                text,
                ("identification", "difference-in-differences", "event study", "instrument", "regression discontinuity", "panel"),
                limit=20,
            ),
            "common_datasets": _lines_containing(text, ("data", "dataset", "survey", "administrative", "cps", "acs", "ipums", "bls"), limit=20),
            "empirical_design_risks": _lines_containing(
                text,
                ("risk", "threat", "limitation", "bias", "measurement", "endogeneity", "pre-trend", "placebo"),
                limit=20,
            ),
            "policy_theory_contribution_options": _lines_containing(text, ("contribution", "policy", "theory", "framework"), limit=20),
        },
    )
    path = write_validated_sidecar(workspace, sidecar, emit=emit)
    state.sidecar_paths["lit_review_manifest"] = str(path.relative_to(workspace))
    state.validation_status = sidecar.validation.get("status")


def _snapshot(workspace: Path, glob: str) -> dict[Path, int]:
    return {p: p.stat().st_mtime_ns for p in workspace.glob(glob)}


def _new_files(workspace: Path, glob: str, before: dict[Path, int]) -> list[Path]:
    files = [
        p
        for p in workspace.glob(glob)
        if p not in before or p.stat().st_mtime_ns > before[p]
    ]
    return sorted(files, key=lambda p: p.stat().st_mtime_ns)


def _latest(workspace: Path, glob: str) -> Path | None:
    files = sorted(workspace.glob(glob), key=lambda p: p.stat().st_mtime_ns)
    return files[-1] if files else None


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


def _first_nonempty_lines(text: str, limit: int) -> str:
    lines = [line.strip(" #") for line in text.splitlines() if line.strip(" #")]
    return " ".join(lines[:limit])[:1000]


def _bullet_lines(text: str, *, limit: int) -> list[str]:
    out: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(("-", "*")) and len(stripped) > 8:
            out.append(stripped.lstrip("-* ").strip()[:500])
        if len(out) >= limit:
            break
    return out


def _lines_containing(text: str, needles: tuple[str, ...], *, limit: int) -> list[str]:
    out: list[str] = []
    for line in text.splitlines():
        stripped = " ".join(line.split())
        lower = stripped.lower()
        if stripped and any(needle in lower for needle in needles):
            out.append(stripped[:500])
        if len(out) >= limit:
            break
    return out


def _bib_keys_from_text(text: str, *, limit: int) -> list[str]:
    keys: list[str] = []
    for match in re.finditer(r"@\w+\s*\{\s*([^,\s]+)\s*,", text):
        key = match.group(1).strip()
        if key and key not in keys:
            keys.append(key)
        if len(keys) >= limit:
            break
    return keys
