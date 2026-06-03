"""Stage 7 — analysis_loop: run /data-analysis and review generated analysis code."""

from __future__ import annotations

import hashlib
import json
import os
import re
import selectors
import shlex
import shutil
import signal
import subprocess
import time
import urllib.parse
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from auto_research.analysis_language import (
    AnalysisLanguage,
    engine_contract_path,
    host_timeout_s,
    language_label,
    normalize_analysis_language,
    resolve_host_command,
    review_report_glob,
    review_stage_key,
    run_all_paths,
    script_dir,
    script_glob,
)
from auto_research.context_builder import PromptBuilder, build_context_packet
from auto_research.events import EventDetail
from auto_research.prompt_policy import ARTIFACT_FIRST_SUFFIX, stage_output_contract
from auto_research.schemas import R_REVIEW_SUMMARY_SCHEMA
from auto_research.sidecars import ArtifactRef, SidecarEnvelope
from auto_research.stage_policy import runner_kwargs
from auto_research.validators import emit_report_budget_warnings, write_validated_sidecar

_INTERNAL_OUTPUT_FILES = {
    "output/diagnostics/analysis_exec.log",
    "output/diagnostics/run_status.txt",
}

_ANALYSIS_PROMOTION_DIRS = [
    Path("scripts") / "ingest",
    Path("scripts") / "R",
    Path("scripts") / "python",
    Path("data") / "processed",
    Path("output") / "tables",
    Path("output") / "figures",
    Path("output") / "diagnostics",
    Path("output") / "analysis",
]

if TYPE_CHECKING:
    from auto_research.budget import BudgetConfig
    from auto_research.claude_runner import ClaudeRunner
    from auto_research.events import EventEmitter
    from auto_research.state import RunState


def run(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
    *,
    extra_context: str | None = None,
    backtrack: bool = False,
) -> RunState:
    if state.used_theoretical_fallback:
        emit.emit("info", stage="analysis_loop", message="skipping /data-analysis: theoretical fallback path")
        workspace = Path(state.workspace_path)
        _write_analysis_manifest(
            state,
            workspace,
            emit,
            status="skipped",
            caveats=["Theoretical fallback path; no original empirical analysis was run."],
            failure_class="theoretical_fallback",
        )
        return state
    if state.research_track == "empirical" and state.data_automatable is False:
        emit.emit(
            "info",
            stage="analysis_loop",
            message="skipping /data-analysis: empirical data collection is not automatable for this run",
        )
        workspace = Path(state.workspace_path)
        _write_analysis_manifest(
            state,
            workspace,
            emit,
            status="blocked",
            caveats=["Empirical data collection was not automatable or not explicitly enabled for this run."],
            failure_class="data_unverified",
        )
        return state
    if state.research_track == "empirical" and not state.real_data_verified:
        emit.emit(
            "info",
            stage="analysis_loop",
            message="skipping /data-analysis: empirical real data access was not verified",
        )
        workspace = Path(state.workspace_path)
        _write_analysis_manifest(
            state,
            workspace,
            emit,
            status="blocked",
            caveats=["Empirical real data access was not verified by data_resolver."],
            failure_class="data_unverified",
        )
        return state

    workspace = Path(state.workspace_path)
    selected_language = normalize_analysis_language(state.analysis_language)
    state.analysis_language = selected_language.value
    max_rounds = 1 + _max_analysis_fix_rounds(budget)
    last_error: str | None = None
    last_failure_class = "unknown"
    last_trace_path: str | None = None
    rejected_artifacts: list[dict] = []

    for round_idx in range(1, max_rounds + 1):
        staging = _prepare_analysis_staging(workspace)
        try:
            _write_engine_contract(staging, selected_language)
            before_scripts = _snapshot(staging, script_glob(selected_language))
            before_outputs = _snapshot_outputs(staging)
            result = runner.run(
                _analysis_prompt(state, staging, budget, round_idx, extra_context),
                staging,
                emit=emit,
                stage=f"analysis_r{round_idx}" if not backtrack else f"analysis_backtrack_r{round_idx}",
                profile="plugin_analysis",
                **runner_kwargs(f"analysis_backtrack_r{round_idx}" if backtrack else f"analysis_r{round_idx}"),
            )
            last_trace_path = getattr(result, "trace_path", None)
            if result.exit_code != 0:
                last_error = f"data-analysis exited {result.exit_code}"
                last_failure_class = result.transient_class or "provider_exit"
                _emit_analysis_failure_classified(
                    emit,
                    last_failure_class,
                    last_error,
                    last_trace_path,
                )
                _promote_analysis_failure_diagnostics(
                    staging,
                    workspace,
                    round_idx,
                    last_error,
                    emit,
                    selected_language,
                )
                emit.emit("info", stage="analysis_loop", message=last_error)
                if round_idx == max_rounds:
                    break
                continue

            _analysis_preflight(staging, emit, selected_language)
            require_regenerated = round_idx > 1 or backtrack
            if _needs_host_execution(
                staging,
                before_outputs,
                require_regenerated=require_regenerated,
            ):
                _run_generated_analysis(staging, emit, selected_language)
            _verify_analysis_outputs(
                staging,
                before_scripts,
                before_outputs,
                require_regenerated=require_regenerated,
                language=selected_language,
            )
            synthetic_hits = _synthetic_data_violations(staging)
            if synthetic_hits:
                last_error = "synthetic empirical data was generated despite real-data requirement"
                last_failure_class = "synthetic_data"
                rejected_artifacts = synthetic_hits
                emit.emit(
                    "synthetic_data_blocked",
                    stage="analysis_loop",
                    message=last_error,
                    violations=synthetic_hits,
                    output_files=_violation_paths(synthetic_hits),
                )
                _emit_analysis_failure_classified(emit, last_failure_class, last_error, last_trace_path)
                _promote_analysis_failure_diagnostics(
                    staging,
                    workspace,
                    round_idx,
                    last_error,
                    emit,
                    selected_language,
                )
                if round_idx == max_rounds:
                    break
                continue
            _validate_data_provenance(staging)
            _promote_analysis_artifacts(staging, workspace)
        except RuntimeError as e:
            last_error = str(e)
            last_failure_class = _classify_analysis_failure(last_error)
            _emit_analysis_failure_classified(emit, last_failure_class, last_error, last_trace_path)
            _promote_analysis_failure_diagnostics(
                staging,
                workspace,
                round_idx,
                last_error,
                emit,
                selected_language,
            )
            emit.emit("info", stage="analysis_loop", message=last_error)
            if round_idx == max_rounds:
                break
            continue
        finally:
            _promote_analysis_trace(staging, workspace, emit)
            _discard_staging(staging)

        state.analysis_rounds_run = round_idx
        try:
            review_report = _run_analysis_review(
                state,
                runner,
                budget,
                emit,
                workspace,
                round_idx,
                extra_context,
            )
            summary = _summarize_analysis_review(
                runner,
                emit,
                workspace,
                review_report,
                budget,
                selected_language,
            )
            _write_analysis_review_manifest(
                state,
                workspace,
                emit,
                review_report,
                summary,
                round_idx,
                selected_language,
            )
        except RuntimeError as e:
            last_error = str(e)
            emit.emit("info", stage="analysis_loop", message=last_error)
            if round_idx == max_rounds:
                break
            extra_context = (
                f"The generated {language_label(selected_language)} pipeline produced output, "
                "but the analysis review could not complete: "
                f"{last_error}. Keep the pipeline runnable, regenerate outputs, and write diagnostics."
            )
            continue
        rel_review = str(review_report.relative_to(workspace))
        state.analysis_review_report_paths.append(rel_review)
        state.analysis_review_critical_count = int(summary.get("critical_count", 0) or 0)
        state.analysis_review_high_count = int(summary.get("high_count", 0) or 0)
        if selected_language == AnalysisLanguage.R:
            state.r_review_report_paths.append(rel_review)
            state.r_review_critical_count = state.analysis_review_critical_count
            state.r_review_high_count = state.analysis_review_high_count

        if state.analysis_review_critical_count == 0 and state.analysis_review_high_count == 0:
            emit.emit("info", stage="analysis_loop", message=f"analysis accepted after round {round_idx}")
            _write_analysis_manifest(state, workspace, emit, status="ok", caveats=[], failure_class="none")
            return state

        last_error = (
            f"{language_label(selected_language)} analysis review found "
            f"{state.analysis_review_critical_count} Critical and "
            f"{state.analysis_review_high_count} High issues"
        )
        emit.emit("info", stage="analysis_loop", message=last_error)
        if round_idx == max_rounds:
            review_failure_class = _classify_r_review_blocker(summary, _read(review_report, 60_000))
            issue_categories = _issue_categories(summary)
            emit.emit(
                "analysis_review_unresolved",
                stage="analysis_loop",
                critical_count=state.analysis_review_critical_count,
                high_count=state.analysis_review_high_count,
                analysis_language=selected_language.value,
                analysis_language_label=language_label(selected_language),
                review_report_path=str(review_report.relative_to(workspace)),
                rounds_run=round_idx,
                failure_class=review_failure_class,
                issue_categories=issue_categories,
                draft_disposition=_draft_disposition_for_failure(
                    "degraded",
                    review_failure_class,
                    state,
                    output_count=len(_output_files(workspace)),
                ),
                message="analysis review still has severe findings after repair budget; proceeding with caveats",
            )
            _write_analysis_manifest(
                state,
                workspace,
                emit,
                status="degraded",
                caveats=[
                    f"{language_label(selected_language)} analysis review still has severe findings after repair budget."
                ],
                failure_class=review_failure_class,
                review_summary=summary,
                review_report_path=str(review_report.relative_to(workspace)),
            )
            return state
        extra_context = _read(review_report, 30_000)

    emit.emit(
        "analysis_unresolved",
        stage="analysis_loop",
        rounds_run=state.analysis_rounds_run,
        max_rounds=max_rounds,
        failure_class=last_failure_class,
        last_error=last_error or "unknown error",
        analysis_language=selected_language.value,
        analysis_language_label=language_label(selected_language),
        reuse_data=True,
        next_stage="analysis_loop",
        data_selection_hash=_file_hash(workspace / state.data_selection_path) if state.data_selection_path else "",
        data_access_hash=_file_hash(workspace / "quality_reports" / "sidecars" / "data_access_manifest.json"),
        trace_path=last_trace_path,
        message="analysis did not complete cleanly after repair budget; proceeding with caveats",
    )
    _write_analysis_manifest(
        state,
        workspace,
        emit,
        status="blocked" if state.research_track == "empirical" else "degraded",
        caveats=[last_error or "analysis did not complete cleanly after repair budget"],
        rejected_artifacts=rejected_artifacts,
        failure_class=last_failure_class,
    )
    return state


