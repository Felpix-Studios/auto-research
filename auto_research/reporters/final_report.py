"""Final reporter: write run-report.md and CAVEATS.md from state + events.jsonl + plugin outputs."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING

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
    events = _read_events(workspace / "events.jsonl", state.run_id)
    by_stage = _aggregate_by_stage(events)

    _write_run_report(workspace, state, budget, by_stage, events)
    _write_caveats(workspace, state)
    return state


def _read_events(path: Path, run_id: str | None = None) -> list[dict]:
    if not path.exists():
        return []
    out: list[dict] = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if run_id is not None and ev.get("run_id") != run_id:
            continue
        out.append(ev)
    return out


def _aggregate_by_stage(events: list[dict]) -> dict[str, dict]:
    agg: dict[str, dict] = defaultdict(
        lambda: {
            "duration_s": 0.0,
            "cost_usd": 0.0,
            "tokens_in": 0,
            "tokens_out": 0,
            "cache_read_tokens": 0,
            "cache_creation_tokens": 0,
            "claude_calls": 0,
        }
    )
    for ev in events:
        stage = ev.get("stage")
        if not stage:
            continue
        # claude_done is the legacy event name; claude_call_finished is the compact event.
        if ev.get("type") in {"claude_done", "claude_call_finished"}:
            agg[stage]["cost_usd"] += float(ev.get("cost_usd", 0.0) or 0.0)
            agg[stage]["tokens_in"] += int(ev.get("tokens_in", 0) or 0)
            agg[stage]["tokens_out"] += int(ev.get("tokens_out", 0) or 0)
            agg[stage]["cache_read_tokens"] += int(ev.get("cache_read_tokens", 0) or 0)
            agg[stage]["cache_creation_tokens"] += int(ev.get("cache_creation_tokens", 0) or 0)
            agg[stage]["claude_calls"] += 1
        if ev.get("type") == "stage_end":
            agg[stage]["duration_s"] = float(ev.get("duration_s", 0.0) or 0.0)
    return agg


def _aggregate_model_usage(events: list[dict]) -> dict[str, dict]:
    agg: dict[str, dict] = defaultdict(
        lambda: {
            "cost_usd": 0.0,
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_read_tokens": 0,
            "cache_creation_tokens": 0,
            "web_search_requests": 0,
        }
    )
    for ev in events:
        if ev.get("type") not in {"claude_done", "claude_call_finished"}:
            continue
        model_usage = ev.get("model_usage") or {}
        if not isinstance(model_usage, dict):
            continue
        for model, values in model_usage.items():
            if not isinstance(values, dict):
                continue
            agg[model]["cost_usd"] += float(values.get("costUSD", 0.0) or 0.0)
            agg[model]["input_tokens"] += int(values.get("inputTokens", 0) or 0)
            agg[model]["output_tokens"] += int(values.get("outputTokens", 0) or 0)
            agg[model]["cache_read_tokens"] += int(values.get("cacheReadInputTokens", 0) or 0)
            agg[model]["cache_creation_tokens"] += int(
                values.get("cacheCreationInputTokens", 0) or 0
            )
            agg[model]["web_search_requests"] += int(values.get("webSearchRequests", 0) or 0)
    return agg


def _write_run_report(
    workspace: Path,
    state: RunState,
    budget: BudgetConfig,
    by_stage: dict[str, dict],
    events: list[dict],
) -> None:
    target = workspace / "run-report.md"

    total_cost = sum(s["cost_usd"] for s in by_stage.values())
    total_tokens_in = sum(s["tokens_in"] for s in by_stage.values())
    total_tokens_out = sum(s["tokens_out"] for s in by_stage.values())
    total_cache_read = sum(s["cache_read_tokens"] for s in by_stage.values())
    total_cache_creation = sum(s["cache_creation_tokens"] for s in by_stage.values())
    total_duration = sum(s["duration_s"] for s in by_stage.values())
    by_model = _aggregate_model_usage(events)

    artifacts = sorted(_artifact_paths(workspace))
    backtrack_reports = _backtrack_report_paths(workspace)

    lines = [
        "# Run Report",
        "",
        f"- **Workspace:** `{workspace}`",
        f"- **Budget mode:** {budget.name}",
        f"- **Run id:** `{state.run_id}`",
        f"- **Status:** {state.status}",
        f"- **Started:** {state.started_at}",
        f"- **Finished:** {state.finished_at}",
    ]
    if state.error:
        lines.append(f"- **Error:** {state.error}")
    if state.manuscript_path:
        lines.append(f"- **Manuscript:** `{state.manuscript_path}`")
    lines += [
        "",
        "## Totals",
        f"- duration: {total_duration:.1f}s",
        f"- cost: ${total_cost:.4f}",
        f"- tokens (in/out): {total_tokens_in:,} / {total_tokens_out:,}",
        f"- cache tokens (read/created): {total_cache_read:,} / {total_cache_creation:,}",
        "",
        "## Research Design / Data",
        f"- research_track: {state.research_track}",
        f"- theoretical_fallback: {state.used_theoretical_fallback}",
        f"- lit_review_report: `{state.lit_review_report_path}`",
        f"- data_finder_report: `{state.data_finder_report_path}`",
        f"- data_selection: `{state.data_selection_path}`",
        f"- data_available: {state.data_available}",
        f"- data_automatable: {state.data_automatable}",
        f"- data_source: `{state.data_source}`",
        f"- data_backtracks_run: {state.data_backtracks_run}",
        "",
        "## Analysis Loop",
        f"- language: {state.analysis_language}",
        f"- rounds run: {state.analysis_rounds_run}",
        f"- R review reports: {_join_paths(state.r_review_report_paths)}",
        f"- R review Critical count: {state.r_review_critical_count}",
        f"- R review High count: {state.r_review_high_count}",
        "",
        "## QA loop",
        f"- rounds run: {state.qa_rounds_run}",
        f"- quality_gate_score: {state.quality_gate_score}",
        f"- fatal_flaws_count: {state.fatal_flaws_count}",
        f"- backtrack_reports: {_join_paths(backtrack_reports)}",
        "",
        "## Per-stage",
        "",
        "| Stage | Duration (s) | Cost (USD) | Tokens in | Tokens out | Cache read | Cache created | claude calls |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for stage in _STAGE_ORDER:
        s = by_stage.get(stage, {})
        lines.append(
            f"| {stage} | {s.get('duration_s', 0):.1f} | ${s.get('cost_usd', 0):.4f}"
            f" | {s.get('tokens_in', 0):,} | {s.get('tokens_out', 0):,}"
            f" | {s.get('cache_read_tokens', 0):,} | {s.get('cache_creation_tokens', 0):,}"
            f" | {s.get('claude_calls', 0)} |"
        )
    # Stages we may have run that aren't in the canonical order (e.g., per-paper ingest substages)
    for stage in sorted(set(by_stage) - set(_STAGE_ORDER)):
        s = by_stage[stage]
        lines.append(
            f"| {stage} | {s['duration_s']:.1f} | ${s['cost_usd']:.4f}"
            f" | {s['tokens_in']:,} | {s['tokens_out']:,}"
            f" | {s['cache_read_tokens']:,} | {s['cache_creation_tokens']:,}"
            f" | {s['claude_calls']} |"
        )

    if by_model:
        lines += [
            "",
            "## Model Usage",
            "",
            "| Model | Cost (USD) | Input | Output | Cache read | Cache created | Web searches |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
        for model, s in sorted(by_model.items()):
            lines.append(
                f"| {model} | ${s['cost_usd']:.4f} | {s['input_tokens']:,}"
                f" | {s['output_tokens']:,} | {s['cache_read_tokens']:,}"
                f" | {s['cache_creation_tokens']:,} | {s['web_search_requests']:,} |"
            )

    lines += [
        "",
        f"## Artifacts ({len(artifacts)})",
        "",
    ]
    for p in artifacts[:200]:
        lines.append(f"- `{p}`")
    if len(artifacts) > 200:
        lines.append(f"- _… {len(artifacts) - 200} more files omitted_")

    target.write_text("\n".join(lines))


_STAGE_ORDER = [
    "ingest",
    "topic_seed",
    "spec_seed",
    "lit_review",
    "research_design",
    "data_finder",
    "data_selection",
    "analysis_loop",
    "analysis_r1",
    "review_r_r1",
    "analysis_r2",
    "review_r_r2",
    "analysis_r3",
    "review_r_r3",
    "draft",
    "proofread_initial",
    "revise_proofread",
    "quality_gate_r1",
    "review_paper_r1",
    "review_triage",
    "revise_paper_r1",
    "quality_gate_r2",
    "review_paper_r2",
    "revise_paper_r2",
    "quality_gate_r3",
    "review_paper_r3",
    "revise_paper_r3",
    "proofread_final",
    "validate_bib",
    "report",
]


def _artifact_paths(workspace: Path) -> list[str]:
    out: list[str] = []
    for p in workspace.rglob("*"):
        if not p.is_file():
            continue
        if any(part.startswith(".") for part in p.relative_to(workspace).parts):
            continue
        out.append(str(p.relative_to(workspace)))
    return out


def _backtrack_report_paths(workspace: Path) -> list[str]:
    out: list[str] = []
    for pattern in (
        "quality_reports/backtrack_failed_round_*.md",
        "quality_reports/backtrack_deferred_round_*.md",
    ):
        out.extend(str(p.relative_to(workspace)) for p in workspace.glob(pattern))
    return sorted(out)


def _join_paths(paths: list[str]) -> str:
    return ", ".join(f"`{p}`" for p in paths) if paths else "None"


def _write_caveats(workspace: Path, state: RunState) -> None:
    target = workspace / "CAVEATS.md"
    lines = ["# Caveats", ""]

    if state.used_theoretical_fallback:
        lines.append("- " + _fallback_caveat(state))
    elif state.research_track == "empirical" and state.analysis_rounds_run == 0:
        lines.append(
            "- The project was classified as empirical, but no completed R analysis round is "
            "recorded. Treat empirical claims as unsupported unless output artifacts show otherwise."
        )

    data_fallback = _latest(workspace, "quality_reports/data_fallback_*.md")
    if data_fallback:
        lines.append(f"\n## Data Fallback: `{data_fallback.name}`")
        lines.append(_truncate(data_fallback.read_text(), 2000))

    for pattern, label in (
        ("backtrack_failed_round_*.md", "Backtrack Failure"),
        ("backtrack_deferred_round_*.md", "Deferred Backtrack"),
    ):
        for report in sorted((workspace / "quality_reports").glob(pattern)):
            lines.append(f"\n## {label}: `{report.name}`")
            lines.append(_truncate(report.read_text(), 2000))

    r_review = _latest(workspace, "quality_reports/*_r_review.md")
    if r_review:
        lines.append(f"\n## R Review: `{r_review.name}`")
        lines.append(_truncate(r_review.read_text(), 2000))

    # Pull adversarial-reviewer fatal_flaws + over_claims from latest paper_review
    paper_review = _latest(workspace, "quality_reports/paper_review_*.md")
    if paper_review:
        text = paper_review.read_text()
        for header in ("fatal flaws", "fatal_flaws", "over-claims", "over_claims", "alternative explanations"):
            block = _extract_section(text, header)
            if block:
                lines.append(f"\n## {header.title()}")
                lines.append(block.strip())

    # Proofread + validate-bib reports
    for pattern in ("*_proofread.md", "*proofread*.md"):
        for f in sorted((workspace / "quality_reports").glob(pattern)):
            lines.append(f"\n## Proofread: `{f.name}`")
            lines.append(_truncate(f.read_text(), 2000))

    quality_gate = _latest(workspace, "quality_reports/quality_gate_*.md")
    if quality_gate:
        lines.append(f"\n## Quality Gate: `{quality_gate.name}`")
        lines.append(_truncate(quality_gate.read_text(), 2000))

    if len(lines) == 2:
        lines.append("_No caveats recorded._")
    target.write_text("\n".join(lines))


def _fallback_caveat(state: RunState) -> str:
    if state.research_track == "theoretical" and state.data_finder_report_path is None:
        return (
            "The research-design stage classified the project as theoretical/literature-synthesis. "
            "The manuscript should not claim original empirical estimates."
        )
    if state.data_available is False or state.data_automatable is False:
        return (
            "No public, automatable dataset was selected for this run. The manuscript was "
            "rewritten as a theoretical/literature-synthesis paper and should not claim "
            "original estimates, tables, or figures."
        )
    if state.error and "analysis" in state.error.lower():
        return (
            "The empirical analysis did not complete successfully after the configured retries. "
            "Any empirical claims should be removed or treated as unsupported."
        )
    return (
        "The run used the theoretical/literature-synthesis fallback. Empirical claims should "
        "be limited to cited literature, not newly generated estimates."
    )


def _latest(workspace: Path, glob: str) -> Path | None:
    files = sorted(workspace.glob(glob), key=lambda p: p.stat().st_mtime)
    return files[-1] if files else None


def _extract_section(text: str, header: str) -> str:
    pat = re.compile(rf"#{1,4}\s*{re.escape(header)}.*?\n(.+?)(?:\n#{1,4}|\Z)", re.DOTALL | re.IGNORECASE)
    m = pat.search(text)
    return m.group(1) if m else ""


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n… (truncated; {len(text)-limit} more chars)"
