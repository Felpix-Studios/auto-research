"""Durable data artifact cache helpers.

The cache is intentionally workspace-local. It records enough metadata to reuse
large verified downloads and IPUMS extracts across retry loops without changing
the public run state schema.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import urllib.parse
from pathlib import Path
from typing import Any

from auto_research.data_sources.ipums_requests import IpumsExtractRequest
from auto_research.state import utcnow_iso

HTTP_CACHE_INDEX = Path("data/raw/verified/cache_index.json")
IPUMS_CACHE_INDEX = Path("data/raw/ipums/cache_index.json")


def normalized_url_key(url: str) -> str:
    """Return a stable hash for semantically equivalent HTTP URLs."""
    raw = url.strip()
    parsed = urllib.parse.urlparse(raw)
    query = urllib.parse.urlencode(sorted(urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)))
    normalized = urllib.parse.urlunparse(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            parsed.path or "/",
            "",
            query,
            "",
        )
    )
    return _hash_json({"type": "http", "url": normalized})


def normalized_ipums_key(request: IpumsExtractRequest) -> str:
    """Return a content-addressed key for an IPUMS request."""
    return _hash_json(_ipums_signature(request))


def find_cached_http(workspace: Path, url: str) -> dict[str, Any] | None:
    key = normalized_url_key(url)
    index = _read_index(Path(workspace) / HTTP_CACHE_INDEX)
    entry = index.get(key)
    if not isinstance(entry, dict):
        return None
    if not _entry_files_valid(workspace, entry.get("files")):
        return None
    return entry


def store_cached_http(
    workspace: Path,
    url: str,
    path: Path,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    key = normalized_url_key(url)
    target = Path(path)
    rel = _relpath(workspace, target)
    entry = {
        "cache_key": key,
        "kind": "http",
        "url": url,
        "created_at": utcnow_iso(),
        "files": [
            {
                "path": rel,
                "size_bytes": target.stat().st_size,
                "sha256": sha256_file(target),
            }
        ],
        **(metadata or {}),
    }
    index_path = Path(workspace) / HTTP_CACHE_INDEX
    index = _read_index(index_path)
    index[key] = entry
    _write_index(index_path, index)
    return entry


def find_cached_ipums(workspace: Path, request: IpumsExtractRequest) -> dict[str, Any] | None:
    key = normalized_ipums_key(request)
    index_path = Path(workspace) / IPUMS_CACHE_INDEX
    index = _read_index(index_path)
    entry = index.get(key)
    if isinstance(entry, dict) and _entry_files_valid(workspace, entry.get("files")):
        return entry

    inferred = _infer_ipums_cache_entry(workspace, request, key)
    if inferred is not None:
        index[key] = inferred
        _write_index(index_path, index)
    return inferred


def store_cached_ipums(workspace: Path, request: IpumsExtractRequest, result: Any) -> dict[str, Any]:
    key = normalized_ipums_key(request)
    files: list[dict[str, Any]] = []
    for path in [getattr(result, "manifest_path", None), *list(getattr(result, "files", []) or [])]:
        if path is None:
            continue
        p = Path(path)
        if p.exists() and p.is_file() and p.stat().st_size > 0:
            files.append(
                {
                    "path": _relpath(workspace, p),
                    "size_bytes": p.stat().st_size,
                    "sha256": sha256_file(p),
                }
            )
    entry = {
        "cache_key": key,
        "kind": "ipums",
        "collection": request.collection,
        "api_family": request.api_family,
        "extract_id": str(getattr(result, "extract_id", "")),
        "data_dir": _relpath(workspace, Path(result.data_dir)),
        "manifest_path": _relpath(workspace, Path(result.manifest_path)),
        "created_at": utcnow_iso(),
        "files": files,
    }
    index_path = Path(workspace) / IPUMS_CACHE_INDEX
    index = _read_index(index_path)
    index[key] = entry
    _write_index(index_path, index)
    return entry


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _infer_ipums_cache_entry(
    workspace: Path,
    request: IpumsExtractRequest,
    key: str,
) -> dict[str, Any] | None:
    root = Path(workspace) / "data" / "raw" / "ipums" / request.collection
    if not root.exists():
        return None
    for manifest_path in sorted(root.glob("*/ipums_manifest.json")):
        try:
            manifest = json.loads(manifest_path.read_text(errors="replace"))
        except json.JSONDecodeError:
            continue
        if not isinstance(manifest, dict):
            continue
        submitted = manifest.get("submitted_request") or manifest.get("request")
        if not isinstance(submitted, dict):
            continue
        manifest_key = _hash_json(
            {
                "type": "ipums",
                "collection": str(manifest.get("collection") or request.collection),
                "api_family": str(manifest.get("api_family") or request.api_family),
                "payload": submitted,
                "supplemental_url": submitted.get("supplementalUrl") or submitted.get("supplemental_url"),
            }
        )
        if manifest_key != key:
            continue
        entry = _entry_from_ipums_manifest(workspace, manifest_path, request, key)
        if entry is not None:
            return entry
    return None


def _entry_from_ipums_manifest(
    workspace: Path,
    manifest_path: Path,
    request: IpumsExtractRequest,
    key: str,
) -> dict[str, Any] | None:
    try:
        manifest = json.loads(manifest_path.read_text(errors="replace"))
    except json.JSONDecodeError:
        return None
    raw_files = manifest.get("files")
    if not isinstance(raw_files, dict):
        return None
    files: list[dict[str, Any]] = [
        {
            "path": _relpath(workspace, manifest_path),
            "size_bytes": manifest_path.stat().st_size,
            "sha256": sha256_file(manifest_path),
        }
    ]
    for item in raw_files.values():
        if not isinstance(item, dict):
            continue
        filename = str(item.get("filename") or "").strip()
        if not filename:
            continue
        path = manifest_path.parent / filename
        if not path.exists() or path.stat().st_size <= 0:
            return None
        expected_sha = str(item.get("sha256") or item.get("expected_sha256") or "").strip().lower()
        actual_sha = sha256_file(path)
        if expected_sha and expected_sha != actual_sha:
            return None
        files.append(
            {
                "path": _relpath(workspace, path),
                "size_bytes": path.stat().st_size,
                "sha256": actual_sha,
            }
        )
    if len(files) <= 1:
        return None
    return {
        "cache_key": key,
        "kind": "ipums",
        "collection": request.collection,
        "api_family": request.api_family,
        "extract_id": str(manifest.get("extract_id") or manifest_path.parent.name),
        "data_dir": _relpath(workspace, manifest_path.parent),
        "manifest_path": _relpath(workspace, manifest_path),
        "created_at": str(manifest.get("created_at") or utcnow_iso()),
        "files": files,
    }


def _entry_files_valid(workspace: Path, raw_files: Any) -> bool:
    if not isinstance(raw_files, list) or not raw_files:
        return False
    for item in raw_files:
        if not isinstance(item, dict):
            return False
        rel = str(item.get("path") or "").strip()
        if not rel:
            return False
        path = Path(rel)
        if not path.is_absolute():
            path = Path(workspace) / path
        if not path.exists() or not path.is_file() or path.stat().st_size <= 0:
            return False
        expected_size = item.get("size_bytes")
        if isinstance(expected_size, int) and expected_size > 0 and path.stat().st_size != expected_size:
            return False
        expected_sha = str(item.get("sha256") or "").strip().lower()
        if expected_sha and sha256_file(path) != expected_sha:
            return False
    return True


def _ipums_signature(request: IpumsExtractRequest) -> dict[str, Any]:
    return {
        "type": "ipums",
        "collection": request.collection,
        "api_family": request.api_family,
        "payload": request.payload,
        "supplemental_url": request.supplemental_url,
    }


def _hash_json(value: dict[str, Any]) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _read_index(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(errors="replace"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_index(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
        text=True,
    )
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise


def _relpath(workspace: Path, path: Path) -> str:
    try:
        return Path(path).resolve().relative_to(Path(workspace).resolve()).as_posix()
    except ValueError:
        return str(path)
