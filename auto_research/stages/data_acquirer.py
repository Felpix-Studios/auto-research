"""Stage 6 — data_finder: invoke /data-finder and decide if analysis is automatable."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

from auto_research.analysis_language import language_label, normalize_analysis_language
from auto_research.claude_runner import require_clean_exit
from auto_research.context_builder import PromptBuilder, build_context_packet
from auto_research.data_sources.ipums_catalog import format_prompt_catalog
from auto_research.json_utils import extract_first_json_object
from auto_research.prompt_policy import ARTIFACT_FIRST_SUFFIX, stage_output_contract
from auto_research.schemas import DATA_SELECTION_SCHEMA
from auto_research.sidecars import ArtifactRef, SidecarEnvelope
from auto_research.stage_policy import runner_kwargs
from auto_research.stages import spec_writer
from auto_research.validators import emit_report_budget_warnings, write_validated_sidecar

if TYPE_CHECKING:
    from auto_research.budget import BudgetConfig
    from auto_research.claude_runner import ClaudeRunner
    from auto_research.events import EventEmitter
    from auto_research.state import RunState


DATA_FINDER_SUFFIX = """Use the latest project spec, preferring `quality_reports/specs/project_spec_*.md`.
Do not ask the user any questions.
Choose conservative defaults when variables are underspecified.
Include:
- a ranked candidate dataset list,
- every required real data source needed for the empirical analysis,
- the recommended path forward,
- access path with URL or local path,
- and a {analysis_language_label} ingest recipe.
Only recommend an empirical path if the data are public and automatable in this workspace.
The selected data must be identification-compatible with the proposed claim.
Explicitly check whether coverage, pre/post periods, treatment timing variation,
comparison groups, outcome measurement, controls, and placebo/diagnostic variables
are sufficient for the proposed empirical strategy. If they are not sufficient for
a causal claim but can support descriptive or exploratory analysis, say so in
`analysis_goal` and `reasoning` instead of overselling the design.
Save the report to `quality_reports/data_exploration_<sanitized_topic>.md`.
Also write the data-selection decision to `quality_reports/data_selection_<sanitized_topic>.json`
with keys matching the structured data-selection schema, including
`analysis_language="{analysis_language}"` and `ingest_recipe`.

CRITICAL: Return only concrete, fully-substituted URLs. Do NOT include `{{year}}`,
`{{quarter}}`, `{{date}}`, `{{yyyy}}`, or any other template-placeholder syntax in
`source_url_or_path`, `fallback_candidates[].url`, or `candidate_datasets[].url`. If a
source publishes one file per year, list each year separately under
`required_sources[]` with its own URL and `required=true`; do not rely on a single
representative URL. Also mirror those URLs under `candidate_datasets[]` when helpful. If
access requires authentication (IPUMS, IRS SOI restricted, etc.), surface that via
`access_type='restricted'` and provide an `ipums_extract_request` or equivalent
connector spec rather than a private URL. Provide at least 3 fallback candidates
whenever possible — the engine will try each in order if the primary fails.
{bounded_contract}
{artifact_suffix}
"""


IPUMS_PROVIDER_GUIDANCE = f"""IPUMS provider handling:
- Consider IPUMS whenever the topic needs census, survey, demographic, labor, migration, health, household, time-use, historical census, GIS boundary, harmonized international microdata, aggregate census tables, or IPUMS supplemental NHGIS assets.
- If IPUMS is selected or used as a fallback, include `source_kind` and an `ipums_extract_request`; do not provide only an IPUMS landing-page URL.
- Use `source_kind="ipums_microdata"` for microdata collections, `source_kind="ipums_nhgis"` for NHGIS aggregate/spatial/supplemental assets, and `source_kind="ipums_ihgis"` for IHGIS aggregate/spatial requests.
- Microdata requests require exact `collection`, exact `samples`, exact `variables`, `dataFormat`/`data_format`, `dataStructure`/`data_structure`, and `description`.
- NHGIS/IHGIS extract requests require the documented dataset/table/geography/time payload fields for their API family. NHGIS supplemental assets may use `supplemental_url`.
- The IPUMS API does not provide all microdata sample IDs or variable mnemonics; gather them from the relevant IPUMS collection metadata/catalog pages before writing the request.

Current IPUMS API collection map:
{format_prompt_catalog()}"""


DATA_FINDER_BOUNDED_CONTRACT = """AutoResearch bounded execution contract:
Treat this as a fast data-decision stage, not an exhaustive dataset landscape review. The goal is to select one public, automatable source for the next analysis stage, or quickly justify fallback.

