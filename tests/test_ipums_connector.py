import hashlib
import io
import json
from pathlib import Path

import pytest

from auto_research.credentials import CredentialRequired
from auto_research.data_sources import ipums


class FakeResponse:
    def __init__(self, body: bytes):
        self._body = io.BytesIO(body)

    def read(self, size: int = -1) -> bytes:
        return self._body.read(size)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _json_response(payload: dict) -> FakeResponse:
    return FakeResponse(json.dumps(payload).encode("utf-8"))


def test_ipums_connector_submits_polls_and_downloads(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("IPUMS_API_KEY", "test-key")
    downloaded = b"data\n"
    expected_sha = hashlib.sha256(downloaded).hexdigest()
    requests = []
    poll_count = {"n": 0}

    def fake_urlopen(request, timeout):
        requests.append(request)
        assert request.get_header("Authorization") == "test-key"
        url = request.full_url
        if request.get_method() == "POST":
            assert url == "https://api.ipums.org/extracts?collection=cps&version=2"
            body = json.loads(request.data.decode("utf-8"))
            assert body["samples"] == {"cps2024_03s": {}}
            assert body["variables"] == {"AGE": {}, "HOURWAGE": {}}
            return _json_response({"number": 42, "status": "queued"})
        if "/extracts/42" in url:
            poll_count["n"] += 1
            if poll_count["n"] == 1:
                return _json_response({"number": 42, "status": "running"})
            return _json_response(
                {
                    "number": 42,
                    "status": "completed",
                    "downloadLinks": {
                        "data": {"url": "https://api.ipums.org/downloads/cps_00042.dat.gz", "sha256": expected_sha}
                    },
                }
            )
        if url == "https://api.ipums.org/downloads/cps_00042.dat.gz":
            return FakeResponse(downloaded)
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(ipums.urllib.request, "urlopen", fake_urlopen)
    result = ipums.resolve_extract(
        tmp_path,
        {
            "collection": "cps",
            "samples": ["cps2024_03s"],
            "variables": ["AGE", "HOURWAGE"],
            "dataFormat": "csv",
        },
        poll_interval_s=0,
        timeout_s=10,
    )

    assert result.extract_id == "42"
    assert result.data_dir == tmp_path / "data" / "raw" / "ipums" / "cps" / "42"
    assert [path.name for path in result.files] == ["cps_00042.dat.gz"]
    manifest = json.loads(result.manifest_path.read_text())
    assert manifest["api_family"] == "microdata"
    assert manifest["submitted_request"]["collection"] == "cps"
    assert manifest["files"]["data"]["sha256"] == expected_sha


def test_ipums_connector_reuses_identical_cached_extract(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("IPUMS_API_KEY", "test-key")
    downloaded = b"data\n"
    expected_sha = hashlib.sha256(downloaded).hexdigest()
    requests = []

    def first_urlopen(request, timeout):
        requests.append(request)
        url = request.full_url
        if request.get_method() == "POST":
            return _json_response({"number": 42, "status": "queued"})
        if "/extracts/42" in url:
            return _json_response(
                {
                    "number": 42,
                    "status": "completed",
                    "downloadLinks": {
                        "data": {"url": "https://api.ipums.org/downloads/cps_00042.dat.gz", "sha256": expected_sha}
                    },
                }
            )
        if url == "https://api.ipums.org/downloads/cps_00042.dat.gz":
            return FakeResponse(downloaded)
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(ipums.urllib.request, "urlopen", first_urlopen)
    request = {"collection": "cps", "samples": ["cps2024_03s"], "variables": ["AGE"]}
    first = ipums.resolve_extract(tmp_path, request, poll_interval_s=0, timeout_s=10)

    events = []

    class Emitter:
        def emit(self, event_type, **payload):
            events.append({"type": event_type, **payload})

    def second_urlopen(request, timeout):
        raise AssertionError("cached IPUMS extract should not touch the network")

    monkeypatch.setattr(ipums.urllib.request, "urlopen", second_urlopen)
    second = ipums.resolve_extract(tmp_path, request, emit=Emitter(), poll_interval_s=0, timeout_s=10)

    assert first.extract_id == second.extract_id == "42"
    assert [r.get_method() for r in requests].count("POST") == 1
    assert any(event["type"] == "ipums_extract_reused" for event in events)


def test_ipums_connector_supports_nhgis_payload(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("IPUMS_API_KEY", "test-key")
    downloaded = b"nhgis\n"
    expected_sha = hashlib.sha256(downloaded).hexdigest()

    def fake_urlopen(request, timeout):
        url = request.full_url
        if request.get_method() == "POST":
            assert url == "https://api.ipums.org/extracts?collection=nhgis&version=2"
            body = json.loads(request.data.decode("utf-8"))
            assert body["datasets"]["ds1"]["dataTables"] == ["NT1"]
            assert body["datasets"]["ds1"]["geogLevels"] == ["county"]
            return _json_response(
                {
                    "number": 7,
                    "status": "completed",
                    "downloadLinks": {
                        "data": {"url": "https://api.ipums.org/downloads/nhgis_00007.zip", "sha256": expected_sha}
                    },
                }
            )
        if "/extracts/7" in url:
            return _json_response(
                {
                    "number": 7,
                    "status": "completed",
                    "downloadLinks": {
                        "data": {"url": "https://api.ipums.org/downloads/nhgis_00007.zip", "sha256": expected_sha}
                    },
                }
            )
        if url == "https://api.ipums.org/downloads/nhgis_00007.zip":
            return FakeResponse(downloaded)
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(ipums.urllib.request, "urlopen", fake_urlopen)
    result = ipums.resolve_extract(
        tmp_path,
        {
            "collection": "nhgis",
            "datasets": {"ds1": {"dataTables": ["NT1"], "geogLevels": ["county"]}},
            "dataFormat": "csv_no_header",
        },
        poll_interval_s=0,
        timeout_s=10,
    )

    assert result.api_family == "nhgis"
    assert result.data_dir == tmp_path / "data" / "raw" / "ipums" / "nhgis" / "7"


def test_ipums_connector_downloads_nhgis_supplemental_asset(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("IPUMS_API_KEY", "test-key")

    def fake_urlopen(request, timeout):
        assert request.full_url == "https://api.ipums.org/supplemental-data/nhgis/crosswalks/test.zip"
        return FakeResponse(b"supplemental\n")

    monkeypatch.setattr(ipums.urllib.request, "urlopen", fake_urlopen)
    result = ipums.resolve_extract(
        tmp_path,
        {
            "collection": "nhgis",
            "supplemental_url": "https://secure-assets.ipums.org/nhgis/crosswalks/test.zip",
        },
    )

    assert result.collection == "nhgis"
    assert result.extract_id.startswith("supplemental-")
    assert result.files[0].read_bytes() == b"supplemental\n"


def test_ipums_connector_checksum_mismatch_fails(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("IPUMS_API_KEY", "test-key")

    def fake_urlopen(request, timeout):
        url = request.full_url
        if request.get_method() == "POST":
            return _json_response({"number": 42, "status": "queued"})
        if "/extracts/42" in url:
            return _json_response(
                {
                    "number": 42,
                    "status": "completed",
                    "downloadLinks": {"data": {"url": "https://api.ipums.org/downloads/file.dat", "sha256": "bad"}},
                }
            )
        return FakeResponse(b"data\n")

    monkeypatch.setattr(ipums.urllib.request, "urlopen", fake_urlopen)

    with pytest.raises(RuntimeError, match="checksum mismatch"):
        ipums.resolve_extract(tmp_path, {"collection": "cps", "samples": ["s"], "variables": ["AGE"]}, timeout_s=10)


def test_ipums_connector_timeout_fails(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("IPUMS_API_KEY", "test-key")

    def fake_urlopen(request, timeout):
        if request.get_method() == "POST":
            return _json_response({"number": 42, "status": "queued"})
        raise AssertionError("poll should not run when timeout is zero")

    monkeypatch.setattr(ipums.urllib.request, "urlopen", fake_urlopen)

    with pytest.raises(RuntimeError, match="not ready within 0s"):
        ipums.resolve_extract(
            tmp_path,
            {"collection": "cps", "samples": ["s"], "variables": ["AGE"]},
            timeout_s=0,
        )


def test_ipums_connector_requires_key(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("IPUMS_API_KEY", raising=False)

    with pytest.raises(CredentialRequired):
        ipums.resolve_extract(tmp_path, {"collection": "cps", "samples": ["s"], "variables": ["AGE"]})
