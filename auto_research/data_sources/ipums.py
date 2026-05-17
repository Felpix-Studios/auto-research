"""IPUMS microdata extract connector.

The connector reads ``IPUMS_API_KEY`` from the process environment and never
writes the key to workspace artifacts, events, prompts, or generated scripts.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from auto_research.credentials import IPUMS_CREDENTIAL, require_credential
from auto_research.state import utcnow_iso

API_BASE = "https://api.ipums.org"


@dataclass(frozen=True)
class IpumsResult:
    collection: str
    extract_id: str
    data_dir: Path
    files: list[Path]
    manifest_path: Path


def resolve_extract(
    workspace: Path,
    extract_request: dict[str, Any],
    *,
    timeout_s: int | None = None,
    poll_interval_s: float | None = None,
) -> IpumsResult:
    key = require_credential(IPUMS_CREDENTIAL, stage="data_resolver")
    request_payload = _normalize_extract_request(extract_request)
    collection = str(request_payload.pop("collection")).strip().lower()
    timeout = timeout_s if timeout_s is not None else _env_int("AUTO_RESEARCH_IPUMS_TIMEOUT_S", 900)
    poll = poll_interval_s if poll_interval_s is not None else float(
        os.environ.get("AUTO_RESEARCH_IPUMS_POLL_INTERVAL_S", "15")
    )

    submitted = _request_json(
        "POST",
        f"{API_BASE}/extracts?collection={urllib.parse.quote(collection)}&version=2",
        key=key,
        payload=request_payload,
    )
    extract_id = str(submitted.get("number") or "").strip()
    if not extract_id:
        raise RuntimeError("IPUMS extract submission did not return an extract number")

    deadline = time.time() + timeout
    status_payload = submitted
    while time.time() < deadline:
        status_payload = _request_json(
            "GET",
            f"{API_BASE}/extracts/{urllib.parse.quote(extract_id)}"
            f"?collection={urllib.parse.quote(collection)}&version=2",
            key=key,
        )
        status = str(status_payload.get("status") or "").lower()
        links = status_payload.get("downloadLinks")
        if status in {"completed", "produced"} and isinstance(links, dict) and links:
            break
        if status in {"failed", "canceled", "cancelled"}:
            raise RuntimeError(f"IPUMS extract {extract_id} ended with status {status}")
        time.sleep(max(1.0, poll))
    else:
        raise RuntimeError(f"IPUMS extract {extract_id} was not ready within {timeout}s")

    links = status_payload.get("downloadLinks")
    if not isinstance(links, dict) or not links:
        raise RuntimeError(f"IPUMS extract {extract_id} completed without download links")

    out_dir = Path(workspace) / "data" / "raw" / "ipums" / collection / extract_id
    out_dir.mkdir(parents=True, exist_ok=True)
    downloaded: list[Path] = []
    link_manifest: dict[str, Any] = {}
    for label, link in links.items():
        if not isinstance(link, dict):
            continue
        url = str(link.get("url") or "")
        if not url:
            continue
        filename = _safe_download_name(url, str(label))
        target = out_dir / filename
        _download(url, target, key=key)
        expected_sha = str(link.get("sha256") or "").strip().lower()
        actual_sha = _sha256(target)
        if expected_sha and expected_sha != actual_sha:
            raise RuntimeError(f"IPUMS download checksum mismatch for {filename}")
        downloaded.append(target)
        link_manifest[str(label)] = {
            "filename": filename,
            "bytes": target.stat().st_size,
            "sha256": actual_sha,
        }

    if not downloaded:
        raise RuntimeError(f"IPUMS extract {extract_id} had no downloadable files")

    manifest = {
        "provider": "ipums",
        "collection": collection,
        "extract_id": extract_id,
        "created_at": utcnow_iso(),
        "request": _redacted_request_for_manifest(collection, request_payload),
        "files": link_manifest,
    }
    manifest_path = out_dir / "ipums_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    return IpumsResult(
        collection=collection,
        extract_id=extract_id,
        data_dir=out_dir,
        files=downloaded,
        manifest_path=manifest_path,
    )


def _normalize_extract_request(raw: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("IPUMS extract request must be an object")
    collection = str(raw.get("collection") or "").strip().lower()
    if not collection:
        raise ValueError("IPUMS extract request missing collection")
    samples = _mapping_from_names(raw.get("samples"))
    variables = _mapping_from_names(raw.get("variables"))
    if not samples:
        raise ValueError("IPUMS extract request missing samples")
    if not variables:
        raise ValueError("IPUMS extract request missing variables")
    data_structure = raw.get("dataStructure") or raw.get("data_structure")
    if not isinstance(data_structure, dict):
        data_structure = {"rectangular": {"on": str(raw.get("rectangular_on") or "P")}}
    data_format = str(raw.get("dataFormat") or raw.get("data_format") or "fixed_width").strip()
    description = str(raw.get("description") or "AutoResearch IPUMS extract").strip()
    payload: dict[str, Any] = {
        "collection": collection,
        "description": description,
        "dataStructure": data_structure,
        "dataFormat": data_format,
        "samples": samples,
        "variables": variables,
    }
    for optional in ("caseSelectWho", "sampleMembers", "timeUseVariables"):
        value = raw.get(optional)
        if value is not None:
            payload[optional] = value
    return payload


def _mapping_from_names(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return {str(k): (v if isinstance(v, dict) else {}) for k, v in value.items() if str(k).strip()}
    if isinstance(value, list):
        return {str(item): {} for item in value if str(item).strip()}
    return {}


def _request_json(method: str, url: str, *, key: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    body = None
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        method=method,
        headers={
            "Authorization": key,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "AutoResearch/0.1",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            text = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"IPUMS API HTTP {e.code}: {detail}") from e
    data = json.loads(text)
    if not isinstance(data, dict):
        raise RuntimeError("IPUMS API returned non-object JSON")
    return data


def _download(url: str, target: Path, *, key: str) -> None:
    request = urllib.request.Request(
        url,
        headers={
            "Authorization": key,
            "User-Agent": "AutoResearch/0.1",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=300) as response, target.open("wb") as out:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"IPUMS download HTTP {e.code} for {target.name}") from e
    if target.stat().st_size <= 0:
        raise RuntimeError(f"IPUMS download was empty: {target.name}")


def _safe_download_name(url: str, label: str) -> str:
    parsed = urllib.parse.urlparse(url)
    name = Path(parsed.path).name or f"{label}.dat"
    safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in name)
    return safe or f"{label}.dat"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _redacted_request_for_manifest(collection: str, payload: dict[str, Any]) -> dict[str, Any]:
    data = dict(payload)
    data["collection"] = collection
    return data


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except ValueError:
        return default
