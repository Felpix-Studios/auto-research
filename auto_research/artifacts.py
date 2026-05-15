"""Workspace artifact diffing for UI events."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from auto_research.events import EventEmitter


EXCLUDED_NAMES = {"state.json", "events.jsonl"}
EXCLUDED_DIRS = {".auto_research_cache", ".claude", "control", "traces"}


@dataclass(frozen=True)
class ArtifactInfo:
    mtime_ns: int
    size_bytes: int


ArtifactSnapshot = dict[str, ArtifactInfo]


def snapshot(workspace: Path) -> ArtifactSnapshot:
    workspace = Path(workspace)
    out: ArtifactSnapshot = {}
    if not workspace.exists():
        return out
    for path in workspace.rglob("*"):
        if not path.is_file() or not _included(workspace, path):
            continue
        rel = path.relative_to(workspace).as_posix()
        stat = path.stat()
        out[rel] = ArtifactInfo(mtime_ns=stat.st_mtime_ns, size_bytes=stat.st_size)
    return out


def emit_changes(
    workspace: Path,
    before: ArtifactSnapshot,
    after: ArtifactSnapshot,
    stage: str,
    emit: EventEmitter,
) -> None:
    workspace = Path(workspace)
    for rel in sorted(set(after) - set(before)):
        _emit_artifact_event(workspace, rel, after[rel], stage, emit, "file_created")
    for rel in sorted(set(after) & set(before)):
        if after[rel] != before[rel]:
            _emit_artifact_event(workspace, rel, after[rel], stage, emit, "file_modified")


def _emit_artifact_event(
    workspace: Path,
    rel: str,
    info: ArtifactInfo,
    stage: str,
    emit: EventEmitter,
    event_type: str,
) -> None:
    path = workspace / rel
    emit.emit(
        event_type,
        stage=stage,
        path=rel,
        absolute_path=str(path),
        size_bytes=info.size_bytes,
        extension=path.suffix.lower().lstrip("."),
    )


def _included(workspace: Path, path: Path) -> bool:
    rel = path.relative_to(workspace)
    if rel.name in EXCLUDED_NAMES:
        return False
    return not any(part in EXCLUDED_DIRS for part in rel.parts)
