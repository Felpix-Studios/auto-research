import json
from pathlib import Path

import auto_research.ingest.papers as papers_module
from auto_research.claude_runner import ClaudeResult
from auto_research.ingest.papers import clean_extracted_text, summarize_papers


def test_clean_extracted_text_removes_null_bytes():
    assert clean_extracted_text("alpha\x00 beta\x00") == "alpha beta"


class StubRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None]] = []

    def run_json(
        self,
        prompt: str,
        workspace: Path,
        schema: dict,
        emit=None,
        stage: str | None = None,
        profile: str | None = None,
        timeout_s: int = 1800,
    ) -> dict:
        self.calls.append((prompt, stage))
        payload = json.loads(prompt.split("PAPERS JSON BEGINS", 1)[1].split("PAPERS JSON ENDS", 1)[0])
        return {
            "papers": [
                {
                    "filename": item["filename"],
                    "title": f"Title for {item['filename']}",
                    "authors": ["A"],
                    "year": "2026",
                    "abstract": "Abstract.",
                    "methods": "Methods.",
                    "key_findings": "Findings.",
                    "identified_gaps": "Gaps.",
                }
                for item in payload
            ]
        }

    def run(self, prompt: str, workspace: Path, emit=None, stage: str | None = None) -> ClaudeResult:
        self.calls.append((prompt, stage))
        payload = json.loads(prompt.split("PAPERS JSON BEGINS", 1)[1].split("PAPERS JSON ENDS", 1)[0])
        return ClaudeResult(
            exit_code=0,
            final_text=json.dumps(
                {
                    "papers": [
                        {
                            "filename": item["filename"],
                            "title": f"Title for {item['filename']}",
                            "authors": ["A"],
                            "year": "2026",
                            "abstract": "Abstract.",
                            "methods": "Methods.",
                            "key_findings": "Findings.",
                            "identified_gaps": "Gaps.",
                        }
                        for item in payload
                    ]
                }
            ),
        )


def test_summarize_papers_batches_same_task_once(tmp_path: Path, monkeypatch):
    pdfs = [tmp_path / "a.pdf", tmp_path / "b.pdf", tmp_path / "c.pdf"]
    monkeypatch.setattr(papers_module, "extract_text", lambda p: f"text for {p.name}")

    runner = StubRunner()
    summaries = summarize_papers(pdfs, tmp_path, runner, "be concise")

    assert len(runner.calls) == 1
    prompt, stage = runner.calls[0]
    assert stage == "ingest:batch_1"
    assert "a.pdf" in prompt
    assert "b.pdf" in prompt
    assert "c.pdf" in prompt
    assert [summary.title for summary in summaries] == [
        "Title for a.pdf",
        "Title for b.pdf",
        "Title for c.pdf",
    ]
