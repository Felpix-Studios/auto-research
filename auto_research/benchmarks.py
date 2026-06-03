"""Read-only benchmark helpers for run logs and UI event volume."""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from auto_research.costing import canonical_stage_for_cost
from auto_research.usage_accounting import (
    estimate_event_api_rate_cost,
    rollup_billing_mode,
    rollup_cost_kind,
)

CLAUDE_FINISH_EVENTS = {"claude_done", "claude_call_finished"}
MID_CALL_EVENTS = {
    "claude_progress",
    "claude_text",
    "claude_tool_call",
    "claude_tool_result",
    "claude_subagent",
}
COMPACT_UI_EVENTS = {
    "engine_start",
    "engine_done",
    "stage_start",
    "stage_end",
    "artifact_activity",
    "artifact_summary",
    "error",
    "pause_requested",
    "pause_acknowledged",
    "cancel_requested",
    "qa_iteration",
    "analysis_exec_start",
    "analysis_exec_done",
    "analysis_review_unresolved",
    "analysis_unresolved",
    "sidecar_validated",
    "validation_warning",
    "stage_degraded",
    "stage_retrying",
    "stage_recovered",
    "artifact_salvaged",
    "checkpoint_reused",
    "plugin_prompt_warning",
    "credential_required",
    "data_access_probe_started",
    "data_access_probe_finished",
    "data_access_blocked",
    "data_search_redo_started",
    "data_search_redo_finished",
    "ipums_extract_started",
    "ipums_extract_finished",
    "synthetic_data_blocked",
    "info",
}
DETAILED_UI_EVENTS = (
    COMPACT_UI_EVENTS
    | {"claude_invocation", "claude_call_started", "file_created", "file_modified", "files_changed"}
    | CLAUDE_FINISH_EVENTS
)


