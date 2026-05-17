"""EventEmitter: structured events to stdout (for the Swift app) and to events.jsonl."""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, TextIO


def utcnow_iso() -> str:
    return datetime.now(UTC).isoformat()


class EventDetail(StrEnum):
    # COMPACT events are durable UI/history events and are appended to events.jsonl.
    COMPACT = "compact"
    # DETAILED events are printed for live diagnostics but are not persisted unless explicitly requested.
    DETAILED = "detailed"
    # DEBUG events are printed only; use sparingly for local troubleshooting.
    DEBUG = "debug"
    # TRACE_ONLY events should live in trace files, not stdout or events.jsonl.
    TRACE_ONLY = "trace_only"


class EventEmitter:
    def __init__(
        self,
        jsonl_path: Path | None = None,
        stream: TextIO | None = None,
        run_id: str | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.jsonl_path = jsonl_path
        self.stream = stream or sys.stdout
        self.run_id = run_id
        self.on_event = on_event
        self._lock = threading.RLock()
        if jsonl_path is not None:
            jsonl_path.parent.mkdir(parents=True, exist_ok=True)

    def emit(
        self,
        type: str,
        *,
        detail: EventDetail = EventDetail.COMPACT,
        persist: bool | None = None,
        **data: Any,
    ) -> None:
        with self._lock:
            event: dict[str, Any] = {"type": type, "ts": utcnow_iso(), **data}
            if self.run_id is not None and "run_id" not in event:
                event["run_id"] = self.run_id
            line = json.dumps(event, default=str)
            should_persist = detail == EventDetail.COMPACT if persist is None else persist
            should_print = detail in {EventDetail.COMPACT, EventDetail.DETAILED, EventDetail.DEBUG}
            if should_print:
                print(line, file=self.stream, flush=True)
            if should_persist and self.jsonl_path is not None:
                with self.jsonl_path.open("a") as f:
                    f.write(line + "\n")
            if self.on_event is not None:
                self.on_event(event)