def _analysis_prompt(
    state: RunState,
    workspace: Path,
    budget: BudgetConfig,
    round_idx: int,
    extra_context: str | None,
) -> str:
    source = state.data_source or "the dataset recommended by `/data-finder`"
    selection_digest = _selection_digest(workspace / state.data_selection_path) if state.data_selection_path else ""
    analysis_goal = _extract_analysis_goal(selection_digest) or state.gap_topic or "the project analysis goal"
    stage = "analysis_backtrack" if extra_context else "analysis_loop"
    selected_language = normalize_analysis_language(state.analysis_language)
    contract = _analysis_language_contract(selected_language)
    builder = PromptBuilder(stage=stage, workspace=workspace)
    builder.add_instruction(
        "analysis_contract",
        f"""/data-analysis {source}

{contract}

The analysis goal is: {analysis_goal}

Claim-strength and identification gate:
- Estimate the strongest defensible empirical claim supported by the verified data, not necessarily the strongest claim implied by the initial question.
- For any causal interpretation, run the design-specific credibility diagnostics and decide whether the claim can remain causal, must be narrowed, or must be demoted to exploratory/descriptive.
- If pre-trends, placebo tests, weak-IV diagnostics, balance checks, or other design diagnostics fail, first try a better supported estimand/specification using the same verified data. If no credible causal design is supported, keep the real-data results but label them exploratory and write the limitation plainly.
- Write `output/diagnostics/causal_credibility.json` with keys `claim_strength`, `diagnostic_failures`, `recommended_framing`, `needs_new_data`, and `needs_new_analysis`.
- Do not fabricate a clean causal result. A candid exploratory result with caveats is preferable to an over-claimed causal estimate.

Round: {round_idx}
Budget guidance: {budget.rigor_hint}
{ARTIFACT_FIRST_SUFFIX}
{stage_output_contract('analysis_backtrack' if extra_context else 'analysis_loop')}
""",
        required=True,
    )
    if selection_digest:
        builder.add_context_section(
            "Data Selection Digest",
            selection_digest,
            source_path=state.data_selection_path,
            reason="single authoritative data-selection representation",
            priority=15,
            required=True,
        )
    packet = build_context_packet(workspace, stage)
    if packet.sections:
        builder.add_context_packet(packet)
    if state.data_finder_report_path:
        builder.add_artifact_ref(state.data_finder_report_path, kind="data_finder_report", reason="full report available for ingest nuance if digest is insufficient")
    if extra_context:
        repair_text = (
            "This is a repair round. Prioritize fixing every Critical and High issue below. "
            f"Edit the {language_label(selected_language)} scripts, rerun the run-all script, and regenerate outputs. "
            "If the issue is an identification or causal-credibility blocker, repair by "
            "narrowing the estimand, adding the missing diagnostic, changing to a better "
            "supported design with the verified data, or demoting the claim to exploratory "
            "with machine-readable caveats. Do not keep forcing the original causal claim "
            "if the verified data cannot support it. "
            "If an issue cannot be fixed because the needed data or system dependency is unavailable, "
            "make the limitation explicit in `output/diagnostics/run_status.txt`, but do not "
            "fabricate, simulate, synthesize, mock, or create placeholder empirical data. "
            "If real data cannot be used, leave the analysis unsupported rather than producing "
            "synthetic estimates.\n\n"
            + _repair_delta(extra_context)
        )
        builder.add_context_section(
            "Repair Delta",
            repair_text,
            reason="structured issue delta for analysis backtrack",
            priority=25,
            required=True,
        )
    builder.add_user_context()
    return builder.render()


def _analysis_language_contract(language: AnalysisLanguage) -> str:
    if language == AnalysisLanguage.PYTHON:
        return """Use Python. Do not ask language-selection questions.
Use the `/data-finder` recommended dataset and Python ingest recipe.
Use the verified real-data source from `data_access_manifest` when present.
Run non-tabular, API, compressed, or remote ingestion when needed.
Save slow extraction/API scripts under `scripts/ingest/`.
Save cleaned derivative intermediates under `data/processed/`.
Write scripts under `scripts/python/`.
The engine provides `scripts/python/00_engine_contract.py`; import from it and use
`ENGINE_PROVENANCE_PATH`, `record_real_input()`, and `write_engine_provenance()`.
Write an idempotent run-all script at `scripts/python/99_run_all.py` or `scripts/python/run_all.py`.
Produce outputs under all relevant directories:
- `output/tables/`
- `output/figures/`
- `output/diagnostics/`
- `output/analysis/`
Do not stop after writing scripts. The run-all script must execute from the workspace root
and create at least one real artifact under the expected `output/` directories.
Cleaned files under `data/processed/` are useful intermediates, but they do not
count as final analysis output artifacts.
Write data provenance only to `output/analysis/data_provenance.json`. Do not write
`data_provenance.json` at the workspace root.
Write `output/diagnostics/causal_credibility.json` when the analysis makes any causal claim.
The provenance JSON must include at least one verified original raw/source input
from `data_access_manifest`; it may also include derivative `data/processed/`
files used by the analysis."""
    return """Use R. Do not ask language-selection questions.
Use the `/data-finder` recommended dataset and R ingest recipe.
Use the verified real-data source from `data_access_manifest` when present.
Run non-tabular, API, compressed, or remote ingestion when needed.
Save slow extraction/API scripts under `scripts/ingest/`.
Save cleaned derivative intermediates under `data/processed/`.
Write scripts under `scripts/R/`.
The engine provides `scripts/R/00_engine_contract.R`; source it and use
`ENGINE_PROVENANCE_PATH`, `record_real_input()`, and `write_engine_provenance()`.
Write an idempotent run-all script at `scripts/R/99_run_all.R` or `scripts/R/run_all.R`.
Produce outputs under all relevant directories:
- `output/tables/`
- `output/figures/`
- `output/diagnostics/`
- `output/analysis/`
Do not stop after writing scripts. The run-all script must execute from the workspace root
and create at least one real artifact under the expected `output/` directories.
Cleaned files under `data/processed/` are useful intermediates, but they do not
count as final analysis output artifacts.
Write data provenance only to `output/analysis/data_provenance.json`. Do not write
`data_provenance.json` at the workspace root.
The provenance JSON must include at least one verified original raw/source input
from `data_access_manifest`; it may also include derivative `data/processed/`
files used by the analysis."""


def _needs_host_execution(
    workspace: Path,
    before_outputs: dict[Path, int],
    *,
    require_regenerated: bool,
) -> bool:
    outputs = _output_files(workspace)
    if not outputs:
        return True
    if require_regenerated and not _changed_after(outputs, before_outputs):
        return True
    return False