def load_events(path: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    if not path.exists():
        return events
    for line in path.read_text(errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            events.append(item)
    return events


def summarize_events(events_path: Path) -> dict[str, Any]:
    started = time.perf_counter()
    events = load_events(events_path)
    decode_ms = (time.perf_counter() - started) * 1000
    by_type = Counter(str(ev.get("type", "")) for ev in events)
    costs_by_stage: dict[str, float] = defaultdict(float)
    duration_by_stage: dict[str, float] = defaultdict(float)
    tokens_by_stage: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    prompt_chars_by_stage = Counter()
    calls_by_stage = Counter()
    transients_by_stage = Counter()
    validation_issues_by_stage = Counter()
    backtrack_outcomes = Counter()
    artifact_activity_batches_by_stage = Counter()
    artifact_files_created_by_stage = Counter()
    artifact_files_modified_by_stage = Counter()
    for ev in events:
        if ev.get("type") in {"artifact_activity", "artifact_summary"}:
            stage = canonical_stage_for_cost(str(ev.get("stage") or "unknown")) or "unknown"
            artifact_activity_batches_by_stage[stage] += 1
            artifact_files_created_by_stage[stage] += int(ev.get("created_count") or 0)
            artifact_files_modified_by_stage[stage] += int(ev.get("modified_count") or 0)
        if ev.get("type") == "claude_call_started":
            stage = canonical_stage_for_cost(str(ev.get("stage") or "unknown")) or "unknown"
            prompt_chars_by_stage[stage] += int(ev.get("prompt_chars") or 0)
        if ev.get("type") == "validation_warning":
            stage = canonical_stage_for_cost(str(ev.get("stage") or "unknown")) or "unknown"
            validation_issues_by_stage[stage] += 1
        if ev.get("type") == "sidecar_validated":
            stage = canonical_stage_for_cost(str(ev.get("stage") or "unknown")) or "unknown"
            validation_issues_by_stage[stage] += int(ev.get("issue_count") or 0)
        if ev.get("type") == "stage_degraded":
            backtrack_outcomes[str(ev.get("degradation_reason") or "degraded")] += 1
        if ev.get("type") not in CLAUDE_FINISH_EVENTS:
            continue
        stage = canonical_stage_for_cost(str(ev.get("stage") or "unknown")) or "unknown"
        calls_by_stage[stage] += 1
        costs_by_stage[stage] += estimate_event_api_rate_cost(ev)
        duration_by_stage[stage] += float(ev.get("duration_s") or 0.0)
        tokens_by_stage[stage]["tokens_in"] += int(ev.get("tokens_in") or 0)
        tokens_by_stage[stage]["tokens_out"] += int(ev.get("tokens_out") or 0)
        tokens_by_stage[stage]["cache_read_tokens"] += int(ev.get("cache_read_tokens") or 0)
        tokens_by_stage[stage]["cache_creation_tokens"] += int(ev.get("cache_creation_tokens") or 0)
        tokens_by_stage[stage]["reasoning_output_tokens"] += int(
            ev.get("reasoning_output_tokens") or 0
        )
        tokens_by_stage[stage]["web_search_requests"] += int(ev.get("web_search_requests") or 0)
        transient_class = ev.get("transient_class")
        if transient_class:
            transients_by_stage[f"{stage}:{transient_class}"] += 1
        elif ev.get("timed_out"):
            transients_by_stage[f"{stage}:timeout"] += 1
    wall_time = _wall_time(events)
    return {
        "events_path": str(events_path),
        "events": len(events),
        "events_bytes": events_path.stat().st_size if events_path.exists() else 0,
        "decode_ms": round(decode_ms, 2),
        "wall_time_s": wall_time,
        "events_by_type": dict(sorted(by_type.items())),
        "mid_call_events": sum(by_type.get(event_type, 0) for event_type in MID_CALL_EVENTS),
        "claude_calls": sum(calls_by_stage.values()),
        "claude_calls_by_stage": dict(sorted(calls_by_stage.items())),
        "cost_usd": round(sum(costs_by_stage.values()), 4),
        "cost_kind": rollup_cost_kind(events),
        "billing_mode": rollup_billing_mode(events),
        "cost_usd_by_stage": {k: round(v, 4) for k, v in sorted(costs_by_stage.items())},
        "duration_s_by_stage": {k: round(v, 2) for k, v in sorted(duration_by_stage.items())},
        "transients_by_stage": dict(sorted(transients_by_stage.items())),
        "prompt_chars_by_stage": dict(sorted(prompt_chars_by_stage.items())),
        "tokens_by_stage": {k: dict(v) for k, v in sorted(tokens_by_stage.items())},
        "report_size_bytes_by_stage": _report_sizes(events_path.parent),
        "sidecars_by_stage": _sidecars_by_stage(events_path.parent),
        "validation_issues_by_stage": dict(sorted(validation_issues_by_stage.items())),
        "artifact_activity_batches_by_stage": dict(sorted(artifact_activity_batches_by_stage.items())),
        "artifact_summary_events_by_stage": dict(sorted(artifact_activity_batches_by_stage.items())),
        "artifact_files_created_by_stage": dict(sorted(artifact_files_created_by_stage.items())),
        "artifact_files_modified_by_stage": dict(sorted(artifact_files_modified_by_stage.items())),
        "qa_stop_reason": _qa_stop_reason(events_path.parent),
        "backtrack_outcomes": dict(sorted(backtrack_outcomes.items())),
        "ui_rows": {
            "compact": len(_ui_events(events, "compact")),
            "detailed": len(_ui_events(events, "detailed")),
            "raw": len(_ui_events(events, "raw")),
        },
        "forecast_snapshots": _forecast_snapshots(events_path, events),
    }


def summarize_workspace(workspace: Path) -> dict[str, Any]:
    return summarize_events(workspace / "events.jsonl")


def compare(before: Path, after: Path) -> dict[str, Any]:
    old = summarize_events(before)
    new = summarize_events(after)

    def delta(key: str) -> float:
        return float(new.get(key) or 0) - float(old.get(key) or 0)

    return {
        "before": old,
        "after": new,
        "delta": {
            "events": delta("events"),
            "events_bytes": delta("events_bytes"),
            "mid_call_events": delta("mid_call_events"),
            "claude_calls": delta("claude_calls"),
            "cost_usd": round(delta("cost_usd"), 4),
            "compact_rows": new["ui_rows"]["compact"] - old["ui_rows"]["compact"],
            "detailed_rows": new["ui_rows"]["detailed"] - old["ui_rows"]["detailed"],
            "raw_rows": new["ui_rows"]["raw"] - old["ui_rows"]["raw"],
        },
    }


def replay_ui(events_path: Path) -> dict[str, Any]:
    events = load_events(events_path)
    out: dict[str, Any] = {"events_path": str(events_path), "events": len(events)}
    for mode in ("compact", "detailed", "raw"):
        started = time.perf_counter()
        rows = _ui_events(events, mode)
        elapsed_ms = (time.perf_counter() - started) * 1000
        out[mode] = {"rows": len(rows), "filter_ms": round(elapsed_ms, 2)}
    return out


def _ui_events(events: list[dict[str, Any]], mode: str) -> list[dict[str, Any]]:
    if mode == "compact":
        return [ev for ev in events if ev.get("type") in COMPACT_UI_EVENTS]
    if mode == "detailed":
        return [ev for ev in events if ev.get("type") in DETAILED_UI_EVENTS]
    if mode == "raw":
        return [ev for ev in events if ev.get("type") not in MID_CALL_EVENTS]
    raise ValueError(f"unknown mode: {mode}")


def _wall_time(events: list[dict[str, Any]]) -> float | None:
    start = next((ev for ev in events if ev.get("type") == "engine_start"), None)
    done = next((ev for ev in reversed(events) if ev.get("type") == "engine_done"), None)
    if start is None or done is None:
        return None
    start_ts = str(start.get("ts") or "")
    done_ts = str(done.get("ts") or "")
    if not start_ts or not done_ts:
        return None
    from datetime import datetime

    try:
        started = datetime.fromisoformat(start_ts.replace("Z", "+00:00"))
        finished = datetime.fromisoformat(done_ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    return round((finished - started).total_seconds(), 2)


def _forecast_snapshots(events_path: Path, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    sidecar = events_path.parent / "control" / "cost_forecast.json"
    if sidecar.exists():
        try:
            payload = json.loads(sidecar.read_text(errors="replace"))
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict):
            return [
                {
                    "ts": payload.get("price_checked_at"),
                    "actual_cost_usd": payload.get("actual_cost_usd"),
                    "cost_kind": payload.get("cost_kind"),
                    "billing_mode": payload.get("billing_mode"),
                    "api_rate_estimate_usd": payload.get("api_rate_estimate_usd"),
                    "projected_total_usd_mid": payload.get("projected_total_usd_mid"),
                    "projected_remaining_usd_mid": payload.get("projected_remaining_usd_mid"),
                    "source": "control/cost_forecast.json",
                }
            ]

    snapshots: list[dict[str, Any]] = []
    for ev in events:
        if ev.get("type") != "cost_forecast":
            continue
        snapshots.append(
            {
                "ts": ev.get("ts"),
                "actual_cost_usd": ev.get("actual_cost_usd"),
                "cost_kind": ev.get("cost_kind"),
                "billing_mode": ev.get("billing_mode"),
                "api_rate_estimate_usd": ev.get("api_rate_estimate_usd"),
                "projected_total_usd_mid": ev.get("projected_total_usd_mid"),
                "projected_remaining_usd_mid": ev.get("projected_remaining_usd_mid"),
            }
        )
    return snapshots


def _report_sizes(workspace: Path) -> dict[str, int]:
    patterns = {
        "lit_review": "quality_reports/lit_review_*.md",
        "data_finder": "quality_reports/data_exploration_*.md",
        "review_r": "quality_reports/*_r_review.md",
        "review_py": "quality_reports/*_python_review.md",
        "quality_gate": "quality_reports/quality_gate_*.md",
        "review_paper": "quality_reports/paper_review_*.md",
        "revise_paper": "quality_reports/revision_summary_*.md",
        "proofread": "quality_reports/*proofread*.md",
    }
    out: dict[str, int] = {}
    for stage, pattern in patterns.items():
        out[stage] = sum(p.stat().st_size for p in workspace.glob(pattern) if p.is_file())
    return out


def _sidecars_by_stage(workspace: Path) -> dict[str, int]:
    root = workspace / "quality_reports" / "sidecars"
    counts = Counter()
    if not root.exists():
        return {}
    for path in root.glob("*.json"):
        try:
            data = json.loads(path.read_text(errors="replace"))
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            counts[str(data.get("stage") or "unknown")] += 1
    return dict(sorted(counts.items()))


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
    value = data.get("stop_reason")
    return str(value) if value else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m auto_research.benchmarks")
    sub = parser.add_subparsers(dest="command", required=True)

    p_summary = sub.add_parser("summarize")
    p_summary.add_argument("--workspace", required=True, type=Path)

    p_compare = sub.add_parser("compare")
    p_compare.add_argument("--before", required=True, type=Path)
    p_compare.add_argument("--after", required=True, type=Path)

    p_replay = sub.add_parser("replay-ui")
    p_replay.add_argument("--events", required=True, type=Path)

    args = parser.parse_args(argv)
    if args.command == "summarize":
        payload = summarize_workspace(args.workspace)
    elif args.command == "compare":
        payload = compare(args.before, args.after)
    elif args.command == "replay-ui":
        payload = replay_ui(args.events)
    else:
        parser.error(f"unknown command: {args.command}")
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
