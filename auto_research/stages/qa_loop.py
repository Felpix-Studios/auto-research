"""Stage 10 — manuscript_review_loop with bounded data/analysis backtracking."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

from auto_research.claude_runner import TransientStageError
from auto_research.context_builder import PromptBuilder, build_context_packet, sidecar_hash
from auto_research.prompt_policy import ARTIFACT_FIRST_SUFFIX, stage_output_contract
from auto_research.schemas import REVIEW_TRIAGE_SCHEMA
from auto_research.sidecars import ArtifactRef, SidecarEnvelope
from auto_research.stage_policy import runner_kwargs
from auto_research.stages import analysis, data_acquirer, data_resolver
from auto_research.validators import emit_report_budget_warnings, write_validated_sidecar

if TYPE_CHECKING:
    from auto_research.budget import BudgetConfig
    from auto_research.claude_runner import ClaudeRunner
    from auto_research.events import EventEmitter
    from auto_research.state import RunState


REVISE_SUFFIX = (
    "Apply ALL proposed revisions without asking. Do NOT stop for confirmation. "
    "Edit the manuscript in place and write a revision_summary_<paper-name>.md."
)


def run(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
) -> RunState:
    workspace = Path(state.workspace_path)
    if not state.manuscript_path:
        raise RuntimeError("no manuscript_path in state; draft stage incomplete")
    paper_rel = state.manuscript_path

    score: int | None = state.quality_gate_score
    fatal: int | None = state.fatal_flaws_count
    qa_state = _read_qa_state(workspace)
    threshold = int(getattr(budget, "qa_score_threshold", 90) or 90)
    max_attempts = int(getattr(budget, "qa_max_attempts", getattr(budget, "qa_rounds", 1)) or 1)

    last_action_was_revise = False
    last_triage: dict | None = None
    round_idx = 0

    while round_idx < max_attempts:
        round_idx += 1
        current_hashes = _current_hashes(workspace, state)
        if round_idx > 1 and _unchanged_since_last_review(qa_state, current_hashes):
            _record_qa_state(workspace, qa_state, round_idx, current_hashes, stop_reason="inputs_unchanged")
            emit.emit(
                "info",
                stage="manuscript_review_loop",
                message="review inputs unchanged since previous round; skipping remaining review loop",
            )
            last_action_was_revise = False
            break

        qg_result = _run_quality_gate(runner, emit, workspace, paper_rel, round_idx)
        if len(qg_result) == 2:
            qg_report, parsed_score = qg_result
            qg_fatal = _parse_fatal_flaws(qg_report)
        else:
            qg_report, parsed_score, qg_fatal = qg_result
        if parsed_score is not None:
            score = parsed_score
        if qg_fatal is not None:
            fatal = max(fatal or 0, qg_fatal)
        quality_gate_requires_revision = _quality_gate_requires_revision(parsed_score, qg_fatal, threshold)

        review_path, parsed_fatal = _run_review_paper(runner, emit, workspace, paper_rel, round_idx)
        if parsed_fatal is not None:
            fatal = max(fatal or 0, parsed_fatal)

        triage = _triage_review(
            runner,
            emit,
            workspace,
            qg_report,
            review_path,
            round_idx=round_idx,
            parsed_score=score,
            parsed_fatal=fatal,
        )
        score = _valid_score(triage.get("quality_score"), score)
        fatal = _valid_count(triage.get("fatal_flaws_count"), fatal)
        if quality_gate_requires_revision:
            triage["revision_needed"] = True
            if qg_fatal and qg_fatal > 0:
                triage["fatal_flaws_count"] = max(_valid_count(triage.get("fatal_flaws_count"), 0) or 0, qg_fatal)
                fatal = _valid_count(triage.get("fatal_flaws_count"), fatal)
        revision_source = _select_revision_source(
            qg_report, review_path, triage, parsed_score=parsed_score, qg_fatal=qg_fatal, threshold=threshold
        )

        state.qa_rounds_run = round_idx
        state.quality_gate_score = score
        state.fatal_flaws_count = fatal
        current_hashes = _current_hashes(workspace, state)
        _write_review_manifest(state, workspace, emit, qg_report, review_path, triage, round_idx)
        last_triage = triage
        last_action_was_revise = False

        emit.emit(
            "qa_iteration",
            stage="manuscript_review_loop",
            round=round_idx,
            score=score,
            fatal_flaws=fatal,
            threshold=threshold,
            requires_new_data=bool(triage.get("requires_new_data")),
            requires_new_analysis=bool(triage.get("requires_new_analysis")),
        )

        if not quality_gate_requires_revision and score is not None and score >= threshold and fatal == 0:
            _record_qa_state(workspace, qa_state, round_idx, current_hashes, triage=triage, stop_reason="quality_converged")
            emit.emit("info", stage="manuscript_review_loop", message=f"review loop converged at round {round_idx}")
            # State is already up-to-date with the post-QG measurement, but per
            # the plan §B2 we still run one terminal verification pass for
            # uniform telemetry (and to catch any flaw missed in this round's
            # report).
            break

        needs_backtrack = bool(triage.get("requires_new_data")) or bool(triage.get("requires_new_analysis"))
        if round_idx >= 1 and triage.get("revision_needed") is False and not needs_backtrack:
            _record_qa_state(workspace, qa_state, round_idx, current_hashes, triage=triage, stop_reason="revision_not_needed")
            emit.emit("info", stage="manuscript_review_loop", message="review triage says no revision needed; stopping loop")
            break

        state = _maybe_backtrack(
            state,
            runner,
            budget,
            emit,
            workspace,
            revision_source,
            requires_new_data=bool(triage.get("requires_new_data")),
            requires_new_analysis=bool(triage.get("requires_new_analysis")),
            round_idx=round_idx,
        )

        if revision_source is None:
            artifact = _write_missing_revision_source_caveat(workspace, round_idx)
            _record_qa_state(workspace, qa_state, round_idx, current_hashes, triage=triage, stop_reason="missing_review_report")
            emit.emit(
                "stage_degraded",
                stage="manuscript_review_loop",
                degradation_reason="missing_revision_source",
                output_files=[str(artifact.relative_to(workspace))],
            )
            emit.emit("info", stage="manuscript_review_loop", message="no paper_review_*.md or quality_gate_*.md to feed /revise-paper; stopping loop")
            break

        if review_path is None and revision_source == qg_report:
            emit.emit(
                "stage_recovered",
                stage="manuscript_review_loop",
                reason="review_report_missing_using_quality_gate",
                output_files=[revision_source.relative_to(workspace).as_posix()],
            )
            if quality_gate_requires_revision:
                emit.emit(
                    "info",
                    stage="manuscript_review_loop",
                    message="Quality gate found fatal flaws or low score; repairing from quality-gate report",
                    output_files=[revision_source.relative_to(workspace).as_posix()],
                )

        rel = revision_source.relative_to(workspace)
        before_revision_hash = _file_hash(workspace / paper_rel)
        before_revision_reports = _snapshot(workspace, "quality_reports/revision_summary_*.md")
        rev_builder = PromptBuilder(stage="revise_paper", workspace=workspace, emit=emit)
        rev_builder.add_instruction(
            "revise_paper_contract",
            f"/revise-paper {rel}\n\n{REVISE_SUFFIX}\n\n{ARTIFACT_FIRST_SUFFIX}{stage_output_contract('revise_paper')}",
            required=True,
        )
        rev_builder.add_context_packet(build_context_packet(workspace, "revise_paper", emit=emit))
        rev_builder.add_user_context()
        rev_prompt = rev_builder.render()
        rev = runner.run(
            rev_prompt,
            workspace,
            emit=emit,
            stage=f"revise_paper_r{round_idx}",
            **runner_kwargs("revise_paper"),
        )
        if rev.exit_code != 0:
            after_revision_hash = _file_hash(workspace / paper_rel)
            if before_revision_hash and before_revision_hash != after_revision_hash:
                recovered = _write_recovered_revision_summary(workspace, round_idx, rel.as_posix(), rev)
                emit.emit(
                    "stage_recovered",
                    stage=f"revise_paper_r{round_idx}",
                    reason="revision_summary_recovered_from_manuscript_changes",
                    output_files=[str(recovered.relative_to(workspace))],
                )
            else:
                artifact = _write_failed_revision_caveat(workspace, round_idx, rel.as_posix(), rev)
                emit.emit(
                    "stage_degraded",
                    stage=f"revise_paper_r{round_idx}",
                    degradation_reason="revise_paper_failed_without_manuscript_change",
                    transient_class=rev.transient_class,
                    output_files=[str(artifact.relative_to(workspace))],
                )
            emit.emit("info", stage=f"revise_paper_r{round_idx}", message=f"revise_paper exited {rev.exit_code}; continuing with recorded caveats")
        emit_report_budget_warnings(
            workspace,
            emit,
            "revise_paper",
            _newest_after(workspace, "quality_reports/revision_summary_*.md", before_revision_reports),
        )
        after_revision_hash = _file_hash(workspace / paper_rel)
        if before_revision_hash and before_revision_hash == after_revision_hash:
            artifact = _write_noop_revision_caveat(workspace, round_idx, rel.as_posix())
            _record_qa_state(workspace, qa_state, round_idx, _current_hashes(workspace, state), triage=triage, stop_reason="revision_noop")
            emit.emit(
                "info",
                stage="manuscript_review_loop",
                message="revise-paper did not change the manuscript; stopping review loop with caveat",
                output_files=[str(artifact.relative_to(workspace))],
            )
            last_action_was_revise = False
            break
        _record_qa_state(workspace, qa_state, round_idx, _current_hashes(workspace, state), triage=triage)
        last_action_was_revise = True

        if round_idx >= max_attempts:
            _record_qa_state(workspace, qa_state, round_idx, _current_hashes(workspace, state), triage=triage, stop_reason="max_attempts")
            emit.emit(
                "info",
                stage="manuscript_review_loop",
                message=(
                    f"review loop hit max attempts ({max_attempts}) without converging "
                    f"(score={score}, fatal={fatal}, threshold={threshold}); "
                    "running final verification pass"
                ),
            )
            # Fall through to the final verification below.

    # Mandatory final verification pass — always update state with the latest
    # manuscript's QG score and fatal-flaw count, even if convergence was
    # already declared. See plan §B2.
    state = _run_final_verification(
        state,
        runner,
        budget,
        emit,
        workspace,
        paper_rel,
        last_triage=last_triage,
        last_action_was_revise=last_action_was_revise,
        max_attempt=round_idx if round_idx > 0 else 1,
    )
    return state


def _run_final_verification(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
    workspace: Path,
    paper_rel: str,
    *,
    last_triage: dict | None,
    last_action_was_revise: bool,
    max_attempt: int,
) -> RunState:
    """Re-measure QG score + fatal flaws on the current manuscript.

    Always runs after the main loop, regardless of how the loop exited. This
    guarantees state.quality_gate_score and state.fatal_flaws_count reflect the
    latest revision rather than a pre-revision snapshot.
    """
    threshold = int(getattr(budget, "qa_score_threshold", 90) or 90)
    final_round_label = max_attempt + 1 if last_action_was_revise else max_attempt

    qg_result = _run_quality_gate(runner, emit, workspace, paper_rel, final_round_label)
    if len(qg_result) == 2:
        qg_report, parsed_score = qg_result
        qg_fatal = _parse_fatal_flaws(qg_report)
    else:
        qg_report, parsed_score, qg_fatal = qg_result
    review_path, parsed_fatal = _run_review_paper(runner, emit, workspace, paper_rel, final_round_label)

    score = parsed_score if parsed_score is not None else state.quality_gate_score
    fatal = max(parsed_fatal or 0, qg_fatal or 0) if (parsed_fatal is not None or qg_fatal is not None) else state.fatal_flaws_count

    triage = _triage_review(
        runner,
        emit,
        workspace,
        qg_report,
        review_path,
        round_idx=final_round_label,
        parsed_score=score,
        parsed_fatal=fatal,
    )
    score = _valid_score(triage.get("quality_score"), score)
    fatal = _valid_count(triage.get("fatal_flaws_count"), fatal)

    state.quality_gate_score = score
    state.fatal_flaws_count = fatal
    _write_review_manifest(state, workspace, emit, qg_report, review_path, triage, final_round_label)

    qa_state = _read_qa_state(workspace)
    # Pass stop_reason=None so the top-level "why did the loop stop" reason
    # (e.g. "quality_converged", "max_attempts") set by the main loop is
    # preserved. The final verification is a procedural re-measurement, not a
    # stop condition.
    _record_qa_state(
        workspace,
        qa_state,
        final_round_label,
        _current_hashes(workspace, state),
        triage=triage,
        stop_reason=None,
    )

    emit.emit(
        "qa_iteration",
        stage="manuscript_review_loop",
        round=final_round_label,
        score=score,
        fatal_flaws=fatal,
        threshold=threshold,
        requires_new_data=bool(triage.get("requires_new_data")),
        requires_new_analysis=bool(triage.get("requires_new_analysis")),
        final_verification=True,
    )
    emit.emit(
        "info",
        stage="manuscript_review_loop",
        message=(
            f"final verification complete: score={score}, fatal_flaws={fatal}, threshold={threshold}"
        ),
    )
    return state


def _run_quality_gate(
    runner: ClaudeRunner,
    emit: EventEmitter,
    workspace: Path,
    paper_rel: str,
    round_idx: int,
) -> tuple[Path | None, int | None, int | None]:
    builder = PromptBuilder(stage="quality_gate", workspace=workspace, emit=emit)
    builder.add_instruction(
        "quality_gate_contract",
        f"/quality-gate {paper_rel}\n\n{ARTIFACT_FIRST_SUFFIX}{stage_output_contract('quality_gate')}",
        required=True,
    )
    builder.add_context_packet(build_context_packet(workspace, "quality_gate", emit=emit))
    builder.add_user_context()
    qg_prompt = builder.render()
    qg_before = _snapshot(workspace, "quality_reports/quality_gate_*.md")
    qg = runner.run(qg_prompt, workspace, emit=emit, stage=f"quality_gate_r{round_idx}", **runner_kwargs("quality_gate"))
    if qg.exit_code != 0:
        emit.emit("info", stage=f"quality_gate_r{round_idx}", message=f"quality_gate exited {qg.exit_code}; continuing")
    qg_report = _newest_after(workspace, "quality_reports/quality_gate_*.md", qg_before)
    emit_report_budget_warnings(workspace, emit, "quality_gate", qg_report)
    return qg_report, _parse_score(qg_report), _parse_fatal_flaws(qg_report)


def _run_review_paper(
    runner: ClaudeRunner,
    emit: EventEmitter,
    workspace: Path,
    paper_rel: str,
    round_idx: int,
) -> tuple[Path | None, int | None]:
    builder = PromptBuilder(stage="review_paper", workspace=workspace, emit=emit)
    builder.add_instruction(
        "review_paper_contract",
        (
            f"/review-paper {paper_rel}\n\n"
            "Use the compact factual guardrails below to check support for claims without treating project history as a substitute for reading the manuscript.\n"
            f"Also write `quality_reports/review_triage_round_{round_idx}.json` with keys "
            "quality_score, fatal_flaws_count, requires_new_data, requires_new_analysis, "
            "revision_needed, caveats, and reasoning.\n\n"
            f"{ARTIFACT_FIRST_SUFFIX}{stage_output_contract('review_paper')}"
        ),
        required=True,
    )
    builder.add_context_packet(build_context_packet(workspace, "review_paper", emit=emit))
    builder.add_user_context()
    rv_prompt = builder.render()
    rv_before = _snapshot(workspace, "quality_reports/paper_review_*.md")
    rv = runner.run(
        rv_prompt,
        workspace,
        emit=emit,
        stage=f"review_paper_r{round_idx}",
        **runner_kwargs("review_paper"),
    )
    if rv.exit_code != 0:
        emit.emit("info", stage=f"review_paper_r{round_idx}", message=f"review_paper exited {rv.exit_code}; continuing")
    review_path = _newest_after(workspace, "quality_reports/paper_review_*.md", rv_before)
    emit_report_budget_warnings(workspace, emit, "review_paper", review_path)
    return review_path, _parse_fatal_flaws(review_path)


def _triage_review(
    runner: ClaudeRunner,
    emit: EventEmitter,
    workspace: Path,
    qg_report: Path | None,
    review_path: Path | None,
    *,
    round_idx: int,
    parsed_score: int | None,
    parsed_fatal: int | None,
) -> dict:
    sidecar = _newest_review_triage_sidecar(workspace, round_idx, qg_report, review_path)
    if sidecar is not None:
        try:
            data = json.loads(sidecar.read_text(errors="replace"))
            if _valid_review_triage(data):
                emit.emit(
                    "info",
                    stage="review_triage",
                    message=f"used sidecar triage {sidecar.name}",
                )
                return data
        except json.JSONDecodeError:
            pass
    qg_text = _read(qg_report, 12_000)
    review_text = _read(review_path, 20_000)
    prompt = f"""Triage this manuscript review round using the structured output schema.

