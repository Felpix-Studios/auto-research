"""Stage — data_resolver: verify data access and use engine-owned connectors."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from auto_research import data_cache
from auto_research.credentials import CredentialRequired
from auto_research.data_sources import ipums
from auto_research.data_sources.ipums_requests import (
    IpumsRequestIssue,
    detect_ipums_collection,
    normalize_ipums_extract_request,
    supplemental_request_from_url,
    validate_ipums_extract_request,
)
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

# Deprecated compatibility constant. Empirical data resolution no longer stops
# at a hard cap; the orchestrator keeps retrying until real data is verified or
# the user pauses/cancels the run.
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
class SourceRef:
    """One real-data source required by an empirical source group."""

    role: str
    name: str
    url_or_path: str
    source_kind: str = ""
    access_type: str = ""
    required: bool = True
    notes: str = ""
    ipums_extract_request: dict[str, Any] | None = None


@dataclass
class SourceGroup:
    """A candidate dataset group; every required source must verify."""

    name: str
    sources: list[SourceRef] = field(default_factory=list)
    reasoning: str = ""


@dataclass
class VerifiedSource:
    role: str
    name: str
    source_kind: str
    access_type: str
    source: str
    resolved_source: str
    local_path: str
    sha256: str
    size_bytes: int
    content_type: str | None = None
    status_code: int | None = None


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
    """Verify complete source groups for empirical projects.

    A group succeeds only when every required source in that group verifies.
    Retrying new searches is handled by the orchestrator's empirical loop so
    data_resolver can remain a deterministic verifier for the current selection.
    """
    attempted: set[str] = set(state.data_urls_attempted or [])
    last_probe: ProbeResult | None = None
    failure_history: list[dict[str, Any]] = []

    for group in _build_source_groups(selection):
        verified: list[VerifiedSource] = []
        group_failures: list[dict[str, Any]] = []
        permanent_failures: dict[str, dict[str, Any]] = {}
        required_sources = [src for src in group.sources if src.required]
        if not required_sources:
            continue
        emit.emit(
            "data_source_group_started",
            stage="data_resolver",
            group_name=group.name,
            required_source_count=len(required_sources),
        )

        for source in required_sources:
            if not source.url_or_path:
                group_failures.append(
                    {
                        "group": group.name,
                        "source": source.name,
                        "url_or_path": "",
                        "reason": "Required source has no URL or local path.",
                    }
                )
                continue
            if source.url_or_path in permanent_failures:
                group_failures.append(permanent_failures[source.url_or_path])
                continue
            attempted.add(source.url_or_path)
            state.data_urls_attempted = sorted(attempted)
            state.data_acquisition_attempts += 1
            emit.emit(
                "data_acquisition_attempt",
                stage="data_resolver",
                attempt=state.data_acquisition_attempts,
                candidate_name=group.name,
                source_name=source.name,
                source_url_or_path=source.url_or_path,
                source_kind=source.source_kind,
                access_type=source.access_type,
            )

            if source.ipums_extract_request is not None and (
                _should_try_ipums_first(selection) or "ipums" in source.source_kind.lower()
            ):
                try:
                    verified.append(
                        _resolve_ipums_source(
                            state,
                            runner,
                            budget,
                            emit,
                            workspace,
                            source,
                            source.ipums_extract_request,
                        )
                    )
                    continue
                except CredentialRequired:
                    raise
                except (OSError, RuntimeError, ValueError) as e:
                    failure = {
                        "group": group.name,
                        "source": source.name,
                        "url_or_request": source.name,
                        "ipums": True,
                        "reason": f"IPUMS extract failed: {e}",
                    }
                    group_failures.append(failure)
                    last_probe = ProbeResult(False, f"IPUMS extract failed: {e}")
                    emit.emit(
                        "data_access_blocked",
                        stage="data_resolver",
                        source_url_or_path=source.name,
                        source_kind=source.source_kind,
                        message=str(e),
                    )
                    continue

            probe, verified_source = _verify_source(workspace, source, emit)
            last_probe = probe
            if verified_source is not None:
                verified.append(verified_source)
                continue
            failure = {
                "group": group.name,
                "source": source.name,
                "url_or_request": source.url_or_path,
                "status_code": probe.status_code,
                "reason": probe.reason,
                "failure_class": _classify_probe_failure(probe),
            }
            if failure["failure_class"] == "permanent":
                permanent_failures[source.url_or_path] = failure
            emit.emit(
                "source_failure_classified",
                stage="data_resolver",
                source_url_or_path=source.url_or_path,
                source_kind=source.source_kind,
                failure_class=failure["failure_class"],
                status_code=probe.status_code,
                message=probe.reason,
            )
            group_failures.append(failure)

        single_sufficient = _verification_mode(selection) == "single_sufficient_source"
        group_complete = not group_failures and len(verified) >= len(required_sources)
        group_sufficient = single_sufficient and bool(verified)
        if group_complete or group_sufficient:
            resolved_sources = [item.resolved_source for item in verified]
            ipums_only = bool(verified) and all(item.source_kind.startswith("ipums") for item in verified)
            state.data_access_status = "ipums_succeeded" if ipums_only else "ok"
            state.real_data_verified = True
            state.data_available = True
            state.data_automatable = True
            state.data_source = resolved_sources[0] if resolved_sources else None
            verified_payload = [item.__dict__ for item in verified]
            _write_data_access_manifest(
                state,
                workspace,
                emit,
                status=state.data_access_status,
                real_data_verified=True,
                primary_source=group.sources[0].url_or_path,
                resolved_source=state.data_source or "",
                resolved_local_paths=[item.local_path for item in verified if item.local_path],
                selected_source_group=group.name,
                verified_sources=verified_payload,
                failed_sources=group_failures,
                source_group_status="verified" if group_complete else "partial_verified",
                partial=not group_complete,
                data_hash=_data_hash(verified_payload),
                ipums_attempted=any(item.source_kind.startswith("ipums") for item in verified),
                ipums_extract_id=state.ipums_extract_id or "",
                ipums_data_path=state.ipums_data_path or "",
                ipums_files=_files_under_rel(workspace, state.ipums_data_path or "")
                if state.ipums_data_path
                else [],
                probe=last_probe,
            )
            emit.emit(
                "data_source_group_verified",
                stage="data_resolver",
                group_name=group.name,
                verified_source_count=len(verified),
                failed_source_count=len(group_failures),
                partial=not group_complete,
                output_files=[item.local_path for item in verified if item.local_path],
            )
            return state

        failure_history.extend(group_failures)
        emit.emit(
            "data_source_group_failed",
            stage="data_resolver",
            group_name=group.name,
            failed_source_count=len(group_failures),
            message="required source group did not fully verify",
        )

    return _fail_real_data(
        state,
        workspace,
        emit,
        reason="No complete real-data source group could be verified for this empirical project.",
        selection=selection,
        probe=last_probe,
        force_empirical_fail=True,
        failure_history=failure_history,
        failed_sources=failure_history,
        source_group_status="failed",
        partial=bool(failure_history),
        ipums_attempted=any(bool(item.get("ipums")) for item in failure_history),
        ipums_request_valid=False if any(bool(item.get("ipums")) for item in failure_history) else None,
    )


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


def _build_source_groups(selection: dict[str, Any]) -> list[SourceGroup]:
    """Build ordered real-data source groups from a data-selection JSON.

    Backward compatibility: if `required_sources` is absent, derive a group from
    `candidate_datasets[]` when present; otherwise derive a one-source group
    from `source_url_or_path`. Fallback candidates are tried only after primary
    groups and may themselves provide `required_sources`.
    """
    groups: list[SourceGroup] = []
    primary_name = str(selection.get("best_dataset") or "primary").strip() or "primary"
    explicit = _source_refs_from_required_sources(
        selection.get("required_sources"),
        default_role="primary",
        default_access_type=str(selection.get("access_type") or ""),
        default_source_kind=str(selection.get("source_kind") or ""),
        default_name=primary_name,
        default_ipums_extract_request=selection.get("ipums_extract_request")
        if isinstance(selection.get("ipums_extract_request"), dict) and _should_try_ipums_first(selection)
        else None,
    )
    if explicit:
        groups.append(SourceGroup(name=primary_name, sources=explicit, reasoning=str(selection.get("reasoning") or "")))
    candidate_sources = _source_refs_from_items(
        selection.get("candidate_datasets"),
        default_role="primary",
        default_access_type=str(selection.get("access_type") or ""),
        default_source_kind=str(selection.get("source_kind") or ""),
    )
    if candidate_sources:
        groups.append(
            SourceGroup(
                name=f"{primary_name} candidate datasets",
                sources=candidate_sources,
                reasoning=str(selection.get("reasoning") or ""),
            )
        )
    elif not explicit:
        groups.append(
            SourceGroup(
                name=primary_name,
                sources=_expand_source_year_range(
                    _source_ref_from_mapping(
                        selection,
                        role="primary",
                        default_name=primary_name,
                        default_access_type=str(selection.get("access_type") or ""),
                        default_source_kind=str(selection.get("source_kind") or ""),
                    ),
                    selection,
                ),
                reasoning=str(selection.get("reasoning") or ""),
            )
        )

    for item in selection.get("fallback_candidates") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("best_dataset") or item.get("url") or "fallback").strip()
        fallback_sources = _source_refs_from_required_sources(
            item.get("required_sources"),
            default_role="fallback",
            default_access_type=str(item.get("access_type") or selection.get("access_type") or ""),
            default_source_kind=str(item.get("source_kind") or selection.get("source_kind") or ""),
            default_name=name,
            default_ipums_extract_request=item.get("ipums_extract_request")
            if isinstance(item.get("ipums_extract_request"), dict) and _looks_like_ipums_source(item)
            else None,
        )
        if not fallback_sources:
            fallback_sources = _expand_source_year_range(
                _source_ref_from_mapping(
                    item,
                    role="fallback",
                    default_name=name,
                    default_access_type=str(item.get("access_type") or selection.get("access_type") or ""),
                    default_source_kind=str(item.get("source_kind") or selection.get("source_kind") or ""),
                ),
                item,
            )
        if fallback_sources:
            groups.append(SourceGroup(name=name or "fallback", sources=fallback_sources, reasoning=str(item.get("note") or "")))
    return [group for group in groups if group.sources]


def _source_refs_from_required_sources(
    raw: object,
    *,
    default_role: str,
    default_access_type: str,
    default_source_kind: str,
    default_name: str,
    default_ipums_extract_request: dict[str, Any] | None = None,
) -> list[SourceRef]:
    if not isinstance(raw, list):
        return []
    refs: list[SourceRef] = []
    for idx, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            continue
        url = str(item.get("url_or_path") or item.get("url") or item.get("source_url_or_path") or "").strip()
        if not url:
            continue
        item_ipums_req = item.get("ipums_extract_request") if isinstance(item.get("ipums_extract_request"), dict) else None
        if item_ipums_req is None:
            item_ipums_req = supplemental_request_from_url(url)
        if item_ipums_req is None and _looks_like_ipums_source(item):
            item_ipums_req = default_ipums_extract_request
        refs.append(
            SourceRef(
                role=str(item.get("role") or default_role),
                name=str(item.get("name") or f"{default_name} source {idx}"),
                url_or_path=url,
                source_kind=str(item.get("source_kind") or default_source_kind),
                access_type=str(item.get("access_type") or default_access_type),
                required=bool(item.get("required", True)),
                notes=str(item.get("notes") or item.get("note") or ""),
                ipums_extract_request=item_ipums_req,
            )
        )
    return refs


def _source_refs_from_items(
    raw: object,
    *,
    default_role: str,
    default_access_type: str,
    default_source_kind: str,
) -> list[SourceRef]:
    if not isinstance(raw, list):
        return []
    refs: list[SourceRef] = []
    for idx, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            continue
        refs.extend(
            _expand_source_year_range(
                _source_ref_from_mapping(
                    item,
                    role=default_role,
                    default_name=f"candidate source {idx}",
                    default_access_type=str(item.get("access_type") or default_access_type),
                    default_source_kind=str(item.get("source_kind") or default_source_kind),
                ),
                item,
            )
        )
    return refs


def _source_ref_from_mapping(
    item: dict[str, Any],
    *,
    role: str,
    default_name: str,
    default_access_type: str,
    default_source_kind: str,
) -> SourceRef:
    url = str(item.get("url_or_path") or item.get("url") or item.get("source_url_or_path") or "").strip()
    ipums_req = item.get("ipums_extract_request") if isinstance(item.get("ipums_extract_request"), dict) else None
    if ipums_req is None:
        ipums_req = supplemental_request_from_url(url)
    return SourceRef(
        role=role,
        name=str(item.get("name") or item.get("best_dataset") or default_name),
        url_or_path=url,
        source_kind=str(item.get("source_kind") or default_source_kind),
        access_type=str(item.get("access_type") or default_access_type),
        required=bool(item.get("required", True)),
        notes=str(item.get("notes") or item.get("note") or item.get("reasoning") or ""),
        ipums_extract_request=ipums_req,
    )


def _expand_source_year_range(source: SourceRef, item: dict[str, Any]) -> list[SourceRef]:
    """Expand obvious one-file-per-year sources into required source refs.

    This catches legacy selections like "MORG 2019-2024" with only `morg19.dta`
    listed. If no range is visible, return the source unchanged.
    """
    if not source.url_or_path:
        return []
    haystack = " ".join(
        str(item.get(key) or "")
        for key in ("name", "best_dataset", "note", "notes", "reasoning", "analysis_goal")
    )
    match = re.search(r"\b(20\d{2}|19\d{2})\s*[-\u2013]\s*(20\d{2}|19\d{2})\b", haystack)
    if not match:
        return [source]
    start, end = int(match.group(1)), int(match.group(2))
    if end < start or end - start > 20:
        return [source]
    expanded: list[SourceRef] = []
    for year in range(start, end + 1):
        url = _replace_year_token(source.url_or_path, year)
        if url == source.url_or_path and str(year) not in source.url_or_path:
            continue
        expanded.append(
            SourceRef(
                role=source.role,
                name=f"{source.name} {year}",
                url_or_path=url,
                source_kind=source.source_kind,
                access_type=source.access_type,
                required=source.required,
                notes=source.notes,
                ipums_extract_request=source.ipums_extract_request,
            )
        )
    return expanded or [source]


def _replace_year_token(value: str, year: int) -> str:
    yy = f"{year % 100:02d}"
    yyyy = str(year)
    replaced = re.sub(r"(?<!\d)(20\d{2}|19\d{2})(?!\d)", yyyy, value, count=1)
    if replaced != value:
        return replaced
    return re.sub(r"(?<!\d)(\d{2})(?=\D*$)", yy, value, count=1)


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


def _resolve_ipums_source(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
    workspace: Path,
    source: SourceRef,
    extract_request: dict[str, Any],
) -> VerifiedSource:
    try:
        normalized_request = normalize_ipums_extract_request(extract_request)
        validation_issues = validate_ipums_extract_request(normalized_request)
        collection = normalized_request.collection
        api_family = normalized_request.api_family
    except ValueError as e:
        validation_issues = [IpumsRequestIssue("request", str(e))]
        collection = detect_ipums_collection(extract_request) or str(extract_request.get("collection") or "").strip().lower()
        api_family = ""
    if validation_issues:
        message = "; ".join(f"{issue.field}: {issue.message}" for issue in validation_issues)
        emit.emit(
            "ipums_extract_failed",
            stage="data_resolver",
            provider="ipums",
            collection=collection,
            api_family=api_family,
            message=f"invalid IPUMS extract request: {message}",
        )
        raise ValueError(f"Invalid IPUMS extract request: {message}")
    docs = provider_docs.fetch(state, runner, budget, emit, "ipums")
    emit.emit(
        "ipums_extract_started",
        stage="data_resolver",
        provider="ipums",
        collection=collection,
        api_family=api_family,
        docs_path=docs.relative_to(workspace).as_posix(),
    )
    try:
        result = ipums.resolve_extract(workspace, extract_request, emit=emit)
    except (OSError, RuntimeError, ValueError) as e:
        emit.emit(
            "ipums_extract_failed",
            stage="data_resolver",
            provider="ipums",
            collection=collection,
            api_family=api_family,
            message=str(e),
        )
        raise
    rel_dir = result.data_dir.relative_to(workspace).as_posix()
    rel_files = [p.relative_to(workspace).as_posix() for p in result.files]
    rel_manifest = result.manifest_path.relative_to(workspace).as_posix()
    state.ipums_extract_id = result.extract_id
    state.ipums_data_path = rel_dir
    state.data_source = rel_dir
    state.data_available = True
    state.data_automatable = True
    emit.emit(
        "ipums_extract_finished",
        stage="data_resolver",
        provider="ipums",
        collection=result.collection,
        extract_id=result.extract_id,
        output_files=[rel_manifest, *rel_files],
    )
    return VerifiedSource(
        role=source.role,
        name=f"IPUMS {collection} extract {result.extract_id}",
        source_kind=normalized_request.source_kind or source.source_kind or "ipums_microdata",
        access_type=source.access_type or "restricted",
        source=source.url_or_path,
        resolved_source=rel_dir,
        local_path=rel_dir,
        sha256="",
        size_bytes=sum((workspace / rel).stat().st_size for rel in rel_files if (workspace / rel).exists()),
        content_type=None,
        status_code=None,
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
    source = SourceRef(
        role="primary",
        name=str(selection.get("best_dataset") or "IPUMS"),
        url_or_path=str(selection.get("source_url_or_path") or "ipums"),
        source_kind=str(selection.get("source_kind") or "ipums_microdata"),
        access_type=str(selection.get("access_type") or "restricted"),
        ipums_extract_request=extract_request,
    )
    verified = _resolve_ipums_source(state, runner, budget, emit, workspace, source, extract_request)
    state.real_data_verified = True
    state.data_access_status = "ipums_succeeded"
    rel_dir = state.ipums_data_path or verified.local_path
    rel_files = _files_under_rel(workspace, rel_dir)
    verified_payload = [verified.__dict__]
    _write_data_access_manifest(
        state,
        workspace,
        emit,
        status="ipums_succeeded",
        real_data_verified=True,
        primary_source=source.url_or_path,
        resolved_source=rel_dir,
        resolved_local_paths=rel_files,
        selected_source_group=str(selection.get("best_dataset") or "IPUMS"),
        verified_sources=verified_payload,
        source_group_status="verified",
        partial=False,
        data_hash=_data_hash(verified_payload),
        ipums_attempted=True,
        ipums_extract_id=state.ipums_extract_id or "",
        ipums_collection=detect_ipums_collection(extract_request) or "",
        ipums_api_family=normalize_ipums_extract_request(extract_request).api_family,
        ipums_request_valid=True,
        ipums_data_path=rel_dir,
        ipums_files=[rel for rel in rel_files if not rel.endswith("ipums_manifest.json")],
        fallback_reasoning=str(selection.get("reasoning") or ""),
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


def _verify_source(
    workspace: Path,
    source: SourceRef,
    emit: EventEmitter,
) -> tuple[ProbeResult, VerifiedSource | None]:
    parsed = urllib.parse.urlparse(source.url_or_path)
    if parsed.scheme in {"http", "https"}:
        cached = data_cache.find_cached_http(workspace, source.url_or_path)
        if cached is None:
            target = _http_verified_target(workspace, source.url_or_path)
            if target.exists() and target.is_file() and target.stat().st_size > 0:
                cached = data_cache.store_cached_http(
                    workspace,
                    source.url_or_path,
                    target,
                    {"reused_existing": True, "inferred": True},
                )
        if cached is not None:
            emit.emit(
                "data_cache_hit",
                stage="data_resolver",
                source_url_or_path=source.url_or_path,
                source_kind=source.source_kind,
                cache_key=cached.get("cache_key"),
                cache_kind="http",
            )
            verified = _verified_source_from_http_cache(workspace, source, cached)
            return ProbeResult(True, "HTTP source reused from verified cache.", resolved_url=source.url_or_path), verified
        emit.emit(
            "data_cache_miss",
            stage="data_resolver",
            source_url_or_path=source.url_or_path,
            source_kind=source.source_kind,
            cache_kind="http",
        )
    emit.emit(
        "data_access_probe_started",
        stage="data_resolver",
        source_url_or_path=source.url_or_path,
        source_kind=source.source_kind,
    )
    probe = _probe_source(workspace, source.url_or_path, access_type=source.access_type)
    emit.emit(
        "data_access_probe_finished",
        stage="data_resolver",
        source_url_or_path=source.url_or_path,
        source_kind=source.source_kind,
        ok=probe.ok,
        status_code=probe.status_code,
        content_type=probe.content_type,
        message=probe.reason,
        resolved_url=probe.resolved_url,
    )
    if not probe.ok:
        emit.emit(
            "data_access_blocked",
            stage="data_resolver",
            source_url_or_path=source.url_or_path,
            source_kind=source.source_kind,
            status_code=probe.status_code,
            message=probe.reason,
        )
        return probe, None

    resolved = probe.resolved_url or source.url_or_path
    if parsed.scheme in {"http", "https"}:
        try:
            local_path = _download_http_to_verified(workspace, resolved)
        except OSError as e:
            failed = ProbeResult(False, f"HTTP source was reachable but could not be materialized: {e}", probe.status_code, probe.content_type, resolved)
            emit.emit(
                "data_access_blocked",
                stage="data_resolver",
                source_url_or_path=source.url_or_path,
                source_kind=source.source_kind,
                status_code=probe.status_code,
                message=failed.reason,
            )
            return failed, None
    else:
        local_path = Path(source.url_or_path)
        if not local_path.is_absolute():
            local_path = workspace / local_path
    rel_local = local_path.relative_to(workspace).as_posix() if _is_relative_to(local_path, workspace) else str(local_path)
    return probe, VerifiedSource(
        role=source.role,
        name=source.name,
        source_kind=source.source_kind,
        access_type=source.access_type,
        source=source.url_or_path,
        resolved_source=resolved,
        local_path=rel_local,
        sha256=_sha256(local_path),
        size_bytes=local_path.stat().st_size if local_path.exists() else 0,
        content_type=probe.content_type,
        status_code=probe.status_code,
    )


def _verified_source_from_http_cache(
    workspace: Path,
    source: SourceRef,
    entry: dict[str, Any],
) -> VerifiedSource | None:
    files = entry.get("files")
    if not isinstance(files, list) or not files:
        return None
    first = files[0] if isinstance(files[0], dict) else {}
    rel_local = str(first.get("path") or "")
    path = Path(rel_local)
    if not path.is_absolute():
        path = workspace / path
    return VerifiedSource(
        role=source.role,
        name=source.name,
        source_kind=source.source_kind,
        access_type=source.access_type,
        source=source.url_or_path,
        resolved_source=str(entry.get("url") or source.url_or_path),
        local_path=rel_local,
        sha256=str(first.get("sha256") or ""),
        size_bytes=int(first.get("size_bytes") or (path.stat().st_size if path.exists() else 0)),
        content_type=str(entry.get("content_type") or "") or None,
        status_code=int(entry["status_code"]) if isinstance(entry.get("status_code"), int) else None,
    )


def _download_http_to_verified(workspace: Path, url: str) -> Path:
    target = _http_verified_target(workspace, url)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() and target.is_file() and target.stat().st_size > 0:
        data_cache.store_cached_http(workspace, url, target, {"reused_existing": True})
        return target
    tmp = target.with_suffix(target.suffix + ".tmp")
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "AutoResearch/0.1", "Accept": "*/*"},
    )
    last_error: Exception | None = None
    for attempt, backoff in enumerate([0.0, *_http_retry_backoffs()], start=1):
        if backoff > 0:
            time.sleep(backoff)
        try:
            with urllib.request.urlopen(request, timeout=60) as response, tmp.open("wb") as out:
                shutil.copyfileobj(response, out)
            last_error = None
            break
        except Exception as e:
            last_error = e
            try:
                tmp.unlink()
            except FileNotFoundError:
                pass
            if not _exception_is_transient(e) or attempt > len(_http_retry_backoffs()):
                break
    if last_error is not None:
        raise OSError(str(last_error)) from last_error
    if tmp.stat().st_size <= 0:
        tmp.unlink(missing_ok=True)
        raise OSError("downloaded file was empty")
    tmp.replace(target)
    data_cache.store_cached_http(workspace, url, target)
    return target


def _http_verified_target(workspace: Path, url: str) -> Path:
    parsed = urllib.parse.urlparse(url)
    filename = Path(parsed.path).name or "downloaded-data"
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:12]
    return workspace / "data" / "raw" / "verified" / f"{digest}_{_safe_filename(filename)}"


def _safe_filename(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("._")
    return cleaned or "downloaded-data"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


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
    result = _probe_http_once(url, access_type=access_type)
    if result.ok or _classify_probe_failure(result) != "transient":
        return result
    for backoff in _http_retry_backoffs():
        if backoff > 0:
            time.sleep(backoff)
        result = _probe_http_once(url, access_type=access_type)
        if result.ok or _classify_probe_failure(result) != "transient":
            return result
    return result


def _probe_http_once(url: str, *, access_type: str) -> ProbeResult:
    request = urllib.request.Request(
        url,
        method="HEAD",
        headers={"User-Agent": "AutoResearch/0.1", "Accept": "*/*"},
    )
    head_error: str | None = None
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return _http_probe_response(url, response.status, response.headers.get("Content-Type"), access_type)
    except urllib.error.HTTPError as e:
        if e.code not in {403, 405, 429}:
            return ProbeResult(False, f"HTTP probe failed with status {e.code}.", e.code)
        head_error = f"HEAD returned status {e.code}"
    except Exception as e:
        head_error = str(e)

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
        prefix = f" after HEAD fallback ({head_error})" if head_error else ""
        return ProbeResult(False, f"HTTP probe failed{prefix}: {e}")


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


def _classify_probe_failure(probe: ProbeResult) -> str:
    if probe.ok:
        return "none"
    if probe.status_code in {400, 401, 403, 404, 410}:
        return "permanent"
    lower = probe.reason.lower()
    if any(
        marker in lower
        for marker in (
            "timed out",
            "timeout",
            "remote end closed",
            "connection reset",
            "temporarily unavailable",
            "server disconnected",
        )
    ):
        return "transient"
    if probe.status_code in {408, 425, 429, 500, 502, 503, 504} or probe.status_code is None:
        return "transient"
    return "unknown"


def _exception_is_transient(exc: Exception) -> bool:
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in {408, 425, 429, 500, 502, 503, 504}
    lower = str(exc).lower()
    return any(
        marker in lower
        for marker in (
            "timed out",
            "timeout",
            "remote end closed",
            "connection reset",
            "temporarily unavailable",
            "server disconnected",
        )
    )


def _http_retry_backoffs() -> list[float]:
    raw = os.environ.get("AUTO_RESEARCH_HTTP_RETRY_BACKOFF_S", "5,15,45")
    values: list[float] = []
    for item in raw.split(","):
        try:
            value = float(item.strip())
        except ValueError:
            continue
        if value >= 0:
            values.append(value)
    return values or [5.0, 15.0, 45.0]


def _verification_mode(selection: dict[str, Any]) -> str:
    return str(selection.get("verification_mode") or selection.get("source_verification_mode") or "").strip().lower()


def _data_hash(verified_sources: list[dict[str, Any]]) -> str:
    payload = json.dumps(verified_sources, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _files_under_rel(workspace: Path, rel_dir: str) -> list[str]:
    root = Path(rel_dir)
    if not root.is_absolute():
        root = workspace / root
    if root.is_file():
        return [root.relative_to(workspace).as_posix()] if _is_relative_to(root, workspace) else [str(root)]
    if not root.exists():
        return []
    out: list[str] = []
    for path in sorted(root.rglob("*")):
        if path.is_file():
            out.append(path.relative_to(workspace).as_posix() if _is_relative_to(path, workspace) else str(path))
    return out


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
    for key in ("required_sources", "candidate_datasets", "fallback_candidates"):
        for item in selection.get(key) or []:
            if not isinstance(item, dict):
                continue
            request = item.get("ipums_extract_request")
            if isinstance(request, dict) and request:
                return request
            supplemental = supplemental_request_from_url(
                str(item.get("url_or_path") or item.get("url") or item.get("source_url_or_path") or "")
            )
            if supplemental is not None:
                return supplemental
            nested = _find_ipums_extract_request(item)
            if nested is not None:
                return nested
    return None


def _should_try_ipums_first(selection: dict[str, Any]) -> bool:
    haystack = " ".join(
        str(selection.get(key) or "")
        for key in ("source_kind", "best_dataset", "source_url_or_path", "reasoning")
    ).lower()
    return "ipums" in haystack or detect_ipums_collection(selection) is not None


def _looks_like_ipums_source(item: dict[str, Any]) -> bool:
    return detect_ipums_collection(item) is not None or "ipums" in str(item.get("source_kind") or "").lower()


def _can_redo_data_search(state: RunState, budget: BudgetConfig) -> bool:
    allowed = int(getattr(budget, "data_search_redos", 1) or 0)
    return int(state.data_search_redos_run or 0) < allowed


def _redo_context(selection: dict[str, Any], probe: ProbeResult) -> str:
    return (
        "The engine verified the selected empirical data source before analysis and it was "
        f"not accessible: {probe.reason}\n\n"
        "Redo data search in targeted mode. Do not do broad discovery. First find a real, "
        "scriptable replacement source. For census, survey, labor, demographic, health, "
        "time-use, aggregate census, or GIS boundary questions, consider the matching "
        "IPUMS collection and include an `ipums_extract_request` with exact collection, "
        "request fields, sample IDs/variables for microdata, or dataset/table/geography "
        "fields for NHGIS/IHGIS. Do not recommend synthetic or simulated data.\n\n"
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
    failure_history: list[dict[str, Any]] | None = None,
    failed_sources: list[dict[str, Any]] | None = None,
    source_group_status: str = "failed",
    partial: bool = False,
    ipums_attempted: bool = False,
    ipums_request_valid: bool | None = None,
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
        failure_history=failure_history or [],
        failed_sources=failed_sources or failure_history or [],
        source_group_status=source_group_status,
        partial=partial,
        extra_artifacts=[report.relative_to(workspace).as_posix()],
        ipums_attempted=ipums_attempted,
        ipums_request_valid=ipums_request_valid,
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
    ipums_collection: str = "",
    ipums_api_family: str = "",
    ipums_request_valid: bool | None = None,
    ipums_data_path: str = "",
    ipums_files: list[str] | None = None,
    fallback_reasoning: str = "",
    probe: ProbeResult | None = None,
    selected_source_group: str = "",
    verified_sources: list[dict[str, Any]] | None = None,
    failure_history: list[dict[str, Any]] | None = None,
    failed_sources: list[dict[str, Any]] | None = None,
    source_group_status: str = "",
    partial: bool = False,
    data_hash: str = "",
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
            "selected_source_group": selected_source_group,
            "verified_sources": verified_sources or [],
            "failed_sources": failed_sources or [],
            "source_group_status": source_group_status or ("verified" if real_data_verified else "failed"),
            "partial": partial,
            "data_hash": data_hash or _data_hash(verified_sources or []),
            "failure_history": failure_history or [],
            "redo_attempted": bool(state.data_search_redos_run) if redo_attempted is None else redo_attempted,
            "ipums_attempted": ipums_attempted,
            "ipums_extract_id": ipums_extract_id,
            "ipums_collection": ipums_collection,
            "ipums_api_family": ipums_api_family,
            "ipums_request_valid": ipums_request_valid,
            "ipums_data_path": ipums_data_path,
            "ipums_files": ipums_files or [],
            "fallback_reasoning": fallback_reasoning,
            "probe": probe.__dict__ if probe else None,
        },
    )
    path = write_validated_sidecar(workspace, sidecar, emit=emit)
    state.data_access_manifest_path = str(path.relative_to(workspace))
    state.sidecar_paths["data_access_manifest"] = state.data_access_manifest_path
    state.validation_status = sidecar.validation.get("status")
