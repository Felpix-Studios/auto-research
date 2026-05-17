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
