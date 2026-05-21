"""Compile the final manuscript .tex to a .pdf via latexmk.

The main pipeline calls the reusable compiler from final polish so successful
runs prove that the final LaTeX manuscript renders to PDF. The `run` function is
kept as a compatibility wrapper for direct/manual use.
"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from auto_research.sidecars import ArtifactRef, SidecarEnvelope
from auto_research.validators import write_validated_sidecar

if TYPE_CHECKING:
    from auto_research.budget import BudgetConfig
    from auto_research.claude_runner import ClaudeRunner
    from auto_research.events import EventEmitter
    from auto_research.state import RunState


PDF_RENDER_TIMEOUT_S = 600


@dataclass(frozen=True)
class PDFRenderResult:
    status: str
    tex_path: str | None
    pdf_path: str | None
    failure_report: str | None
    reason: str
    returncode: int | None = None


def run(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
) -> RunState:
    """Compile state.manuscript_path to PDF. Idempotent; safe to re-run."""
    del runner, budget  # unused; this stage is a local subprocess call
    workspace = Path(state.workspace_path)
    compile_manuscript_pdf(
        state,
        workspace,
        emit,
        stage="render_pdf",
        sidecar_stage="render_pdf",
        manifest_key="pdf_render_manifest",
        failure_report_name="pdf_render_failure.md",
    )
    return state


def compile_manuscript_pdf(
    state: RunState,
    workspace: Path,
    emit: EventEmitter,
    *,
    stage: str,
    sidecar_stage: str,
    manifest_key: str,
    failure_report_name: str,
) -> PDFRenderResult:
    """Compile `state.manuscript_path` and write a render sidecar."""
    workspace = Path(workspace)
    state.manuscript_pdf_path = None
    if not state.manuscript_path:
        emit.emit("info", stage=stage, message="no manuscript_path; skipping PDF render")
        _write_manifest(
            state,
            workspace,
            emit,
            status="skipped",
            reason="no_manuscript",
            sidecar_stage=sidecar_stage,
            manifest_key=manifest_key,
        )
        return PDFRenderResult(
            status="skipped",
            tex_path=None,
            pdf_path=None,
            failure_report=None,
            reason="no_manuscript",
        )

    tex_rel = state.manuscript_path
    tex_abs = workspace / tex_rel
    if not tex_abs.exists():
        emit.emit(
            "info",
            stage=stage,
            message=f"manuscript .tex not found at {tex_rel}; skipping PDF render",
        )
        _write_manifest(
            state,
            workspace,
            emit,
            status="skipped",
            reason="tex_missing",
            tex_path=tex_rel,
            sidecar_stage=sidecar_stage,
            manifest_key=manifest_key,
        )
        return PDFRenderResult(
            status="skipped",
            tex_path=tex_rel,
            pdf_path=None,
            failure_report=None,
            reason="tex_missing",
        )

    latexmk_bin = shutil.which("latexmk")
    if latexmk_bin is None:
        emit.emit(
            "stage_degraded",
            stage=stage,
            degradation_reason="latexmk_not_installed",
            message="latexmk binary not found on PATH; install TeX Live to enable PDF output",
        )
        _write_manifest(
            state,
            workspace,
            emit,
            status="tool_missing",
            reason="latexmk binary not found on PATH",
            tex_path=tex_rel,
            sidecar_stage=sidecar_stage,
            manifest_key=manifest_key,
        )
        return PDFRenderResult(
            status="tool_missing",
            tex_path=tex_rel,
            pdf_path=None,
            failure_report=None,
            reason="latexmk binary not found on PATH",
        )

    tex_path_obj = Path(tex_rel)
    output_dir = (workspace / tex_path_obj.parent).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        latexmk_bin,
        "-pdf",
        "-interaction=nonstopmode",
        "-halt-on-error",
        f"-output-directory={output_dir}",
        tex_path_obj.name,
    ]
    cwd = (workspace / tex_path_obj.parent).resolve()

    try:
        result = subprocess.run(
            cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=PDF_RENDER_TIMEOUT_S,
            check=False,
        )
    except subprocess.TimeoutExpired as e:
        emit.emit(
            "stage_degraded",
            stage=stage,
            degradation_reason="latexmk_timeout",
            message=f"latexmk exceeded {PDF_RENDER_TIMEOUT_S}s timeout",
        )
        failure_path = _write_failure_report(
            workspace,
            name=failure_report_name,
            reason=f"latexmk timed out after {PDF_RENDER_TIMEOUT_S}s",
            stdout=_coerce_text(e.stdout),
            stderr=_coerce_text(e.stderr),
        )
        failure_rel = failure_path.relative_to(workspace).as_posix()
        _write_manifest(
            state,
            workspace,
            emit,
            status="failed",
            reason="timeout",
            tex_path=tex_rel,
            failure_report=failure_rel,
            sidecar_stage=sidecar_stage,
            manifest_key=manifest_key,
        )
        return PDFRenderResult(
            status="timeout",
            tex_path=tex_rel,
            pdf_path=None,
            failure_report=failure_rel,
            reason="timeout",
        )
    except OSError as e:
        emit.emit(
            "stage_degraded",
            stage=stage,
            degradation_reason="latexmk_invocation_failed",
            message=str(e),
        )
        _write_manifest(
            state,
            workspace,
            emit,
            status="failed",
            reason=f"latexmk invocation failed: {e}",
            tex_path=tex_rel,
            sidecar_stage=sidecar_stage,
            manifest_key=manifest_key,
        )
        return PDFRenderResult(
            status="failed",
            tex_path=tex_rel,
            pdf_path=None,
            failure_report=None,
            reason=f"latexmk invocation failed: {e}",
        )

    pdf_rel = tex_rel[:-4] + ".pdf" if tex_rel.endswith(".tex") else tex_rel + ".pdf"
    pdf_abs = workspace / pdf_rel

    if result.returncode == 0 and pdf_abs.exists() and pdf_abs.stat().st_size > 0:
        state.manuscript_pdf_path = pdf_rel
        emit.emit(
            "info",
            stage=stage,
            message=f"compiled {tex_rel} to {pdf_rel}",
            output_files=[pdf_rel],
        )
        _write_manifest(
            state,
            workspace,
            emit,
            status="ok",
            reason="latexmk succeeded",
            tex_path=tex_rel,
            pdf_path=pdf_rel,
            sidecar_stage=sidecar_stage,
            manifest_key=manifest_key,
        )
        return PDFRenderResult(
            status="ok",
            tex_path=tex_rel,
            pdf_path=pdf_rel,
            failure_report=None,
            reason="latexmk succeeded",
            returncode=result.returncode,
        )

    # Compile failed or PDF missing despite zero exit code.
    failure_path = _write_failure_report(
        workspace,
        name=failure_report_name,
        reason=(
            f"latexmk exit code {result.returncode}; pdf_exists={pdf_abs.exists()}; "
            f"pdf_size={pdf_abs.stat().st_size if pdf_abs.exists() else 0}"
        ),
        stdout=result.stdout or "",
        stderr=result.stderr or "",
    )
    failure_rel = failure_path.relative_to(workspace).as_posix()
    emit.emit(
        "stage_degraded",
        stage=stage,
        degradation_reason="pdf_compile_failed",
        message=(
            f"latexmk failed (exit {result.returncode}); see "
            f"{failure_rel}"
        ),
        output_files=[failure_rel],
    )
    _write_manifest(
        state,
        workspace,
        emit,
        status="failed",
        reason=f"latexmk exit {result.returncode}",
        tex_path=tex_rel,
        failure_report=failure_rel,
        sidecar_stage=sidecar_stage,
        manifest_key=manifest_key,
    )
    return PDFRenderResult(
        status="failed",
        tex_path=tex_rel,
        pdf_path=None,
        failure_report=failure_rel,
        reason=f"latexmk exit {result.returncode}",
        returncode=result.returncode,
    )


def _write_failure_report(workspace: Path, *, name: str, reason: str, stdout: str, stderr: str) -> Path:
    target = workspace / "quality_reports" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    # Keep tails of stdout/stderr — full logs can be huge.
    target.write_text(
        "\n".join(
            [
                "# PDF Render Failure",
                "",
                reason,
                "",
                "## latexmk stdout (tail)",
                "",
                "```",
                _tail(stdout, 6000),
                "```",
                "",
                "## latexmk stderr (tail)",
                "",
                "```",
                _tail(stderr, 6000),
                "```",
                "",
            ]
        )
    )
    return target


def _coerce_text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode(errors="replace")
    return str(value)


def _tail(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return "… (truncated; first portion omitted)\n" + text[-limit:]


def _write_manifest(
    state: RunState,
    workspace: Path,
    emit: EventEmitter,
    *,
    status: str,
    reason: str,
    tex_path: str | None = None,
    pdf_path: str | None = None,
    failure_report: str | None = None,
    sidecar_stage: str = "render_pdf",
    manifest_key: str = "pdf_render_manifest",
) -> None:
    artifacts: list[ArtifactRef] = []
    if tex_path:
        artifacts.append(ArtifactRef(path=tex_path, kind="manuscript_tex", required=True))
    if pdf_path:
        artifacts.append(ArtifactRef(path=pdf_path, kind="manuscript_pdf", required=True))
    if failure_report:
        artifacts.append(ArtifactRef(path=failure_report, kind="caveat", required=False))
    sidecar = SidecarEnvelope(
        sidecar_type=manifest_key,
        stage=sidecar_stage,
        status="ok" if status == "ok" else ("skipped" if status == "skipped" else "degraded"),
        summary=f"PDF render: {status}.",
        artifacts=artifacts,
        caveats=[] if status == "ok" else [reason],
        payload={
            "status": status,
            "reason": reason,
            "tex_path": tex_path,
            "pdf_path": pdf_path,
            "failure_report": failure_report,
        },
    )
    path = write_validated_sidecar(workspace, sidecar, emit=emit)
    state.sidecar_paths["pdf_render_manifest"] = str(path.relative_to(workspace))
    state.validation_status = sidecar.validation.get("status")
