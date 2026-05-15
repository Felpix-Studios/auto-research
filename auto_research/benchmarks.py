"""Read-only benchmark helpers for run logs and UI event volume."""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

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
    "file_created",
    "file_modified",
    "files_changed",
    "error",
    "pause_requested",
    "pause_acknowledged",
    "cancel_requested",
    "qa_iteration",
    "analysis_exec_start",
    "analysis_exec_done",
    "analysis_review_unresolved",
    "analysis_unresolved",
    "cost_forecast",
    "info",
}
DETAILED_UI_EVENTS = COMPACT_UI_EVENTS | {"claude_invocation", "claude_call_started"} | CLAUDE_FINISH_EVENTS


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
    tokens_by_stage: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    calls_by_stage = Counter()
    for ev in events:
        if ev.get("type") not in CLAUDE_FINISH_EVENTS:
            continue
        stage = str(ev.get("stage") or "unknown")
        calls_by_stage[stage] += 1
        costs_by_stage[stage] += float(ev.get("cost_usd") or 0.0)
        tokens_by_stage[stage]["tokens_in"] += int(ev.get("tokens_in") or 0)
        tokens_by_stage[stage]["tokens_out"] += int(ev.get("tokens_out") or 0)
        tokens_by_stage[stage]["cache_read_tokens"] += int(ev.get("cache_read_tokens") or 0)
        tokens_by_stage[stage]["cache_creation_tokens"] += int(ev.get("cache_creation_tokens") or 0)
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
        "cost_usd_by_stage": {k: round(v, 4) for k, v in sorted(costs_by_stage.items())},
        "tokens_by_stage": {k: dict(v) for k, v in sorted(tokens_by_stage.items())},
        "ui_rows": {
            "compact": len(_ui_events(events, "compact")),
            "detailed": len(_ui_events(events, "detailed")),
            "raw": len(_ui_events(events, "raw")),
        },
        "forecast_snapshots": _forecast_snapshots(events),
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


def _forecast_snapshots(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    snapshots: list[dict[str, Any]] = []
    for ev in events:
        if ev.get("type") != "cost_forecast":
            continue
        snapshots.append(
            {
                "ts": ev.get("ts"),
                "actual_cost_usd": ev.get("actual_cost_usd"),
                "projected_total_usd_mid": ev.get("projected_total_usd_mid"),
                "projected_remaining_usd_mid": ev.get("projected_remaining_usd_mid"),
            }
        )
    return snapshots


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
