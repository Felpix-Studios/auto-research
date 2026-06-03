"""Final reporter: write run-report.md and CAVEATS.md from state + events.jsonl + plugin outputs."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING

from auto_research.analysis_language import language_label
from auto_research.sidecars import ArtifactRef, SidecarEnvelope, load_sidecar
from auto_research.usage_accounting import (
    calculate_api_rate_cost,
    canonical_model_usage_from_event,
    estimate_event_api_rate_cost,
    rollup_cost_kind,
)
from auto_research.validators import write_validated_sidecar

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
    _write_final_manifest(workspace, state, emit)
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
    """Aggregate event metrics keyed by the raw stage name that emitted them.

    Previous behavior canonicalized sub-stages (`quality_gate_r1`,
    `revise_paper_r1`, …) into parents (`manuscript_review_loop`), which made
    `_write_run_report`'s per-stage table emit a dozen `$0.0000` rows for
    sub-stages that had been rolled up. Keying by the raw stage gives one row
    per actual claude call.
    """
    agg: dict[str, dict] = defaultdict(
        lambda: {
            "duration_s": 0.0,
            "cost_usd": 0.0,
            "tokens_in": 0,
            "tokens_out": 0,
            "cache_read_tokens": 0,
            "cache_creation_tokens": 0,
            "reasoning_output_tokens": 0,
            "web_search_requests": 0,
            "claude_calls": 0,
            "prompt_chars": 0,
            "retry_events": 0,
            "recovered_events": 0,
            "checkpoint_reuses": 0,
            "artifact_salvages": 0,
            "artifact_summary_events": 0,
            "artifact_files_created": 0,
            "artifact_files_modified": 0,
            "transient_classes": set(),
        }
    )
    for ev in events:
        stage = str(ev.get("stage") or "")
        if not stage:
            continue
        # claude_done is the legacy event name; claude_call_finished is the compact event.
        if ev.get("type") in {"claude_done", "claude_call_finished"}:
            agg[stage]["cost_usd"] += estimate_event_api_rate_cost(ev)
            agg[stage]["tokens_in"] += int(ev.get("tokens_in", 0) or 0)
            agg[stage]["tokens_out"] += int(ev.get("tokens_out", 0) or 0)
            agg[stage]["cache_read_tokens"] += int(ev.get("cache_read_tokens", 0) or 0)
            agg[stage]["cache_creation_tokens"] += int(ev.get("cache_creation_tokens", 0) or 0)
            agg[stage]["reasoning_output_tokens"] += int(ev.get("reasoning_output_tokens", 0) or 0)
            agg[stage]["web_search_requests"] += int(ev.get("web_search_requests", 0) or 0)
            agg[stage]["claude_calls"] += 1
        if ev.get("type") == "claude_call_started":
            agg[stage]["prompt_chars"] += int(ev.get("prompt_chars", 0) or 0)
        if ev.get("type") == "stage_end":
            agg[stage]["duration_s"] = float(ev.get("duration_s", 0.0) or 0.0)
        if ev.get("type") == "stage_retrying":
            agg[stage]["retry_events"] += 1
            if ev.get("transient_class"):
                agg[stage]["transient_classes"].add(str(ev.get("transient_class")))
        if ev.get("type") == "stage_recovered":
            agg[stage]["recovered_events"] += 1
            if ev.get("transient_class"):
                agg[stage]["transient_classes"].add(str(ev.get("transient_class")))
        if ev.get("type") == "checkpoint_reused":
            agg[stage]["checkpoint_reuses"] += 1
        if ev.get("type") == "artifact_salvaged":
            agg[stage]["artifact_salvages"] += 1
        if ev.get("type") in {"artifact_activity", "artifact_summary"}:
            agg[stage]["artifact_summary_events"] += 1
            agg[stage]["artifact_files_created"] += int(ev.get("created_count", 0) or 0)
            agg[stage]["artifact_files_modified"] += int(ev.get("modified_count", 0) or 0)
    return agg


def _aggregate_model_usage(events: list[dict]) -> dict[str, dict]:
    agg: dict[str, dict] = defaultdict(
        lambda: {
            "cost_usd": 0.0,
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_read_tokens": 0,
            "cache_creation_tokens": 0,
            "reasoning_output_tokens": 0,
            "web_search_requests": 0,
            "cost_kind": "",
        }
    )
    for ev in events:
        if ev.get("type") not in {"claude_done", "claude_call_finished"}:
            continue
        model_usage = canonical_model_usage_from_event(ev)
        for model, values in model_usage.items():
            value_cost = float(values.get("costUSD", 0.0) or 0.0)
            if value_cost <= 0:
                value_cost = float(
                    calculate_api_rate_cost(
                        ev.get("provider"),
                        model,
                        input_tokens=int(values.get("inputTokens", 0) or 0),
                        output_tokens=int(values.get("outputTokens", 0) or 0),
                        cache_read_tokens=int(values.get("cacheReadInputTokens", 0) or 0),
                        cache_creation_tokens=int(values.get("cacheCreationInputTokens", 0) or 0),
                        web_search_requests=int(values.get("webSearchRequests", 0) or 0),
                    )
                    or 0.0
                )
            agg[model]["cost_usd"] += value_cost
            agg[model]["input_tokens"] += int(values.get("inputTokens", 0) or 0)
            agg[model]["output_tokens"] += int(values.get("outputTokens", 0) or 0)
            agg[model]["cache_read_tokens"] += int(values.get("cacheReadInputTokens", 0) or 0)
            agg[model]["cache_creation_tokens"] += int(
                values.get("cacheCreationInputTokens", 0) or 0
            )
            agg[model]["reasoning_output_tokens"] += int(values.get("reasoningOutputTokens", 0) or 0)
            agg[model]["web_search_requests"] += int(values.get("webSearchRequests", 0) or 0)
            if values.get("costKind"):
                agg[model]["cost_kind"] = str(values.get("costKind"))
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
    total_reasoning = sum(s["reasoning_output_tokens"] for s in by_stage.values())
    total_web_searches = sum(s["web_search_requests"] for s in by_stage.values())
    total_duration = sum(s["duration_s"] for s in by_stage.values())
    by_model = _aggregate_model_usage(events)
    cost_kind = rollup_cost_kind(events)
    sidecars = _sidecar_summaries(workspace)
    validation_counts = _validation_counts(sidecars)
    output_hotspots = _output_token_hotspots(by_stage)
    report_hotspots = _report_size_hotspots(workspace)
    qa_stop_reason = _qa_stop_reason(workspace)
    recovery_events = _recovery_events(events)

    artifacts = sorted(_artifact_paths(workspace))
    backtrack_reports = _backtrack_report_paths(workspace)
    retry_total = sum(s["retry_events"] for s in by_stage.values())
    recovered_total = sum(s["recovered_events"] for s in by_stage.values())
    checkpoint_total = sum(s["checkpoint_reuses"] for s in by_stage.values())
    salvaged_total = sum(s["artifact_salvages"] for s in by_stage.values())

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
    if state.manuscript_pdf_path:
        lines.append(f"- **Manuscript PDF:** `{state.manuscript_pdf_path}`")
    lines += [
        "",
        "## Totals",
        f"- duration: {total_duration:.1f}s",
        f"- cost: ${total_cost:.4f} ({cost_kind})",
        f"- tokens (in/out): {total_tokens_in:,} / {total_tokens_out:,}",
        f"- cache tokens (read/created): {total_cache_read:,} / {total_cache_creation:,}",
        f"- reasoning output tokens: {total_reasoning:,}",
        f"- provider web searches: {total_web_searches:,}",
        f"- sidecars: {len(sidecars)}",
        f"- validation issues: {validation_counts['errors']} errors, {validation_counts['warnings']} warnings, {validation_counts['caveats']} caveats",
        f"- retry events: {retry_total}",
        f"- recovered stages: {recovered_total}",
        f"- checkpoint reuses: {checkpoint_total}",
        f"- artifact salvage events: {salvaged_total}",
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
        f"- data_access_status: {state.data_access_status}",
        f"- real_data_verified: {state.real_data_verified}",
        f"- data_access_manifest: `{state.data_access_manifest_path}`",
        f"- ipums_extract_id: `{state.ipums_extract_id}`",
        f"- ipums_data_path: `{state.ipums_data_path}`",
        f"- data_search_redos_run: {state.data_search_redos_run}",
        f"- data_backtracks_run: {state.data_backtracks_run}",
        "",
        "## Analysis Loop",
        f"- language: {language_label(state.analysis_language)}",
        f"- rounds run: {state.analysis_rounds_run}",
        f"- analysis review reports: {_join_paths(state.analysis_review_report_paths)}",
        f"- analysis review Critical count: {state.analysis_review_critical_count}",
        f"- analysis review High count: {state.analysis_review_high_count}",
        f"- R review reports: {_join_paths(state.r_review_report_paths)}",
        f"- R review Critical count: {state.r_review_critical_count}",
        f"- R review High count: {state.r_review_high_count}",
        f"- analysis_status: {_analysis_payload_field(workspace, 'execution_status') or _analysis_sidecar_status(workspace)}",
        f"- failure_class: {_analysis_payload_field(workspace, 'failure_class') or 'None'}",
        f"- draft_disposition: {_analysis_payload_field(workspace, 'draft_disposition') or 'None'}",
        f"- claim_strength: {_analysis_payload_field(workspace, 'claim_strength') or 'None'}",
        "",
        "## QA loop",
        f"- rounds run: {state.qa_rounds_run}",
        f"- quality_gate_score: {state.quality_gate_score}",
        f"- fatal_flaws_count: {state.fatal_flaws_count}",
        f"- backtrack_reports: {_join_paths(backtrack_reports)}",
        f"- stop_reason: {qa_stop_reason or 'None'}",
        "",
        "## Per-stage",
        "",
        "| Stage | Duration (s) | Cost (USD) | Tokens in | Tokens out | Cache read | Cache created | Prompt chars | claude calls | Retries | Recovered | Reused | Salvaged | Artifact summaries | Created | Modified |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    # Order: known top-level stages first (in pipeline order), then any other
    # raw stage names that emitted events, sorted by sub-stage round/position.
    # Skip rows that have no recorded events at all.
    ordered_stages = _ordered_stages_for_report(list(by_stage.keys()))
    for stage in ordered_stages:
        s = by_stage.get(stage)
        if not s:
            continue
        if (
            s.get("claude_calls", 0) == 0
            and s.get("duration_s", 0.0) == 0.0
            and s.get("artifact_summary_events", 0) == 0
            and s.get("retry_events", 0) == 0
            and s.get("recovered_events", 0) == 0
        ):
            # Empty rolled-up rows are noise; skip them.
            continue
        lines.append(
            f"| {stage} | {s.get('duration_s', 0):.1f} | ${s.get('cost_usd', 0):.4f}"
            f" | {s.get('tokens_in', 0):,} | {s.get('tokens_out', 0):,}"
            f" | {s.get('cache_read_tokens', 0):,} | {s.get('cache_creation_tokens', 0):,}"
            f" | {s.get('prompt_chars', 0):,}"
            f" | {s.get('claude_calls', 0)}"
            f" | {s.get('retry_events', 0)} | {s.get('recovered_events', 0)}"
            f" | {s.get('checkpoint_reuses', 0)} | {s.get('artifact_salvages', 0)}"
            f" | {s.get('artifact_summary_events', 0)}"
            f" | {s.get('artifact_files_created', 0)} | {s.get('artifact_files_modified', 0)} |"
        )

    if recovery_events:
        lines += ["", "## Recovery Events", ""]
        for item in recovery_events[:40]:
            lines.append(f"- {item}")
        if len(recovery_events) > 40:
            lines.append(f"- _{len(recovery_events) - 40} more recovery events omitted_")

    if output_hotspots or report_hotspots:
        lines += ["", "## Hotspots", ""]
        if output_hotspots:
            lines += ["### Output Tokens", ""]
            for stage, tokens in output_hotspots:
                lines.append(f"- `{stage}`: {tokens:,} output tokens")
        if report_hotspots:
            lines += ["", "### Report Sizes", ""]
            for stage, path, size in report_hotspots:
                lines.append(f"- `{stage}`: {size:,} bytes in `{path}`")

    if sidecars:
        lines += [
            "",
            "## Sidecar Validation",
            "",
            "| Sidecar | Status | Issues |",
            "|---|---:|---:|",
        ]
        for item in sidecars:
            lines.append(f"| `{item['path']}` | {item['status']} | {item['issues']} |")

    if by_model:
        lines += [
            "",
            "## Model Usage",
            "",
            "| Model | Cost (USD) | Cost kind | Input | Output | Reasoning | Cache read | Cache created | Web searches |",
            "|---|---:|---|---:|---:|---:|---:|---:|---:|",
        ]
        for model, s in sorted(by_model.items()):
            lines.append(
                f"| {model} | ${s['cost_usd']:.4f} | {s['cost_kind'] or cost_kind}"
                f" | {s['input_tokens']:,} | {s['output_tokens']:,}"
                f" | {s['reasoning_output_tokens']:,} | {s['cache_read_tokens']:,}"
                f" | {s['cache_creation_tokens']:,} | {s['web_search_requests']:,} |"
            )
        if cost_kind == "api_rate_estimate":
            lines += [
                "",
                "Costs marked api_rate_estimate are API-rate estimates, not confirmed incremental subscription charges.",
            ]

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
    "data_finder_backtrack",
    "provider_docs_ipums",
    "data_resolver",
    "analysis_loop",
    "draft",
    "proofread_initial",
    "revise_proofread",
    "proofread_revise",
    "manuscript_review_loop",
    "review_triage",
    "final_polish",
    "proofread_final",
    "revise_proofread_final",
    "validate_bib",
    "render_pdf",
    "report",
]


def _ordered_stages_for_report(observed: list[str]) -> list[str]:
    """Sort observed stages with known top-level stages in canonical pipeline order,
    sub-rounds grouped under their parent, and any unknown names appended last.
    """
    parent_for: dict[str, str] = {
        "analysis_loop": "analysis_loop",
        "analysis_r": "analysis_loop",
        "analysis_py": "analysis_loop",
        "analysis_backtrack_r": "analysis_loop",
        "analysis_backtrack_py": "analysis_loop",
        "review_r_r": "analysis_loop",
        "review_py_r": "analysis_loop",
        "r_review_summary": "analysis_loop",
        "analysis_review_summary": "analysis_loop",
        "manuscript_review_loop": "manuscript_review_loop",
        "quality_gate_r": "manuscript_review_loop",
        "review_paper_r": "manuscript_review_loop",
        "revise_paper_r": "manuscript_review_loop",
        "review_triage": "manuscript_review_loop",
        "proofread_final": "final_polish",
        "revise_proofread_final": "final_polish",
        "validate_bib": "final_polish",
        "render_pdf": "final_polish",
        "final_polish_latex_compile": "final_polish",
        "final_polish_latex_repair": "final_polish",
    }

    def sort_key(name: str) -> tuple[int, int, str]:
        # First, find the parent in _STAGE_ORDER, if any.
        parent = name
        for prefix, mapped in parent_for.items():
            if name == prefix or name.startswith(prefix):
                parent = mapped
                break
        try:
            parent_idx = _STAGE_ORDER.index(parent)
        except ValueError:
            parent_idx = len(_STAGE_ORDER)
        # Within the same parent, place the parent name first then sub-rounds by digit.
        sub_rank = 0
        round_n = 0
        if name != parent:
            sub_rank = 1
            digits = "".join(ch for ch in name if ch.isdigit())
            if digits:
                try:
                    round_n = int(digits)
                except ValueError:
                    round_n = 0
        return (parent_idx, sub_rank, f"{round_n:04d}_{name}")

    return sorted(set(observed), key=sort_key)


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


def _output_token_hotspots(by_stage: dict[str, dict]) -> list[tuple[str, int]]:
    rows = [
        (stage, int(values.get("tokens_out", 0) or 0))
        for stage, values in by_stage.items()
        if int(values.get("tokens_out", 0) or 0) > 0
    ]
    return sorted(rows, key=lambda item: item[1], reverse=True)[:5]


def _report_size_hotspots(workspace: Path) -> list[tuple[str, str, int]]:
    patterns = {
        "lit_review": ("quality_reports/literature_review_*.md", "quality_reports/lit_review_*.md"),
        "data_finder": ("quality_reports/data_exploration_*.md",),
        "review_r": ("quality_reports/*_r_review.md",),
        "review_py": ("quality_reports/*_python_review.md",),
        "quality_gate": ("quality_reports/quality_gate_*.md",),
        "review_paper": ("quality_reports/paper_review_*.md",),
        "revise_paper": ("quality_reports/revision_summary_*.md",),
        "proofread": ("quality_reports/*proofread*.md",),
    }
    rows: list[tuple[str, str, int]] = []
    for stage, stage_patterns in patterns.items():
        for pattern in stage_patterns:
            for path in workspace.glob(pattern):
                if path.is_file():
                    rows.append((stage, path.relative_to(workspace).as_posix(), path.stat().st_size))
    return sorted(rows, key=lambda item: item[2], reverse=True)[:5]


def _recovery_events(events: list[dict]) -> list[str]:
    rows: list[str] = []
    for ev in events:
        typ = ev.get("type")
        if typ not in {
            "stage_retrying",
            "stage_recovered",
            "artifact_salvaged",
            "checkpoint_reused",
            "plugin_prompt_warning",
        }:
            continue
        stage = str(ev.get("stage") or "unknown")
        if typ == "stage_retrying":
            transient = ev.get("transient_class") or "missing_artifacts"
            rows.append(
                f"`{stage}` retry attempt {ev.get('attempt')}: {transient}; "
                f"next backoff {ev.get('next_backoff_s', 0)}s"
            )
        elif typ == "stage_recovered":
            transient = ev.get("transient_class") or "nonzero_exit"
            rows.append(f"`{stage}` recovered usable artifacts after {transient}")
        elif typ == "artifact_salvaged":
            rows.append(f"`{stage}` salvaged artifacts: {ev.get('message') or 'artifact recovered'}")
        elif typ == "checkpoint_reused":
            rows.append(f"`{stage}` reused checkpoint/report: {ev.get('message') or 'checkpoint reused'}")
        elif typ == "plugin_prompt_warning":
            rows.append(f"`{stage}` prompt warning: {ev.get('message') or 'plugin prompt warning'}")
    return rows


def _qa_stop_reason(workspace: Path) -> str | None:
    path = workspace / "quality_reports" / "sidecars" / "qa_state.json"
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(errors="replace"))
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    reason = data.get("stop_reason")
    return str(reason) if reason else None


def _analysis_sidecar_status(workspace: Path) -> str | None:
    sidecar = load_sidecar(workspace, "analysis_manifest")
    return sidecar.status if sidecar is not None else None


def _analysis_payload_field(workspace: Path, key: str) -> str | None:
    sidecar = load_sidecar(workspace, "analysis_manifest")
    if sidecar is None or not isinstance(sidecar.payload, dict):
        return None
    value = sidecar.payload.get(key)
    return str(value) if value not in (None, "") else None


def _write_caveats(workspace: Path, state: RunState) -> None:
    target = workspace / "CAVEATS.md"
    lines = ["# Caveats", ""]
    analysis_manifest = load_sidecar(workspace, "analysis_manifest")

    if state.used_theoretical_fallback:
        lines.append("- " + _fallback_caveat(state))
    elif state.research_track == "empirical" and state.analysis_rounds_run == 0:
        lines.append(
            "- The project was classified as empirical, but no completed R analysis round is "
            "recorded. Treat empirical claims as unsupported unless output artifacts show otherwise."
        )
    elif state.research_track == "empirical" and analysis_manifest is not None and analysis_manifest.status != "ok":
        payload = analysis_manifest.payload if isinstance(analysis_manifest.payload, dict) else {}
        failure_class = str(payload.get("failure_class") or "analysis_degraded")
        disposition = str(payload.get("draft_disposition") or "proposal_only")
        claim_strength = str(payload.get("claim_strength") or "caveated")
        lines.append(
            "- The empirical analysis did not pass cleanly. "
            f"failure_class={failure_class}; draft_disposition={disposition}; "
            f"claim_strength={claim_strength}. Treat empirical claims according to these caveats."
        )
        for caveat in analysis_manifest.caveats:
            lines.append(f"- Analysis caveat: {caveat}")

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

    py_review = _latest(workspace, "quality_reports/*_python_review.md")
    if py_review:
        lines.append(f"\n## Python Analysis Review: `{py_review.name}`")
        lines.append(_truncate(py_review.read_text(), 2000))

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

    for sidecar in _sidecar_summaries(workspace):
        if sidecar["issues"] <= 0:
            continue
        lines.append(f"\n## Sidecar Validation: `{sidecar['path']}`")
        for issue in sidecar["issue_messages"][:10]:
            lines.append(f"- {issue}")

    if len(lines) == 2:
        lines.append("_No caveats recorded._")
    target.write_text("\n".join(lines))


def _write_final_manifest(workspace: Path, state: RunState, emit) -> None:
    sidecars = _sidecar_summaries(workspace)
    analysis_manifest = load_sidecar(workspace, "analysis_manifest")
    analysis_payload = analysis_manifest.payload if analysis_manifest is not None and isinstance(analysis_manifest.payload, dict) else {}
    sidecar = SidecarEnvelope(
        sidecar_type="final_manifest",
        stage="report",
        summary=f"Run finished with status {state.status}.",
        artifacts=[
            ArtifactRef(path="run-report.md", kind="report", required=True),
            ArtifactRef(path="CAVEATS.md", kind="caveats", required=True),
            *(
                [ArtifactRef(path=state.manuscript_path, kind="manuscript", required=True)]
                if state.manuscript_path else []
            ),
            *(
                [ArtifactRef(path=state.manuscript_pdf_path, kind="manuscript_pdf", required=False)]
                if state.manuscript_pdf_path else []
            ),
        ],
        metrics={
            "sidecar_count": len(sidecars),
            **_validation_counts(sidecars),
        },
        payload={
            "manuscript_path": state.manuscript_path,
            "manuscript_pdf_path": state.manuscript_pdf_path,
            "run_report_path": "run-report.md",
            "caveats_path": "CAVEATS.md",
            "analysis_status": analysis_manifest.status if analysis_manifest is not None else None,
            "analysis_failure_class": analysis_payload.get("failure_class"),
            "analysis_draft_disposition": analysis_payload.get("draft_disposition"),
            "empirical_claim_strength": analysis_payload.get("claim_strength"),
            "completed_with_caveats": bool(
                state.status == "done"
                and analysis_manifest is not None
                and analysis_manifest.status != "ok"
            ),
            "validation_summary": sidecars,
        },
    )
    path = write_validated_sidecar(workspace, sidecar, emit=emit)
    state.sidecar_paths["final_manifest"] = str(path.relative_to(workspace))
    state.validation_status = sidecar.validation.get("status")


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
    if state.research_track == "empirical" and not state.real_data_verified:
        return (
            "The project was empirical, but real data access was not verified by the "
            "data resolver. The manuscript should not claim original estimates, tables, "
            "figures, p-values, or model coefficients."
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


def _sidecar_summaries(workspace: Path) -> list[dict]:
    root = workspace / "quality_reports" / "sidecars"
    if not root.exists():
        return []
    out: list[dict] = []
    for path in sorted(root.glob("*.json")):
        try:
            data = json.loads(path.read_text(errors="replace"))
        except json.JSONDecodeError:
            continue
        validation = data.get("validation", {}) if isinstance(data, dict) else {}
        issues = validation.get("issues", []) if isinstance(validation, dict) else []
        if not isinstance(issues, list):
            issues = []
        out.append(
            {
                "path": path.relative_to(workspace).as_posix(),
                "status": validation.get("status", "unchecked") if isinstance(validation, dict) else "unchecked",
                "issues": len(issues),
                "issue_messages": [
                    f"{issue.get('severity', 'warning')}: {issue.get('message', '')}"
                    for issue in issues
                    if isinstance(issue, dict)
                ],
            }
        )
    return out


def _validation_counts(sidecars: list[dict]) -> dict[str, int]:
    counts = {"errors": 0, "warnings": 0, "caveats": 0}
    for sidecar in sidecars:
        for message in sidecar.get("issue_messages", []):
            lower = str(message).lower()
            if lower.startswith("error:"):
                counts["errors"] += 1
            elif lower.startswith("caveat:"):
                counts["caveats"] += 1
            else:
                counts["warnings"] += 1
    return counts