def _selection_digest(path: Path, limit: int = 16_000) -> str:
    if not path.exists():
        return ""
    try:
        data = json.loads(path.read_text(errors="replace"))
    except json.JSONDecodeError:
        return path.read_text(errors="replace")[:limit]
    if not isinstance(data, dict):
        return path.read_text(errors="replace")[:limit]
    keep = {
        "data_available",
        "automatable",
        "best_dataset",
        "access_type",
        "source_url_or_path",
        "analysis_goal",
        "analysis_language",
        "ingest_recipe",
        "reasoning",
        "required_sources",
        "fallback_candidates",
        "source_kind",
        "ipums_extract_request",
    }
    compact = {key: data[key] for key in keep if key in data and data[key] not in (None, "", [], {})}
    return json.dumps(compact, indent=2, sort_keys=True)[:limit]


def _repair_delta(text: str, limit: int = 18_000) -> str:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = None
    if isinstance(data, dict):
        keep = {
            "issues",
            "failure_class",
            "allows_draft",
            "recommended_disposition",
            "requires_new_data",
            "requires_new_analysis",
            "reasoning",
            "message",
        }
        return json.dumps({k: data[k] for k in keep if k in data}, indent=2, sort_keys=True)[:limit]
    lines: list[str] = []
    needles = ("critical", "high", "issue", "failure", "blocker", "rerun", "draft", "identification", "provenance")
    for line in text.splitlines():
        lower = line.lower()
        if any(needle in lower for needle in needles) or line.strip().startswith(("-", "*", "#")):
            lines.append(line)
        if sum(len(x) + 1 for x in lines) >= limit:
            break
    return ("\n".join(lines).strip() or text[:limit])[:limit]


def _run_generated_analysis(
    workspace: Path,
    emit: EventEmitter,
    language: str | AnalysisLanguage | None = None,
) -> None:
    selected_language = normalize_analysis_language(language)
    lock_path = workspace / "control" / "analysis_execution.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    _acquire_analysis_lock(lock_path, emit)
    run_script = _select_run_script(workspace, selected_language)
    host_cmd = resolve_host_command(selected_language)
    timeout_s = host_timeout_s(selected_language)
    log_path = workspace / "output" / "diagnostics" / "analysis_exec.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    rel_script = run_script.relative_to(workspace).as_posix()
    rel_log = log_path.relative_to(workspace).as_posix()
    cmd = [*host_cmd, rel_script]

    emit.emit(
        "analysis_exec_start",
        stage="analysis_loop",
        analysis_language=selected_language.value,
        analysis_language_label=language_label(selected_language),
        command=" ".join(shlex.quote(part) for part in cmd),
        script_path=rel_script,
        log_path=rel_log,
        timeout_s=timeout_s,
    )
    started_at = time.time()
    try:
        with log_path.open("w", buffering=1) as log:
            log.write("$ " + " ".join(shlex.quote(part) for part in cmd) + "\n")
            try:
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(workspace),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    bufsize=1,
                    start_new_session=True,
                )
            except OSError as e:
                raise RuntimeError(f"could not start {language_label(selected_language)} analysis command: {e}") from e
            try:
                pgid = os.getpgid(proc.pid)
            except Exception:
                pgid = None
            lock_path.write_text(json.dumps({"pid": proc.pid, "pgid": pgid, "started_at": started_at}) + "\n")

            selector = selectors.DefaultSelector()
            try:
                if proc.stdout is not None:
                    selector.register(proc.stdout, selectors.EVENT_READ, data="stdout")
                if proc.stderr is not None:
                    selector.register(proc.stderr, selectors.EVENT_READ, data="stderr")
                while selector.get_map():
                    if time.time() - started_at > timeout_s:
                        _terminate_analysis_process(proc)
                        proc.wait(timeout=5)
                        emit.emit(
                            "analysis_exec_done",
                            stage="analysis_loop",
                            analysis_language=selected_language.value,
                            analysis_language_label=language_label(selected_language),
                            exit_code=None,
                            duration_s=round(time.time() - started_at, 2),
                            script_path=rel_script,
                            log_path=rel_log,
                            timed_out=True,
                            child_pid=proc.pid,
                            child_pgid=pgid,
                            termination_signal=signal.SIGKILL,
                            process_group_killed=True,
                        )
                        raise RuntimeError(
                            f"analysis execution timed out after {timeout_s}s; see {rel_log}"
                        )
                    events = selector.select(timeout=0.2)
                    if not events:
                        if proc.poll() is not None:
                            _drain_closed_streams(selector, log, emit, rel_log)
                        continue
                    for key, _ in events:
                        stream_name = str(key.data)
                        line = key.fileobj.readline()
                        if line:
                            _record_analysis_exec_line(log, emit, stream_name, line, rel_log)
                        else:
                            selector.unregister(key.fileobj)
                exit_code = proc.wait()
            finally:
                selector.close()
    finally:
        try:
            lock_path.unlink()
        except FileNotFoundError:
            pass

    duration_s = round(time.time() - started_at, 2)
    emit.emit(
        "analysis_exec_done",
        stage="analysis_loop",
        analysis_language=selected_language.value,
        analysis_language_label=language_label(selected_language),
        exit_code=exit_code,
        duration_s=duration_s,
        script_path=rel_script,
        log_path=rel_log,
        child_pid=proc.pid,
        child_pgid=pgid,
    )
    if exit_code != 0:
        raise RuntimeError(f"analysis execution exited {exit_code}; see {rel_log}")


def _prepare_analysis_staging(workspace: Path) -> Path:
    root = workspace / ".auto_research_cache" / "analysis_staging"
    root.mkdir(parents=True, exist_ok=True)
    staging = root / uuid4().hex
    shutil.copytree(
        workspace,
        staging,
        ignore=lambda _dir, names: {
            name
            for name in names
            if name in {".git", ".auto_research_cache", ".Rproj.user", "__pycache__", "control", "traces"}
        },
    )
    return staging


def _write_engine_contract(
    workspace: Path,
    language: str | AnalysisLanguage | None = None,
) -> None:
    selected_language = normalize_analysis_language(language)
    path = workspace / engine_contract_path(selected_language)
    path.parent.mkdir(parents=True, exist_ok=True)
    if selected_language == AnalysisLanguage.PYTHON:
        path.write_text(
            "\n".join(
                [
                    '"""AutoResearch engine-owned analysis contract."""',
                    "",
                    "from __future__ import annotations",
                    "",
                    "import json",
                    "from datetime import datetime, timezone",
                    "from pathlib import Path",
                    "",
                    "ENGINE_PROVENANCE_PATH = Path('output') / 'analysis' / 'data_provenance.json'",
                    "",
                    "",
                    "def assert_verified_input_path(path):",
                    "    candidate = Path(path)",
                    "    if not candidate.exists():",
                    "        raise FileNotFoundError(f'verified input does not exist: {path}')",
                    "    return candidate.resolve()",
                    "",
                    "",
                    "def record_real_input(role, source, local_path, sha256='', size_bytes=None, notes=''):",
                    "    return {",
                    "        'role': role,",
                    "        'source': source,",
                    "        'local_path': local_path,",
                    "        'sha256': sha256,",
                    "        'size_bytes': size_bytes,",
                    "        'notes': notes,",
                    "    }",
                    "",
                    "",
                    "def write_engine_provenance(inputs, scripts=None, outputs=None):",
                    "    ENGINE_PROVENANCE_PATH.parent.mkdir(parents=True, exist_ok=True)",
                    "    payload = {",
                    "        'inputs': list(inputs),",
                    "        'scripts': list(scripts or []),",
                    "        'outputs': list(outputs or []),",
                    "        'generated_at': datetime.now(timezone.utc).isoformat(),",
                    "    }",
                    "    ENGINE_PROVENANCE_PATH.write_text(json.dumps(payload, indent=2, sort_keys=True) + '\\n')",
                    "    return ENGINE_PROVENANCE_PATH",
                    "",
                ]
            )
        )
        return
    path.write_text(
        "\n".join(
            [
                "# AutoResearch engine-owned analysis contract.",
                "ENGINE_PROVENANCE_PATH <- file.path('output', 'analysis', 'data_provenance.json')",
                "",
                "assert_verified_input_path <- function(path) {",
                "  if (!file.exists(path)) stop(sprintf('verified input does not exist: %s', path))",
                "  normalizePath(path, mustWork = TRUE)",
                "}",
                "",
                "record_real_input <- function(role, source, local_path, sha256 = '', size_bytes = NA, notes = '') {",
                "  list(role = role, source = source, local_path = local_path, sha256 = sha256,",
                "       size_bytes = size_bytes, notes = notes)",
                "}",
                "",
                "write_engine_provenance <- function(inputs, scripts = character(), outputs = character()) {",
                "  dir.create(dirname(ENGINE_PROVENANCE_PATH), recursive = TRUE, showWarnings = FALSE)",
                "  payload <- list(inputs = inputs, scripts = scripts, outputs = outputs,",
                "                  generated_at = format(Sys.time(), '%Y-%m-%dT%H:%M:%S%z'))",
                "  jsonlite::write_json(payload, ENGINE_PROVENANCE_PATH, auto_unbox = TRUE, pretty = TRUE)",
                "  invisible(ENGINE_PROVENANCE_PATH)",
                "}",
                "",
            ]
        )
        + "\n"
    )


