"""IPUMS extract connector.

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

from auto_research import data_cache
from auto_research.credentials import IPUMS_CREDENTIAL, require_credential
from auto_research.data_sources.ipums_catalog import (
    API_FAMILY_IHGIS,
    API_FAMILY_MICRODATA,
    API_FAMILY_NHGIS,
)
from auto_research.data_sources.ipums_requests import (
    IpumsExtractRequest,
    normalize_ipums_extract_request,
)
from auto_research.state import utcnow_iso

API_BASE = "https://api.ipums.org"


@dataclass(frozen=True)
class IpumsResult:
    collection: str
    extract_id: str
    data_dir: Path
    files: list[Path]
    manifest_path: Path
    api_family: str = API_FAMILY_MICRODATA
    poll_history: list[dict[str, Any]] | None = None


def resolve_extract(
    workspace: Path,
    extract_request: dict[str, Any],
    *,
    timeout_s: int | None = None,
    poll_interval_s: float | None = None,
    emit: Any | None = None,
) -> IpumsResult:
    request = normalize_ipums_extract_request(extract_request)
    cached = data_cache.find_cached_ipums(Path(workspace), request)
    if cached is not None:
        result = _result_from_cached_entry(Path(workspace), cached, request)
        _emit(
            emit,
            "ipums_extract_reused",
            collection=result.collection,
            api_family=result.api_family,
            extract_id=result.extract_id,
            cache_key=str(cached.get("cache_key") or data_cache.normalized_ipums_key(request)),
            output_files=[result.manifest_path.relative_to(workspace).as_posix(), *[p.relative_to(workspace).as_posix() for p in result.files]],
        )
        return result

    key = require_credential(IPUMS_CREDENTIAL, stage="data_resolver")
    if request.is_supplemental:
        result = _download_supplemental(workspace, request, key=key, emit=emit)
        data_cache.store_cached_ipums(Path(workspace), request, result)
        return result

    timeout = timeout_s if timeout_s is not None else _env_int("AUTO_RESEARCH_IPUMS_TIMEOUT_S", 900)
    poll = poll_interval_s if poll_interval_s is not None else float(
        os.environ.get("AUTO_RESEARCH_IPUMS_POLL_INTERVAL_S", "15")
    )

    submitted = _submit_extract(request, key=key)
    extract_id = str(submitted.get("number") or "").strip()
    if not extract_id:
        raise RuntimeError("IPUMS extract submission did not return an extract number")
    _emit(
        emit,
        "ipums_extract_submitted",
        collection=request.collection,
        api_family=request.api_family,
        extract_id=extract_id,
        status=str(submitted.get("status") or ""),
    )

    status_payload, poll_history = poll_extract(
        request.collection,
        extract_id,
        key=key,
        timeout_s=timeout,
        poll_interval_s=poll,
        emit=emit,
        api_family=request.api_family,
    )
    links = status_payload.get("downloadLinks")
    if not isinstance(links, dict) or not links:
        raise RuntimeError(f"IPUMS extract {extract_id} completed without download links")

    out_dir = Path(workspace) / "data" / "raw" / "ipums" / request.collection / extract_id
    downloaded, link_manifest = download_extract_files(links, out_dir, key=key)
    manifest_path = write_ipums_manifest(
        out_dir,
        request=request,
        extract_id=extract_id,
        submitted=submitted,
        poll_history=poll_history,
        file_manifest=link_manifest,
    )
    result = IpumsResult(
        collection=request.collection,
        extract_id=extract_id,
        data_dir=out_dir,
        files=downloaded,
        manifest_path=manifest_path,
        api_family=request.api_family,
        poll_history=poll_history,
    )
    data_cache.store_cached_ipums(Path(workspace), request, result)
    return result


def _result_from_cached_entry(
    workspace: Path,
    entry: dict[str, Any],
    request: IpumsExtractRequest,
) -> IpumsResult:
    manifest_path = _entry_path(workspace, str(entry.get("manifest_path") or ""))
    data_dir = _entry_path(workspace, str(entry.get("data_dir") or manifest_path.parent))
    file_paths: list[Path] = []
    manifest_rel = manifest_path.resolve()
    for item in entry.get("files") or []:
        if not isinstance(item, dict):
            continue
        path = _entry_path(workspace, str(item.get("path") or ""))
        if path.resolve() != manifest_rel:
            file_paths.append(path)
    return IpumsResult(
        collection=str(entry.get("collection") or request.collection),
        extract_id=str(entry.get("extract_id") or data_dir.name),
        data_dir=data_dir,
        files=file_paths,
        manifest_path=manifest_path,
        api_family=str(entry.get("api_family") or request.api_family),
        poll_history=[],
    )


def _entry_path(workspace: Path, value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else Path(workspace) / path


def submit_microdata_extract(request: IpumsExtractRequest, *, key: str) -> dict[str, Any]:
    if request.api_family != API_FAMILY_MICRODATA:
        raise ValueError("submit_microdata_extract requires a microdata request")
    return _submit_extract(request, key=key)


def submit_nhgis_extract(request: IpumsExtractRequest, *, key: str) -> dict[str, Any]:
    if request.api_family != API_FAMILY_NHGIS:
        raise ValueError("submit_nhgis_extract requires an NHGIS request")
    return _submit_extract(request, key=key)


def submit_ihgis_extract(request: IpumsExtractRequest, *, key: str) -> dict[str, Any]:
    if request.api_family != API_FAMILY_IHGIS:
        raise ValueError("submit_ihgis_extract requires an IHGIS request")
    return _submit_extract(request, key=key)


def poll_extract(
    collection: str,
    extract_id: str,
    *,
    key: str,
    timeout_s: int,
    poll_interval_s: float,
    emit: Any | None = None,
    api_family: str = API_FAMILY_MICRODATA,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    deadline = time.time() + timeout_s
    history: list[dict[str, Any]] = []
    status_payload: dict[str, Any] = {}
    while time.time() < deadline:
        status_payload = _request_json(
            "GET",
            f"{API_BASE}/extracts/{urllib.parse.quote(extract_id)}"
            f"?collection={urllib.parse.quote(collection)}&version=2",
            key=key,
        )
        status = str(status_payload.get("status") or "").lower()
        links = status_payload.get("downloadLinks")
        snapshot = {
            "status": status,
            "download_links_present": isinstance(links, dict) and bool(links),
            "checked_at": utcnow_iso(),
        }
        history.append(snapshot)
        _emit(
            emit,
            "ipums_extract_poll",
            collection=collection,
            api_family=api_family,
            extract_id=extract_id,
            status=status,
            download_links_present=snapshot["download_links_present"],
        )
        if status in {"completed", "produced"} and isinstance(links, dict) and links:
            return status_payload, history
        if status in {"failed", "canceled", "cancelled"}:
            raise RuntimeError(f"IPUMS extract {extract_id} ended with status {status}")
        time.sleep(max(1.0, poll_interval_s))
    raise RuntimeError(f"IPUMS extract {extract_id} was not ready within {timeout_s}s")


def download_extract_files(
    links: dict[str, Any],
    out_dir: Path,
    *,
    key: str,
) -> tuple[list[Path], dict[str, Any]]:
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
            "expected_sha256": expected_sha or None,
        }
    if not downloaded:
        raise RuntimeError("IPUMS extract had no downloadable files")
    return downloaded, link_manifest


def write_ipums_manifest(
    out_dir: Path,
    *,
    request: IpumsExtractRequest,
    extract_id: str,
    submitted: dict[str, Any],
    poll_history: list[dict[str, Any]],
    file_manifest: dict[str, Any],
) -> Path:
    manifest = {
        "provider": "ipums",
        "collection": request.collection,
        "api_family": request.api_family,
        "extract_id": extract_id,
        "created_at": utcnow_iso(),
        "docs_url": request.docs_url,
        "metadata_guidance_url": request.metadata_guidance_url,
        "submitted_request": _redacted_request_for_manifest(request.collection, request.payload),
        "submitted_status": {
            "number": submitted.get("number"),
            "status": submitted.get("status"),
            "errors": submitted.get("errors"),
        },
        "poll_history": poll_history,
        "files": file_manifest,
    }
    manifest_path = out_dir / "ipums_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    return manifest_path


def _submit_extract(request: IpumsExtractRequest, *, key: str) -> dict[str, Any]:
    payload = dict(request.payload)
    payload.pop("collection", None)
    return _request_json(
        "POST",
        f"{API_BASE}/extracts?collection={urllib.parse.quote(request.collection)}&version=2",
        key=key,
        payload=payload,
    )


def _download_supplemental(
    workspace: Path,
    request: IpumsExtractRequest,
    *,
    key: str,
    emit: Any | None,
) -> IpumsResult:
    if not request.supplemental_url:
        raise RuntimeError("IPUMS supplemental request missing download URL")
    extract_id = "supplemental-" + hashlib.sha256(request.supplemental_url.encode("utf-8")).hexdigest()[:12]
    out_dir = Path(workspace) / "data" / "raw" / "ipums" / request.collection / extract_id
    out_dir.mkdir(parents=True, exist_ok=True)
    filename = _safe_download_name(request.supplemental_url, "supplemental")
    target = out_dir / filename
    _emit(
        emit,
        "ipums_extract_submitted",
        collection=request.collection,
        api_family=request.api_family,
        extract_id=extract_id,
        status="supplemental_download",
    )
    _download(request.supplemental_url, target, key=key)
    actual_sha = _sha256(target)
    manifest_path = write_ipums_manifest(
        out_dir,
        request=request,
        extract_id=extract_id,
        submitted={"number": extract_id, "status": "supplemental_download"},
        poll_history=[{"status": "supplemental_download", "download_links_present": True, "checked_at": utcnow_iso()}],
        file_manifest={
            "supplemental": {
                "filename": filename,
                "bytes": target.stat().st_size,
                "sha256": actual_sha,
                "expected_sha256": None,
            }
        },
    )
    return IpumsResult(
        collection=request.collection,
        extract_id=extract_id,
        data_dir=out_dir,
        files=[target],
        manifest_path=manifest_path,
        api_family=request.api_family,
        poll_history=[{"status": "supplemental_download", "download_links_present": True, "checked_at": utcnow_iso()}],
    )


def _emit(emit: Any | None, event_type: str, **payload: Any) -> None:
    if emit is not None:
        emit.emit(event_type, stage="data_resolver", provider="ipums", **payload)


def _normalize_extract_request(raw: dict[str, Any]) -> dict[str, Any]:
    """Compatibility wrapper returning the normalized API payload plus collection."""
    request = normalize_ipums_extract_request(raw)
    return dict(request.payload)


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
