from pathlib import Path

import pytest

from auto_research.budget import get as get_budget
from auto_research.events import EventEmitter
from auto_research.stages import ingest
from auto_research.state import RunState


class UnusedRunner:
    pass


def test_ingest_skips_without_pdfs_when_research_idea_exists(tmp_path: Path):
    state = RunState(
        workspace_path=str(tmp_path),
        budget_mode="fast-and-dirty",
        research_idea="Do school funding reforms affect teacher retention?",
    )

    out = ingest.run(state, UnusedRunner(), get_budget("fast-and-dirty"), EventEmitter())

    assert out is state
    assert out.paper_summaries_path is None


def test_ingest_still_requires_pdfs_without_research_idea(tmp_path: Path):
    state = RunState(workspace_path=str(tmp_path), budget_mode="fast-and-dirty")

    with pytest.raises(RuntimeError, match="no PDFs"):
        ingest.run(state, UnusedRunner(), get_budget("fast-and-dirty"), EventEmitter())
