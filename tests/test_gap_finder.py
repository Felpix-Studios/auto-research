from pathlib import Path

import pytest

from auto_research.budget import get as get_budget
from auto_research.events import EventEmitter
from auto_research.stages import gap_finder
from auto_research.state import RunState


class UnusedRunner:
    def run_json(self, *args, **kwargs):
        raise AssertionError("gap_finder should not call Claude when summaries are all errors")


class CapturingRunner:
    def __init__(self):
        self.prompt = ""

    def run_json(self, prompt, *args, **kwargs):
        self.prompt = prompt
        return {
            "chosen_index": 0,
            "gaps": [
                {
                    "gap_description": "Minimum wage spillovers in adjacent counties",
                    "why_unaddressed": "Prior work does not emphasize border counties.",
                    "why_important": "Spillovers affect policy interpretation.",
                    "suggested_method": "Use an adjacent-county difference-in-differences design.",
                }
            ],
        }


def test_gap_finder_refuses_all_ingest_errors(tmp_path: Path):
    (tmp_path / "quality_reports").mkdir()
    (tmp_path / "quality_reports" / "paper_summaries.md").write_text(
        "# Paper Summaries\n\n## Broken\n_Ingest error:_ could not parse JSON\n"
    )
    state = RunState(workspace_path=str(tmp_path), budget_mode="fast-and-dirty")

    with pytest.raises(RuntimeError, match="no usable paper summaries"):
        gap_finder.run(state, UnusedRunner(), get_budget("fast-and-dirty"), EventEmitter())


def test_gap_finder_uses_research_idea_without_summaries(tmp_path: Path):
    idea = "Did minimum wage increases reduce restaurant employment in adjacent counties?"
    state = RunState(
        workspace_path=str(tmp_path),
        budget_mode="fast-and-dirty",
        research_idea=idea,
    )

    out = gap_finder.run(state, UnusedRunner(), get_budget("fast-and-dirty"), EventEmitter())

    assert out.gap_topic == idea
    assert out.gap_topic_slug == "did-minimum-wage-increases-reduce-restau"
    report = (tmp_path / "quality_reports" / "identified_gaps.md").read_text()
    assert "Initial Research Idea" in report
    assert idea in report


def test_gap_finder_includes_research_idea_with_summaries(tmp_path: Path):
    idea = "Did minimum wage increases reduce restaurant employment in adjacent counties?"
    (tmp_path / "quality_reports").mkdir()
    (tmp_path / "quality_reports" / "paper_summaries.md").write_text(
        "# Paper Summaries\n\n"
        "## Paper A\n"
        "- **File:** `a.pdf`\n\n"
        "**Key findings.** Restaurants near county borders respond to wage shocks.\n"
    )
    state = RunState(
        workspace_path=str(tmp_path),
        budget_mode="fast-and-dirty",
        research_idea=idea,
    )
    runner = CapturingRunner()

    out = gap_finder.run(state, runner, get_budget("fast-and-dirty"), EventEmitter())

    assert idea in runner.prompt
    assert "strong seed" in runner.prompt
    assert out.gap_topic == "Minimum wage spillovers in adjacent counties"


def test_gap_finder_uses_balanced_summary_digest_under_budget(tmp_path: Path):
    (tmp_path / "quality_reports").mkdir()
    sections = []
    for i in range(18):
        marker = "LAST_PAPER_MARKER" if i == 17 else f"marker-{i}"
        sections.append(
            "\n".join(
                [
                    f"## Paper {i}",
                    f"- **File:** `paper-{i}.pdf`",
                    "",
                    f"**Methods.** Difference-in-differences design {i}. " + ("methods filler " * 120),
                    f"**Key findings.** Finding {i} with {marker}. " + ("findings filler " * 120),
                    f"**Identified gaps.** Gap {i}. " + ("gap filler " * 120),
                ]
            )
        )
    (tmp_path / "quality_reports" / "paper_summaries.md").write_text(
        "# Paper Summaries\n\n" + "\n\n".join(sections)
    )
    state = RunState(workspace_path=str(tmp_path), budget_mode="fast-and-dirty")
    runner = CapturingRunner()

    gap_finder.run(state, runner, get_budget("fast-and-dirty"), EventEmitter())

    assert len(runner.prompt) < 30_000
    assert "Balanced digest of 18 paper summaries" in runner.prompt
    assert "LAST_PAPER_MARKER" in runner.prompt
    assert "full summaries remain available at quality_reports/paper_summaries.md" in runner.prompt