def _analysis_preflight(
    workspace: Path,
    emit: EventEmitter,
    language: str | AnalysisLanguage | None = None,
) -> None:
    selected_language = normalize_analysis_language(language)
    root_provenance = workspace / "data_provenance.json"
    if root_provenance.exists():
        raise RuntimeError(
            "analysis wrote data_provenance.json at workspace root; expected output/analysis/data_provenance.json"
        )
    scripts = _analysis_scripts(workspace, selected_language)
    if not scripts and not _output_files(workspace):
        rel_dir = script_dir(selected_language).as_posix()
        raise RuntimeError(f"data-analysis produced no {language_label(selected_language)} scripts under {rel_dir}/")
    if scripts and not any((workspace / rel).exists() for rel in run_all_paths(selected_language)):
        expected = " or ".join(rel.as_posix() for rel in run_all_paths(selected_language))
        raise RuntimeError(
            f"data-analysis produced {language_label(selected_language)} scripts but no run-all orchestrator "
            f"(expected {expected})"
        )
    offenders = [p.relative_to(workspace).as_posix() for p in scripts if _script_parses_year_from_hashed_filename(p)]
    if offenders:
        emit.emit(
            "analysis_failure_classified",
            stage="analysis_loop",
            failure_class="hashed_filename_year_parse",
            severity="warning",
            message=(
                "analysis script appears to parse years from hashed cache filenames; "
                "use data_access_manifest source metadata or file contents instead"
            ),
            output_files=offenders,
        )


def _script_parses_year_from_hashed_filename(path: Path) -> bool:
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return False
    lower = text.lower()
    return "basename(" in lower and ("regexpr(\"[0-9]{4}" in lower or "str_extract" in lower)


def _discard_staging(staging: Path) -> None:
    try:
        shutil.rmtree(staging)
    except FileNotFoundError:
        pass


def _promote_analysis_artifacts(staging: Path, workspace: Path) -> None:
    for rel in _ANALYSIS_PROMOTION_DIRS:
        src = staging / rel
        dst = workspace / rel
        if not src.exists():
            continue
        if dst.exists():
            if dst.is_dir():
                shutil.rmtree(dst)
            else:
                dst.unlink()
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)


def _promote_analysis_failure_diagnostics(
    staging: Path,
    workspace: Path,
    round_idx: int,
    last_error: str,
    emit: EventEmitter,
    language: str | AnalysisLanguage | None = None,
) -> None:
    selected_language = normalize_analysis_language(language)
    failure_dir = workspace / "output" / "diagnostics" / "analysis_failures" / f"round_{round_idx}"
    copied: list[str] = []
    for rel in (
        Path("output") / "diagnostics" / "analysis_exec.log",
        Path("output") / "diagnostics" / "run_status.txt",
        Path("data_provenance.json"),
    ):
        src = staging / rel
        if not src.exists() or not src.is_file():
            continue
        dst = workspace / rel if rel.parts[0] == "output" else failure_dir / rel.name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied.append(dst.relative_to(workspace).as_posix())
        if rel.parts[0] == "output":
            archived = failure_dir / rel.name
            archived.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, archived)
            copied.append(archived.relative_to(workspace).as_posix())
    scripts = staging / script_dir(selected_language)
    if scripts.exists():
        dst_scripts = failure_dir / script_dir(selected_language)
        if dst_scripts.exists():
            shutil.rmtree(dst_scripts)
        shutil.copytree(scripts, dst_scripts)
        copied.extend(
            path.relative_to(workspace).as_posix()
            for path in sorted(dst_scripts.rglob("*"))
            if path.is_file()
        )
    ingest = staging / "scripts" / "ingest"
    if ingest.exists():
        dst_ingest = failure_dir / "scripts" / "ingest"
        if dst_ingest.exists():
            shutil.rmtree(dst_ingest)
        shutil.copytree(ingest, dst_ingest)
        copied.extend(
            path.relative_to(workspace).as_posix()
            for path in sorted(dst_ingest.rglob("*"))
            if path.is_file()
        )
    if copied:
        summary = failure_dir / "failure_summary.json"
        summary.write_text(
            json.dumps(
                {
                    "round": round_idx,
                    "last_error": last_error,
                    "copied_files": copied,
                },
                indent=2,
                sort_keys=True,
            )
            + "\n"
        )
        copied.append(summary.relative_to(workspace).as_posix())
        emit.emit(
            "analysis_failure_diagnostics_promoted",
            stage="analysis_loop",
            round=round_idx,
            output_files=copied,
        )


def _promote_analysis_trace(staging: Path, workspace: Path, emit: EventEmitter) -> None:
    traces = staging / "traces"
    if not traces.exists():
        return
    promoted: list[str] = []
    for src in sorted(traces.glob("*/*")):
        if not src.is_dir():
            continue
        dst = workspace / "traces" / src.relative_to(traces)
        shutil.copytree(src, dst, dirs_exist_ok=True)
        promoted.append(dst.relative_to(workspace).as_posix())
    if promoted:
        emit.emit(
            "analysis_trace_promoted",
            stage="analysis_loop",
            output_files=promoted,
        )


def _validate_data_provenance(workspace: Path) -> None:
    provenance = workspace / "output" / "analysis" / "data_provenance.json"
    if not provenance.exists():
        raise RuntimeError("analysis did not write output/analysis/data_provenance.json")
    try:
        data = json.loads(provenance.read_text(errors="replace"))
    except json.JSONDecodeError as e:
        raise RuntimeError(f"data_provenance.json is not valid JSON: {e}") from e
    inputs = _provenance_inputs(data)
    if not inputs:
        raise RuntimeError("data_provenance.json must list at least one real input source")
    verified = _verified_source_keys(workspace)
    if not verified:
        raise RuntimeError("data_access_manifest has no verified_sources for provenance validation")
    has_verified_original = any(_matches_verified_source(item, verified, workspace) for item in inputs)
    missing = []
    for item in inputs:
        if _matches_verified_source(item, verified, workspace):
            continue
        if has_verified_original and _is_processed_derivative(item, workspace):
            continue
        missing.append(item)
    if missing:
        preview = ", ".join(missing[:5])
        raise RuntimeError(f"analysis used unverified input source(s): {preview}")
    missing_processed = [
        path.relative_to(workspace).as_posix()
        for path in _processed_data_files(workspace)
        if not _provenance_mentions(path, inputs, workspace)
    ]
    if missing_processed:
        preview = ", ".join(missing_processed[:5])
        raise RuntimeError(f"data_provenance.json omitted processed input(s): {preview}")


def _provenance_inputs(data: object) -> list[str]:
    if not isinstance(data, dict):
        return []
    out: list[str] = []
    for key in ("inputs", "input_sources", "source_files", "processed_inputs", "derived_inputs"):
        raw = data.get(key) or []
        if not isinstance(raw, list):
            continue
        for item in raw:
            if isinstance(item, str):
                value = item
            elif isinstance(item, dict):
                value = str(
                    item.get("path")
                    or item.get("local_path")
                    or item.get("source")
                    or item.get("resolved_source")
                    or item.get("url_or_path")
                    or ""
                )
            else:
                value = ""
            value = value.strip()
            if value and value not in out:
                out.append(value)
    return out


def _verified_source_keys(workspace: Path) -> set[str]:
    manifest = workspace / "quality_reports" / "sidecars" / "data_access_manifest.json"
    if not manifest.exists():
        return set()
    try:
        data = json.loads(manifest.read_text(errors="replace"))
    except json.JSONDecodeError:
        return set()
    payload = data.get("payload", {}) if isinstance(data, dict) else {}
    sources = payload.get("verified_sources", []) if isinstance(payload, dict) else []
    keys: set[str] = set()
    if not isinstance(sources, list):
        return keys
    for source in sources:
        if not isinstance(source, dict):
            continue
        for field in ("local_path", "source", "resolved_source", "url_or_path"):
            value = str(source.get(field) or "").strip()
            if value:
                keys.add(value)
                if not urllib.parse.urlparse(value).scheme:
                    keys.add(str((workspace / value).resolve()))
    return keys


def _matches_verified_source(value: str, verified: set[str], workspace: Path) -> bool:
    if value in verified:
        return True
    if not urllib.parse.urlparse(value).scheme:
        resolved = str((workspace / value).resolve())
        if resolved in verified:
            return True
    return False


