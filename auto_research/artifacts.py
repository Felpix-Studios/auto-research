"""Workspace artifact diffing for UI events."""

from __future__ import annotations

from dataclasses import dataclass
from collections import Counter
import json
import threading
import time
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from auto_research.events import EventEmitter

from auto_research.events import EventDetail, utcnow_iso

EXCLUDED_NAMES = {"state.json", "events.jsonl", ".DS_Store"}
EXCLUDED_DIRS = {".auto_research_cache", ".claude", ".Rproj.user", "__pycache__", "control", "traces"}
EXCLUDED_SUFFIXES = {".swp", ".swo", ".tmp", ".temp", ".lock"}
EXCLUDED_PREFIXES = {".#", "~$"}


@dataclass(frozen=True)
class ArtifactInfo:
    mtime_ns: int
    size_bytes: int


ArtifactSnapshot = dict[str, ArtifactInfo]


@dataclass(frozen=True)
class ArtifactChange:
    path: str
    change: Literal["created", "modified"]
    size_bytes: int
    extension: str
    mtime_ns: int

    def as_event_dict(self) -> dict[str, str | int]:
        return {
            "path": self.path,
            "change": self.change,
            "size_bytes": self.size_bytes,
            "extension": self.extension,
        }


@dataclass(frozen=True)
class ArtifactChangeBatch:
    created: list[ArtifactChange]
    modified: list[ArtifactChange]

    @property
    def all_changes(self) -> list[ArtifactChange]:
        return [*self.created, *self.modified]

    @property
    def is_empty(self) -> bool:
        return not self.created and not self.modified

    @property
    def latest(self) -> ArtifactChange | None:
        candidates = self.created or self.modified
        if not candidates:
            return None
        return max(candidates, key=lambda item: item.mtime_ns)


@dataclass
class ArtifactSummary:
    stage: str
    created_count: int = 0
    modified_count: int = 0
    latest_path: str | None = None
    latest_change: str | None = None
    created_paths: list[str] | None = None
    modified_paths: list[str] | None = None
    recent_files: list[dict[str, str | int]] | None = None
    largest_files: list[dict[str, str | int]] | None = None
    extensions: dict[str, int] | None = None

    @property
    def has_changes(self) -> bool:
        return self.created_count > 0 or self.modified_count > 0


def snapshot(workspace: Path) -> ArtifactSnapshot:
    workspace = Path(workspace)
    out: ArtifactSnapshot = {}
    if not workspace.exists():
        return out
    for path in workspace.rglob("*"):
        if not path.is_file() or not _included(workspace, path):
            continue
        try:
            rel = path.relative_to(workspace).as_posix()
            stat = path.stat()
        except FileNotFoundError:
            continue
        out[rel] = ArtifactInfo(mtime_ns=stat.st_mtime_ns, size_bytes=stat.st_size)
    return out


def diff_snapshots(before: ArtifactSnapshot, after: ArtifactSnapshot) -> ArtifactChangeBatch:
    created = [
        _change(rel, after[rel], "created")
        for rel in sorted(set(after) - set(before))
    ]
    modified = [
        _change(rel, after[rel], "modified")
        for rel in sorted(set(after) & set(before))
        if after[rel] != before[rel]
    ]
    return ArtifactChangeBatch(created=created, modified=modified)


def emit_changes(
    workspace: Path,
    before: ArtifactSnapshot,
    after: ArtifactSnapshot,
    stage: str,
    emit: EventEmitter,
) -> None:
    workspace = Path(workspace)
    emit_change_batch(workspace, diff_snapshots(before, after), stage, emit)


def emit_change_batch(
    workspace: Path,
    batch: ArtifactChangeBatch,
    stage: str,
    emit: EventEmitter,
    *,
    recent_limit: int = 8,
    live: bool = True,
) -> None:
    if batch.is_empty:
        return
    summary = _summary_from_changes(stage, batch.all_changes, recent_limit=recent_limit)
    write_live_artifacts(workspace, summary, active=False)
    emit_artifact_summary(workspace, summary, emit)


def _emit_artifact_event(
    workspace: Path,
    change: ArtifactChange,
    stage: str,
    emit: EventEmitter,
    event_type: str,
    *,
    live: bool = True,
) -> None:
    path = workspace / change.path
    emit.emit(
        event_type,
        detail=EventDetail.DETAILED,
        persist=True,
        stage=stage,
        path=change.path,
        absolute_path=str(path),
        size_bytes=change.size_bytes,
        extension=change.extension,
        live=live,
    )


