"""Stage — data_resolver: verify data access and use engine-owned connectors."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from auto_research.credentials import CredentialRequired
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

# Hard safety cap on candidate-and-redo attempts to avoid runaway loops if the
# model keeps returning the same broken sources. 50 attempts is far beyond what
# a healthy run needs but guards against pathological cases.
DATA_ACQUISITION_HARD_CAP = 50

URL_TEMPLATE_PATTERN = re.compile(r"\{([a-zA-Z][a-zA-Z0-9_]*)\}")


@dataclass(frozen=True)
class ProbeResult:
    ok: bool
    reason: str
    status_code: int | None = None
    content_type: str | None = None
    resolved_url: str | None = None  # concrete URL that actually worked, if a template was expanded


@dataclass
class Candidate:
    """One dataset access candidate to try (primary or fallback)."""

    name: str
    url: str
    source_kind: str = ""
    access_type: str = ""
    ipums_extract_request: dict[str, Any] | None = None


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
    allow_redo: bool,  # kept for signature compat with older callers; ignored for empirical
) -> RunState:
    if state.used_theoretical_fallback or state.research_track == "theoretical":
        state.real_data_verified = False
        state.data_access_status = "skipped"
        _write_data_access_manifest(state, workspace, emit, status="skipped", real_data_verified=False)
        return state

    if state.research_track == "empirical":
        return _resolve_selection_empirical(state, runner, budget, emit, workspace, selection)

    # Legacy path: research_track not explicitly empirical. Best-effort one-shot probe.
    return _resolve_selection_legacy(state, runner, budget, emit, workspace, selection, allow_redo=allow_redo)


def _resolve_selection_empirical(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
    workspace: Path,
    selection: dict[str, Any],
) -> RunState:
    """Unbounded retry loop for empirical projects.

    Iterates every candidate in the current selection (primary + fallback +
    candidate_datasets). If all fail, re-invokes `/data-finder` with the full
    history of attempted URLs and asks for fresh sources. Never calls
    `spec_writer.write_fallback_spec()` — theoretical fallback is impossible for
    empirical projects per the engine contract.
    """
    attempted: set[str] = set(state.data_urls_attempted or [])
    last_probe: ProbeResult | None = None
    failure_history: list[dict[str, Any]] = []

    while True:
        if state.data_acquisition_attempts >= DATA_ACQUISITION_HARD_CAP:
            # This should be unreachable in normal operation; the cap protects
            # against runaway loops where the model keeps returning identical
            # broken URLs.
            return _fail_real_data(
                state,
                workspace,
                emit,
                reason=(
                    f"Hard safety cap of {DATA_ACQUISITION_HARD_CAP} data acquisition attempts reached; "
                    "every attempted source failed. Investigate logs and restart with adjusted spec."
                ),
                selection=selection,
                probe=last_probe,
                force_empirical_fail=True,
            )

        attempts_this_iteration = 0
        for candidate in _build_candidates(selection):
            if not candidate.url:
                continue
            if candidate.url in attempted:
                continue
            attempted.add(candidate.url)
            state.data_urls_attempted = sorted(attempted)
            state.data_acquisition_attempts += 1
            attempts_this_iteration += 1

            emit.emit(
                "data_acquisition_attempt",
                stage="data_resolver",
                attempt=state.data_acquisition_attempts,
                candidate_name=candidate.name,
                source_url_or_path=candidate.url,
                source_kind=candidate.source_kind,
                access_type=candidate.access_type,
            )

            if candidate.ipums_extract_request is not None and (
                _should_try_ipums_first(selection) or "ipums" in candidate.source_kind.lower()
            ):
                try:
                    return _resolve_ipums(state, runner, budget, emit, workspace, selection, candidate.ipums_extract_request)
                except CredentialRequired:
                    # Credential-required is unrecoverable here — surface it to the
                    # orchestrator's pause-for-credential path.
                    raise
                except (OSError, RuntimeError, ValueError) as e:
                    # Recoverable failures: record and try the next candidate.
                    failure_history.append({
                        "url_or_request": candidate.name,
                        "ipums": True,
                        "reason": f"IPUMS extract failed: {e}",
                    })
                    last_probe = ProbeResult(False, f"IPUMS extract failed: {e}")
                    emit.emit(
                        "data_access_blocked",
                        stage="data_resolver",
                        source_url_or_path=candidate.name,
                        source_kind=candidate.source_kind,
                        message=str(e),
                    )
                    continue

            emit.emit(
                "data_access_probe_started",
                stage="data_resolver",
                source_url_or_path=candidate.url,
                source_kind=candidate.source_kind,
            )
            probe = _probe_source(workspace, candidate.url, access_type=candidate.access_type)
            last_probe = probe
            emit.emit(
                "data_access_probe_finished",
                stage="data_resolver",
                source_url_or_path=candidate.url,
                source_kind=candidate.source_kind,
                ok=probe.ok,
                status_code=probe.status_code,
                content_type=probe.content_type,
                message=probe.reason,
                resolved_url=probe.resolved_url,
            )
            if probe.ok:
                resolved = probe.resolved_url or candidate.url
                state.data_access_status = "ok"
                state.real_data_verified = True
                state.data_available = True
                state.data_automatable = True
                state.data_source = resolved
                _write_data_access_manifest(
                    state,
                    workspace,
                    emit,
                    status="ok",
                    real_data_verified=True,
                    primary_source=candidate.url,
                    resolved_source=resolved,
                    probe=probe,
                )
                return state

            failure_history.append({
                "url_or_request": candidate.url,
                "candidate": candidate.name,
                "status_code": probe.status_code,
                "reason": probe.reason,
            })
            emit.emit(
                "data_access_blocked",
                stage="data_resolver",
                source_url_or_path=candidate.url,
                source_kind=candidate.source_kind,
                status_code=probe.status_code,
                message=probe.reason,
            )

        # Every candidate in the current selection failed (or every candidate was
        # already in the attempted set). Count this as an attempt for the safety
        # cap so a stuck data_finder can't busy-spin indefinitely.
        if attempts_this_iteration == 0:
            state.data_acquisition_attempts += 1
        # Re-invoke data_finder with the full failure history and ask for fresh
        # sources. This loops without bound for empirical projects until either a
        # source verifies or the safety cap is hit.
        state.data_search_redos_run += 1
        emit.emit(
            "data_search_redo_started",
            stage="data_resolver",
            attempt=state.data_search_redos_run,
            attempts_total=state.data_acquisition_attempts,
            message=(
                f"all {len(failure_history)} candidate sources failed; re-invoking /data-finder "
                f"with full attempted-URL history (no fallback to theoretical for empirical projects)"
            ),
        )
        extra_context = _redo_context_with_history(selection, failure_history, attempted)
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
        if replacement is None:
            # data_finder produced no usable selection; loop with same selection but
            # bumped history so we don't busy-spin against an empty result.
            continue
        selection = replacement


def _resolve_selection_legacy(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
    workspace: Path,
    selection: dict[str, Any],
    *,
    allow_redo: bool,
) -> RunState:
    """Original best-effort one-shot probe behavior for non-empirical projects."""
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
        resolved_url=probe.resolved_url,
    )
    if probe.ok:
        resolved = probe.resolved_url or source
        state.data_access_status = "ok"
        state.real_data_verified = True
        state.data_available = True
        state.data_automatable = True
        state.data_source = resolved or state.data_source
        _write_data_access_manifest(
            state,
            workspace,
            emit,
            status="ok",
            real_data_verified=True,
            primary_source=source,
            resolved_source=resolved,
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
            return _resolve_selection_legacy(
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


def _build_candidates(selection: dict[str, Any]) -> list[Candidate]:
    """Flatten the selection into an ordered list of access candidates.

    Primary (`source_url_or_path` + `ipums_extract_request`) first, then
    `fallback_candidates`, then `candidate_datasets`. Each candidate's URL may
    still contain `{year}`-style placeholders; `_probe_source` handles
    expansion.
    """
    out: list[Candidate] = []
    primary_url = str(selection.get("source_url_or_path") or "").strip()
    primary_ipums = selection.get("ipums_extract_request") if isinstance(
        selection.get("ipums_extract_request"), dict
    ) else None
    primary_name = str(selection.get("best_dataset") or primary_url or "primary").strip()
    if primary_url or primary_ipums:
        out.append(
            Candidate(
                name=primary_name,
                url=primary_url,
                source_kind=str(selection.get("source_kind") or ""),
                access_type=str(selection.get("access_type") or ""),
                ipums_extract_request=primary_ipums,
            )
        )

    for key in ("fallback_candidates", "candidate_datasets"):
        for item in selection.get(key) or []:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or item.get("source_url_or_path") or "").strip()
            ipums_req = item.get("ipums_extract_request") if isinstance(
                item.get("ipums_extract_request"), dict
            ) else None
            if not url and not ipums_req:
                continue
            name = str(item.get("name") or item.get("best_dataset") or url or key).strip()
            out.append(
                Candidate(
                    name=name,
                    url=url,
                    source_kind=str(item.get("source_kind") or ""),
                    access_type=str(item.get("access_type") or ""),
                    ipums_extract_request=ipums_req,
                )
            )
    return out


def _redo_context_with_history(
    selection: dict[str, Any],
    failure_history: list[dict[str, Any]],
    attempted: set[str],
) -> str:
    history_lines: list[str] = ["URLs already probed and rejected (do NOT recommend any of these again):"]
    for url in sorted(attempted):
        # Find the latest failure reason for this URL, if recorded.
        reason = next(
            (
                f.get("reason") or "(no reason recorded)"
                for f in reversed(failure_history)
                if f.get("url_or_request") == url
            ),
            "(no reason recorded)",
        )
        history_lines.append(f"- {url}\n  reason: {reason}")
    return (
        "Every candidate dataset from the prior selection failed verification. The engine "
        "must obtain real, public, automatable data for this empirical project. Do NOT "
        "recommend a theoretical fallback. Return at least one fresh source not in the "
        "attempted-URLs list below. Return fully-substituted concrete URLs — DO NOT "
        "include `{year}`, `{quarter}`, `{date}`, or any other template placeholder. If "
        "a source publishes one file per year, list each year explicitly under "
        "`candidate_datasets[]` with its own URL. If access requires authentication, "
        "use `access_type='restricted'` and provide an `ipums_extract_request` or "
        "equivalent connector spec rather than a private URL.\n\n"
        + "\n".join(history_lines)
        + "\n\nPrevious data selection JSON:\n"
        + json.dumps(selection, indent=2, sort_keys=True)[:6_000]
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


def _expand_url_template(url: str) -> list[str]:
    """Expand `{year}`/`{quarter}`/`{yyyy}` placeholders into concrete URL variants.

    Returns a non-empty list. If no recognized placeholder exists, returns `[url]`
    unchanged. If a placeholder is recognized, returns the cartesian product of all
    substitutions (most-recent-first for years, ascending for quarters).
    """
    placeholders = URL_TEMPLATE_PATTERN.findall(url)
    if not placeholders:
        return [url]

    current_year = datetime.now(UTC).year

    substitutions: dict[str, list[str]] = {}
    for placeholder in placeholders:
        lower = placeholder.lower()
        if lower in {"year", "yyyy", "yr"}:
            substitutions[placeholder] = [str(y) for y in range(current_year - 1, current_year - 8, -1)]
        elif lower in {"quarter", "qtr", "q"}:
            substitutions[placeholder] = ["1", "2", "3", "4"]
        elif lower in {"month", "mm"}:
            substitutions[placeholder] = [f"{m:02d}" for m in range(1, 13)]
        else:
            # Unknown placeholder — refuse to expand. Return original; probe will fail.
            return [url]

    expansions = [url]
    for placeholder, values in substitutions.items():
        next_expansions: list[str] = []
        for variant in expansions:
            for value in values:
                next_expansions.append(variant.replace("{" + placeholder + "}", value))
        expansions = next_expansions
    return expansions


def _has_template_placeholders(url: str) -> bool:
    return bool(URL_TEMPLATE_PATTERN.search(url))


def _probe_source(workspace: Path, source: str, *, access_type: str) -> ProbeResult:
    source = source.strip()
    if not source:
        return ProbeResult(False, "No source URL or local path was selected.")
    parsed = urllib.parse.urlparse(source)
    if parsed.scheme in {"http", "https"}:
        return _probe_http_with_template(source, access_type=access_type)
    if _has_template_placeholders(source):
        return ProbeResult(
            False,
            f"Local data path contains unresolved placeholder: {source}",
        )
    path = Path(source)
    if not path.is_absolute():
        path = Path(workspace) / path
    if not path.exists():
        return ProbeResult(False, f"Local data path does not exist: {source}")
    if path.is_file() and path.stat().st_size <= 0:
        return ProbeResult(False, f"Local data file is empty: {source}")
    return ProbeResult(True, "Local data path exists and is non-empty.")


def _probe_http_with_template(url: str, *, access_type: str) -> ProbeResult:
    """Probe an HTTP URL; if it contains `{year}`-style placeholders, try expansions."""
    if not _has_template_placeholders(url):
        return _probe_http(url, access_type=access_type)
    variants = _expand_url_template(url)
    if variants == [url]:
        # Unknown placeholder — caller should retry data_finder; report this clearly.
        return ProbeResult(
            False,
            f"URL contains unresolved placeholder(s): {url} — data_finder must return concrete URLs.",
        )
    last_result: ProbeResult | None = None
    for concrete in variants:
        result = _probe_http(concrete, access_type=access_type)
        if result.ok:
            return ProbeResult(
                True,
                f"HTTP source is reachable via template expansion: {concrete}",
                result.status_code,
                result.content_type,
                resolved_url=concrete,
            )
        last_result = result
    if last_result is None:
        return ProbeResult(False, f"No template variants probed for {url}.")
    return ProbeResult(
        False,
        (
            f"URL template '{url}' had no reachable variants among "
            f"{len(variants)} substitutions; last reason: {last_result.reason}"
        ),
        last_result.status_code,
        last_result.content_type,
    )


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
    force_empirical_fail: bool = False,
) -> RunState:
    """Record a data-access failure.

    For empirical projects we never silently rewrite the spec as theoretical
    (see plan §A3). `force_empirical_fail=True` is used by the hard safety cap
    path: the empirical track stays empirical and the run finishes the data
    stage in a failed state so downstream stages skip analysis but the
    manuscript preserves the empirical framing with explicit caveats.
    """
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
    if force_empirical_fail or state.research_track == "empirical":
        # Empirical projects never rewrite the spec as theoretical. The manuscript
        # will still be drafted from the empirical spec, with the access failure
        # surfaced as a caveat.
        return state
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