def _is_processed_derivative(value: str, workspace: Path) -> bool:
    if urllib.parse.urlparse(value).scheme:
        return False
    path = Path(value)
    try:
        rel = path.resolve().relative_to(workspace) if path.is_absolute() else path
    except ValueError:
        return False
    return rel.as_posix().startswith("data/processed/")


def _provenance_mentions(path: Path, inputs: list[str], workspace: Path) -> bool:
    rel = path.relative_to(workspace).as_posix()
    resolved = str(path.resolve())
    for item in inputs:
        if item == rel or item == resolved:
            return True
        if not urllib.parse.urlparse(item).scheme and str((workspace / item).resolve()) == resolved:
            return True
    return False


def _acquire_analysis_lock(lock_path: Path, emit: EventEmitter) -> None:
    if lock_path.exists():
        try:
            data = json.loads(lock_path.read_text(errors="replace"))
        except json.JSONDecodeError:
            data = {}
        pid = data.get("pid") if isinstance(data, dict) else None
        if isinstance(pid, int) and _pid_is_live(pid):
            emit.emit(
                "stage_degraded",
                stage="analysis_loop",
                degradation_reason="analysis_execution_lock_active",
                child_pid=pid,
                output_files=[lock_path.relative_to(lock_path.parents[1]).as_posix()] if len(lock_path.parents) > 1 else [],
            )
            raise RuntimeError(f"analysis execution already active with pid {pid}; see {lock_path}")
        lock_path.unlink(missing_ok=True)
    lock_path.write_text(json.dumps({"pid": None, "started_at": time.time()}) + "\n")