Fast triage before Explorer fanout:
1. Classify the required data path as exactly one of: named_local_file, named_public_url, public_api, replication_archive, generated_or_api_experiment, conventional_dataset_search, no_automatable_data.
2. If the spec names a local file, URL, API, replication archive, or generated/API experiment, evaluate that path first. Do not run broad Explorer searches unless that path is unusable.
3. If one public, scriptable, identification-compatible source is confirmed, stop discovery and write the final report and JSON decision.

Search bounds:
- Search only categories that match the spec's unit, geography, time period, variables, and empirical strategy.
- Do not choose a source just because it is easy to fetch; it must support the intended diagnostic checks or the claim must be demoted.
- Do not search every canonical category by default.
- Skip CPS/ACS/NHIS/admin/panel/international/satellite/proprietary/RCT sources unless the spec makes that category plausible.
- Assess at most 5 candidate datasets in detail.
- Include at most 3 top candidates and at most 2 rejected candidates.
- Use at most 6 WebSearch calls and 6 WebFetch calls total if possible.
- Prefer direct documentation pages over generic search.
- If no public, automatable path is found after the bounded first pass, do not expand to generic broad search. Mark automatable=false and explain the fallback.

Explorer Task prompt addition:
When dispatching Explorer agents, include this instruction inside each Task prompt:
"Bounded search: do not do an exhaustive category sweep. Use at most 3 WebSearch calls and 2 WebFetch calls. Return immediately after confirming 2 plausible public/automatable candidates or after determining that assigned categories do not match the spec. Skip implausible categories instead of searching them."

Explorer-Critic prompt addition:
When dispatching Explorer-Critic, include this instruction:
"Critique at most 5 candidates. For known issues, rely on existing knowledge unless a top candidate needs verification; use at most 1 WebSearch per top candidate. Do not search limitations for obvious rejected or non-automatable candidates."

Synthetic/generated data handling:
- Never recommend synthetic, simulated, mocked, placeholder, fabricated, model-generated, prompt-generated, or internally generated empirical observations.
- A public API is valid only when it returns external real-world observations from a real provider. APIs that generate observations, model responses, prompts, benchmark stimuli, or synthetic panels are not valid empirical data sources.
- If only generated/simulated data are possible, set `automatable=false` and explain that a real-data source must be found instead.

Checkpoint/output contract:
Before any optional broad exploration, write a "Fast Triage Decision" section in the report. If fast triage yields a usable source or clear fallback, make that the final decision.
Always write quality_reports/data_selection_<sanitized_topic>.json with exactly:
data_available, automatable, best_dataset, access_type, source_url_or_path, analysis_goal, reasoning, and required_sources.
Each `required_sources[]` item must include role, name, access_type, source_kind, url_or_path, required, and optional notes.
Allowed access_type values: public_api, public_download, replication_archive, local_file, restricted, manual, none, unknown.

Credentialed/fallback provider handling:
{ipums_provider_guidance}
- If the primary source is BLS OEWS or another government table/download, set source_kind when known (for example bls_oews or bls_timeseries) and include fallback_candidates when there is a credible alternative.
- Do not recommend synthetic, simulated, placeholder, fabricated, mocked, or generated empirical data as a fallback. If only such data are possible, mark automatable=false.
- For causal designs, prefer sources with enough pre-period observations, credible comparison groups, and variables needed for placebo, balance, or robustness diagnostics. If those diagnostics are structurally impossible, mark the recommended claim strength as exploratory/descriptive in `reasoning`.

Backtrack mode:
If reviewer/backtrack context is present, do not restart general discovery. Reassess only the existing selected source and the specific reviewer concern; search at most 2 targeted alternatives.""".replace(
    "{ipums_provider_guidance}", IPUMS_PROVIDER_GUIDANCE
)


DATA_FINDER_RETRY_PROMPT = """Retry mode: prior data-finder attempt did not produce required artifacts. Do not repeat broad discovery. First inspect any existing traces, checkpoints, data_selection JSON, and data_exploration reports. Then write the missing final artifacts. Use only targeted verification needed to complete the JSON decision."""


DATA_FINDER_RECOVERY_PROMPT = """Recovery mode: complete the required data-selection decision from the project spec, validated sidecars, and any partial trace text. Do not dispatch broad Explorer searches. If a public automatable path is not already clear, write automatable=false with a precise reason and continue honestly."""


DATA_FINDER_BUDGET_GUIDANCE = "Budget guidance for data-finder: prioritize a bounded, automatable data decision over exhaustive discovery. Stop once a usable public/scriptable source or a clear fallback is established."


SELECTION_PROMPT = """Extract the data-selection decision from this `/data-finder` report.

