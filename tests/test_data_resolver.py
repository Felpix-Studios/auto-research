import io
import json
from pathlib import Path

import pytest

from auto_research.budget import get as get_budget
from auto_research.credentials import CredentialRequired
from auto_research.data_sources.ipums import IpumsResult
from auto_research.events import EventEmitter
from auto_research.stages import data_resolver
from auto_research.state import RunState


def _emitter(ws: Path) -> EventEmitter:
    return EventEmitter(ws / "events.jsonl", stream=io.StringIO(), run_id="run-1")


def _events(ws: Path) -> list[dict]:
    return [json.loads(line) for line in (ws / "events.jsonl").read_text().splitlines()]


def _state(ws: Path, selection: dict) -> RunState:
    quality = ws / "quality_reports"
    quality.mkdir(parents=True, exist_ok=True)
    selection_path = quality / "data_selection_test.json"
    selection_path.write_text(json.dumps(selection) + "\n")
    return RunState(
        workspace_path=str(ws),
        budget_mode="fast-and-dirty",
        research_track="empirical",
        data_available=True,
        data_automatable=True,
        data_selection_path=selection_path.relative_to(ws).as_posix(),
        data_source=str(selection.get("source_url_or_path") or ""),
        gap_topic_slug="test",
    )


def _fake_download(monkeypatch, ws: Path):
    def fake(workspace: Path, url: str) -> Path:
        target = Path(workspace) / "data" / "raw" / "verified" / (url.rsplit("/", 1)[-1] or "data.csv")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x\n1\n")
        return target

    monkeypatch.setattr(data_resolver, "_download_http_to_verified", fake)


def test_http_cache_hit_avoids_probe_and_download(tmp_path: Path, monkeypatch):
    ws = tmp_path / "ws"
    url = "https://example.com/data.csv"
    target = data_resolver._http_verified_target(ws, url)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("x\n1\n")
    state = _state(
        ws,
        {
            "data_available": True,
            "automatable": True,
            "best_dataset": "Cached HTTP data",
            "access_type": "public_download",
            "source_url_or_path": url,
            "analysis_goal": "x",
            "source_kind": "generic_http",
        },
    )

    def fail_probe(url: str, *, access_type: str) -> data_resolver.ProbeResult:
        raise AssertionError("cache hit should avoid HTTP probing")

    monkeypatch.setattr(data_resolver, "_probe_http", fail_probe)

    result = data_resolver.run(state, runner=object(), budget=get_budget("fast-and-dirty"), emit=_emitter(ws))

    assert result.real_data_verified is True
    assert result.data_source == url
    assert any(event["type"] == "data_cache_hit" for event in _events(ws))