Extract:
- quality_score
- fatal_flaws_count
- whether the review requires new/more data
- whether it requires new analyses or reruns
- whether ordinary manuscript revision is needed
- caveats and reasoning

QUALITY GATE REPORT
---
{qg_text}
---

PAPER REVIEW REPORT
---
{review_text}
---
"""
    try:
        return runner.run_json(
            prompt,
            workspace,
            schema=REVIEW_TRIAGE_SCHEMA,
            emit=emit,
            stage="review_triage",
            profile="structured_reasoning",
        )
    except Exception as e:
        emit.emit("info", stage="review_triage", message=f"structured review triage failed: {e}")
        return _heuristic_triage(review_text, parsed_score, parsed_fatal)


def _newest_review_triage_sidecar(
    workspace: Path,
    round_idx: int,
    qg_report: Path | None,
    review_path: Path | None,
) -> Path | None:
    candidate = workspace / "quality_reports" / f"review_triage_round_{round_idx}.json"
    if not candidate.exists():
        return None
    source = review_path or qg_report
    if source is not None and candidate.stat().st_mtime_ns < source.stat().st_mtime_ns:
        return None
    return candidate


def _valid_review_triage(data: object) -> bool:
    if not isinstance(data, dict):
        return False
    required = {
        "quality_score",
        "fatal_flaws_count",
        "requires_new_data",
        "requires_new_analysis",
        "revision_needed",
        "caveats",
        "reasoning",
    }
    if not required.issubset(data):
        return False
    return isinstance(data["requires_new_data"], bool) and isinstance(
        data["requires_new_analysis"], bool
    )


def _maybe_backtrack(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
    workspace: Path,
    review_path: Path | None,
    *,
    requires_new_data: bool,
    requires_new_analysis: bool,
    round_idx: int,
) -> RunState:
    if not (requires_new_data or requires_new_analysis):
        return state

    if state.research_track == "empirical":
        return _empirical_backtrack_until_clean(
            state,
            runner,
            budget,
            emit,
            workspace,
            review_text=_read(review_path, 8_000),
            requires_new_data=requires_new_data,
            requires_new_analysis=requires_new_analysis,
            round_idx=round_idx,
        )

    allowed = _max_data_backtracks(budget)
    review_text = _read(review_path, 8_000)
    if state.data_backtracks_run >= allowed:
        artifact = _write_deferred_backtrack(workspace, round_idx, review_text, allowed)
        _write_backtrack_outcome(
            workspace,
            emit,
            round_idx,
            status="deferred",
            message="budget did not allow another backtrack",
            artifact=artifact,
        )
        emit.emit(
            "info",
            stage="manuscript_review_loop",
            message="review requested data/analysis backtracking, but budget does not allow more backtracks",
        )
        return state

    state.data_backtracks_run += 1
    emit.emit(
        "info",
        stage="manuscript_review_loop",
        message=f"running data/analysis backtrack {state.data_backtracks_run}/{allowed}",
    )

    before_data_hash = sidecar_hash(workspace, "data_selection_manifest")
    before_analysis_hash = sidecar_hash(workspace, "analysis_manifest")
    try:
        if requires_new_data:
            state = data_acquirer.run(
                state,
                runner,
                budget,
                emit,
                extra_context=review_text,
                backtrack=True,
            )
            after_data_hash = sidecar_hash(workspace, "data_selection_manifest")
            if after_data_hash and before_data_hash == after_data_hash:
                emit.emit(
                    "info",
                    stage="manuscript_review_loop",
                    message="data backtrack produced unchanged data selection",
                )
            state = data_resolver.run(state, runner, budget, emit)
        if not state.used_theoretical_fallback and (requires_new_data or requires_new_analysis):
            state = analysis.run(
                state,
                runner,
                budget,
                emit,
                extra_context=review_text,
                backtrack=True,
            )
            after_analysis_hash = sidecar_hash(workspace, "analysis_manifest")
            if after_analysis_hash and before_analysis_hash == after_analysis_hash:
                emit.emit(
                    "info",
                    stage="manuscript_review_loop",
                    message="analysis backtrack produced unchanged analysis manifest",
                )
    except TransientStageError as e:
        artifact = _write_failed_backtrack(workspace, round_idx, review_text, allowed, e)
        _write_backtrack_outcome(
            workspace,
            emit,
            round_idx,
            status="transient_failed",
            message=f"{e.stage} failed transiently: {e.transient_class}",
            artifact=artifact,
            transient_class=e.transient_class,
        )
        emit.emit(
            "stage_degraded",
            stage="manuscript_review_loop",
            degradation_reason="backtrack_transient_failure",
            transient_class=e.transient_class,
            output_files=[str(artifact.relative_to(workspace))],
        )
        emit.emit(
            "info",
            stage="manuscript_review_loop",
            message=(
                "review requested data/analysis backtracking, but the backtrack failed "
                f"transiently ({e.transient_class}); proceeding with caveats"
            ),
            output_files=[str(artifact.relative_to(workspace))],
        )
    return state


def _empirical_backtrack_until_clean(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
    workspace: Path,
    *,
    review_text: str,
    requires_new_data: bool,
    requires_new_analysis: bool,
    round_idx: int,
) -> RunState:
    loops = 0
    limit = _empirical_retry_loop_limit()
    extra_context = review_text
    while True:
        loops += 1
        if limit is not None and loops > limit:
            reason = (
                f"empirical QA backtrack reached retry limit ({limit}) "
                "without clean real-data analysis"
            )
            artifact = _write_deferred_backtrack(workspace, round_idx, review_text, limit)
            _write_backtrack_outcome(
                workspace,
                emit,
                round_idx,
                status="retry_limit_continuing_with_caveats",
                message=reason,
                artifact=artifact,
            )
            analysis.write_empirical_continuation_manifest(
                state,
                workspace,
                emit,
                reason=reason,
                failure_class="qa_backtrack_retry_limit",
            )
            emit.emit(
                "stage_degraded",
                stage="manuscript_review_loop",
                degradation_reason="empirical_backtrack_retry_limit_continuing_with_caveats",
                output_files=[str(artifact.relative_to(workspace))],
                message=reason,
            )
            return state
        state.data_backtracks_run += 1
        emit.emit(
            "info",
            stage="manuscript_review_loop",
            message=f"running empirical real-data backtrack {state.data_backtracks_run}",
        )
        try:
            if requires_new_data or not state.real_data_verified:
                state = data_acquirer.run(
                    state,
                    runner,
                    budget,
                    emit,
                    extra_context=extra_context,
                    backtrack=True,
                )
                state = data_resolver.run(state, runner, budget, emit)
            if requires_new_data or requires_new_analysis or state.real_data_verified:
                state = analysis.run(
                    state,
                    runner,
                    budget,
                    emit,
                    extra_context=extra_context,
                    backtrack=True,
                )
        except TransientStageError as e:
            artifact = _write_failed_backtrack(workspace, round_idx, review_text, _max_data_backtracks(budget), e)
            _write_backtrack_outcome(
                workspace,
                emit,
                round_idx,
                status="transient_failed",
                message=f"{e.stage} failed transiently: {e.transient_class}",
                artifact=artifact,
                transient_class=e.transient_class,
            )
            emit.emit(
                "stage_degraded",
                stage="manuscript_review_loop",
                degradation_reason="backtrack_transient_failure",
                transient_class=e.transient_class,
                output_files=[str(artifact.relative_to(workspace))],
            )
            return state
        if state.analysis_rounds_run > 0 and (
            analysis.analysis_manifest_ok(workspace)
            or analysis.analysis_manifest_allows_draft(workspace)
        ):
            return state
        requires_new_data = True
        requires_new_analysis = True
        extra_context = (
            "The prior empirical backtrack did not produce a clean real-data analysis. "
            "Retry with a fresh complete external real-data source group. Do not use "
            "synthetic, simulated, placeholder, fabricated, model-generated, or internally "
            "generated empirical observations.\n\n"
            + _read(workspace / "quality_reports" / "sidecars" / "data_access_manifest.json", 4000)
            + "\n\n"
            + _read(workspace / "quality_reports" / "sidecars" / "analysis_manifest.json", 4000)
        )


def _empirical_retry_loop_limit() -> int | None:
    raw = os.environ.get("AUTO_RESEARCH_DATA_RETRY_MAX_LOOPS", "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value > 0 else None


def _write_deferred_backtrack(workspace: Path, round_idx: int, review_text: str, allowed: int) -> Path:
    target = workspace / "quality_reports" / f"backtrack_deferred_round_{round_idx}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "\n".join(
            [
                "# Deferred Data/Analysis Backtrack",
                "",
                f"Allowed backtracks for this budget: {allowed}.",
                "The review requested additional data or analysis, but the budget policy did not allow another backtrack.",
                "",
                "## Review Context",
                "",
                review_text[:4_000],
            ]
        )
    )
    return target


def _write_failed_backtrack(
    workspace: Path,
    round_idx: int,
    review_text: str,
    allowed: int,
    error: TransientStageError,
) -> Path:
    target = workspace / "quality_reports" / f"backtrack_failed_round_{round_idx}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "\n".join(
            [
                "# Failed Data/Analysis Backtrack",
                "",
                f"Allowed backtracks for this budget: {allowed}.",
                f"Backtrack stage: {error.stage}.",
                f"Transient class: {error.transient_class}.",
                f"Claude exit code: {error.result.exit_code}.",
                "",
                "The review requested additional data or analysis, but the backtrack failed "
                "with a transient Claude error. The manuscript review loop continued with "
                "the existing review report and this caveat.",
                "",
                "## Review Context",
                "",
                review_text[:4_000],
            ]
        )
    )
    return target


def _write_backtrack_outcome(
    workspace: Path,
    emit: EventEmitter,
    round_idx: int,
    *,
    status: str,
    message: str,
    artifact: Path,
    transient_class: str | None = None,
) -> None:
    rel = artifact.relative_to(workspace).as_posix()
    sidecar = SidecarEnvelope(
        sidecar_type="backtrack_outcome",
        stage="manuscript_review_loop",
        status=status,
        source_markdown=rel,
        summary=message,
        artifacts=[ArtifactRef(path=rel, kind="caveat", required=True)],
        caveats=[message],
        payload={
            "round": round_idx,
            "status": status,
            "message": message,
            "transient_class": transient_class,
        },
    )
    write_validated_sidecar(workspace, sidecar, emit=emit)


def _write_review_manifest(
    state: RunState,
    workspace: Path,
    emit: EventEmitter,
    qg_report: Path | None,
    review_path: Path | None,
    triage: dict,
    round_idx: int,
) -> None:
    artifacts = []
    qg_rel = qg_report.relative_to(workspace).as_posix() if qg_report else None
    review_rel = review_path.relative_to(workspace).as_posix() if review_path else None
    if qg_rel:
        artifacts.append(ArtifactRef(path=qg_rel, kind="quality_gate", required=False))
    if review_rel:
        artifacts.append(ArtifactRef(path=review_rel, kind="paper_review", required=False))
    status = "degraded" if qg_rel and not review_rel else "ok"
    sidecar = SidecarEnvelope(
        sidecar_type="review_manifest",
        stage="manuscript_review_loop",
        status=status,
        source_markdown=review_rel or qg_rel,
        summary=str(triage.get("reasoning") or "")[:500],
        artifacts=artifacts,
        caveats=[str(c) for c in triage.get("caveats", []) or []],
        metrics={
            "quality_score": state.quality_gate_score,
            "fatal_flaws_count": state.fatal_flaws_count,
        },
        payload={
            "round": round_idx,
            "quality_score": state.quality_gate_score,
            "fatal_flaws_count": state.fatal_flaws_count,
            "revision_needed": bool(triage.get("revision_needed")),
            "requires_new_data": bool(triage.get("requires_new_data")),
            "requires_new_analysis": bool(triage.get("requires_new_analysis")),
            "caveats": triage.get("caveats", []),
            "reasoning": triage.get("reasoning"),
            "quality_gate_report": qg_rel,
            "paper_review_report": review_rel,
        },
    )
    path = write_validated_sidecar(workspace, sidecar, emit=emit)
    state.sidecar_paths[f"review_manifest_round_{round_idx}"] = str(path.relative_to(workspace))
    state.validation_status = sidecar.validation.get("status")


def _qa_state_path(workspace: Path) -> Path:
    return workspace / "quality_reports" / "sidecars" / "qa_state.json"


def _read_qa_state(workspace: Path) -> dict:
    path = _qa_state_path(workspace)
    if not path.exists():
        return {"schema_version": 1, "rounds": []}
    try:
        data = json.loads(path.read_text(errors="replace"))
    except json.JSONDecodeError:
        return {"schema_version": 1, "rounds": []}
    return data if isinstance(data, dict) else {"schema_version": 1, "rounds": []}


def _record_qa_state(
    workspace: Path,
    qa_state: dict,
    round_idx: int,
    hashes: dict,
    *,
    triage: dict | None = None,
    stop_reason: str | None = None,
) -> None:
    qa_state.setdefault("schema_version", 1)
    rounds = qa_state.setdefault("rounds", [])
    if not isinstance(rounds, list):
        qa_state["rounds"] = rounds = []
    record = {
        "round": round_idx,
        **hashes,
        "review_decision": triage or {},
        "stop_reason": stop_reason,
    }
    rounds[:] = [item for item in rounds if not isinstance(item, dict) or item.get("round") != round_idx]
    rounds.append(record)
    if stop_reason:
        qa_state["stop_reason"] = stop_reason
    target = _qa_state_path(workspace)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(qa_state, indent=2, sort_keys=True) + "\n")


def _current_hashes(workspace: Path, state: RunState) -> dict:
    return {
        "manuscript_hash": _file_hash(workspace / state.manuscript_path) if state.manuscript_path else "",
        "analysis_manifest_hash": sidecar_hash(workspace, "analysis_manifest"),
        "data_selection_manifest_hash": sidecar_hash(workspace, "data_selection_manifest"),
    }


def _unchanged_since_last_review(qa_state: dict, hashes: dict) -> bool:
    rounds = qa_state.get("rounds")
    if not isinstance(rounds, list) or not rounds:
        return False
    previous = next((item for item in reversed(rounds) if isinstance(item, dict)), None)
    if previous is None:
        return False
    return all(previous.get(key) == hashes.get(key) and hashes.get(key) for key in hashes)


def _file_hash(path: Path) -> str:
    if not path.exists() or not path.is_file():
        return ""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_noop_revision_caveat(workspace: Path, round_idx: int, review_rel: str) -> Path:
    target = workspace / "quality_reports" / f"revision_noop_round_{round_idx}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "\n".join(
            [
                "# No-op Manuscript Revision",
                "",
                f"Review report: `{review_rel}`",
                "",
                "The revise-paper step completed but did not change the manuscript. "
                "The review loop stopped to avoid spending another full round on unchanged inputs.",
            ]
        )
    )
    return target


def _write_missing_revision_source_caveat(workspace: Path, round_idx: int) -> Path:
    target = workspace / "quality_reports" / f"missing_revision_source_round_{round_idx}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "\n".join(
            [
                "# Missing Revision Source",
                "",
                "The manuscript review loop could not find a paper review report or an actionable quality-gate report to feed `/revise-paper`.",
                "The run continued with this caveat instead of treating the QA loop as clean.",
            ]
        )
        + "\n"
    )
    return target


def _write_recovered_revision_summary(workspace: Path, round_idx: int, source_rel: str, result) -> Path:
    target = workspace / "quality_reports" / f"revision_summary_recovered_round_{round_idx}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "\n".join(
            [
                "# Recovered Revision Summary",
                "",
                f"Source report: `{source_rel}`",
                f"Claude exit code: `{result.exit_code}`",
                f"Transient class: `{result.transient_class or 'none'}`",
                "",
                "Claude changed the manuscript but did not produce the requested revision summary before exiting. "
                "AutoResearch recovered this summary deterministically from the manuscript hash change.",
            ]
        )
        + "\n"
    )
    return target


def _write_failed_revision_caveat(workspace: Path, round_idx: int, source_rel: str, result) -> Path:
    target = workspace / "quality_reports" / f"revision_failed_round_{round_idx}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "\n".join(
            [
                "# Failed Manuscript Revision",
                "",
                f"Source report: `{source_rel}`",
                f"Claude exit code: `{result.exit_code}`",
                f"Transient class: `{result.transient_class or 'none'}`",
                "",
                "The revise-paper step failed and did not change the manuscript. "
                "The unresolved review issues remain caveated.",
            ]
        )
        + "\n"
    )
    return target


def _max_data_backtracks(budget: BudgetConfig) -> int:
    configured = getattr(budget, "data_backtracks", None)
    if configured is not None:
        return max(0, int(configured))
    name = budget.name.lower()
    if name == "low":
        return 0
    if name == "medium":
        return 1
    return 2


def _valid_score(value: object, fallback: int | None) -> int | None:
    try:
        score = int(value)
    except (TypeError, ValueError):
        return fallback
    return score if 0 <= score <= 100 else fallback


def _valid_count(value: object, fallback: int | None) -> int | None:
    try:
        count = int(value)
    except (TypeError, ValueError):
        return fallback
    return count if count >= 0 else fallback


def _quality_gate_requires_revision(score: int | None, fatal: int | None, threshold: int = 90) -> bool:
    return (score is not None and score < threshold) or (fatal is not None and fatal > 0)


def _select_revision_source(
    qg_report: Path | None,
    review_path: Path | None,
    triage: dict,
    *,
    parsed_score: int | None,
    qg_fatal: int | None,
    threshold: int = 90,
) -> Path | None:
    if review_path is not None:
        return review_path
    if qg_report is not None and (
        _quality_gate_requires_revision(parsed_score, qg_fatal, threshold)
        or bool(triage.get("revision_needed"))
    ):
        return qg_report
    return None


def _heuristic_triage(review_text: str, score: int | None, fatal: int | None) -> dict:
    lower = review_text.lower()
    requires_new_data = any(
        phrase in lower
        for phrase in (
            "new data",
            "more data",
            "additional data",
            "better data",
            "find data",
            "dataset",
            "data source",
        )
    )
    requires_new_analysis = any(
        phrase in lower
        for phrase in (
            "new analysis",
            "additional analysis",
            "rerun",
            "re-run",
            "robustness",
            "specification",
            "estimate",
        )
    )
    return {
        "quality_score": score if score is not None else 0,
        "fatal_flaws_count": fatal if fatal is not None else 0,
        "requires_new_data": requires_new_data,
        "requires_new_analysis": requires_new_analysis,
        "revision_needed": True,
        "caveats": [],
        "reasoning": "Heuristic triage from review text.",
    }


def _snapshot(workspace: Path, glob: str) -> dict[Path, int]:
    return {p: p.stat().st_mtime_ns for p in workspace.glob(glob)}


def _newest_after(workspace: Path, glob: str, before: dict[Path, int]) -> Path | None:
    files = sorted(
        [p for p in workspace.glob(glob) if p not in before or p.stat().st_mtime_ns > before[p]],
        key=lambda p: p.stat().st_mtime_ns,
    )
    return files[-1] if files else None


_SCORE_PATTERNS = [
    re.compile(r"\bscore\s*[:=]\s*(\d{1,3})\b", re.IGNORECASE),
    re.compile(r"\bquality\s*score\s*[:=]\s*(\d{1,3})\b", re.IGNORECASE),
    re.compile(r"\b(\d{1,3})\s*/\s*100\b"),
]


def _parse_score(report_path: Path | None) -> int | None:
    text = _read(report_path, 80_000)
    if not text:
        return None
    for pat in _SCORE_PATTERNS:
        m = pat.search(text)
        if m:
            try:
                v = int(m.group(1))
                if 0 <= v <= 100:
                    return v
            except ValueError:
                pass
    return None


def _parse_fatal_flaws(report_path: Path | None) -> int | None:
    text = _read(report_path, 80_000).lower()
    if not text:
        return None
    m = re.search(r"#{1,4}\s*fatal[_\s-]?flaws.*?\n(.+?)(?:\n#{1,4}|\Z)", text, re.DOTALL)
    if not m:
        return 0
    section = m.group(1)
    items = re.findall(r"^\s*(?:[-*]|\d+\.)\s+\S", section, re.MULTILINE)
    if not items and ("none" in section[:200] or "n/a" in section[:200]):
        return 0
    return len(items)


def _read(path: Path | None, limit: int) -> str:
    if path is None or not path.exists():
        return ""
    return path.read_text(errors="replace")[:limit]
