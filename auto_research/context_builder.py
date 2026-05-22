"""Compact sidecar-first context construction for downstream stages."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from auto_research.sidecars import latest_sidecar, load_sidecar

_CONTEXT_SIDECARS: dict[str, list[str]] = {
    "research_design": ["spec_manifest", "lit_review_manifest"],
    "data_finder": ["research_design_manifest", "spec_manifest"],
    "analysis_loop": ["research_design_manifest", "data_selection_manifest", "data_access_manifest"],
    "draft": ["research_design_manifest", "data_selection_manifest", "data_access_manifest", "analysis_manifest", "lit_review_manifest"],
    "manuscript_review_loop": ["draft_manifest", "analysis_manifest", "lit_review_manifest", "data_selection_manifest", "data_access_manifest"],
    "backtrack": ["review_manifest", "analysis_manifest", "data_selection_manifest", "data_access_manifest"],
}


def build_context(workspace: Path, target_stage: str, *, markdown_excerpt_chars: int = 4000) -> str:
    workspace = Path(workspace)
    sidecar_types = _CONTEXT_SIDECARS.get(target_stage, [])
    chunks: list[str] = []
    for sidecar_type in sidecar_types:
        sidecar = load_sidecar(workspace, sidecar_type)
        if sidecar is None:
            continue
        data = sidecar.to_dict()
        if sidecar_type == "analysis_manifest" and data.get("status") != "ok":
            payload = data.get("payload")
            allows_draft = False
            if isinstance(payload, dict):
                disposition = str(payload.get("draft_disposition") or "")
                allows_draft = bool(payload.get("allows_draft")) or disposition in {
                    "degraded_empirical",
                    "proposal_only",
                    "theoretical",
                }
            if allows_draft:
                data.setdefault("caveats", [])
            else:
                data["artifacts"] = []
                if isinstance(payload, dict):
                    for key in ("scripts", "run_script", "tables", "figures", "diagnostics", "model_files"):
                        if key == "run_script":
                            payload[key] = None
                        else:
                            payload[key] = []
        data["artifacts"] = [
            item
            for item in data.get("artifacts", [])
            if item.get("path")
        ]
        chunks.append(
            "SIDECAR "
            + sidecar_type
            + "\n"
            + json.dumps(_compact(data), indent=2, sort_keys=True)[:12000]
        )
        if sidecar.source_markdown and markdown_excerpt_chars > 0:
            excerpt = _read_excerpt(workspace / sidecar.source_markdown, markdown_excerpt_chars)
            if excerpt:
                chunks.append(f"MARKDOWN EXCERPT {sidecar.source_markdown}\n---\n{excerpt}\n---")
    return "\n\n".join(chunks)


def sidecar_hash(workspace: Path, sidecar_type: str) -> str:
    import hashlib

    path = latest_sidecar(workspace, sidecar_type)
    if path is None:
        return ""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _compact(data: dict[str, Any]) -> dict[str, Any]:
    keep = {
        "schema_version",
        "sidecar_type",
        "stage",
        "status",
        "source_markdown",
        "summary",
        "artifacts",
        "caveats",
        "metrics",
        "payload",
        "validation",
    }
    return {k: v for k, v in data.items() if k in keep and v not in (None, "", [], {})}


def _read_excerpt(path: Path, limit: int) -> str:
    if not path.exists() or not path.is_file():
        return ""
    return path.read_text(errors="replace")[:limit]
