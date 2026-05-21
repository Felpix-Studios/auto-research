"""Stage 7 — analysis_loop: run /data-analysis in R and review the R code."""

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

from auto_research.context_builder import build_context
from auto_research.events import EventDetail
from auto_research.prompt_policy import ARTIFACT_FIRST_SUFFIX, stage_output_contract
from auto_research.schemas import R_REVIEW_SUMMARY_SCHEMA
from auto_research.sidecars import ArtifactRef, SidecarEnvelope
from auto_research.stage_policy import runner_kwargs
from auto_research.user_context import append_context_to_prompt
from auto_research.validators import emit_report_budget_warnings, write_validated_sidecar

_INTERNAL_OUTPUT_FILES = {
    "output/diagnostics/analysis_exec.log",
    "output/diagnostics/run_status.txt",
}

_ANALYSIS_PROMOTION_DIRS = [
    Path("scripts") / "R",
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
        )
        return state

    workspace = Path(state.workspace_path)
    state.analysis_language = "R"
    max_rounds = 1 + _max_analysis_fix_rounds(budget)
    last_error: str | None = None
    last_failure_class = "unknown"
    last_trace_path: str | None = None
    rejected_artifacts: list[dict] = []

    for round_idx in range(1, max_rounds + 1):
        staging = _prepare_analysis_staging(workspace)
        try:
            _write_engine_contract(staging)
            before_scripts = _snapshot(staging, "scripts/R/*.R")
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
                _promote_analysis_failure_diagnostics(staging, workspace, round_idx, last_error, emit)
                emit.emit("info", stage="analysis_loop", message=last_error)
                if round_idx == max_rounds:
                    break
                continue

            _analysis_preflight(staging, emit)
            require_regenerated = round_idx > 1 or backtrack
            if _needs_host_execution(
                staging,
                before_outputs,
                require_regenerated=require_regenerated,
            ):
                _run_generated_analysis(staging, emit)
            _verify_analysis_outputs(
                staging,
                before_scripts,
                before_outputs,
                require_regenerated=require_regenerated,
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
                _promote_analysis_failure_diagnostics(staging, workspace, round_idx, last_error, emit)
                if round_idx == max_rounds:
                    break
                continue
            _validate_data_provenance(staging)
            _promote_analysis_artifacts(staging, workspace)
        except RuntimeError as e:
            last_error = str(e)
            last_failure_class = _classify_analysis_failure(last_error)
            _emit_analysis_failure_classified(emit, last_failure_class, last_error, last_trace_path)
            _promote_analysis_failure_diagnostics(staging, workspace, round_idx, last_error, emit)
            emit.emit("info", stage="analysis_loop", message=last_error)
            if round_idx == max_rounds:
                break
            continue
        finally:
            _promote_analysis_trace(staging, workspace, emit)
            _discard_staging(staging)

        state.analysis_rounds_run = round_idx
        try:
            review_report = _run_r_review(state, runner, budget, emit, workspace, round_idx, extra_context)
            summary = _summarize_r_review(runner, emit, workspace, review_report, budget)
            _write_r_review_manifest(state, workspace, emit, review_report, summary, round_idx)
        except RuntimeError as e:
            last_error = str(e)
            emit.emit("info", stage="analysis_loop", message=last_error)
            if round_idx == max_rounds:
                break
            extra_context = (
                "The generated R pipeline produced output, but `/review-r` could not complete: "
                f"{last_error}. Keep the pipeline runnable, regenerate outputs, and write diagnostics."
            )
            continue
        state.r_review_report_paths.append(str(review_report.relative_to(workspace)))
        state.r_review_critical_count = int(summary.get("critical_count", 0) or 0)
        state.r_review_high_count = int(summary.get("high_count", 0) or 0)

        if state.r_review_critical_count == 0 and state.r_review_high_count == 0:
            emit.emit("info", stage="analysis_loop", message=f"analysis accepted after round {round_idx}")
            _write_analysis_manifest(state, workspace, emit, status="ok", caveats=[])
            return state

        last_error = (
            f"review-r found {state.r_review_critical_count} Critical and "
            f"{state.r_review_high_count} High issues"
        )
        emit.emit("info", stage="analysis_loop", message=last_error)
        if round_idx == max_rounds:
            emit.emit(
                "analysis_review_unresolved",
                stage="analysis_loop",
                critical_count=state.r_review_critical_count,
                high_count=state.r_review_high_count,
                review_report_path=str(review_report.relative_to(workspace)),
                rounds_run=round_idx,
                message="analysis review still has severe findings after repair budget; proceeding with caveats",
            )
            _write_analysis_manifest(
                state,
                workspace,
                emit,
                status="degraded",
                caveats=["R review still has severe findings after repair budget."],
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
    )
    return state


def _analysis_prompt(
    state: RunState,
    workspace: Path,
    budget: BudgetConfig,
    round_idx: int,
    extra_context: str | None,
) -> str:
    selection = _read(workspace / state.data_selection_path, 12_000) if state.data_selection_path else ""
    finder = _read(workspace / state.data_finder_report_path, 8_000) if state.data_finder_report_path else ""
    sidecar_context = build_context(workspace, "analysis_loop", markdown_excerpt_chars=1000)
    source = state.data_source or "the dataset recommended by `/data-finder`"
    analysis_goal = _extract_analysis_goal(selection) or state.gap_topic or "the project analysis goal"
    prompt = f"""/data-analysis {source}

Use R. Do not ask language-selection questions.
Use the `/data-finder` recommended dataset and R ingest recipe.
Use the verified real-data source from `data_access_manifest` when present.
Run non-tabular, API, compressed, or remote ingestion when needed.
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
Write data provenance only to `output/analysis/data_provenance.json`. Do not write
`data_provenance.json` at the workspace root.

The analysis goal is: {analysis_goal}

Round: {round_idx}
Budget guidance: {budget.rigor_hint}
{ARTIFACT_FIRST_SUFFIX}
{stage_output_contract('analysis_backtrack' if extra_context else 'analysis_loop')}

DATA SELECTION
---
{selection}
---

COMPACT SIDECAR CONTEXT
---
{sidecar_context}
---

DATA-FINDER REPORT
---
{finder}
---
"""
    if extra_context:
        prompt += (
            "\nREPAIR INSTRUCTIONS\n---\n"
            "This is a repair round. Prioritize fixing every Critical and High issue below. "
            "Edit the R scripts, rerun the run-all script, and regenerate outputs. "
            "If an issue cannot be fixed because the needed data or system dependency is unavailable, "
            "make the limitation explicit in `output/diagnostics/run_status.txt`, but do not "
            "fabricate, simulate, synthesize, mock, or create placeholder empirical data. "
            "If real data cannot be used, leave the analysis unsupported rather than producing "
            "synthetic estimates.\n\n"
            + extra_context[:8_000]
            + "\n---\n"
        )
    return append_context_to_prompt(prompt, workspace)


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


def _run_generated_analysis(workspace: Path, emit: EventEmitter) -> None:
    lock_path = workspace / "control" / "analysis_execution.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    _acquire_analysis_lock(lock_path, emit)
    run_script = _select_run_script(workspace)
    rscript_cmd = _resolve_rscript_command()
    timeout_s = _rscript_timeout_s()
    log_path = workspace / "output" / "diagnostics" / "analysis_exec.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    rel_script = run_script.relative_to(workspace).as_posix()
    rel_log = log_path.relative_to(workspace).as_posix()
    cmd = [*rscript_cmd, rel_script]

    emit.emit(
        "analysis_exec_start",
        stage="analysis_loop",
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
                raise RuntimeError(f"could not start Rscript: {e}") from e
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


def _write_engine_contract(workspace: Path) -> None:
    path = workspace / "scripts" / "R" / "00_engine_contract.R"
    path.parent.mkdir(parents=True, exist_ok=True)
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


def _analysis_preflight(workspace: Path, emit: EventEmitter) -> None:
    root_provenance = workspace / "data_provenance.json"
    if root_provenance.exists():
        raise RuntimeError(
            "analysis wrote data_provenance.json at workspace root; expected output/analysis/data_provenance.json"
        )
    scripts = _analysis_scripts(workspace)
    if not scripts and not _output_files(workspace):
        raise RuntimeError("data-analysis produced no R scripts under scripts/R/")
    if scripts and not any((workspace / rel).exists() for rel in ("scripts/R/99_run_all.R", "scripts/R/run_all.R")):
        raise RuntimeError(
            "data-analysis produced R scripts but no run-all orchestrator "
            "(expected scripts/R/99_run_all.R or scripts/R/run_all.R)"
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
) -> None:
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
    scripts = staging / "scripts" / "R"
    if scripts.exists():
        dst_scripts = failure_dir / "scripts" / "R"
        if dst_scripts.exists():
            shutil.rmtree(dst_scripts)
        shutil.copytree(scripts, dst_scripts)
        copied.extend(
            path.relative_to(workspace).as_posix()
            for path in sorted(dst_scripts.rglob("*"))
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
    missing = [item for item in inputs if not _matches_verified_source(item, verified, workspace)]
    if missing:
        preview = ", ".join(missing[:5])
        raise RuntimeError(f"analysis used unverified input source(s): {preview}")


def _provenance_inputs(data: object) -> list[str]:
    if not isinstance(data, dict):
        return []
    raw = data.get("inputs") or data.get("input_sources") or data.get("source_files") or []
    if not isinstance(raw, list):
        return []
    out: list[str] = []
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
        if value:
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


def _select_run_script(workspace: Path) -> Path:
    scripts = _analysis_scripts(workspace)
    if not scripts:
        raise RuntimeError("data-analysis produced no R scripts under scripts/R/")
    for rel in ("scripts/R/99_run_all.R", "scripts/R/run_all.R"):
        candidate = workspace / rel
        if candidate.exists():
            return candidate
    raise RuntimeError(
        "data-analysis produced R scripts but no run-all orchestrator "
        "(expected scripts/R/99_run_all.R or scripts/R/run_all.R)"
    )


def _resolve_rscript_command() -> list[str]:
    configured = os.environ.get("AUTO_RESEARCH_RSCRIPT", "Rscript").strip() or "Rscript"
    parts = shlex.split(configured)
    if not parts:
        parts = ["Rscript"]
    executable = parts[0]
    if Path(executable).is_absolute():
        if not Path(executable).exists():
            raise RuntimeError(
                "Rscript not found; install R or configure AUTO_RESEARCH_RSCRIPT"
            )
        return parts
    resolved = shutil.which(executable)
    if resolved is None:
        raise RuntimeError("Rscript not found; install R or configure AUTO_RESEARCH_RSCRIPT")
    return [resolved, *parts[1:]]


def _rscript_timeout_s() -> int:
    raw = os.environ.get("AUTO_RESEARCH_RSCRIPT_TIMEOUT_S", "3600")
    try:
        value = int(raw)
    except ValueError:
        value = 3600
    return max(1, value)


def _run_r_review(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
    workspace: Path,
    round_idx: int,
    extra_context: str | None,
) -> Path:
    prompt = "/review-r all\n\nReview every R script in `scripts/R/` and the analysis outputs. "
    prompt += "Classify findings as Critical, High, Medium, or Low. "
    prompt += "Write a report to `quality_reports/<slug>_r_review.md`. "
    prompt += (
        f"Also write a machine-readable summary to "
        f"`quality_reports/r_review_summary_round_{round_idx}.json` with keys "
        "critical_count, high_count, medium_count, low_count, requires_rerun, issues, and reasoning. "
    )
    prompt += budget.rigor_hint + "."
    prompt += "\n\n" + ARTIFACT_FIRST_SUFFIX + stage_output_contract("review_r")
    if extra_context:
        prompt += "\n\nRelevant context:\n---\n" + extra_context[:8_000] + "\n---\n"
    prompt = append_context_to_prompt(prompt, workspace)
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


def _summarize_r_review(
    runner: ClaudeRunner,
    emit: EventEmitter,
    workspace: Path,
    report: Path,
    budget: BudgetConfig,
) -> dict:
    sidecar = _newest_review_summary_sidecar(workspace, report)
    if sidecar is not None:
        try:
            data = json.loads(sidecar.read_text(errors="replace"))
            if _valid_r_review_summary(data):
                emit.emit(
                    "info",
                    stage="r_review_summary",
                    message=f"used sidecar summary {sidecar.name}",
                )
                return data
        except json.JSONDecodeError:
            pass
    text = _read(report, 60_000)
    prompt = f"""Summarize this R review report using the structured output schema.

Count Critical, High, Medium, and Low findings. Set requires_rerun true if any
Critical or High issue remains.

Budget guidance: {budget.rigor_hint}

R REVIEW REPORT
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
            stage="r_review_summary",
            profile="structured_reasoning",
        )
    except Exception as e:
        emit.emit("info", stage="r_review_summary", message=f"structured R review summary failed: {e}")
        return _heuristic_r_review_summary(text)


def _newest_review_summary_sidecar(workspace: Path, report: Path) -> Path | None:
    candidates = sorted(
        (workspace / "quality_reports").glob("r_review_summary*.json"),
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
) -> None:
    scripts = _analysis_scripts(workspace) if status == "ok" else []
    outputs = _output_files(workspace) if status == "ok" else []
    script_paths = [p.relative_to(workspace).as_posix() for p in scripts]
    output_paths = [p.relative_to(workspace).as_posix() for p in outputs]
    artifacts = [
        *[ArtifactRef(path=path, kind="script", required=True) for path in script_paths],
        *[ArtifactRef(path=path, kind=_artifact_kind(path), required=status == "ok") for path in output_paths],
    ]
    if status == "ok" and (workspace / "output" / "diagnostics" / "analysis_exec.log").exists():
        artifacts.append(ArtifactRef(path="output/diagnostics/analysis_exec.log", kind="log", required=False))
    provenance_path = "output/analysis/data_provenance.json" if (workspace / "output" / "analysis" / "data_provenance.json").exists() and status == "ok" else None
    sidecar = SidecarEnvelope(
        sidecar_type="analysis_manifest",
        stage="analysis_loop",
        status=status,
        summary=f"Analysis rounds run: {state.analysis_rounds_run}; outputs: {len(output_paths)}.",
        artifacts=artifacts,
        caveats=caveats,
        metrics={
            "analysis_rounds_run": state.analysis_rounds_run,
            "r_review_critical_count": state.r_review_critical_count,
            "r_review_high_count": state.r_review_high_count,
            "output_count": len(output_paths),
        },
        payload={
            "language": state.analysis_language,
            "execution_status": status,
            "empirical_data_policy": "real_data_only",
            "promoted_from_staging": status == "ok",
            "provenance_path": provenance_path,
            "rejected_artifacts": rejected_artifacts or [],
            "scripts": script_paths,
            "run_script": _run_script_rel(workspace) if status == "ok" else None,
            "tables": [p for p in output_paths if p.startswith("output/tables/")],
            "figures": [p for p in output_paths if p.startswith("output/figures/")],
            "diagnostics": [p for p in output_paths if p.startswith("output/diagnostics/")],
            "model_files": [p for p in output_paths if p.startswith("output/analysis/")],
            "r_review_reports": state.r_review_report_paths,
            "limitations": caveats,
        },
    )
    path = write_validated_sidecar(workspace, sidecar, emit=emit)
    state.sidecar_paths["analysis_manifest"] = str(path.relative_to(workspace))
    state.validation_status = sidecar.validation.get("status")


def _write_r_review_manifest(
    state: RunState,
    workspace: Path,
    emit: EventEmitter,
    report: Path,
    summary: dict,
    round_idx: int,
) -> None:
    rel = report.relative_to(workspace).as_posix()
    sidecar = SidecarEnvelope(
        sidecar_type="r_review_manifest",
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
            "requires_rerun": bool(summary.get("requires_rerun")),
            "issues": summary.get("issues", []),
            "reasoning": summary.get("reasoning") or summary.get("summary"),
            "report_path": rel,
        },
    )
    path = write_validated_sidecar(workspace, sidecar, emit=emit)
    state.sidecar_paths[f"r_review_manifest_round_{round_idx}"] = str(path.relative_to(workspace))
    state.validation_status = sidecar.validation.get("status")


def _verify_analysis_outputs(
    workspace: Path,
    before_scripts: dict[Path, int],
    before_outputs: dict[Path, int],
    *,
    require_regenerated: bool,
) -> None:
    scripts = _analysis_scripts(workspace)
    outputs = _output_files(workspace)
    if not scripts:
        raise RuntimeError("data-analysis produced no R scripts under scripts/R/")
    if not outputs:
        raise RuntimeError("data-analysis produced no files under output/")
    if require_regenerated:
        changed_scripts = _changed_after(scripts, before_scripts)
        changed_outputs = _changed_after(outputs, before_outputs)
        if not changed_scripts:
            raise RuntimeError("data-analysis did not regenerate any R scripts")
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
        *sorted((workspace / "scripts" / "R").glob("*.R")),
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
    if "rscript not found" in lower:
        return "r_dependency_missing"
    if "analysis execution exited" in lower:
        return "r_exec_failure"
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
        "reasoning": "Heuristic severity counts from the R review report.",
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


def _analysis_scripts(workspace: Path) -> list[Path]:
    return [
        path
        for path in sorted((workspace / "scripts" / "R").glob("*.R"))
        if path.name != "00_engine_contract.R"
    ]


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
    if rel_path.startswith("output/tables/"):
        return "table"
    if rel_path.startswith("output/figures/"):
        return "figure"
    if rel_path.startswith("output/diagnostics/"):
        return "diagnostic"
    if rel_path.startswith("output/analysis/"):
        return "model"
    return "file"


def _run_script_rel(workspace: Path) -> str | None:
    try:
        return _select_run_script(workspace).relative_to(workspace).as_posix()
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
