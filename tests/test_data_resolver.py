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

    def fake_resolve(workspace, extract_request):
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
        return data_resolver.ProbeResult(False, f"HTTP probe failed with status 404.", 404)

    monkeypatch.setattr(data_resolver, "_probe_http", fake_probe)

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

    fallback_spy = {"called": False}

    def spy_write_fallback(*args, **kwargs):
        fallback_spy["called"] = True
        return args[0]  # state

    monkeypatch.setattr(data_resolver.spec_writer, "write_fallback_spec", spy_write_fallback)

    result = data_resolver.run(state, runner=object(), budget=get_budget("fast-and-dirty"), emit=_emitter(ws))

    assert result.real_data_verified is True
    assert result.data_source == "https://example.com/ok.csv"
    assert fallback_spy["called"] is False, "empirical projects must NEVER call write_fallback_spec"


def test_empirical_never_writes_theoretical_fallback_after_hard_cap(tmp_path: Path, monkeypatch):
    """Even when every candidate fails and data_acquirer keeps returning the
    same broken selection, the empirical loop reaches the hard cap and exits
    WITHOUT writing a theoretical fallback (forced empirical fail)."""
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

    # data_acquirer.run always returns the same broken selection — simulates an
    # unhelpful model that won't propose anything new.
    def stuck_data_acquirer(state, runner, budget, emit, **kwargs):
        return state

    monkeypatch.setattr(data_resolver.data_acquirer, "run", stuck_data_acquirer)

    fallback_spy = {"called": False}

    def spy_write_fallback(*args, **kwargs):
        fallback_spy["called"] = True
        return args[0]

    monkeypatch.setattr(data_resolver.spec_writer, "write_fallback_spec", spy_write_fallback)

    # Lower the hard cap for the test so it doesn't run 50 iterations.
    monkeypatch.setattr(data_resolver, "DATA_ACQUISITION_HARD_CAP", 3)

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
    # current_year-1 .. current_year-7 × 4 quarters = 28 variants
    assert len(out) == 7 * 4
    # No unsubstituted placeholders remain.
    assert all("{" not in url for url in out)


def test_expand_url_template_unknown_placeholder_refuses():
    """Unknown placeholder names are NOT expanded — caller must retry."""
    out = data_resolver._expand_url_template("https://x/{cohort}/data.csv")
    assert out == ["https://x/{cohort}/data.csv"]