class LiveArtifactMonitor:
    def __init__(
        self,
        workspace: Path,
        stage: str,
        emit: EventEmitter,
        *,
        poll_interval_s: float = 2.0,
        modified_detail_interval_s: float = 30.0,
        recent_limit: int = 8,
        persist_file_events: bool = False,
    ) -> None:
        self.workspace = Path(workspace)
        self.stage = stage
        self.emit = emit
        self.poll_interval_s = poll_interval_s
        self.modified_detail_interval_s = modified_detail_interval_s
        self.recent_limit = recent_limit
        self.persist_file_events = persist_file_events
        self._snapshot = snapshot(self.workspace)
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()
        self._total_created = 0
        self._total_modified = 0
        self._created_paths: list[str] = []
        self._modified_paths: list[str] = []
        self._recent_changes: list[ArtifactChange] = []
        self._seen_created_paths: set[str] = set()
        self._latest: ArtifactChange | None = None
        self._extensions: Counter[str] = Counter()
        self._largest_by_path: dict[str, ArtifactChange] = {}
        self._created_emitted: set[str] = set()
        self._modified_detail_at: dict[str, float] = {}
        self._pending_modified_detail: dict[str, ArtifactChange] = {}

    def __enter__(self) -> "LiveArtifactMonitor":
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop(flush=True)

    def start(self) -> None:
        if self._thread is not None:
            return
        write_live_artifacts(self.workspace, self._summary(active=True), active=True)
        self._thread = threading.Thread(
            target=self._run,
            name=f"auto-research-artifacts-{self.stage}",
            daemon=True,
        )
        self._thread.start()

    def stop(self, *, flush: bool = True) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=max(1.0, self.poll_interval_s + 0.5))
            self._thread = None
        if flush:
            self.scan_once(force=True)
            if self.persist_file_events:
                self._flush_pending_modified_details()
            emit_artifact_summary(self.workspace, self._summary(active=False), self.emit)
        write_live_artifacts(self.workspace, self._summary(active=False), active=False)

    def scan_once(self, *, force: bool = False) -> ArtifactChangeBatch:
        with self._lock:
            after = snapshot(self.workspace)
            batch = diff_snapshots(self._snapshot, after)
            self._snapshot = after
            if batch.is_empty:
                return batch
            self._record_activity(batch)
            write_live_artifacts(self.workspace, self._summary(active=True))
            if self.persist_file_events:
                self._emit_created_details(batch.created)
                self._emit_modified_details(batch.modified, force=force)
            return batch

    def _run(self) -> None:
        while not self._stop_event.wait(self.poll_interval_s):
            self.scan_once(force=False)

    def _record_activity(self, batch: ArtifactChangeBatch) -> None:
        self._total_created += len(batch.created)
        self._total_modified += len(batch.modified)
        self._latest = batch.latest or self._latest
        for change in batch.created:
            if change.path not in self._seen_created_paths:
                self._seen_created_paths.add(change.path)
                self._created_paths.append(change.path)
            self._record_change(change)
        for change in batch.modified:
            self._modified_paths.append(change.path)
            self._record_change(change)

    def _record_change(self, change: ArtifactChange) -> None:
        self._recent_changes.append(change)
        self._recent_changes = self._recent_changes[-self.recent_limit :]
        self._extensions[change.extension or "(none)"] += 1
        current = self._largest_by_path.get(change.path)
        if current is None or change.size_bytes >= current.size_bytes:
            self._largest_by_path[change.path] = change

    def _summary(self, *, active: bool) -> ArtifactSummary:
        largest = sorted(
            self._largest_by_path.values(),
            key=lambda change: change.size_bytes,
            reverse=True,
        )[:10]
        return ArtifactSummary(
            stage=self.stage,
            created_count=self._total_created,
            modified_count=self._total_modified,
            latest_path=self._latest.path if self._latest else None,
            latest_change=self._latest.change if self._latest else None,
            created_paths=list(self._created_paths),
            modified_paths=_bounded_paths(self._modified_paths),
            recent_files=[change.as_event_dict() for change in self._recent_changes],
            largest_files=[
                {
                    "path": change.path,
                    "change": change.change,
                    "size_bytes": change.size_bytes,
                    "extension": change.extension,
                }
                for change in largest
            ],
            extensions=dict(sorted(self._extensions.items())),
        )

    def _emit_created_details(self, created: list[ArtifactChange]) -> None:
        for change in created:
            if change.path in self._created_emitted:
                continue
            self._created_emitted.add(change.path)
            _emit_artifact_event(self.workspace, change, self.stage, self.emit, "file_created", live=True)

    def _emit_modified_details(self, modified: list[ArtifactChange], *, force: bool) -> None:
        now = time.time()
        for change in modified:
            previous = self._modified_detail_at.get(change.path)
            if force or previous is None or now - previous >= self.modified_detail_interval_s:
                self._modified_detail_at[change.path] = now
                self._pending_modified_detail.pop(change.path, None)
                _emit_artifact_event(self.workspace, change, self.stage, self.emit, "file_modified", live=True)
            else:
                self._pending_modified_detail[change.path] = change

    def _flush_pending_modified_details(self) -> None:
        for change in sorted(self._pending_modified_detail.values(), key=lambda item: item.path):
            _emit_artifact_event(self.workspace, change, self.stage, self.emit, "file_modified", live=True)
            self._modified_detail_at[change.path] = time.time()
        self._pending_modified_detail.clear()


