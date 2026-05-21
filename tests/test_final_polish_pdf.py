from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from auto_research.budget import get as get_budget
from auto_research.events import EventEmitter
from auto_research.stages import polish, render_pdf
from auto_research.state import RunState


class DummyRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[str | None, str]] = []

    def run(self, prompt: str, workspace: Path, emit=None, stage: str | None = None, **kwargs):
        del emit, kwargs
        self.calls.append((stage, prompt))
        quality = Path(workspace) / "quality_reports"
        quality.mkdir(parents=True, exist_ok=True)
        if stage == "proofread_final":
            (quality / "draft_proofread.md").write_text("# Proofread\n\nTotal actionable issues: 0\n")
        if stage and stage.startswith("final_polish_latex_repair"):
            (quality / f"revision_summary_{stage}.md").write_text("# Revision Summary\n\nFixed LaTeX.\n")
        return SimpleNamespace(exit_code=0, transient_class=None)


def _emitter(ws: Path) -> EventEmitter:
    return EventEmitter(ws / "events.jsonl", stream=io.StringIO(), run_id="run-1")


def _state_with_tex(ws: Path, mode: str = "fast-and-dirty") -> RunState:
    manuscript = ws / "manuscripts" / "draft.tex"
    manuscript.parent.mkdir(parents=True, exist_ok=True)
    manuscript.write_text("\\documentclass{article}\n\\begin{document}\nHello.\n\\end{document}\n")
    return RunState(
        workspace_path=str(ws),
        budget_mode=mode,
        manuscript_path="manuscripts/draft.tex",
    )


def _payload(ws: Path) -> dict:
    return json.loads((ws / "quality_reports" / "sidecars" / "final_polish_manifest.json").read_text())["payload"]


def test_final_polish_succeeds_when_initial_pdf_compile_succeeds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    ws = tmp_path / "ws"
    state = _state_with_tex(ws)
    runner = DummyRunner()
    calls = 0

    monkeypatch.setattr(render_pdf.shutil, "which", lambda name: "/usr/bin/latexmk" if name == "latexmk" else None)

    def fake_run(cmd, cwd, capture_output, text, timeout, check):
        nonlocal calls
        calls += 1
        (ws / "manuscripts" / "draft.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
        return subprocess.CompletedProcess(cmd, returncode=0, stdout="OK", stderr="")

    monkeypatch.setattr(render_pdf.subprocess, "run", fake_run)

    polish.final_polish(state, runner, get_budget("fast-and-dirty"), _emitter(ws))

    assert state.manuscript_pdf_path == "manuscripts/draft.pdf"
    assert calls == 1
    assert [stage for stage, _ in runner.calls] == ["proofread_final", "validate_bib"]
    payload = _payload(ws)
    assert payload["pdf_compile_status"] == "ok"
    assert payload["pdf_compile_attempts"] == 1
    assert payload["latex_repair_attempts"] == 0
    assert payload["latex_repair_cap"] == 3


def test_final_polish_repairs_latex_then_succeeds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    ws = tmp_path / "ws"
    state = _state_with_tex(ws, mode="caffeinated-post-doc")
    runner = DummyRunner()
    calls = 0

    monkeypatch.setattr(render_pdf.shutil, "which", lambda name: "/usr/bin/latexmk" if name == "latexmk" else None)

    def fake_run(cmd, cwd, capture_output, text, timeout, check):
        nonlocal calls
        calls += 1
        if calls == 1:
            return subprocess.CompletedProcess(cmd, returncode=1, stdout="", stderr="! Undefined control sequence.\n")
        (ws / "manuscripts" / "draft.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
        return subprocess.CompletedProcess(cmd, returncode=0, stdout="OK", stderr="")

    monkeypatch.setattr(render_pdf.subprocess, "run", fake_run)

    polish.final_polish(state, runner, get_budget("caffeinated-post-doc"), _emitter(ws))

    assert state.manuscript_pdf_path == "manuscripts/draft.pdf"
    assert calls == 2
    repair_calls = [stage for stage, _ in runner.calls if stage and stage.startswith("final_polish_latex_repair")]
    assert repair_calls == ["final_polish_latex_repair_r1"]
    repair_prompt = next(prompt for stage, prompt in runner.calls if stage == "final_polish_latex_repair_r1")
    assert "Fix only LaTeX compilation blockers" in repair_prompt
    payload = _payload(ws)
    assert payload["pdf_compile_status"] == "ok"
    assert payload["pdf_compile_attempts"] == 2
    assert payload["latex_repair_attempts"] == 1
    assert payload["latex_repair_cap"] == 5
    assert payload["failure_reports"] == ["quality_reports/pdf_render_failure_final_polish_initial.md"]


@pytest.mark.parametrize(
    ("mode", "cap"),
    [
        ("fast-and-dirty", 3),
        ("caffeinated-post-doc", 5),
        ("tenure-track-professor", 10),
    ],
)
def test_final_polish_latex_repair_caps_are_mode_based(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    cap: int,
):
    ws = tmp_path / "ws"
    state = _state_with_tex(ws, mode=mode)
    runner = DummyRunner()
    compile_calls = 0

    monkeypatch.setattr(render_pdf.shutil, "which", lambda name: "/usr/bin/latexmk" if name == "latexmk" else None)

    def fake_run(cmd, cwd, capture_output, text, timeout, check):
        nonlocal compile_calls
        compile_calls += 1
        return subprocess.CompletedProcess(cmd, returncode=1, stdout="", stderr="! Missing $ inserted.\n")

    monkeypatch.setattr(render_pdf.subprocess, "run", fake_run)

    with pytest.raises(RuntimeError, match=f"{cap} LaTeX repair attempts"):
        polish.final_polish(state, runner, get_budget(mode), _emitter(ws))

    repair_calls = [stage for stage, _ in runner.calls if stage and stage.startswith("final_polish_latex_repair")]
    assert len(repair_calls) == cap
    assert compile_calls == cap + 1
    payload = _payload(ws)
    assert payload["pdf_compile_status"] == "failed"
    assert payload["pdf_compile_attempts"] == cap + 1
    assert payload["latex_repair_attempts"] == cap
    assert payload["latex_repair_cap"] == cap
    assert len(payload["failure_reports"]) == cap + 1


def test_final_polish_missing_latexmk_fails_without_repairs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    ws = tmp_path / "ws"
    state = _state_with_tex(ws)
    runner = DummyRunner()

    monkeypatch.setattr(render_pdf.shutil, "which", lambda name: None)
    monkeypatch.setattr(
        render_pdf.subprocess,
        "run",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not call latexmk")),
    )

    with pytest.raises(RuntimeError, match="latexmk binary not found"):
        polish.final_polish(state, runner, get_budget("fast-and-dirty"), _emitter(ws))

    repair_calls = [stage for stage, _ in runner.calls if stage and stage.startswith("final_polish_latex_repair")]
    assert repair_calls == []
    payload = _payload(ws)
    assert payload["pdf_compile_status"] == "tool_missing"
    assert payload["pdf_compile_attempts"] == 1
    assert payload["latex_repair_attempts"] == 0