def test_http_probe_head_timeout_falls_back_to_ranged_get(monkeypatch):
    calls: list[str] = []

    class Response:
        def __init__(self):
            self.status = 200
            self.headers = {"Content-Type": "text/csv"}

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    def fake_urlopen(request, timeout):
        calls.append(request.get_method())
        if request.get_method() == "HEAD":
            raise TimeoutError("The read operation timed out")
        assert request.get_header("Range") == "bytes=0-2047"
        return Response()

    monkeypatch.setattr(data_resolver.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setenv("AUTO_RESEARCH_HTTP_RETRY_BACKOFF_S", "0")

    result = data_resolver._probe_http("https://example.com/data.csv", access_type="public_download")

    assert result.ok is True
    assert calls == ["HEAD", "GET"]


def test_data_resolver_accepts_local_real_data(tmp_path: Path):
    ws = tmp_path / "ws"
    data = ws / "data" / "raw" / "input.csv"
    data.parent.mkdir(parents=True)
    data.write_text("x\n1\n")
    state = _state(
        ws,
        {
            "data_available": True,
            "automatable": True,
            "best_dataset": "Local data",
            "access_type": "local_file",
            "source_url_or_path": "data/raw/input.csv",
            "analysis_goal": "Analyze local data.",
            "reasoning": "Provided locally.",
            "source_kind": "local_file",
        },
    )

    result = data_resolver.run(state, runner=object(), budget=get_budget("fast-and-dirty"), emit=_emitter(ws))

    assert result.real_data_verified is True
    assert result.data_access_status == "ok"
    assert result.data_access_manifest_path == "quality_reports/sidecars/data_access_manifest.json"


def test_data_resolver_requires_ipums_key_when_extract_spec_present(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("IPUMS_API_KEY", raising=False)
    ws = tmp_path / "ws"
    state = _state(
        ws,
        {
            "data_available": True,
            "automatable": True,
            "best_dataset": "IPUMS CPS",
            "access_type": "public_api",
            "source_url_or_path": "https://developer.ipums.org/",
            "analysis_goal": "Analyze CPS wages.",
            "reasoning": "Use IPUMS.",
            "source_kind": "ipums_microdata",
            "ipums_extract_request": {
                "collection": "cps",
                "samples": ["cps2024_03s"],
                "variables": ["AGE", "SEX", "HOURWAGE"],
            },
        },
    )

    def fake_docs(state, runner, budget, emit, provider_id):
        path = Path(state.workspace_path) / "quality_reports" / "provider_docs" / "ipums_api_test.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# docs\n")
        return path

    monkeypatch.setattr(data_resolver.provider_docs, "fetch", fake_docs)

    with pytest.raises(CredentialRequired) as raised:
        data_resolver.run(state, runner=object(), budget=get_budget("fast-and-dirty"), emit=_emitter(ws))

    assert raised.value.provider == "ipums"
    assert raised.value.env_var == "IPUMS_API_KEY"


def test_data_resolver_uses_ipums_connector_when_key_available(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("IPUMS_API_KEY", "test-key")
    ws = tmp_path / "ws"
    state = _state(
        ws,
        {
            "data_available": True,
            "automatable": True,
            "best_dataset": "IPUMS CPS",
            "access_type": "public_api",
            "source_url_or_path": "https://developer.ipums.org/",
            "analysis_goal": "Analyze CPS wages.",
            "reasoning": "Use IPUMS.",
            "source_kind": "ipums_microdata",
            "ipums_extract_request": {
                "collection": "cps",
                "samples": ["cps2024_03s"],
                "variables": ["AGE", "SEX", "HOURWAGE"],
            },
        },
    )

    def fake_docs(state, runner, budget, emit, provider_id):
        path = Path(state.workspace_path) / "quality_reports" / "provider_docs" / "ipums_api_test.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# docs\n")
        return path

    def fake_resolve(workspace, extract_request, **kwargs):
        out = Path(workspace) / "data" / "raw" / "ipums" / "cps" / "42"
        out.mkdir(parents=True, exist_ok=True)
        data = out / "cps_00042.dat.gz"
        data.write_text("data")
        manifest = out / "ipums_manifest.json"
        manifest.write_text("{}\n")
        return IpumsResult("cps", "42", out, [data], manifest)

    monkeypatch.setattr(data_resolver.provider_docs, "fetch", fake_docs)
    monkeypatch.setattr(data_resolver.ipums, "resolve_extract", fake_resolve)

    result = data_resolver.run(state, runner=object(), budget=get_budget("fast-and-dirty"), emit=_emitter(ws))

    assert result.real_data_verified is True
    assert result.data_access_status == "ipums_succeeded"
    assert result.ipums_extract_id == "42"
    assert result.ipums_data_path == "data/raw/ipums/cps/42"


def test_data_resolver_preserves_required_source_ipums_request(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("IPUMS_API_KEY", "test-key")
    ws = tmp_path / "ws"
    state = _state(
        ws,
        {
            "data_available": True,
            "automatable": True,
            "best_dataset": "IPUMS CPS",
            "access_type": "restricted",
            "source_url_or_path": "https://cps.ipums.org/cps/",
            "analysis_goal": "Analyze CPS wages.",
            "reasoning": "Use IPUMS.",
            "source_kind": "ipums_microdata",
            "required_sources": [
                {
                    "role": "primary",
                    "name": "IPUMS CPS extract",
                    "access_type": "restricted",
                    "source_kind": "ipums_microdata",
                    "url_or_path": "https://cps.ipums.org/cps/",
                    "required": True,
                    "ipums_extract_request": {
                        "collection": "cps",
                        "samples": ["cps2024_03s"],
                        "variables": ["AGE", "HOURWAGE"],
                    },
                }
            ],
        },
    )
    seen = {}

    def fake_docs(state, runner, budget, emit, provider_id):
        path = Path(state.workspace_path) / "quality_reports" / "provider_docs" / "ipums_api_test.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# docs\n")
        return path

    def fake_resolve(workspace, extract_request, **kwargs):
        seen["request"] = extract_request
        out = Path(workspace) / "data" / "raw" / "ipums" / "cps" / "42"
        out.mkdir(parents=True, exist_ok=True)
        data = out / "cps_00042.dat.gz"
        data.write_text("data")
        manifest = out / "ipums_manifest.json"
        manifest.write_text("{}\n")
        return IpumsResult("cps", "42", out, [data], manifest)

    monkeypatch.setattr(data_resolver.provider_docs, "fetch", fake_docs)
    monkeypatch.setattr(data_resolver.ipums, "resolve_extract", fake_resolve)

    result = data_resolver.run(state, runner=object(), budget=get_budget("fast-and-dirty"), emit=_emitter(ws))

    assert result.real_data_verified is True
    assert seen["request"]["collection"] == "cps"
    assert result.ipums_data_path == "data/raw/ipums/cps/42"


def test_ipums_success_does_not_verify_incomplete_required_group(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("IPUMS_API_KEY", "test-key")
    ws = tmp_path / "ws"
    state = _state(
        ws,
        {
            "data_available": True,
            "automatable": True,
            "best_dataset": "IPUMS plus missing required file",
            "access_type": "restricted",
            "source_url_or_path": "https://cps.ipums.org/cps/",
            "analysis_goal": "x",
            "reasoning": "both required",
            "source_kind": "ipums_microdata",
            "required_sources": [
                {
                    "role": "microdata",
                    "name": "IPUMS CPS extract",
                    "access_type": "restricted",
                    "source_kind": "ipums_microdata",
                    "url_or_path": "https://cps.ipums.org/cps/",
                    "required": True,
                    "ipums_extract_request": {
                        "collection": "cps",
                        "samples": ["cps2024_03s"],
                        "variables": ["AGE", "HOURWAGE"],
                    },
                },
                {
                    "role": "crosswalk",
                    "name": "Required crosswalk",
                    "access_type": "public_download",
                    "source_kind": "generic_http",
                    "url_or_path": "https://example.com/missing-crosswalk.csv",
                    "required": True,
                },
            ],
        },
    )

    def fake_docs(state, runner, budget, emit, provider_id):
        path = Path(state.workspace_path) / "quality_reports" / "provider_docs" / "ipums_api_test.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# docs\n")
        return path

    def fake_resolve(workspace, extract_request, **kwargs):
        out = Path(workspace) / "data" / "raw" / "ipums" / "cps" / "42"
        out.mkdir(parents=True, exist_ok=True)
        data = out / "cps_00042.dat.gz"
        data.write_text("data")
        manifest = out / "ipums_manifest.json"
        manifest.write_text("{}\n")
        return IpumsResult("cps", "42", out, [data], manifest)

    monkeypatch.setattr(data_resolver.provider_docs, "fetch", fake_docs)
    monkeypatch.setattr(data_resolver.ipums, "resolve_extract", fake_resolve)
    monkeypatch.setattr(
        data_resolver,
        "_probe_http",
        lambda url, *, access_type: data_resolver.ProbeResult(False, "404", 404),
    )

    result = data_resolver.run(state, runner=object(), budget=get_budget("fast-and-dirty"), emit=_emitter(ws))

    assert result.real_data_verified is False
    manifest = json.loads((ws / "quality_reports" / "sidecars" / "data_access_manifest.json").read_text())
    assert manifest["payload"]["source_group_status"] == "failed"
    assert "missing-crosswalk.csv" in manifest["payload"]["failed_sources"][0]["url_or_request"]


def test_data_resolver_uses_ipums_fallback_after_primary_failure(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("IPUMS_API_KEY", "test-key")
    ws = tmp_path / "ws"
    state = _state(
        ws,
        {
            "data_available": True,
            "automatable": True,
            "best_dataset": "Primary source",
            "access_type": "public_download",
            "source_url_or_path": "https://example.com/missing.csv",
            "analysis_goal": "x",
            "reasoning": "Use public source first.",
            "fallback_candidates": [
                {
                    "name": "IPUMS CPS fallback",
                    "access_type": "restricted",
                    "source_kind": "ipums_microdata",
                    "url": "https://cps.ipums.org/cps/",
                    "ipums_extract_request": {
                        "collection": "cps",
                        "samples": ["cps2024_03s"],
                        "variables": ["AGE", "HOURWAGE"],
                    },
                }
            ],
        },
    )
    probed: list[str] = []

    def fake_probe(url: str, *, access_type: str) -> data_resolver.ProbeResult:
        probed.append(url)
        return data_resolver.ProbeResult(False, "404", 404)

    def fake_docs(state, runner, budget, emit, provider_id):
        path = Path(state.workspace_path) / "quality_reports" / "provider_docs" / "ipums_api_test.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# docs\n")
        return path

    def fake_resolve(workspace, extract_request, **kwargs):
        out = Path(workspace) / "data" / "raw" / "ipums" / "cps" / "99"
        out.mkdir(parents=True, exist_ok=True)
        data = out / "cps_00099.dat.gz"
        data.write_text("data")
        manifest = out / "ipums_manifest.json"
        manifest.write_text("{}\n")
        return IpumsResult("cps", "99", out, [data], manifest)

    monkeypatch.setattr(data_resolver, "_probe_http", fake_probe)
    monkeypatch.setattr(data_resolver.provider_docs, "fetch", fake_docs)
    monkeypatch.setattr(data_resolver.ipums, "resolve_extract", fake_resolve)

    result = data_resolver.run(state, runner=object(), budget=get_budget("fast-and-dirty"), emit=_emitter(ws))

    assert result.real_data_verified is True
    assert result.ipums_extract_id == "99"
    assert probed == ["https://example.com/missing.csv"]


def test_data_resolver_invalid_ipums_request_degrades_without_url_probe(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("IPUMS_API_KEY", "test-key")
    ws = tmp_path / "ws"
    state = _state(
        ws,
        {
            "data_available": True,
            "automatable": True,
            "best_dataset": "IPUMS CPS",
            "access_type": "restricted",
            "source_url_or_path": "https://cps.ipums.org/cps/",
            "analysis_goal": "x",
            "reasoning": "Use IPUMS.",
            "source_kind": "ipums_microdata",
            "ipums_extract_request": {"collection": "cps", "variables": ["AGE"]},
        },
    )

    def fail_probe(url: str, *, access_type: str) -> data_resolver.ProbeResult:
        raise AssertionError("invalid IPUMS requests should not be probed as generic landing-page URLs")

    monkeypatch.setattr(data_resolver, "_probe_http", fail_probe)

    result = data_resolver.run(state, runner=object(), budget=get_budget("fast-and-dirty"), emit=_emitter(ws))

    assert result.real_data_verified is False
    manifest = json.loads((ws / "quality_reports" / "sidecars" / "data_access_manifest.json").read_text())
    assert manifest["payload"]["ipums_attempted"] is True
    assert manifest["payload"]["ipums_request_valid"] is False
    assert "missing samples" in manifest["payload"]["failure_history"][0]["reason"]


def test_url_template_expansion_finds_a_working_year(tmp_path: Path, monkeypatch):
    """A `{year}` template is expanded into per-year URL probes; the first
    successful one becomes state.data_source."""
    ws = tmp_path / "ws"
    state = _state(
        ws,
        {
            "data_available": True,
            "automatable": True,
            "best_dataset": "BLS QCEW industry by year",
            "access_type": "public_download",
            "source_url_or_path": "https://example.com/cew/{year}/file.zip",
            "analysis_goal": "QCEW analysis.",
            "reasoning": "Bulk download per year.",
            "source_kind": "bls_qcew",
        },
    )

    probed: list[str] = []

    def fake_probe(url: str, *, access_type: str) -> data_resolver.ProbeResult:
        probed.append(url)
        # Refuse every variant except 2023.
        if url.endswith("/2023/file.zip"):
            return data_resolver.ProbeResult(True, "HTTP source is reachable.", 200)
        return data_resolver.ProbeResult(False, "HTTP probe failed with status 404.", 404)

    monkeypatch.setattr(data_resolver, "_probe_http", fake_probe)
    _fake_download(monkeypatch, ws)

    result = data_resolver.run(state, runner=object(), budget=get_budget("fast-and-dirty"), emit=_emitter(ws))

    assert result.real_data_verified is True
    assert result.data_source.endswith("/2023/file.zip")
    assert any(url.endswith("/2023/file.zip") for url in probed)


def test_empirical_iterates_fallback_candidates_then_succeeds(tmp_path: Path, monkeypatch):
    """If the primary URL fails but a fallback_candidate succeeds, the run
    completes with real_data_verified=True and never writes a theoretical
    fallback spec."""
    ws = tmp_path / "ws"
    state = _state(
        ws,
        {
            "data_available": True,
            "automatable": True,
            "best_dataset": "Primary that 404s",
            "access_type": "public_download",
            "source_url_or_path": "https://example.com/missing.csv",
            "analysis_goal": "x",
            "reasoning": "y",
            "fallback_candidates": [
                {
                    "name": "Backup OK source",
                    "url": "https://example.com/ok.csv",
                    "access_type": "public_download",
                },
            ],
        },
    )

    def fake_probe(url: str, *, access_type: str) -> data_resolver.ProbeResult:
        if "ok.csv" in url:
            return data_resolver.ProbeResult(True, "ok", 200)
        return data_resolver.ProbeResult(False, "404", 404)

    monkeypatch.setattr(data_resolver, "_probe_http", fake_probe)
    _fake_download(monkeypatch, ws)

    fallback_spy = {"called": False}

    def spy_write_fallback(*args, **kwargs):
        fallback_spy["called"] = True
        return args[0]  # state

    monkeypatch.setattr(data_resolver.spec_writer, "write_fallback_spec", spy_write_fallback)

    result = data_resolver.run(state, runner=object(), budget=get_budget("fast-and-dirty"), emit=_emitter(ws))

    assert result.real_data_verified is True
    assert result.data_source == "https://example.com/ok.csv"
    assert fallback_spy["called"] is False, "empirical projects must NEVER call write_fallback_spec"


def test_empirical_requires_every_required_source(tmp_path: Path, monkeypatch):
    ws = tmp_path / "ws"
    state = _state(
        ws,
        {
            "data_available": True,
            "automatable": True,
            "best_dataset": "Two-file panel",
            "access_type": "public_download",
            "source_url_or_path": "https://example.com/part1.csv",
            "analysis_goal": "x",
            "reasoning": "y",
            "required_sources": [
                {
                    "role": "outcome",
                    "name": "Part 1",
                    "access_type": "public_download",
                    "source_kind": "generic_http",
                    "url_or_path": "https://example.com/part1.csv",
                    "required": True,
                },
                {
                    "role": "treatment",
                    "name": "Part 2",
                    "access_type": "public_download",
                    "source_kind": "generic_http",
                    "url_or_path": "https://example.com/part2.csv",
                    "required": True,
                },
            ],
        },
    )

    def fake_probe(url: str, *, access_type: str) -> data_resolver.ProbeResult:
        if url.endswith("part1.csv"):
            return data_resolver.ProbeResult(True, "ok", 200)
        return data_resolver.ProbeResult(False, "404", 404)

    monkeypatch.setattr(data_resolver, "_probe_http", fake_probe)
    _fake_download(monkeypatch, ws)

    result = data_resolver.run(state, runner=object(), budget=get_budget("fast-and-dirty"), emit=_emitter(ws))

    assert result.real_data_verified is False
    manifest = json.loads((ws / "quality_reports" / "sidecars" / "data_access_manifest.json").read_text())
    failures = manifest["payload"]["failure_history"]
    assert any("part2.csv" in item["url_or_request"] for item in failures)


def test_empirical_tries_primary_candidates_before_fallbacks_with_required_sources(
    tmp_path: Path, monkeypatch
):
    ws = tmp_path / "ws"
    state = _state(
        ws,
        {
            "data_available": True,
            "automatable": True,
            "best_dataset": "Two-source primary",
            "access_type": "public_download",
            "source_url_or_path": "https://example.com/primary.csv",
            "analysis_goal": "x",
            "reasoning": "y",
            "required_sources": [
                {
                    "role": "primary",
                    "name": "Primary required",
                    "access_type": "public_download",
                    "source_kind": "generic_http",
                    "url_or_path": "https://example.com/missing-primary.csv",
                    "required": True,
                }
            ],
            "candidate_datasets": [
                {
                    "name": "Primary candidate",
                    "url": "https://example.com/candidate-ok.csv",
                    "access_type": "public_download",
                    "source_kind": "generic_http",
                }
            ],
            "fallback_candidates": [
                {
                    "name": "Fallback candidate",
                    "url": "https://example.com/fallback-ok.csv",
                    "access_type": "public_download",
                    "source_kind": "generic_http",
                }
            ],
        },
    )
    probed: list[str] = []

    def fake_probe(url: str, *, access_type: str) -> data_resolver.ProbeResult:
        probed.append(url)
        if url.endswith("candidate-ok.csv") or url.endswith("fallback-ok.csv"):
            return data_resolver.ProbeResult(True, "ok", 200)
        return data_resolver.ProbeResult(False, "404", 404)

    monkeypatch.setattr(data_resolver, "_probe_http", fake_probe)
    _fake_download(monkeypatch, ws)

    result = data_resolver.run(state, runner=object(), budget=get_budget("fast-and-dirty"), emit=_emitter(ws))

    assert result.real_data_verified is True
    assert result.data_source == "https://example.com/candidate-ok.csv"
    assert probed == [
        "https://example.com/missing-primary.csv",
        "https://example.com/candidate-ok.csv",
    ]


def test_ai_wage_style_single_fallback_url_expands_year_range(tmp_path: Path, monkeypatch):
    ws = tmp_path / "ws"
    state = _state(
        ws,
        {
            "data_available": True,
            "automatable": True,
            "best_dataset": "BLS OEWS National (2019-2024)",
            "access_type": "public_download",
            "source_url_or_path": "https://www.bls.gov/oes/special.requests/oesm24nat.zip",
            "analysis_goal": "occupation-year panel 2019-2024",
            "reasoning": "primary blocked; use fallback if complete",
            "fallback_candidates": [
                {
                    "name": "NBER Merged Outgoing Rotation Groups (CPS MORG), 2019-2024",
                    "access_type": "public_download",
                    "url": "https://data.nber.org/morg/annual/morg19.dta",
                    "note": "Additional year files: morg20.dta through morg24.dta at same base URL.",
                }
            ],
        },
    )

    def fake_probe(url: str, *, access_type: str) -> data_resolver.ProbeResult:
        if url.endswith("morg19.dta"):
            return data_resolver.ProbeResult(True, "ok", 200)
        return data_resolver.ProbeResult(False, "blocked", 403)

    monkeypatch.setattr(data_resolver, "_probe_http", fake_probe)
    _fake_download(monkeypatch, ws)

    result = data_resolver.run(state, runner=object(), budget=get_budget("fast-and-dirty"), emit=_emitter(ws))

    assert result.real_data_verified is False
    assert any(url.endswith("morg24.dta") for url in result.data_urls_attempted)


def test_empirical_failed_group_never_writes_theoretical_fallback(tmp_path: Path, monkeypatch):
    """A failed empirical verifier pass records failure without theoretical fallback.

    The unbounded retry loop now lives in orchestrator, so data_resolver itself
    performs one deterministic verification pass over the current source groups.
    """
    ws = tmp_path / "ws"
    state = _state(
        ws,
        {
            "data_available": True,
            "automatable": True,
            "best_dataset": "All broken",
            "access_type": "public_download",
            "source_url_or_path": "https://broken.example.com/data.csv",
            "analysis_goal": "x",
            "reasoning": "y",
        },
    )

    monkeypatch.setattr(
        data_resolver,
        "_probe_http",
        lambda url, *, access_type: data_resolver.ProbeResult(False, "always fails", 500),
    )

    fallback_spy = {"called": False}

    def spy_write_fallback(*args, **kwargs):
        fallback_spy["called"] = True
        return args[0]

    monkeypatch.setattr(data_resolver.spec_writer, "write_fallback_spec", spy_write_fallback)

    result = data_resolver.run(state, runner=object(), budget=get_budget("fast-and-dirty"), emit=_emitter(ws))

    assert result.real_data_verified is False
    assert result.data_access_status == "failed"
    assert fallback_spy["called"] is False, "empirical projects must stay empirical even at the hard cap"
    # research_track stays empirical — theoretical fallback never engaged.
    assert result.research_track == "empirical"
    assert result.used_theoretical_fallback is False


def test_expand_url_template_year_quarter():
    """Helper: `{year}` and `{quarter}` placeholders produce concrete variants."""
    out = data_resolver._expand_url_template("https://x/{year}/q{quarter}.zip")
    # current_year-1 .. current_year-7 x 4 quarters = 28 variants
    assert len(out) == 7 * 4
    # No unsubstituted placeholders remain.
    assert all("{" not in url for url in out)


def test_expand_url_template_unknown_placeholder_refuses():
    """Unknown placeholder names are NOT expanded — caller must retry."""
    out = data_resolver._expand_url_template("https://x/{cohort}/data.csv")
    assert out == ["https://x/{cohort}/data.csv"]
