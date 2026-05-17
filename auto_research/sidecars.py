"""Canonical typed sidecars for the AutoResearch workflow."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SIDECAR_SCHEMA_VERSION = 1
SIDECAR_ROOT = Path("quality_reports") / "sidecars"


@dataclass
class ArtifactRef:
    path: str
    kind: str = "file"
    required: bool = True
    exists: bool = False
    size_bytes: int = 0


@dataclass
class ValidationIssue:
    severity: str
    code: str
    message: str
    path: str | None = None


@dataclass
class SidecarEnvelope:
    sidecar_type: str
    stage: str
    status: str = "ok"
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    source_markdown: str | None = None
    summary: str = ""
    artifacts: list[ArtifactRef] = field(default_factory=list)
    caveats: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    payload: dict[str, Any] = field(default_factory=dict)
    validation: dict[str, Any] = field(default_factory=lambda: {"status": "unchecked", "issues": []})
    schema_version: int = SIDECAR_SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SidecarEnvelope:
        artifacts = [
            ArtifactRef(**item)
            for item in data.get("artifacts", [])
            if isinstance(item, dict) and "path" in item
        ]
        return cls(
            schema_version=int(data.get("schema_version") or SIDECAR_SCHEMA_VERSION),
            sidecar_type=str(data.get("sidecar_type") or ""),
            stage=str(data.get("stage") or ""),
            status=str(data.get("status") or "ok"),
            created_at=str(data.get("created_at") or datetime.now(UTC).isoformat()),
            source_markdown=data.get("source_markdown"),
            summary=str(data.get("summary") or ""),
            artifacts=artifacts,
            caveats=[str(x) for x in data.get("caveats", []) if str(x)],
            metrics=data.get("metrics", {}) if isinstance(data.get("metrics"), dict) else {},
            payload=data.get("payload", {}) if isinstance(data.get("payload"), dict) else {},
            validation=data.get("validation", {}) if isinstance(data.get("validation"), dict) else {},
        )


def sidecar_path(stage: str, sidecar_type: str, round_idx: int | None = None) -> Path:
    del stage  # Filenames are keyed by sidecar type so downstream readers do not need stage aliases.
    name = f"{sidecar_type}_round_{round_idx}.json" if round_idx is not None else f"{sidecar_type}.json"
    return SIDECAR_ROOT / name


def write_sidecar(workspace: Path, sidecar: SidecarEnvelope) -> Path:
    workspace = Path(workspace)
    rel = sidecar_path(sidecar.stage, sidecar.sidecar_type, _round_from_payload(sidecar.payload))
    target = workspace / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    _refresh_artifacts(workspace, sidecar)
    target.write_text(json.dumps(sidecar.to_dict(), indent=2, sort_keys=True) + "\n")
    return target


def load_sidecar(workspace: Path, sidecar_type: str) -> SidecarEnvelope | None:
    path = latest_sidecar(workspace, sidecar_type)
    if path is None:
        return None
    try:
        data = json.loads(path.read_text(errors="replace"))
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    return SidecarEnvelope.from_dict(data)


def latest_sidecar(workspace: Path, sidecar_type: str) -> Path | None:
    root = Path(workspace) / SIDECAR_ROOT
    if not root.exists():
        return None
    exact = root / f"{sidecar_type}.json"
    if exact.exists():
        return exact
    candidates = sorted(
        root.glob(f"{sidecar_type}_round_*.json"),
        key=lambda p: (_round_from_filename(p, sidecar_type), p.stat().st_mtime_ns),
    )
    return candidates[-1] if candidates else None


def sidecar_relpath(path: Path, workspace: Path) -> str:
    return path.relative_to(workspace).as_posix()


def artifact_refs(workspace: Path, paths: list[str], *, kind: str = "file", required: bool = True) -> list[ArtifactRef]:
    refs: list[ArtifactRef] = []
    for raw in paths:
        path = str(raw or "").strip()
        if not path:
            continue
        full = Path(workspace) / path
        exists = full.exists()
        refs.append(
            ArtifactRef(
                path=path,
                kind=kind,
                required=required,
                exists=exists,
                size_bytes=full.stat().st_size if exists and full.is_file() else 0,
            )
        )
    return refs


def _refresh_artifacts(workspace: Path, sidecar: SidecarEnvelope) -> None:
    for artifact in sidecar.artifacts:
        full = Path(workspace) / artifact.path
        artifact.exists = full.exists()
        artifact.size_bytes = full.stat().st_size if full.exists() and full.is_file() else 0


def _round_from_payload(payload: dict[str, Any]) -> int | None:
    value = payload.get("round")
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _round_from_filename(path: Path, sidecar_type: str) -> int:
    prefix = f"{sidecar_type}_round_"
    stem = path.stem
    if not stem.startswith(prefix):
        return -1
    try:
        return int(stem.removeprefix(prefix))
    except ValueError:
        return -1