Use the structured output schema. A dataset is usable only if it is both public and
automatable from the current workspace. Restricted, manual-application, email-only,
login-gated, or non-downloadable sources are not automatable for this run.

Return:
- data_available: true if a plausible dataset exists
- automatable: true only if the engine can fetch or read it without manual access
- best_dataset
- access_type
- source_url_or_path
- analysis_goal
- analysis_language: exactly "{analysis_language}"
- ingest_recipe: the selected-language ingest recipe for {analysis_language_label}
- reasoning
- required_sources: every required real data source needed by the proposed analysis,
  not just one representative URL. If the source publishes one file per year,
  include every required year explicitly.

PROJECT SPEC
---
{spec}
---

DATA-FINDER REPORT
---
{report}
---

EXTRA CONTEXT
---
{extra_context}
---
"""


def run(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
    *,
    extra_context: str | None = None,
    backtrack: bool = False,
) -> RunState:
    workspace = Path(state.workspace_path)
    if state.used_theoretical_fallback or state.research_track == "theoretical":
        emit.emit("info", stage="data_finder", message="skipping /data-finder: theoretical track")
        _write_skipped_data_selection_manifest(state, workspace, emit, "theoretical track")
        return state
    if state.research_track and state.research_track != "empirical":
        emit.emit("info", stage="data_finder", message=f"skipping /data-finder: track={state.research_track}")
        _write_skipped_data_selection_manifest(state, workspace, emit, f"track={state.research_track}")
        return state

    before = _snapshot(workspace, "quality_reports/data_exploration_*.md")
    before_selection = _snapshot(workspace, "quality_reports/data_selection_*.json")
    stage_name = "data_finder_backtrack" if backtrack else "data_finder"
    attempt = 1
    while True:
        prompt = _build_data_finder_prompt(
            state,
            budget,
            workspace,
            extra_context=extra_context,
            attempt=attempt,
            emit=emit,
        )
        result = runner.run(
            prompt,
            workspace,
            emit=emit,
            stage=stage_name,
            **runner_kwargs(stage_name),
        )
        if (
            result.slash_commands is not None
            and "social-science-research:data-finder" not in result.slash_commands
        ):
            raise RuntimeError("social-science-research plugin not loaded for /data-finder")

        completed = _try_finish_data_finder_outputs(
            state,
            runner,
            budget,
            emit,
            workspace,
            before,
            before_selection,
            result,
            extra_context,
        )
        if completed is not None:
            return completed

        if backtrack:
            require_clean_exit(result, "data_finder")
            raise RuntimeError("data_finder produced no recoverable data artifacts")
        if result.exit_code != 0 and result.transient_class is None:
            require_clean_exit(result, "data_finder")

        _emit_stage_retrying(
            emit,
            stage="data_finder",
            attempt=attempt,
            result=result,
            reason="transient_failure" if result.transient_class else "missing_data_artifacts",
        )
        _sleep_between_retries(runner, attempt)
        attempt += 1


def _finish_data_selection(
    state: RunState,
    workspace: Path,
    emit: EventEmitter,
    report: Path,
    selection: dict,
) -> RunState:
    selection = _apply_generated_data_policy(state, report, selection)
    state.data_finder_report_path = str(report.relative_to(workspace))
    selection_path = _write_selection(workspace, state.gap_topic_slug or "topic", selection)
    state.data_selection_path = str(selection_path.relative_to(workspace))
    state.data_available = bool(selection.get("data_available"))
    state.data_automatable = bool(selection.get("automatable"))
    state.data_source = str(selection.get("source_url_or_path") or selection.get("best_dataset") or "").strip() or None
    _write_data_selection_manifest(state, workspace, emit, report, selection_path, selection)

    if _is_generated_api_selection(selection, report):
        state.research_track = "empirical"
        state.used_theoretical_fallback = False
        artifact = workspace / "quality_reports" / f"synthetic_data_selection_rejected_{state.gap_topic_slug or 'topic'}.md"
        artifact.write_text(_render_generated_data_opt_in(selection))
        emit.emit(
            "info",
            stage="data_finder",
            message="synthetic/generated empirical data source rejected; data resolver will keep searching for real data",
            output_files=[str(artifact.relative_to(workspace)), str(selection_path.relative_to(workspace))],
        )
        return state

    if not _is_public_automatable(selection):
        reason = str(selection.get("reasoning") or "No public, automatable dataset was selected.")
        if state.research_track == "empirical":
            # Empirical projects never silently rewrite as theoretical. Leave
            # the (non-automatable) selection on disk so data_resolver's
            # empirical loop can iterate candidates, attempt template
            # expansion, and re-invoke /data-finder until a real source is
            # verified. The user-facing contract is: empirical stays empirical.
            emit.emit(
                "info",
                stage="data_finder",
                message=(
                    "selected dataset not automatable, but research_track=empirical; "
                    "data_resolver will iterate candidates and re-invoke /data-finder until real data is verified"
                ),
                output_files=[str(selection_path.relative_to(workspace))],
            )
            return state
        fallback = workspace / "quality_reports" / f"data_fallback_{state.gap_topic_slug or 'topic'}.md"
        fallback.write_text(_render_fallback(selection, reason))
        state = spec_writer.write_fallback_spec(state, workspace, reason, emit)
        emit.emit(
            "info",
            stage="data_finder",
            message="no public automatable dataset; switching to theoretical fallback",
            output_files=[str(fallback.relative_to(workspace)), str(selection_path.relative_to(workspace))],
        )
        return state

    state.research_track = "empirical"
    state.used_theoretical_fallback = False
    emit.emit(
        "info",
        stage="data_finder",
        message=f"selected dataset: {selection.get('best_dataset')}",
        output_files=[str(report.relative_to(workspace)), str(selection_path.relative_to(workspace))],
    )
    return state


def _build_data_finder_prompt(
    state: RunState,
    budget: BudgetConfig,
    workspace: Path,
    *,
    extra_context: str | None,
    attempt: int,
    emit: EventEmitter | None = None,
) -> str:
    stage = "data_finder_backtrack" if attempt > 1 or extra_context else "data_finder"
    builder = PromptBuilder(stage=stage, workspace=workspace, emit=emit)
    builder.add_instruction(
        "data_finder_contract",
        "/data-finder from spec\n\n"
        + DATA_FINDER_SUFFIX.format(
            analysis_language=normalize_analysis_language(state.analysis_language).value,
            analysis_language_label=language_label(state.analysis_language),
            bounded_contract=DATA_FINDER_BOUNDED_CONTRACT,
            artifact_suffix=ARTIFACT_FIRST_SUFFIX,
        )
        + stage_output_contract(stage),
        required=True,
    )
    packet = build_context_packet(workspace, stage, emit=emit)
    if packet.sections:
        builder.add_context_packet(packet)
    if attempt == 2:
        builder.add_context_section("Retry Mode", DATA_FINDER_RETRY_PROMPT, priority=30, required=True)
    elif attempt >= 3:
        builder.add_context_section("Recovery Mode", DATA_FINDER_RECOVERY_PROMPT, priority=30, required=True)
    if extra_context:
        builder.add_context_section(
            "Reviewer Backtrack Delta",
            extra_context,
            reason="specific resolver/reviewer concern for data-finder retry",
            priority=35,
        )
    builder.add_context_section("Data Finder Budget Guidance", DATA_FINDER_BUDGET_GUIDANCE + "\n" + budget.rigor_hint + ".", priority=10, required=True)
    builder.add_user_context()
    return builder.render()


def _try_finish_data_finder_outputs(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
    workspace: Path,
    before_report: dict[Path, int],
    before_selection: dict[Path, int],
    result,
    extra_context: str | None,
) -> RunState | None:
    report = _newest_after(workspace, "quality_reports/data_exploration_*.md", before_report)
    selection_sidecar = _newest_after(workspace, "quality_reports/data_selection_*.json", before_selection)
    if report is None:
        report = _latest(workspace, "quality_reports/data_exploration_*.md")
    if selection_sidecar is None:
        selection_sidecar = _latest(workspace, "quality_reports/data_selection_*.json")

    selection_from_sidecar = _selection_from_json_path(selection_sidecar, state) if selection_sidecar else None
    if report is None and selection_from_sidecar is not None:
        report = _write_report_from_selection(workspace, state.gap_topic_slug or "topic", selection_from_sidecar)
        emit.emit(
            "artifact_salvaged",
            stage="data_finder",
            message="rendered data exploration report from data_selection JSON",
            output_files=[str(report.relative_to(workspace)), str(selection_sidecar.relative_to(workspace))],
        )
    if report is None:
        return None

    emit_report_budget_warnings(workspace, emit, "data_finder", report)
    if selection_from_sidecar is not None:
        selection = selection_from_sidecar
        emit.emit(
            "info",
            stage="data_selection",
            message=f"used sidecar selection {selection_sidecar.name if selection_sidecar else ''}",
        )
    else:
        selection = _select_data(state, runner, budget, emit, workspace, report, extra_context)

    if getattr(result, "exit_code", 0) != 0:
        emit.emit(
            "stage_recovered",
            stage="data_finder",
            message="data_finder invocation exited nonzero but produced usable artifacts",
            transient_class=getattr(result, "transient_class", None),
            trace_path=getattr(result, "trace_path", None),
            output_files=[str(report.relative_to(workspace))],
        )
    return _finish_data_selection(state, workspace, emit, report, selection)


def _select_data(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
    workspace: Path,
    report: Path,
    extra_context: str | None,
) -> dict:
    sidecar = _newest_data_selection_sidecar(workspace, report)
    if sidecar is not None:
        try:
            data = json.loads(sidecar.read_text(errors="replace"))
            if _valid_data_selection(data):
                emit.emit(
                    "info",
                    stage="data_selection",
                    message=f"used sidecar selection {sidecar.name}",
                )
                return _normalize_selection(data, state)
        except json.JSONDecodeError:
            pass
    report_selection = _selection_from_report(report, state, emit)
    if report_selection is not None:
        return report_selection
    spec_path = spec_writer.latest_project_spec_path(workspace, state)
    builder = PromptBuilder(stage="data_selection", workspace=workspace, emit=emit)
    builder.add_instruction(
        "data_selection_schema_contract",
        SELECTION_PROMPT.format(
            analysis_language=normalize_analysis_language(state.analysis_language).value,
            analysis_language_label=language_label(state.analysis_language),
            spec="Use the canonical spec digest and artifact reference below.",
            report="Use the candidate snippets below.",
            extra_context="Use the failure delta below if present.",
        )
        + "\n"
        + budget.rigor_hint
        + ".",
        required=True,
    )
    builder.add_context_packet(build_context_packet(workspace, "data_selection", emit=emit))
    if spec_path:
        builder.add_artifact_ref(spec_path.relative_to(workspace).as_posix(), kind="spec", reason="canonical spec for data selection")
    builder.add_context_section(
        "Data Finder Candidate Snippets",
        _candidate_snippets(report),
        source_path=report.relative_to(workspace).as_posix(),
        reason="bounded data-finder report snippets for structured fallback",
        priority=40,
    )
    if extra_context:
        builder.add_context_section("Data Selection Failure Delta", extra_context, priority=45)
    builder.add_user_context()
    prompt = builder.render()
    try:
        data = runner.run_json(
            prompt,
            workspace,
            schema=DATA_SELECTION_SCHEMA,
            emit=emit,
            stage="data_selection",
            profile="structured_reasoning",
        )
    except Exception as e:
        emit.emit("info", stage="data_selection", message=f"structured selection failed: {e}")
        data = _heuristic_selection(report.read_text(errors="replace"))
    return _normalize_selection(data, state)


def _newest_data_selection_sidecar(workspace: Path, report: Path) -> Path | None:
    candidates = sorted(
        (workspace / "quality_reports").glob("data_selection_*.json"),
        key=lambda p: p.stat().st_mtime_ns,
    )
    after_report = [p for p in candidates if p.stat().st_mtime_ns >= report.stat().st_mtime_ns]
    return after_report[-1] if after_report else None


def _selection_from_report(report: Path, state: RunState, emit: EventEmitter | None) -> dict | None:
    text = report.read_text(errors="replace")
    try:
        data = extract_first_json_object(text)
    except ValueError:
        return None
    if not _valid_data_selection(data):
        return None
    if emit is not None:
        emit.emit(
            "info",
            stage="data_selection",
            message="extracted structured data selection directly from data-finder report",
            output_files=[report.relative_to(Path(state.workspace_path)).as_posix()],
        )
    return _normalize_selection(data, state)


def _candidate_snippets(report: Path, limit: int = 18_000) -> str:
    text = report.read_text(errors="replace")
    lines = []
    include_next = 0
    needles = (
        "candidate",
        "recommended",
        "dataset",
        "source",
        "url",
        "access",
        "required_sources",
        "analysis_goal",
        "ingest",
        "fallback",
    )
    for line in text.splitlines():
        stripped = line.strip()
        lower = stripped.lower()
        if any(needle in lower for needle in needles) or stripped.startswith(("#", "|", "- ")):
            lines.append(line)
            include_next = 2
        elif include_next > 0:
            lines.append(line)
            include_next -= 1
        if sum(len(x) + 1 for x in lines) >= limit:
            break
    snippet = "\n".join(lines).strip()
    return snippet[:limit] if snippet else text[:limit]


def _ingest_recipe_from_report(report: Path, limit: int = 4000) -> str:
    text = report.read_text(errors="replace")
    lines: list[str] = []
    include = False
    for line in text.splitlines():
        lower = line.lower()
        if (
            "ingest" in lower
            or "r recipe" in lower
            or "python recipe" in lower
            or "download" in lower
            or "read_" in lower
            or "read_csv" in lower
        ):
            include = True
        if include:
            lines.append(line)
            if len("\n".join(lines)) >= limit:
                break
            if line.startswith("#") and len(lines) > 1:
                include = False
    return "\n".join(lines).strip()[:limit]


def _valid_data_selection(data: object) -> bool:
    if not isinstance(data, dict):
        return False
    required = {
        "data_available",
        "automatable",
        "best_dataset",
        "access_type",
        "source_url_or_path",
        "analysis_goal",
        "reasoning",
    }
    if not required.issubset(data):
        return False
    return isinstance(data["data_available"], bool) and isinstance(data["automatable"], bool)


def _normalize_selection(data: dict, state: RunState) -> dict:
    access = str(data.get("access_type") or "unknown").strip().lower()
    allowed = {
        "public_api",
        "public_download",
        "replication_archive",
        "local_file",
        "restricted",
        "manual",
        "none",
        "unknown",
    }
    if access not in allowed:
        access = "unknown"
    best = str(data.get("best_dataset") or "").strip()
    source = str(data.get("source_url_or_path") or "").strip()
    analysis_goal = str(data.get("analysis_goal") or "").strip()
    normalized = {
        "data_available": bool(data.get("data_available")),
        "automatable": bool(data.get("automatable")),
        "best_dataset": best or "No usable public dataset selected",
        "access_type": access,
        "source_url_or_path": source,
        "analysis_goal": analysis_goal or state.gap_topic or "Analyze the selected research question.",
        "analysis_language": normalize_analysis_language(data.get("analysis_language") or state.analysis_language).value,
        "ingest_recipe": str(data.get("ingest_recipe") or data.get("r_ingest_recipe") or "").strip(),
        "reasoning": str(data.get("reasoning") or "").strip()
        or "No structured reasoning was returned.",
    }
    if data.get("data_path_type") or data.get("data_strategy"):
        normalized["data_path_type"] = str(data.get("data_path_type") or data.get("data_strategy") or "").strip()
    if isinstance(data.get("candidate_datasets"), list):
        normalized["candidate_datasets"] = data["candidate_datasets"]
    if isinstance(data.get("required_sources"), list):
        normalized["required_sources"] = data["required_sources"]
    source_kind = str(data.get("source_kind") or "").strip()
    if source_kind:
        normalized["source_kind"] = source_kind
    if isinstance(data.get("fallback_candidates"), list):
        normalized["fallback_candidates"] = data["fallback_candidates"]
    if isinstance(data.get("ipums_extract_request"), dict):
        normalized["ipums_extract_request"] = data["ipums_extract_request"]
    return normalized


def _selection_from_json_path(path: Path | None, state: RunState) -> dict | None:
    if path is None or not path.exists():
        return None
    try:
        data = json.loads(path.read_text(errors="replace"))
    except json.JSONDecodeError:
        return None
    if not _valid_data_selection(data):
        return None
    return _normalize_selection(data, state)


def _heuristic_selection(text: str) -> dict:
    lower = text.lower()
    restricted = any(
        term in lower
        for term in ("restricted", "manual", "application required", "email", "login", "not public")
    )
    public = any(term in lower for term in ("public", "api", "download", "replication archive"))
    url_match = re.search(r"https?://\S+", text)
    has_recipe = "r ingest" in lower or "read_" in lower or "download.file" in lower
    automatable = public and not restricted and (has_recipe or bool(url_match))
    return {
        "data_available": public or bool(url_match),
        "automatable": automatable,
        "best_dataset": _first_heading_or_dataset(text),
        "access_type": "public_download" if automatable else ("restricted" if restricted else "unknown"),
        "source_url_or_path": url_match.group(0).rstrip(").,") if url_match else "",
        "required_sources": [
            {
                "role": "primary",
                "name": "Heuristic selected source",
                "access_type": "public_download" if automatable else "unknown",
                "source_kind": "generic_http",
                "url_or_path": url_match.group(0).rstrip(").,") if url_match else "",
                "required": True,
                "notes": "Derived by heuristic selection.",
            }
        ] if url_match else [],
        "analysis_goal": "Run the empirical analysis recommended by `/data-finder`.",
        "reasoning": (
            "Heuristic extraction found a public automatable access path."
            if automatable
            else "Heuristic extraction did not find a public, automatable access path."
        ),
    }


def _is_public_automatable(selection: dict) -> bool:
    if not bool(selection.get("data_available")) or not bool(selection.get("automatable")):
        return False
    return str(selection.get("access_type") or "").lower() in {
        "public_api",
        "public_download",
        "replication_archive",
        "local_file",
    }


def _apply_generated_data_policy(state: RunState, report: Path, selection: dict) -> dict:
    del state
    if not _is_generated_api_selection(selection, report):
        return selection
    selection = dict(selection)
    selection["data_available"] = bool(selection.get("data_available", True))
    selection["automatable"] = False
    if str(selection.get("access_type") or "").lower() in {"public_api", "local_file"}:
        selection["access_type"] = "manual"
    selection["data_path_type"] = selection.get("data_path_type") or "generated_or_api_experiment"
    reason = str(selection.get("reasoning") or "").strip()
    opt_in_note = (
        "Synthetic, simulated, placeholder, or internally generated empirical data "
        "is forbidden. The engine must keep searching for an external real-data source."
    )
    selection["reasoning"] = f"{reason} {opt_in_note}".strip()
    return selection


def _is_generated_api_selection(selection: dict, report: Path | None = None) -> bool:
    marker = str(selection.get("data_path_type") or selection.get("data_strategy") or "").lower()
    if marker == "generated_or_api_experiment":
        return True
    text_parts = [
        str(selection.get("best_dataset") or ""),
        str(selection.get("analysis_goal") or ""),
        str(selection.get("reasoning") or ""),
    ]
    if report is not None and report.exists():
        text_parts.append(report.read_text(errors="replace")[:10_000])
    haystack = " ".join(text_parts).lower()
    generated_markers = (
        "generated/api experiment",
        "generated_or_api_experiment",
        "fabricated stimuli",
        "generated by the research team",
        "llm api",
        "llm/apis",
        "huggingface",
        "model responses",
        "prompt/api parameters",
        "llm reviewer",
        "self-generated experiment",
    )
    return any(marker in haystack for marker in generated_markers)


def _write_selection(workspace: Path, slug: str, selection: dict) -> Path:
    target = workspace / "quality_reports" / f"data_selection_{slug}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(selection, indent=2) + "\n")
    return target


def _write_report_from_selection(workspace: Path, slug: str, selection: dict) -> Path:
    target = workspace / "quality_reports" / f"data_exploration_{slug}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "\n".join(
            [
                "# Data Exploration",
                "",
                "## Fast Triage Decision",
                "",
                f"**Best dataset:** {selection.get('best_dataset') or 'No usable dataset selected'}",
                f"**Access type:** {selection.get('access_type') or 'unknown'}",
                f"**Source:** {selection.get('source_url_or_path') or 'N/A'}",
                f"**Data available:** {bool(selection.get('data_available'))}",
                f"**Automatable:** {bool(selection.get('automatable'))}",
                "",
                "## Analysis Goal",
                "",
                str(selection.get("analysis_goal") or "N/A"),
                "",
                "## Reasoning",
                "",
                str(selection.get("reasoning") or "No structured reasoning was returned."),
                "",
            ]
        )
    )
    return target


def _write_data_selection_manifest(
    state: RunState,
    workspace: Path,
    emit: EventEmitter,
    report: Path,
    selection_path: Path,
    selection: dict,
) -> None:
    report_rel = report.relative_to(workspace).as_posix()
    selection_rel = selection_path.relative_to(workspace).as_posix()
    sidecar = SidecarEnvelope(
        sidecar_type="data_selection_manifest",
        stage="data_finder",
        source_markdown=report_rel,
        summary=str(selection.get("reasoning") or selection.get("best_dataset") or "")[:500],
        artifacts=[
            ArtifactRef(path=report_rel, kind="report", required=True),
            ArtifactRef(path=selection_rel, kind="json", required=True),
        ],
        caveats=[] if _is_public_automatable(selection) else [str(selection.get("reasoning") or "No automatable dataset selected.")],
        payload={
            "selected_dataset": selection.get("best_dataset"),
            "best_dataset": selection.get("best_dataset"),
            "data_available": bool(selection.get("data_available")),
            "automatable": bool(selection.get("automatable")),
            "access_type": selection.get("access_type"),
            "source_url_or_path": selection.get("source_url_or_path"),
            "analysis_goal": selection.get("analysis_goal"),
            "analysis_language": selection.get("analysis_language") or normalize_analysis_language(state.analysis_language).value,
            "candidate_datasets": selection.get("candidate_datasets", []),
            "required_sources": selection.get("required_sources", []),
            "fallback_candidates": selection.get("fallback_candidates", []),
            "source_kind": selection.get("source_kind"),
            "ipums_extract_request": selection.get("ipums_extract_request") if isinstance(selection.get("ipums_extract_request"), dict) else None,
            "ipums_extract_request_present": isinstance(selection.get("ipums_extract_request"), dict),
            "ingest_recipe": selection.get("ingest_recipe") or selection.get("r_ingest_recipe") or _ingest_recipe_from_report(report),
            "reasoning": selection.get("reasoning"),
            "data_path_type": selection.get("data_path_type"),
        },
    )
    path = write_validated_sidecar(workspace, sidecar, emit=emit)
    state.sidecar_paths["data_selection_manifest"] = str(path.relative_to(workspace))
    state.validation_status = sidecar.validation.get("status")


def _write_skipped_data_selection_manifest(
    state: RunState,
    workspace: Path,
    emit: EventEmitter,
    reason: str,
) -> None:
    sidecar = SidecarEnvelope(
        sidecar_type="data_selection_manifest",
        stage="data_finder",
        status="skipped",
        summary=f"Data finder skipped: {reason}.",
        caveats=[reason],
        payload={
            "selected_dataset": None,
            "data_available": False,
            "automatable": False,
            "access_type": "none",
            "source_url_or_path": "",
            "analysis_goal": "",
            "analysis_language": normalize_analysis_language(state.analysis_language).value,
            "analysis_language_label": language_label(state.analysis_language),
            "ingest_recipe": "",
            "candidate_datasets": [],
            "reasoning": reason,
        },
    )
    path = write_validated_sidecar(workspace, sidecar, emit=emit)
    state.sidecar_paths["data_selection_manifest"] = str(path.relative_to(workspace))
    state.validation_status = sidecar.validation.get("status")


def _render_fallback(selection: dict, reason: str) -> str:
    return "\n".join(
        [
            "# Data Fallback",
            "",
            "The run is continuing autonomously as a theoretical/literature-synthesis paper.",
            "",
            f"- **Best dataset considered:** {selection.get('best_dataset')}",
            f"- **Access type:** {selection.get('access_type')}",
            f"- **Source:** {selection.get('source_url_or_path') or 'N/A'}",
            f"- **Reason:** {reason}",
            "",
            "Unsupported empirical claims should be removed from the project spec and manuscript.",
        ]
    )


def _render_generated_data_opt_in(selection: dict) -> str:
    return "\n".join(
        [
            "# Generated/API Data Collection Requires Opt-In",
            "",
            "The workflow is continuing as a transparent empirical proposal because this project requires generated data, API calls, model-response collection, or similar paid/manual execution.",
            "",
            f"- **Data path:** {selection.get('best_dataset')}",
            f"- **Access type:** {selection.get('access_type')}",
            f"- **Source:** {selection.get('source_url_or_path') or 'N/A'}",
            f"- **Reason:** {selection.get('reasoning') or 'Generated/API collection was not enabled.'}",
            "",
            "The deprecated `--allow-generated-data-collection` flag is ignored; empirical runs require real external data.",
        ]
    )


def _first_heading_or_dataset(text: str) -> str:
    for line in text.splitlines():
        stripped = line.strip(" #*-")
        if stripped and any(word in stripped.lower() for word in ("dataset", "data", "archive")):
            return stripped[:160]
    return "No usable public dataset selected"


def _snapshot(workspace: Path, glob: str) -> dict[Path, int]:
    return {p: p.stat().st_mtime_ns for p in workspace.glob(glob)}


def _newest_after(workspace: Path, glob: str, before: dict[Path, int]) -> Path | None:
    files = sorted(
        [p for p in workspace.glob(glob) if p not in before or p.stat().st_mtime_ns > before[p]],
        key=lambda p: p.stat().st_mtime_ns,
    )
    return files[-1] if files else None


def _latest(workspace: Path, glob: str) -> Path | None:
    files = sorted(workspace.glob(glob), key=lambda p: p.stat().st_mtime_ns)
    return files[-1] if files else None


def _read(path: Path | None, limit: int) -> str:
    if path is None or not path.exists():
        return ""
    return path.read_text(errors="replace")[:limit]


def _emit_stage_retrying(
    emit: EventEmitter,
    *,
    stage: str,
    attempt: int,
    result,
    reason: str,
) -> None:
    backoff = _retry_backoff_s(attempt)
    emit.emit(
        "stage_retrying",
        stage=stage,
        attempt=attempt,
        reason=reason,
        transient_class=getattr(result, "transient_class", None),
        last_trace_path=getattr(result, "trace_path", None),
        next_backoff_s=backoff,
        message=f"{stage} did not produce required artifacts; retrying",
    )


def _retry_backoff_s(attempt: int) -> float:
    return [30.0, 90.0, 180.0][attempt - 1] if attempt <= 3 else 300.0


def _sleep_between_retries(runner: ClaudeRunner, attempt: int) -> None:
    sleeper = getattr(runner, "_sleep_with_cancel", None)
    if callable(sleeper):
        sleeper(_retry_backoff_s(attempt))
