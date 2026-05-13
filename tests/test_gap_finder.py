from pathlib import Path

import pytest

from auto_research.budget import get as get_budget
from auto_research.events import EventEmitter
from auto_research.stages import gap_finder
from auto_research.state import RunState


class UnusedRunner:
    def run_json(self, *args, **kwargs):
        raise AssertionError("gap_finder should not call Claude when summaries are all errors")


def test_gap_finder_refuses_all_ingest_errors(tmp_path: Path):
    (tmp_path / "quality_reports").mkdir()
    (tmp_path / "quality_reports" / "paper_summaries.md").write_text(
        "# Paper Summaries\n\n## Broken\n_Ingest error:_ could not parse JSON\n"
    )
    state = RunState(workspace_path=str(tmp_path), budget_mode="fast-and-dirty")

    with pytest.raises(RuntimeError, match="no usable paper summaries"):
        gap_finder.run(state, UnusedRunner(), get_budget("fast-and-dirty"), EventEmitter())