def _pid_is_live(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _terminate_analysis_process(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    except Exception:
        proc.kill()


def _drain_closed_streams(
    selector: selectors.DefaultSelector,
    log,
    emit: EventEmitter,
    log_path: str,
) -> None:
    for key in list(selector.get_map().values()):
        rest = key.fileobj.read()
        if rest:
            stream_name = str(key.data)
            for line in rest.splitlines(keepends=True):
                _record_analysis_exec_line(log, emit, stream_name, line, log_path)
        selector.unregister(key.fileobj)


def _record_analysis_exec_line(
    log,
    emit: EventEmitter,
    stream_name: str,
    line: str,
    log_path: str,
) -> None:
    log.write(f"[{stream_name}] {line}")
    emit.emit(
        f"analysis_exec_{stream_name}",
        detail=EventDetail.TRACE_ONLY,
        stage="analysis_loop",
        line=_line_excerpt(line, 1_000),
        log_path=log_path,
    )


def _line_excerpt(text: str, limit: int) -> str:
    return " ".join(text.split())[:limit]


def _select_run_script(
    workspace: Path,
    language: str | AnalysisLanguage | None = None,
) -> Path:
    selected_language = normalize_analysis_language(language)
    scripts = _analysis_scripts(workspace, selected_language)
    if not scripts:
        rel_dir = script_dir(selected_language).as_posix()
        raise RuntimeError(f"data-analysis produced no {language_label(selected_language)} scripts under {rel_dir}/")
    for rel in run_all_paths(selected_language):
        candidate = workspace / rel
        if candidate.exists():
            return candidate
    expected = " or ".join(rel.as_posix() for rel in run_all_paths(selected_language))
    raise RuntimeError(
        f"data-analysis produced {language_label(selected_language)} scripts but no run-all orchestrator "
        f"(expected {expected})"
    )


def _resolve_rscript_command() -> list[str]:
    return resolve_host_command(AnalysisLanguage.R)


def _rscript_timeout_s() -> int:
    return host_timeout_s(AnalysisLanguage.R)


def _run_analysis_review(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
    workspace: Path,
    round_idx: int,
    extra_context: str | None,
) -> Path:
    selected_language = normalize_analysis_language(state.analysis_language)
    if selected_language == AnalysisLanguage.R:
        return _run_r_review(state, runner, budget, emit, workspace, round_idx, extra_context)
    return _run_python_review(state, runner, budget, emit, workspace, round_idx, extra_context)


def _run_r_review(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
    workspace: Path,
    round_idx: int,
    extra_context: str | None,
) -> Path:
    builder = PromptBuilder(stage="review_r", workspace=workspace, emit=emit)
    builder.add_instruction(
        "review_r_contract",
        "/review-r all\n\n"
        "Review only the referenced R scripts, run-all script, logs, provenance, diagnostics, tables, and figures unless a referenced artifact is missing or inconsistent. "
        "Classify findings as Critical, High, Medium, or Low. "
        "For each Critical or High issue, classify the issue category as one of "
        "execution, data_provenance, identification, manuscript_handoff, artifact_size, "
        "style, or other. Treat failed causal credibility diagnostics, unsupported "
        "causal language, missing pretrend/placebo evidence, weak-IV evidence, or an "
        "unidentified estimand as identification issues. "
        "Write a report to `quality_reports/<slug>_r_review.md`. "
        f"Also write a machine-readable summary to "
        f"`quality_reports/r_review_summary_round_{round_idx}.json` with keys "
        "critical_count, high_count, medium_count, low_count, requires_rerun, issues, and reasoning. "
        "Each issue should include severity, summary, category, transient, allows_draft, "
        "requires_new_data, requires_new_analysis, and recommended_disposition when known. "
        + budget.rigor_hint
        + ".\n\n"
        + ARTIFACT_FIRST_SUFFIX
        + stage_output_contract("review_r"),
        required=True,
    )
    builder.add_context_packet(build_context_packet(workspace, "review_r", emit=emit))
    if extra_context:
        builder.add_context_section("Review Delta", _repair_delta(extra_context), priority=35)
    builder.add_user_context()
    prompt = builder.render()
    before = _snapshot(workspace, "quality_reports/*_r_review.md")
    result = runner.run(prompt, workspace, emit=emit, stage=f"review_r_r{round_idx}", **runner_kwargs("review_r"))
    if result.exit_code != 0:
        raise RuntimeError(f"review-r exited {result.exit_code}")
    if (
        result.slash_commands is not None
        and "social-science-research:review-r" not in result.slash_commands
    ):
        raise RuntimeError("social-science-research plugin not loaded for /review-r")
    report = _newest_after(workspace, "quality_reports/*_r_review.md", before)
    if report is None:
        raise RuntimeError("review-r produced no *_r_review.md report")
    emit_report_budget_warnings(workspace, emit, "review_r", report)
    return report


def _run_python_review(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
    workspace: Path,
    round_idx: int,
    extra_context: str | None,
) -> Path:
    del state
    builder = PromptBuilder(stage="review_py", workspace=workspace, emit=emit)
    builder.add_instruction(
        "review_python_contract",
        "Review the Python empirical analysis pipeline.\n\n"
        "Review only `scripts/python/*.py`, the Python run-all script, logs, provenance, diagnostics, tables, and figures unless a referenced artifact is missing or inconsistent. "
        "Do not call `/review-r`; this is the Python analysis review path. "
        "Classify findings as Critical, High, Medium, or Low. "
        "For each Critical or High issue, classify the issue category as one of "
        "execution, data_provenance, identification, manuscript_handoff, artifact_size, "
        "style, or other. Treat failed causal credibility diagnostics, unsupported "
        "causal language, missing pretrend/placebo evidence, weak-IV evidence, or an "
        "unidentified estimand as identification issues. "
        "Write a report to `quality_reports/<slug>_python_review.md`. "
        f"Also write a machine-readable summary to "
        f"`quality_reports/python_review_summary_round_{round_idx}.json` with keys "
        "critical_count, high_count, medium_count, low_count, requires_rerun, issues, and reasoning. "
        "Each issue should include severity, summary, category, transient, allows_draft, "
        "requires_new_data, requires_new_analysis, and recommended_disposition when known. "
        + budget.rigor_hint
        + ".\n\n"
        + ARTIFACT_FIRST_SUFFIX
        + stage_output_contract("review_py"),
        required=True,
    )
    builder.add_context_packet(build_context_packet(workspace, "review_py", emit=emit))
    if extra_context:
        builder.add_context_section("Review Delta", _repair_delta(extra_context), priority=35)
    builder.add_user_context()
    prompt = builder.render()
    before = _snapshot(workspace, review_report_glob(AnalysisLanguage.PYTHON))
    result = runner.run(
        prompt,
        workspace,
        emit=emit,
        stage=review_stage_key(AnalysisLanguage.PYTHON, round_idx),
        **runner_kwargs("review_py"),
    )
    if result.exit_code != 0:
        raise RuntimeError(f"Python analysis review exited {result.exit_code}")
    report = _newest_after(workspace, review_report_glob(AnalysisLanguage.PYTHON), before)
    if report is None:
        raise RuntimeError("Python analysis review produced no *_python_review.md report")
    emit_report_budget_warnings(workspace, emit, "review_py", report)
    return report


def _summarize_analysis_review(
    runner: ClaudeRunner,
    emit: EventEmitter,
    workspace: Path,
    report: Path,
    budget: BudgetConfig,
    language: str | AnalysisLanguage | None = None,
) -> dict:
    selected_language = normalize_analysis_language(language)
    sidecar = _newest_review_summary_sidecar(workspace, report, selected_language)
    if sidecar is not None:
        try:
            data = json.loads(sidecar.read_text(errors="replace"))
            if _valid_r_review_summary(data):
                emit.emit(
                    "info",
                    stage=_analysis_review_summary_stage(selected_language),
                    message=f"used sidecar summary {sidecar.name}",
                )
                return data
        except json.JSONDecodeError:
            pass
    text = _read(report, 60_000)
    label = language_label(selected_language)
    prompt = f"""Summarize this {label} analysis review report using the structured output schema.

Count Critical, High, Medium, and Low findings. Set requires_rerun true if any
Critical or High issue remains.

For every Critical or High issue, assign:
- category: execution, data_provenance, identification, manuscript_handoff, artifact_size, style, or other
- transient: true only for infrastructure or execution failures that another run may fix
- allows_draft: true if the manuscript can proceed with caveats and weaker claim language
- requires_new_data / requires_new_analysis when the reviewer explicitly requires them
- recommended_disposition: rerun_analysis, rerun_data, proceed_with_caveats, or stop_for_attention

Use category="identification" for substantive causal-credibility blockers such as
failed pre-trends, failed placebo checks, weak identification, unsupported causal
language, or a design that cannot identify the claimed estimand.

Budget guidance: {budget.rigor_hint}

{label.upper()} ANALYSIS REVIEW REPORT
---
{text}
---
"""
    try:
        return runner.run_json(
            prompt,
            workspace,
            schema=R_REVIEW_SUMMARY_SCHEMA,
            emit=emit,
            stage=_analysis_review_summary_stage(selected_language),
            profile="structured_reasoning",
        )
    except Exception as e:
        emit.emit(
            "info",
            stage=_analysis_review_summary_stage(selected_language),
            message=f"structured {label} analysis review summary failed: {e}",
        )
        return _heuristic_r_review_summary(text)


def _summarize_r_review(
    runner: ClaudeRunner,
    emit: EventEmitter,
    workspace: Path,
    report: Path,
    budget: BudgetConfig,
) -> dict:
    return _summarize_analysis_review(runner, emit, workspace, report, budget, AnalysisLanguage.R)


def _analysis_review_summary_stage(language: str | AnalysisLanguage | None = None) -> str:
    selected_language = normalize_analysis_language(language)
    return "analysis_review_summary" if selected_language == AnalysisLanguage.PYTHON else "r_review_summary"


def _newest_review_summary_sidecar(
    workspace: Path,
    report: Path,
    language: str | AnalysisLanguage | None = None,
) -> Path | None:
    selected_language = normalize_analysis_language(language)
    prefix = "python_review_summary" if selected_language == AnalysisLanguage.PYTHON else "r_review_summary"
    candidates = sorted(
        (workspace / "quality_reports").glob(f"{prefix}*.json"),
        key=lambda p: p.stat().st_mtime_ns,
    )
    after_report = [p for p in candidates if p.stat().st_mtime_ns >= report.stat().st_mtime_ns]
    return after_report[-1] if after_report else None


def _valid_r_review_summary(data: object) -> bool:
    if not isinstance(data, dict):
        return False
    required = {
        "critical_count",
        "high_count",
        "medium_count",
        "low_count",
        "requires_rerun",
        "issues",
        "reasoning",
    }
    if not required.issubset(data):
        return False
    return all(isinstance(data.get(key), int) and data[key] >= 0 for key in required & {
        "critical_count",
        "high_count",
        "medium_count",
        "low_count",
    })


def _write_analysis_manifest(
    state: RunState,
    workspace: Path,
    emit: EventEmitter,
    *,
    status: str,
    caveats: list[str],
    rejected_artifacts: list[dict] | None = None,
    failure_class: str | None = None,
    review_summary: dict | None = None,
    review_report_path: str | None = None,
) -> None:
    include_result_artifacts = status in {"ok", "degraded"}
    selected_language = normalize_analysis_language(state.analysis_language)
    scripts = _analysis_scripts(workspace, selected_language) if include_result_artifacts else []
    ingest_scripts = _ingest_scripts(workspace) if include_result_artifacts else []
    processed_data = _processed_data_files(workspace) if include_result_artifacts else []
    outputs = _output_files(workspace) if include_result_artifacts else []
    script_paths = [p.relative_to(workspace).as_posix() for p in scripts]
    ingest_script_paths = [p.relative_to(workspace).as_posix() for p in ingest_scripts]
    processed_data_paths = [p.relative_to(workspace).as_posix() for p in processed_data]
    output_paths = [p.relative_to(workspace).as_posix() for p in outputs]
    failure_class = failure_class or _manifest_failure_class(status, caveats, rejected_artifacts)
    draft_disposition = _draft_disposition_for_failure(
        status,
        failure_class,
        state,
        output_count=len(output_paths),
    )
    claim_strength = _claim_strength_for_disposition(draft_disposition, failure_class)
    allows_draft = draft_disposition in {
        "clean_empirical",
        "degraded_empirical",
        "proposal_only",
        "theoretical",
    }
    artifacts = [
        *[ArtifactRef(path=path, kind="ingest_script", required=False) for path in ingest_script_paths],
        *[ArtifactRef(path=path, kind="script", required=status == "ok") for path in script_paths],
        *[ArtifactRef(path=path, kind="processed_data", required=False) for path in processed_data_paths],
        *[ArtifactRef(path=path, kind=_artifact_kind(path), required=status == "ok") for path in output_paths],
    ]
    if include_result_artifacts and (workspace / "output" / "diagnostics" / "analysis_exec.log").exists():
        artifacts.append(ArtifactRef(path="output/diagnostics/analysis_exec.log", kind="log", required=False))
    provenance_path = (
        "output/analysis/data_provenance.json"
        if (workspace / "output" / "analysis" / "data_provenance.json").exists()
        and include_result_artifacts
        else None
    )
    review_manifest_path = state.sidecar_paths.get(f"analysis_review_manifest_round_{state.analysis_rounds_run}")
    legacy_r_review_manifest_path = state.sidecar_paths.get(f"r_review_manifest_round_{state.analysis_rounds_run}")
    sidecar = SidecarEnvelope(
        sidecar_type="analysis_manifest",
        stage="analysis_loop",
        status=status,
        summary=(
            f"Analysis rounds run: {state.analysis_rounds_run}; outputs: {len(output_paths)}; "
            f"disposition: {draft_disposition}."
        ),
        artifacts=artifacts,
        caveats=caveats,
        metrics={
            "analysis_rounds_run": state.analysis_rounds_run,
            "analysis_review_critical_count": state.analysis_review_critical_count,
            "analysis_review_high_count": state.analysis_review_high_count,
            "r_review_critical_count": state.r_review_critical_count,
            "r_review_high_count": state.r_review_high_count,
            "output_count": len(output_paths),
        },
        payload={
            "language": selected_language.value,
            "analysis_language": selected_language.value,
            "analysis_language_label": language_label(selected_language),
            "execution_status": status,
            "empirical_data_policy": "real_data_only",
            "failure_class": failure_class,
            "draft_disposition": draft_disposition,
            "claim_strength": claim_strength,
            "allows_draft": allows_draft,
            "requires_attention": status != "ok",
            "promoted_from_staging": include_result_artifacts and bool(script_paths or output_paths),
            "provenance_path": provenance_path,
            "rejected_artifacts": rejected_artifacts or [],
            "ingest_scripts": ingest_script_paths,
            "processed_data": processed_data_paths,
            "scripts": script_paths,
            "run_script": _run_script_rel(workspace, selected_language) if include_result_artifacts else None,
            "tables": [p for p in output_paths if p.startswith("output/tables/")],
            "figures": [p for p in output_paths if p.startswith("output/figures/")],
            "diagnostics": [p for p in output_paths if p.startswith("output/diagnostics/")],
            "model_files": [p for p in output_paths if p.startswith("output/analysis/")],
            "analysis_review_reports": state.analysis_review_report_paths,
            "latest_analysis_review_manifest": review_manifest_path,
            "latest_analysis_review_report": review_report_path,
            "analysis_review_issue_categories": _issue_categories(review_summary),
            "analysis_review_summary": _compact_review_summary(review_summary),
            "r_review_reports": state.r_review_report_paths,
            "latest_r_review_manifest": legacy_r_review_manifest_path,
            "latest_r_review_report": review_report_path if selected_language == AnalysisLanguage.R else None,
            "r_review_issue_categories": _issue_categories(review_summary) if selected_language == AnalysisLanguage.R else [],
            "r_review_summary": _compact_review_summary(review_summary) if selected_language == AnalysisLanguage.R else {},
            "limitations": caveats,
        },
    )
    path = write_validated_sidecar(workspace, sidecar, emit=emit)
    state.sidecar_paths["analysis_manifest"] = str(path.relative_to(workspace))
    state.validation_status = sidecar.validation.get("status")


def _write_analysis_review_manifest(
    state: RunState,
    workspace: Path,
    emit: EventEmitter,
    report: Path,
    summary: dict,
    round_idx: int,
    language: str | AnalysisLanguage | None = None,
) -> None:
    selected_language = normalize_analysis_language(language)
    _write_single_analysis_review_manifest(
        state,
        workspace,
        emit,
        report,
        summary,
        round_idx,
        selected_language,
        sidecar_type="analysis_review_manifest",
    )
    if selected_language == AnalysisLanguage.R:
        _write_single_analysis_review_manifest(
            state,
            workspace,
            emit,
            report,
            summary,
            round_idx,
            selected_language,
            sidecar_type="r_review_manifest",
        )


def _write_single_analysis_review_manifest(
    state: RunState,
    workspace: Path,
    emit: EventEmitter,
    report: Path,
    summary: dict,
    round_idx: int,
    language: AnalysisLanguage,
    *,
    sidecar_type: str,
) -> None:
    rel = report.relative_to(workspace).as_posix()
    failure_class = _classify_r_review_blocker(summary, _read(report, 60_000))
    issue_categories = _issue_categories(summary)
    sidecar = SidecarEnvelope(
        sidecar_type=sidecar_type,
        stage="analysis_loop",
        source_markdown=rel,
        summary=str(summary.get("reasoning") or summary.get("summary") or "")[:500],
        artifacts=[ArtifactRef(path=rel, kind="review", required=True)],
        metrics={
            "critical_count": int(summary.get("critical_count", 0) or 0),
            "high_count": int(summary.get("high_count", 0) or 0),
            "medium_count": int(summary.get("medium_count", 0) or 0),
            "low_count": int(summary.get("low_count", 0) or 0),
        },
        payload={
            "round": round_idx,
            "analysis_language": language.value,
            "analysis_language_label": language_label(language),
            "requires_rerun": bool(summary.get("requires_rerun")),
            "issues": summary.get("issues", []),
            "issue_categories": issue_categories,
            "failure_class": failure_class,
            "allows_draft": _allows_draft_for_failure_class(failure_class),
            "reasoning": summary.get("reasoning") or summary.get("summary"),
            "report_path": rel,
        },
    )
    path = write_validated_sidecar(workspace, sidecar, emit=emit)
    state.sidecar_paths[f"{sidecar_type}_round_{round_idx}"] = str(path.relative_to(workspace))
    state.validation_status = sidecar.validation.get("status")


def _write_r_review_manifest(
    state: RunState,
    workspace: Path,
    emit: EventEmitter,
    report: Path,
    summary: dict,
    round_idx: int,
) -> None:
    _write_analysis_review_manifest(
        state,
        workspace,
        emit,
        report,
        summary,
        round_idx,
        AnalysisLanguage.R,
    )


def _manifest_failure_class(
    status: str,
    caveats: list[str],
    rejected_artifacts: list[dict] | None,
) -> str:
    if status == "ok":
        return "none"
    if status == "skipped":
        return "theoretical_fallback"
    text = " ".join(caveats).lower()
    if rejected_artifacts:
        return "synthetic_data"
    if "real data access was not verified" in text or "not automatable" in text:
        return "data_unverified"
    if "analysis review" in text or "r review" in text or "severe findings" in text:
        return "review_requires_attention"
    return "analysis_failed"


def _draft_disposition_for_failure(
    status: str,
    failure_class: str,
    state: RunState,
    *,
    output_count: int,
) -> str:
    if state.used_theoretical_fallback or state.research_track == "theoretical" or status == "skipped":
        return "theoretical"
    if status == "ok":
        return "clean_empirical"
    if status == "degraded" and output_count > 0 and _allows_draft_for_failure_class(failure_class):
        return "degraded_empirical"
    return "proposal_only"


def _claim_strength_for_disposition(disposition: str, failure_class: str) -> str:
    if disposition == "clean_empirical":
        return "clean_empirical"
    if disposition == "degraded_empirical":
        if failure_class == "substantive_identification_blocker":
            return "exploratory_or_descriptive"
        return "caveated_empirical"
    if disposition == "theoretical":
        return "no_original_empirical_claims"
    return "proposal_only_no_empirical_results"


def _compact_review_summary(summary: dict | None) -> dict:
    if not isinstance(summary, dict):
        return {}
    keys = {
        "critical_count",
        "high_count",
        "medium_count",
        "low_count",
        "requires_rerun",
        "reasoning",
    }
    compact = {key: summary.get(key) for key in keys if key in summary}
    issues = summary.get("issues")
    if isinstance(issues, list):
        compact["issues"] = issues[:10]
    return compact


def _issue_categories(summary: dict | None) -> list[str]:
    if not isinstance(summary, dict):
        return []
    categories: list[str] = []
    for issue in summary.get("issues", []) or []:
        if not isinstance(issue, dict):
            continue
        category = str(issue.get("category") or "").strip().lower()
        if category and category not in categories:
            categories.append(category)
    return categories


def _classify_r_review_blocker(summary: dict, report_text: str) -> str:
    categories = set(_issue_categories(summary))
    text_parts = [
        str(summary.get("reasoning") or summary.get("summary") or ""),
        report_text,
    ]
    for issue in summary.get("issues", []) or []:
        if isinstance(issue, dict):
            text_parts.extend(str(issue.get(key) or "") for key in ("summary", "category", "recommended_disposition"))
    lower = " ".join(text_parts).lower()
    if "identification" in categories or any(
        marker in lower
        for marker in (
            "causal credibility",
            "causal-credibility",
            "identification",
            "pretrend",
            "pre-trend",
            "placebo",
            "parallel trends",
            "weak instrument",
            "weak iv",
            "unsupported causal",
            "cannot support a causal",
            "not support the causal",
            "not manuscript-ready causal",
        )
    ):
        return "substantive_identification_blocker"
    if "data_provenance" in categories:
        return "missing_provenance"
    if "execution" in categories:
        return "analysis_failed"
    if "manuscript_handoff" in categories:
        return "manuscript_handoff_blocker"
    if "artifact_size" in categories:
        return "artifact_size_warning"
    if int(summary.get("critical_count", 0) or 0) > 0 or int(summary.get("high_count", 0) or 0) > 0:
        return "review_requires_attention"
    return "none"


def _allows_draft_for_failure_class(failure_class: str) -> bool:
    return failure_class in {
        "none",
        "review_requires_attention",
        "substantive_identification_blocker",
        "manuscript_handoff_blocker",
        "artifact_size_warning",
        "data_unverified",
        "analysis_failed",
        "theoretical_fallback",
    }


def _verify_analysis_outputs(
    workspace: Path,
    before_scripts: dict[Path, int],
    before_outputs: dict[Path, int],
    *,
    require_regenerated: bool,
    language: str | AnalysisLanguage | None = None,
) -> None:
    selected_language = normalize_analysis_language(language)
    scripts = _analysis_scripts(workspace, selected_language)
    outputs = _output_files(workspace)
    if not scripts:
        rel_dir = script_dir(selected_language).as_posix()
        raise RuntimeError(f"data-analysis produced no {language_label(selected_language)} scripts under {rel_dir}/")
    if not outputs:
        raise RuntimeError("data-analysis produced no files under output/")
    if require_regenerated:
        changed_scripts = _changed_after(scripts, before_scripts)
        changed_outputs = _changed_after(outputs, before_outputs)
        if not changed_scripts:
            raise RuntimeError(f"data-analysis did not regenerate any {language_label(selected_language)} scripts")
        if not changed_outputs:
            raise RuntimeError("data-analysis did not regenerate any output artifacts")


def _synthetic_data_violations(workspace: Path) -> list[dict[str, str | int]]:
    patterns = {
        "synthetic": "Synthetic empirical data is forbidden.",
        "simulated": "Simulated empirical data is forbidden.",
        "placeholder": "Placeholder empirical data is forbidden.",
        "mock data": "Mock empirical data is forbidden.",
        "fallback panel": "Fallback generated panels are forbidden.",
        "fabricated": "Fabricated empirical data is forbidden.",
    }
    violations: list[dict[str, str | int]] = []
    candidates = [
        *sorted((workspace / "scripts" / "ingest").glob("*")),
        *sorted((workspace / "scripts" / "R").glob("*.R")),
        *sorted((workspace / "scripts" / "python").glob("*.py")),
        *sorted((workspace / "output" / "diagnostics").glob("*.txt")),
        *sorted((workspace / "output" / "diagnostics").glob("*.log")),
        *sorted((workspace / "output" / "diagnostics").glob("*.md")),
        *sorted((workspace / "output" / "analysis").glob("*.json")),
    ]
    for path in candidates:
        if not path.is_file() or path.stat().st_size > 1_000_000:
            continue
        rel = path.relative_to(workspace).as_posix()
        for line_no, line in enumerate(path.read_text(errors="replace").splitlines(), start=1):
            lower = line.lower()
            for pattern, reason in patterns.items():
                if pattern in lower:
                    violations.append(
                        {
                            "path": rel,
                            "line": line_no,
                            "pattern": pattern,
                            "reason": reason,
                        }
                    )
    return violations


def _violation_paths(violations: list[dict]) -> list[str]:
    paths: list[str] = []
    for violation in violations:
        path = str(violation.get("path") or "")
        if path and path not in paths:
            paths.append(path)
    return paths


def _emit_analysis_failure_classified(
    emit: EventEmitter,
    failure_class: str,
    message: str,
    trace_path: str | None,
) -> None:
    emit.emit(
        "analysis_failure_classified",
        stage="analysis_loop",
        failure_class=failure_class,
        message=message,
        trace_path=trace_path,
        reuse_data=True,
        next_stage="analysis_loop",
    )


def _classify_analysis_failure(message: str) -> str:
    lower = message.lower()
    if "synthetic" in lower or "simulated" in lower or "placeholder" in lower:
        return "synthetic_data"
    if "data_provenance.json" in lower and "workspace root" in lower:
        return "misplaced_provenance"
    if "data_provenance.json" in lower and "not valid json" in lower:
        return "invalid_provenance"
    if "data_provenance.json" in lower:
        return "missing_provenance"
    if "unverified input" in lower:
        return "invalid_provenance"
    if "idle_timeout_local" in lower or "idle timeout" in lower:
        return "idle_timeout"
    if "python executable not found" in lower:
        return "python_dependency_missing"
    if "rscript not found" in lower:
        return "r_dependency_missing"
    if "analysis execution exited" in lower:
        return "analysis_exec_failure"
    if "no run-all" in lower or "no run-all orchestrator" in lower:
        return "missing_run_script"
    return "analysis_failed"


def _file_hash(path: Path) -> str:
    if not path.exists() or not path.is_file():
        return ""
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _heuristic_r_review_summary(text: str) -> dict:
    counts = {
        "critical_count": _count_severity(text, "Critical"),
        "high_count": _count_severity(text, "High"),
        "medium_count": _count_severity(text, "Medium"),
        "low_count": _count_severity(text, "Low"),
    }
    return {
        **counts,
        "requires_rerun": counts["critical_count"] > 0 or counts["high_count"] > 0,
        "issues": [],
        "reasoning": "Heuristic severity counts from the analysis review report.",
    }


def _count_severity(text: str, severity: str) -> int:
    pattern = re.compile(rf"\b{re.escape(severity)}\b", re.IGNORECASE)
    return len(pattern.findall(text))


def _max_analysis_fix_rounds(budget: BudgetConfig) -> int:
    configured = getattr(budget, "analysis_rounds", None)
    if configured is not None:
        return max(0, int(configured))
    return 1


def _extract_analysis_goal(selection_json: str) -> str:
    match = re.search(r'"analysis_goal"\s*:\s*"([^"]+)"', selection_json)
    return match.group(1) if match else ""


def _snapshot(workspace: Path, glob: str) -> dict[Path, int]:
    return {p: p.stat().st_mtime_ns for p in workspace.glob(glob)}


def _analysis_scripts(
    workspace: Path,
    language: str | AnalysisLanguage | None = None,
) -> list[Path]:
    selected_language = normalize_analysis_language(language)
    contract_name = engine_contract_path(selected_language).name
    return [
        path
        for path in sorted((workspace / script_dir(selected_language)).glob(f"*{script_extension_for_language(selected_language)}"))
        if path.name != contract_name
    ]


def _ingest_scripts(workspace: Path) -> list[Path]:
    root = workspace / "scripts" / "ingest"
    if not root.exists():
        return []
    return sorted(p for p in root.rglob("*") if p.is_file())


def _processed_data_files(workspace: Path) -> list[Path]:
    root = workspace / "data" / "processed"
    if not root.exists():
        return []
    return sorted(p for p in root.rglob("*") if p.is_file())


def _snapshot_outputs(workspace: Path) -> dict[Path, int]:
    return {p: p.stat().st_mtime_ns for p in _output_files(workspace)}


def _output_files(workspace: Path) -> list[Path]:
    roots = [
        workspace / "output" / "tables",
        workspace / "output" / "figures",
        workspace / "output" / "diagnostics",
        workspace / "output" / "analysis",
    ]
    files: list[Path] = []
    for root in roots:
        if root.exists():
            files.extend(
                p
                for p in root.rglob("*")
                if p.is_file() and p.relative_to(workspace).as_posix() not in _INTERNAL_OUTPUT_FILES
                and not p.relative_to(workspace).as_posix().startswith("output/diagnostics/analysis_failures/")
            )
    return sorted(files)


def _artifact_kind(rel_path: str) -> str:
    if rel_path.startswith("scripts/ingest/"):
        return "ingest_script"
    if rel_path.startswith("data/processed/"):
        return "processed_data"
    if rel_path.startswith("output/tables/"):
        return "table"
    if rel_path.startswith("output/figures/"):
        return "figure"
    if rel_path.startswith("output/diagnostics/"):
        return "diagnostic"
    if rel_path.startswith("output/analysis/"):
        return "model"
    return "file"


def script_extension_for_language(language: str | AnalysisLanguage | None) -> str:
    return ".py" if normalize_analysis_language(language) == AnalysisLanguage.PYTHON else ".R"


def _run_script_rel(
    workspace: Path,
    language: str | AnalysisLanguage | None = None,
) -> str | None:
    try:
        return _select_run_script(workspace, language).relative_to(workspace).as_posix()
    except RuntimeError:
        return None


def _changed_after(files: list[Path], before: dict[Path, int]) -> list[Path]:
    return [p for p in files if p not in before or p.stat().st_mtime_ns > before[p]]


def _newest_after(workspace: Path, glob: str, before: dict[Path, int]) -> Path | None:
    files = sorted(
        [p for p in workspace.glob(glob) if p not in before or p.stat().st_mtime_ns > before[p]],
        key=lambda p: p.stat().st_mtime_ns,
    )
    return files[-1] if files else None


def _read(path: Path, limit: int) -> str:
    if not path.exists():
        return ""
    return path.read_text(errors="replace")[:limit]


def analysis_manifest_ok(workspace: Path) -> bool:
    path = Path(workspace) / "quality_reports" / "sidecars" / "analysis_manifest.json"
    if not path.exists():
        return False
    try:
        data = json.loads(path.read_text(errors="replace"))
    except json.JSONDecodeError:
        return False
    return isinstance(data, dict) and data.get("status") == "ok"


def analysis_manifest_data(workspace: Path) -> dict:
    path = Path(workspace) / "quality_reports" / "sidecars" / "analysis_manifest.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(errors="replace"))
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def analysis_draft_disposition(workspace: Path) -> str:
    data = analysis_manifest_data(workspace)
    if not data:
        return "missing"
    payload = data.get("payload", {}) if isinstance(data.get("payload"), dict) else {}
    disposition = str(payload.get("draft_disposition") or "").strip()
    if disposition:
        return disposition
    status = str(data.get("status") or "")
    if status == "ok":
        return "clean_empirical"
    if status == "degraded":
        return "degraded_empirical"
    if status in {"blocked", "skipped"}:
        return "proposal_only"
    return "missing"


def analysis_manifest_allows_draft(workspace: Path) -> bool:
    data = analysis_manifest_data(workspace)
    if not data:
        return False
    payload = data.get("payload", {}) if isinstance(data.get("payload"), dict) else {}
    if isinstance(payload.get("allows_draft"), bool):
        return bool(payload["allows_draft"])
    status = str(data.get("status") or "")
    if status == "ok":
        return True
    if status == "degraded":
        return analysis_draft_disposition(workspace) in {"degraded_empirical", "theoretical"}
    return False


def write_empirical_continuation_manifest(
    state: RunState,
    workspace: Path,
    emit: EventEmitter,
    *,
    reason: str,
    failure_class: str,
) -> None:
    """Record a bounded-retry continuation point so drafting can proceed honestly."""
    if analysis_manifest_allows_draft(workspace):
        return
    _write_analysis_manifest(
        state,
        workspace,
        emit,
        status="blocked",
        caveats=[reason],
        failure_class=failure_class,
    )
