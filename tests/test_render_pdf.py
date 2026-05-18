"""Tests for the render_pdf stage."""

from __future__ import annotations

import io
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from auto_research.events import EventEmitter
from auto_research.stages import render_pdf
from auto_research.state import RunState


def _emitter(ws: Path) -> EventEmitter:
    return EventEmitter(ws / "events.jsonl", stream=io.StringIO(), run_id="run-1")


def _state_with_tex(ws: Path) -> RunState:
    manuscripts = ws / "manuscripts"
    manuscripts.mkdir(parents=True, exist_ok=True)
    tex = manuscripts / "draft.tex"
    tex.write_text("\\documentclass{article}\n\\begin{document}\nHello.\n\\end{document}\n")
    return RunState(
        workspace_path=str(ws),
        budget_mode="fast-and-dirty",
        manuscript_path="manuscripts/draft.tex",
    )


def _budget():
    from auto_research.budget import get as get_budget
    return get_budget("fast-and-dirty")


def test_render_pdf_success_sets_manuscript_pdf_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    ws = tmp_path / "ws"
    state = _state_with_tex(ws)

    # Pretend latexmk exists and succeeds, and create a non-empty PDF where the
    # stage expects it.
    monkeypatch.setattr(render_pdf.shutil, "which", lambda name: "/usr/bin/latexmk" if name == "latexmk" else None)

    def fake_run(cmd, cwd, capture_output, text, timeout, check):
        # The stage expects the PDF next to the .tex.
        pdf = ws / "manuscripts" / "draft.pdf"
        pdf.write_bytes(b"%PDF-1.4\n%fake\n%%EOF\n")
        return subprocess.CompletedProcess(cmd, returncode=0, stdout="OK", stderr="")

    monkeypatch.setattr(render_pdf.subprocess, "run", fake_run)

    result = render_pdf.run(state, runner=None, budget=_budget(), emit=_emitter(ws))

    assert result.manuscript_pdf_path == "manuscripts/draft.pdf"
    assert (ws / "manuscripts" / "draft.pdf").exists()


def test_render_pdf_missing_latexmk_emits_caveat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    ws = tmp_path / "ws"
    state = _state_with_tex(ws)

    monkeypatch.setattr(render_pdf.shutil, "which", lambda name: None)
    # subprocess should never be called.
    monkeypatch.setattr(
        render_pdf.subprocess,
        "run",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not call latexmk")),
    )

    result = render_pdf.run(state, runner=None, budget=_budget(), emit=_emitter(ws))

    assert result.manuscript_pdf_path is None
    sidecar = ws / "quality_reports" / "sidecars" / "pdf_render_manifest.json"
    assert sidecar.exists()
    text = sidecar.read_text()
    assert "tool_missing" in text or "latexmk" in text


def test_render_pdf_compile_failure_writes_failure_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    ws = tmp_path / "ws"
    state = _state_with_tex(ws)

    monkeypatch.setattr(render_pdf.shutil, "which", lambda name: "/usr/bin/latexmk")

    def fake_run(cmd, cwd, capture_output, text, timeout, check):
        return subprocess.CompletedProcess(cmd, returncode=1, stdout="", stderr="! Undefined control sequence.\n")

    monkeypatch.setattr(render_pdf.subprocess, "run", fake_run)

    result = render_pdf.run(state, runner=None, budget=_budget(), emit=_emitter(ws))

    assert result.manuscript_pdf_path is None
    failure_report = ws / "quality_reports" / "pdf_render_failure.md"
    assert failure_report.exists()
    assert "Undefined control sequence" in failure_report.read_text()


def test_render_pdf_skips_when_no_manuscript_path(tmp_path: Path):
    ws = tmp_path / "ws"
    state = RunState(workspace_path=str(ws), budget_mode="fast-and-dirty")

    result = render_pdf.run(state, runner=None, budget=_budget(), emit=_emitter(ws))

    assert result.manuscript_pdf_path is None
