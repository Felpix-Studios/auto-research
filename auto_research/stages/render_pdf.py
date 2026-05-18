"""Stage — render_pdf: compile the final manuscript .tex to a .pdf via latexmk.

Runs at the tail of the pipeline so the macOS app's "Open Manuscript" button
opens a rendered PDF rather than the LaTeX source. Gracefully degrades when
`latexmk` is not installed: emits a caveat and leaves
`state.manuscript_pdf_path` unset, so the UI falls back to opening the `.tex`.
"""

from __future__ import annotations

import shutil
import subprocess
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


def run(
    state: RunState,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
) -> RunState:
    """Compile state.manuscript_path to PDF. Idempotent; safe to re-run."""
    del runner, budget  # unused; this stage is a local subprocess call
    workspace = Path(state.workspace_path)
    if not state.manuscript_path:
        emit.emit("info", stage="render_pdf", message="no manuscript_path; skipping PDF render")
        _write_manifest(state, workspace, emit, status="skipped", reason="no_manuscript")
        return state

    tex_rel = state.manuscript_path
    tex_abs = workspace / tex_rel
    if not tex_abs.exists():
        emit.emit(
            "info",
            stage="render_pdf",
            message=f"manuscript .tex not found at {tex_rel}; skipping PDF render",
        )
        _write_manifest(state, workspace, emit, status="skipped", reason="tex_missing", tex_path=tex_rel)
        return state

    latexmk_bin = shutil.which("latexmk")
    if latexmk_bin is None:
        emit.emit(
            "stage_degraded",
            stage="render_pdf",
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
        )
        return state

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
            stage="render_pdf",
            degradation_reason="latexmk_timeout",
            message=f"latexmk exceeded {PDF_RENDER_TIMEOUT_S}s timeout",
        )
        failure_path = _write_failure_report(
            workspace,
            reason=f"latexmk timed out after {PDF_RENDER_TIMEOUT_S}s",
            stdout=e.stdout or "",
            stderr=e.stderr or "",
        )
        _write_manifest(
            state,
            workspace,
            emit,
            status="failed",
            reason="timeout",
            tex_path=tex_rel,
            failure_report=failure_path.relative_to(workspace).as_posix(),
        )
        return state
    except OSError as e:
        emit.emit(
            "stage_degraded",
            stage="render_pdf",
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
        )
        return state

    pdf_rel = tex_rel[:-4] + ".pdf" if tex_rel.endswith(".tex") else tex_rel + ".pdf"
    pdf_abs = workspace / pdf_rel

    if result.returncode == 0 and pdf_abs.exists() and pdf_abs.stat().st_size > 0:
        state.manuscript_pdf_path = pdf_rel
        emit.emit(
            "info",
            stage="render_pdf",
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
        )
        return state

    # Compile failed or PDF missing despite zero exit code.
    failure_path = _write_failure_report(
        workspace,
        reason=(
            f"latexmk exit code {result.returncode}; pdf_exists={pdf_abs.exists()}; "
            f"pdf_size={pdf_abs.stat().st_size if pdf_abs.exists() else 0}"
        ),
        stdout=result.stdout or "",
        stderr=result.stderr or "",
    )
    emit.emit(
        "stage_degraded",
        stage="render_pdf",
        degradation_reason="pdf_compile_failed",
        message=(
            f"latexmk failed (exit {result.returncode}); see "
            f"{failure_path.relative_to(workspace).as_posix()}"
        ),
        output_files=[failure_path.relative_to(workspace).as_posix()],
    )
    _write_manifest(
        state,
        workspace,
        emit,
        status="failed",
        reason=f"latexmk exit {result.returncode}",
        tex_path=tex_rel,
        failure_report=failure_path.relative_to(workspace).as_posix(),
    )
    return state


def _write_failure_report(workspace: Path, *, reason: str, stdout: str, stderr: str) -> Path:
    target = workspace / "quality_reports" / "pdf_render_failure.md"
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
) -> None:
    artifacts: list[ArtifactRef] = []
    if tex_path:
        artifacts.append(ArtifactRef(path=tex_path, kind="manuscript_tex", required=True))
    if pdf_path:
        artifacts.append(ArtifactRef(path=pdf_path, kind="manuscript_pdf", required=True))
    if failure_report:
        artifacts.append(ArtifactRef(path=failure_report, kind="caveat", required=False))
    sidecar = SidecarEnvelope(
        sidecar_type="pdf_render_manifest",
        stage="render_pdf",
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