def _change(rel: str, info: ArtifactInfo, change: Literal["created", "modified"]) -> ArtifactChange:
    return ArtifactChange(
        path=rel,
        change=change,
        size_bytes=info.size_bytes,
        extension=Path(rel).suffix.lower().lstrip("."),
        mtime_ns=info.mtime_ns,
    )


def _included(workspace: Path, path: Path) -> bool:
    rel = path.relative_to(workspace)
    if rel.name in EXCLUDED_NAMES:
        return False
    if rel.name.startswith(tuple(EXCLUDED_PREFIXES)):
        return False
    if any(rel.name.endswith(suffix) for suffix in EXCLUDED_SUFFIXES):
        return False
    return not any(part in EXCLUDED_DIRS for part in rel.parts)


def live_artifacts_path(workspace: Path) -> Path:
    return Path(workspace) / "control" / "live_artifacts.json"


def artifact_summary_path(workspace: Path, stage: str) -> Path:
    safe_stage = "".join(ch if ch.isalnum() or ch in {"_", "-"} else "_" for ch in stage).strip("_")
    if not safe_stage:
        safe_stage = "stage"
    return Path(workspace) / "quality_reports" / "sidecars" / f"artifact_summary_{safe_stage}.json"


def write_live_artifacts(workspace: Path, summary: ArtifactSummary, *, active: bool | None = None) -> None:
    active_value = active
    if active_value is None:
        active_value = summary.has_changes
    payload = {
        "schema_version": 1,
        "active": bool(active_value),
        "stage": summary.stage,
        "updated_at": utcnow_iso(),
        "created_count": summary.created_count,
        "modified_count": summary.modified_count,
        "latest_path": summary.latest_path,
        "latest_change": summary.latest_change,
        "recent_files": summary.recent_files or [],
    }
    _write_json_atomic(live_artifacts_path(workspace), payload)


def emit_artifact_summary(workspace: Path, summary: ArtifactSummary, emit: EventEmitter) -> None:
    if not summary.has_changes:
        return
    path = artifact_summary_path(workspace, summary.stage)
    payload = {
        "schema_version": 1,
        "sidecar_type": "artifact_summary",
        "stage": summary.stage,
        "created_at": utcnow_iso(),
        "created_count": summary.created_count,
        "modified_count": summary.modified_count,
        "latest_path": summary.latest_path,
        "latest_change": summary.latest_change,
        "created_paths": summary.created_paths or [],
        "modified_paths": summary.modified_paths or [],
        "recent_files": summary.recent_files or [],
        "largest_files": summary.largest_files or [],
        "extensions": summary.extensions or {},
    }
    _write_json_atomic(path, payload)
    rel = path.relative_to(workspace).as_posix()
    emit.emit(
        "artifact_summary",
        stage=summary.stage,
        created_count=summary.created_count,
        modified_count=summary.modified_count,
        latest_path=summary.latest_path,
        latest_change=summary.latest_change,
        summary_path=rel,
    )


def _summary_from_changes(
    stage: str,
    changes: list[ArtifactChange],
    *,
    recent_limit: int,
) -> ArtifactSummary:
    created = [change for change in changes if change.change == "created"]
    modified = [change for change in changes if change.change == "modified"]
    latest = max(changes, key=lambda item: item.mtime_ns) if changes else None
    largest = sorted(changes, key=lambda change: change.size_bytes, reverse=True)[:10]
    extensions = Counter(change.extension or "(none)" for change in changes)
    return ArtifactSummary(
        stage=stage,
        created_count=len(created),
        modified_count=len(modified),
        latest_path=latest.path if latest else None,
        latest_change=latest.change if latest else None,
        created_paths=[change.path for change in created],
        modified_paths=_bounded_paths([change.path for change in modified]),
        recent_files=[change.as_event_dict() for change in changes[-recent_limit:]],
        largest_files=[
            {
                "path": change.path,
                "change": change.change,
                "size_bytes": change.size_bytes,
                "extension": change.extension,
            }
            for change in largest
        ],
        extensions=dict(sorted(extensions.items())),
    )


def _bounded_paths(paths: list[str], *, limit: int = 250) -> list[str]:
    if len(paths) <= limit:
        return list(paths)
    return [*paths[:100], *paths[-100:]]


def _write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", dir=path.parent, delete=False) as tmp:
        json.dump(payload, tmp, indent=2, sort_keys=True)
        tmp.write("\n")
        tmp_path = Path(tmp.name)
    tmp_path.replace(path)
