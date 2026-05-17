"""Stage — data_resolver: verify data access and use engine-owned connectors."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from auto_research.data_sources import ipums
from auto_research.sidecars import ArtifactRef, SidecarEnvelope
from auto_research.stages import data_acquirer, provider_docs, spec_writer
from auto_research.validators import write_validated_sidecar

if TYPE_CHECKING:
    from auto_research.budget import BudgetConfig
    from auto_research.claude_runner import ClaudeRunner
    from auto_research.events import EventEmitter
    from auto_research.state import RunState


DATA_EXTENSIONS = {
    ".csv",
    ".tsv",
    ".txt",
    ".json",
    ".jsonl",
    ".xlsx",
    ".xls",
    ".zip",
    ".gz",
    ".parquet",
    ".rds",
    ".dta",
    ".dat",
}


@dataclass(frozen=True)
class ProbeResult:
    ok: bool
    reason: str
    status_code: int | None = None
    content_type: str | None = None


def run(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
) -> RunState:
    workspace = Path(state.workspace_path)
    if state.used_theoretical_fallback or state.research_track == "theoretical":
        state.real_data_verified = False
        state.data_access_status = "skipped"
        _write_data_access_manifest(state, workspace, emit, status="skipped", real_data_verified=False)
        emit.emit("info", stage="data_resolver", message="skipping data resolver: theoretical track")
        return state
    if state.research_track != "empirical":
        state.real_data_verified = False
        state.data_access_status = "skipped"
        _write_data_access_manifest(state, workspace, emit, status="skipped", real_data_verified=False)
        emit.emit("info", stage="data_resolver", message="skipping data resolver: non-empirical track")
        return state

    selection = _load_selection(workspace, state.data_selection_path)
    if selection is None:
        return _fail_real_data(
            state,
            workspace,
            emit,
            reason="No data-selection JSON was available for an empirical project.",
        )

    return _resolve_selection(state, runner, budget, emit, workspace, selection, allow_redo=True)


def _resolve_selection(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
    workspace: Path,
    selection: dict[str, Any],
    *,
    allow_redo: bool,
) -> RunState:
    if state.used_theoretical_fallback or state.research_track == "theoretical":
        state.real_data_verified = False
        state.data_access_status = "skipped"
        _write_data_access_manifest(state, workspace, emit, status="skipped", real_data_verified=False)
        return state

    ipums_request = _find_ipums_extract_request(selection)
    if ipums_request is not None and _should_try_ipums_first(selection):
        return _resolve_ipums(state, runner, budget, emit, workspace, selection, ipums_request)

    source = str(selection.get("source_url_or_path") or state.data_source or "").strip()
    emit.emit(
        "data_access_probe_started",
        stage="data_resolver",
        source_url_or_path=source,
        source_kind=selection.get("source_kind"),
    )
    probe = _probe_source(workspace, source, access_type=str(selection.get("access_type") or ""))
    emit.emit(
        "data_access_probe_finished",
        stage="data_resolver",
        source_url_or_path=source,
        source_kind=selection.get("source_kind"),
        ok=probe.ok,
        status_code=probe.status_code,
        content_type=probe.content_type,
        message=probe.reason,
    )
    if probe.ok:
        state.data_access_status = "ok"
        state.real_data_verified = True
        state.data_available = True
        state.data_automatable = True
        state.data_source = source or state.data_source
        _write_data_access_manifest(
            state,
            workspace,
            emit,
            status="ok",
            real_data_verified=True,
            primary_source=source,
            resolved_source=source,
            probe=probe,
        )
        return state

    emit.emit(
        "data_access_blocked",
        stage="data_resolver",
        source_url_or_path=source,
        source_kind=selection.get("source_kind"),
        status_code=probe.status_code,
        message=probe.reason,
    )

    if ipums_request is not None:
        return _resolve_ipums(state, runner, budget, emit, workspace, selection, ipums_request)

    if allow_redo and _can_redo_data_search(state, budget):
        state.data_search_redos_run += 1
        emit.emit(
            "data_search_redo_started",
            stage="data_resolver",
            attempt=state.data_search_redos_run,
            source_url_or_path=source,
            message="selected data source was not verifiably accessible; rerunning targeted data finder",
        )
        extra_context = _redo_context(selection, probe)
        state = data_acquirer.run(
            state,
            runner,
            budget,
            emit,
            extra_context=extra_context,
            backtrack=True,
        )
        emit.emit(
            "data_search_redo_finished",
            stage="data_resolver",
            attempt=state.data_search_redos_run,
            data_selection_path=state.data_selection_path,
        )
        replacement = _load_selection(workspace, state.data_selection_path)
        if replacement is not None:
            return _resolve_selection(
                state,
                runner,
                budget,
                emit,
                workspace,
                replacement,
                allow_redo=False,
            )

    return _fail_real_data(
        state,
        workspace,
        emit,
        reason=(
            f"Selected data source could not be verified from this workspace: {probe.reason}. "
            "No IPUMS extract request or other real-data fallback was available."
        ),
        selection=selection,
        probe=probe,
    )


def _resolve_ipums(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
    workspace: Path,
    selection: dict[str, Any],
    extract_request: dict[str, Any],
) -> RunState:
    docs = provider_docs.fetch(state, runner, budget, emit, "ipums")
    collection = str(extract_request.get("collection") or "").strip().lower()
    emit.emit(
        "ipums_extract_started",
        stage="data_resolver",
        provider="ipums",
        collection=collection,
        docs_path=docs.relative_to(workspace).as_posix(),
    )
    result = ipums.resolve_extract(workspace, extract_request)
    rel_dir = result.data_dir.relative_to(workspace).as_posix()
    rel_files = [p.relative_to(workspace).as_posix() for p in result.files]
    rel_manifest = result.manifest_path.relative_to(workspace).as_posix()
    state.ipums_extract_id = result.extract_id
    state.ipums_data_path = rel_dir
    state.data_source = rel_dir
    state.data_available = True
    state.data_automatable = True
    state.real_data_verified = True
    state.data_access_status = "ipums_succeeded"
    _write_data_access_manifest(
        state,
        workspace,
        emit,
        status="ipums_succeeded",
        real_data_verified=True,
        primary_source=str(selection.get("source_url_or_path") or ""),
        resolved_source=rel_dir,
        resolved_local_paths=[rel_manifest, *rel_files],
        ipums_attempted=True,
        ipums_extract_id=result.extract_id,
        fallback_reasoning=str(selection.get("reasoning") or ""),
    )
    emit.emit(
        "ipums_extract_finished",
        stage="data_resolver",
        provider="ipums",
        collection=result.collection,
        extract_id=result.extract_id,
        output_files=[rel_manifest, *rel_files],
    )
    return state


def _probe_source(workspace: Path, source: str, *, access_type: str) -> ProbeResult:
    source = source.strip()
    if not source:
        return ProbeResult(False, "No source URL or local path was selected.")
    parsed = urllib.parse.urlparse(source)
    if parsed.scheme in {"http", "https"}:
        return _probe_http(source, access_type=access_type)
    path = Path(source)
    if not path.is_absolute():
        path = Path(workspace) / path
    if not path.exists():
        return ProbeResult(False, f"Local data path does not exist: {source}")
    if path.is_file() and path.stat().st_size <= 0:
        return ProbeResult(False, f"Local data file is empty: {source}")
    return ProbeResult(True, "Local data path exists and is non-empty.")


def _probe_http(url: str, *, access_type: str) -> ProbeResult:
    request = urllib.request.Request(
        url,
        method="HEAD",
        headers={"User-Agent": "AutoResearch/0.1", "Accept": "*/*"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return _http_probe_response(url, response.status, response.headers.get("Content-Type"), access_type)
    except urllib.error.HTTPError as e:
        if e.code not in {403, 405, 429}:
            return ProbeResult(False, f"HTTP probe failed with status {e.code}.", e.code)
    except Exception as e:
        return ProbeResult(False, f"HTTP probe failed: {e}")

    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "AutoResearch/0.1",
            "Accept": "*/*",
            "Range": "bytes=0-2047",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return _http_probe_response(url, response.status, response.headers.get("Content-Type"), access_type)
    except urllib.error.HTTPError as e:
        return ProbeResult(False, f"HTTP probe failed with status {e.code}.", e.code)
    except Exception as e:
        return ProbeResult(False, f"HTTP probe failed: {e}")


def _http_probe_response(
    url: str,
    status: int,
    content_type: str | None,
    access_type: str,
) -> ProbeResult:
    if status < 200 or status >= 400:
        return ProbeResult(False, f"HTTP probe returned status {status}.", status, content_type)
    lower_type = (content_type or "").lower()
    if "text/html" in lower_type and access_type != "public_api" and not _looks_like_data_url(url):
        return ProbeResult(
            False,
            "Source appears to be an HTML/documentation page rather than a direct data file.",
            status,
            content_type,
        )
    return ProbeResult(True, "HTTP source is reachable.", status, content_type)


def _looks_like_data_url(url: str) -> bool:
    suffix = Path(urllib.parse.urlparse(url).path).suffix.lower()
    return suffix in DATA_EXTENSIONS


def _load_selection(workspace: Path, rel_path: str | None) -> dict[str, Any] | None:
    if not rel_path:
        return None
    path = Path(workspace) / rel_path
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(errors="replace"))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _find_ipums_extract_request(selection: dict[str, Any]) -> dict[str, Any] | None:
    direct = selection.get("ipums_extract_request")
    if isinstance(direct, dict) and direct:
        return direct
    for item in selection.get("fallback_candidates") or selection.get("candidate_datasets") or []:
        if not isinstance(item, dict):
            continue
        request = item.get("ipums_extract_request")
        if isinstance(request, dict) and request:
            return request
    return None


def _should_try_ipums_first(selection: dict[str, Any]) -> bool:
    haystack = " ".join(
        str(selection.get(key) or "")
        for key in ("source_kind", "best_dataset", "source_url_or_path", "reasoning")
    ).lower()
    return "ipums" in haystack


def _can_redo_data_search(state: RunState, budget: BudgetConfig) -> bool:
    allowed = int(getattr(budget, "data_search_redos", 1) or 0)
    return int(state.data_search_redos_run or 0) < allowed


def _redo_context(selection: dict[str, Any], probe: ProbeResult) -> str:
    return (
        "The engine verified the selected empirical data source before analysis and it was "
        f"not accessible: {probe.reason}\n\n"
        "Redo data search in targeted mode. Do not do broad discovery. First find a real, "
        "scriptable replacement source. For labor, wage, occupation, demographic, or "
        "population microdata questions, consider IPUMS CPS/USA as a fallback and include "
        "an `ipums_extract_request` with exact collection, sample IDs, variables, data "
        "format, and data structure. Do not recommend synthetic or simulated data.\n\n"
        "Previous data selection:\n"
        + json.dumps(selection, indent=2, sort_keys=True)[:6_000]
    )


def _fail_real_data(
    state: RunState,
    workspace: Path,
    emit: EventEmitter,
    *,
    reason: str,
    selection: dict[str, Any] | None = None,
    probe: ProbeResult | None = None,
) -> RunState:
    state.real_data_verified = False
    state.data_access_status = "failed"
    state.data_automatable = False
    slug = state.gap_topic_slug or "topic"
    report = workspace / "quality_reports" / f"data_access_failure_{slug}.md"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(
        "\n".join(
            [
                "# Data Access Failure",
                "",
                reason,
                "",
                "The run must not use synthetic, simulated, placeholder, or generated empirical data.",
                "",
                "## Selected Source",
                "",
                str((selection or {}).get("source_url_or_path") or state.data_source or "N/A"),
                "",
                "## Probe",
                "",
                json.dumps(probe.__dict__, indent=2, sort_keys=True) if probe else "N/A",
                "",
            ]
        )
    )
    _write_data_access_manifest(
        state,
        workspace,
        emit,
        status="failed",
        real_data_verified=False,
        primary_source=str((selection or {}).get("source_url_or_path") or state.data_source or ""),
        blocked_reason=reason,
        probe=probe,
        extra_artifacts=[report.relative_to(workspace).as_posix()],
    )
    emit.emit(
        "stage_degraded",
        stage="data_resolver",
        degradation_reason="real_data_unavailable",
        message=reason,
        output_files=[report.relative_to(workspace).as_posix()],
    )
    return spec_writer.write_fallback_spec(state, workspace, reason, emit)


def _write_data_access_manifest(
    state: RunState,
    workspace: Path,
    emit: EventEmitter,
    *,
    status: str,
    real_data_verified: bool,
    primary_source: str = "",
    resolved_source: str = "",
    resolved_local_paths: list[str] | None = None,
    blocked_reason: str = "",
    redo_attempted: bool | None = None,
    ipums_attempted: bool = False,
    ipums_extract_id: str = "",
    fallback_reasoning: str = "",
    probe: ProbeResult | None = None,
    extra_artifacts: list[str] | None = None,
) -> None:
    paths = [*(resolved_local_paths or []), *(extra_artifacts or [])]
    sidecar = SidecarEnvelope(
        sidecar_type="data_access_manifest",
        stage="data_resolver",
        status="ok" if real_data_verified else ("skipped" if status == "skipped" else "degraded"),
        summary=f"Data access status: {status}; real data verified: {real_data_verified}.",
        artifacts=[ArtifactRef(path=path, kind="data", required=real_data_verified) for path in paths],
        caveats=[] if real_data_verified else [blocked_reason or "Real data was not verified."],
        payload={
            "status": status,
            "real_data_verified": real_data_verified,
            "primary_source": primary_source,
            "resolved_source": resolved_source,
            "resolved_local_paths": paths,
            "blocked_reason": blocked_reason,
            "redo_attempted": bool(state.data_search_redos_run) if redo_attempted is None else redo_attempted,
            "ipums_attempted": ipums_attempted,
            "ipums_extract_id": ipums_extract_id,
            "fallback_reasoning": fallback_reasoning,
            "probe": probe.__dict__ if probe else None,
        },
    )
    path = write_validated_sidecar(workspace, sidecar, emit=emit)
    state.data_access_manifest_path = str(path.relative_to(workspace))
    state.sidecar_paths["data_access_manifest"] = state.data_access_manifest_path
    state.validation_status = sidecar.validation.get("status")
