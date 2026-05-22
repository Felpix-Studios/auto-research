import io
from pathlib import Path

import auto_research.control as control_module
from auto_research.budget import get as get_budget
from auto_research.context_builder import PromptBuilder
from auto_research.control import process_pending_inputs, queue_input
from auto_research.events import EventEmitter
from auto_research.ingest.papers import PaperSummary
from auto_research.state import RunState
from auto_research.user_context import append_context_to_prompt, context_suffix
from auto_research.workspace import create_workspace


class UnusedRunner:
    pass


def test_queued_message_is_available_as_prompt_suffix(tmp_path: Path):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    state = RunState(workspace_path=str(ws), budget_mode="fast-and-dirty", run_id="run-1")
    queue_input(ws, message="focus on measurement error", attachments=[])

    process_pending_inputs(
        ws,
        UnusedRunner(),
        get_budget("fast-and-dirty"),
        EventEmitter(stream=io.StringIO(), run_id="run-1"),
        state,
    )

    assert "focus on measurement error" in (ws / "CLAUDE.md").read_text()
    assert "focus on measurement error" in context_suffix(ws)
    assert "focus on measurement error" in append_context_to_prompt("base prompt", ws)


def test_empty_user_context_does_not_change_prompt(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()

    assert context_suffix(ws) == ""
    assert append_context_to_prompt("base prompt", ws) == "base prompt"


def test_prompt_builder_writes_large_user_context_manifest(tmp_path: Path):
    ws = tmp_path / "ws"
    (ws / "quality_reports").mkdir(parents=True)
    (ws / "quality_reports" / "user_context.md").write_text(
        "must keep the empirical claim caveated\n" + ("large context line\n" * 600)
    )

    prompt = (
        PromptBuilder(stage="draft", workspace=ws)
        .add_instruction("required", "/write-paper from spec", required=True)
        .add_user_context(max_chars=1000)
        .render()
    )

    manifest = ws / "quality_reports" / "sidecars" / "user_context_manifest.json"
    assert manifest.exists()
    assert "Large user context was summarized" in prompt
    assert "must keep the empirical claim caveated" in prompt


def test_uploaded_pdf_is_summarized_into_user_context(tmp_path: Path, monkeypatch):
    ws = tmp_path / "ws"
    create_workspace(ws, field="econ", author="A", project_name="P")
    state = RunState(workspace_path=str(ws), budget_mode="fast-and-dirty", run_id="run-1")
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    queue_input(ws, message="", attachments=[pdf])

    def fake_summarize_papers(pdf_paths, workspace, runner, rigor_hint, emit=None):
        return [
            PaperSummary(
                filename=pdf_paths[0].name,
                title="Uploaded Paper",
                year="2025",
                key_findings="Uploaded finding.",
                identified_gaps="Uploaded gap.",
            )
        ]

    monkeypatch.setattr(control_module, "summarize_papers", fake_summarize_papers)
    stream = io.StringIO()
    process_pending_inputs(
        ws,
        UnusedRunner(),
        get_budget("fast-and-dirty"),
        EventEmitter(stream=stream, run_id="run-1"),
        state,
    )

    assert "Uploaded Paper" in (ws / "quality_reports/attachment_summaries.md").read_text()
    assert "Uploaded finding." in (ws / "quality_reports/user_context.md").read_text()
    assert '"type": "attachment_summary_done"' in stream.getvalue()
