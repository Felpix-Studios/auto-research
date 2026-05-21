"""Provider documentation helper for credentialed data sources."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from auto_research.data_sources.registry import get_provider
from auto_research.prompt_policy import ARTIFACT_FIRST_SUFFIX
from auto_research.sidecars import ArtifactRef, SidecarEnvelope
from auto_research.stage_policy import runner_kwargs
from auto_research.validators import write_validated_sidecar

if TYPE_CHECKING:
    from auto_research.budget import BudgetConfig
    from auto_research.claude_runner import ClaudeRunner
    from auto_research.events import EventEmitter
    from auto_research.state import RunState


def fetch(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
    provider_id: str,
) -> Path:
    workspace = Path(state.workspace_path)
    provider = get_provider(provider_id)
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    target = workspace / "quality_reports" / "provider_docs" / f"{provider.id}_api_{today}.md"
    if target.exists() and target.stat().st_size > 200:
        _write_provider_docs_sidecar(state, workspace, emit, target, provider_id, reused=True)
        emit.emit(
            "checkpoint_reused",
            stage=f"provider_docs_{provider.id}",
            message=f"reused provider docs for {provider.display_name}",
            output_files=[target.relative_to(workspace).as_posix()],
        )
        return target

    target.parent.mkdir(parents=True, exist_ok=True)
    prompt = f"""Research current API access documentation for {provider.display_name}.

Use WebSearch/WebFetch only on these official domains:
{chr(10).join("- " + domain for domain in provider.docs_domains)}

Do not ask for or include credentials, API keys, tokens, account emails, or secrets.
Summarize:
- required environment variable or credential name,
- extract/request workflow,
- polling/download workflow,
- documented limitations relevant to automation,
- official source URLs.

Write the report to `{target.relative_to(workspace).as_posix()}`.
Keep it under 900 words.

{ARTIFACT_FIRST_SUFFIX}
{budget.rigor_hint}.
"""
    before_mtime = target.stat().st_mtime_ns if target.exists() else None
    result = runner.run(
        prompt,
        workspace,
        emit=emit,
        stage=f"provider_docs_{provider.id}",
        **runner_kwargs("provider_docs"),
    )
    if result.exit_code != 0:
        emit.emit(
            "stage_degraded",
            stage=f"provider_docs_{provider.id}",
            degradation_reason="provider_docs_call_failed",
            transient_class=getattr(result, "transient_class", None),
            message=f"provider docs lookup failed for {provider.display_name}; using built-in summary",
        )
    if (
        not target.exists()
        or target.stat().st_size < 50
        or (before_mtime is not None and target.stat().st_mtime_ns == before_mtime)
    ):
        target.write_text(_fallback_provider_docs(provider_id))
    _write_provider_docs_sidecar(state, workspace, emit, target, provider_id, reused=False)
    emit.emit(
        "info",
        stage=f"provider_docs_{provider.id}",
        message=f"provider docs ready for {provider.display_name}",
        output_files=[target.relative_to(workspace).as_posix()],
    )
    return target


def _write_provider_docs_sidecar(
    state: RunState,
    workspace: Path,
    emit: EventEmitter,
    report: Path,
    provider_id: str,
    *,
    reused: bool,
) -> None:
    provider = get_provider(provider_id)
    rel = report.relative_to(workspace).as_posix()
    sidecar = SidecarEnvelope(
        sidecar_type=f"provider_docs_{provider.id}",
        stage=f"provider_docs_{provider.id}",
        source_markdown=rel,
        summary=f"Provider docs for {provider.display_name}.",
        artifacts=[ArtifactRef(path=rel, kind="provider_docs", required=True)],
        payload={
            "provider": provider.id,
            "display_name": provider.display_name,
            "env_var": provider.env_var,
            "docs_url": provider.docs_url,
            "docs_domains": list(provider.docs_domains),
            "reused": reused,
        },
    )
    path = write_validated_sidecar(workspace, sidecar, emit=emit)
    state.sidecar_paths[f"provider_docs_{provider.id}"] = str(path.relative_to(workspace))


def _fallback_provider_docs(provider_id: str) -> str:
    provider = get_provider(provider_id)
    if provider.id == "ipums":
        return "\n".join(
            [
                "# IPUMS API Documentation Summary",
                "",
                "Official documentation should be checked at:",
                f"- {provider.docs_url}",
                "- https://developer.ipums.org/docs/v2/apiprogram/apis/microdata/",
                "",
                "Automation contract:",
                "- Use `IPUMS_API_KEY` in the process environment.",
                "- Submit a JSON extract request to the IPUMS extracts API.",
                "- Poll the returned extract number until completed.",
                "- Download files from returned download links.",
                "- Microdata collection IDs currently include usa, cps, international, dhs, atus, ahtus, mtus, meps, and nhis.",
                "- NHGIS and IHGIS use separate aggregate/spatial extract payload shapes.",
                "- NHGIS supplemental assets can be downloaded through the supplemental-data API.",
                "- Sample IDs, variable mnemonics, dataset IDs, table IDs, and geography fields must be known before requesting an extract.",
                "",
                "No credentials are included in this report.",
                "",
            ]
        )
    return "\n".join(
        [
            f"# {provider.display_name} API Documentation Summary",
            "",
            f"Official documentation: {provider.docs_url}",
            "",
            "No credentials are included in this report.",
            "",
        ]
    )
