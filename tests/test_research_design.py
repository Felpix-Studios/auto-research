import io
from pathlib import Path

from auto_research.budget import get as get_budget
from auto_research.events import EventEmitter
from auto_research.stages import research_design
from auto_research.state import RunState


class CapturingRunner:
    def __init__(self) -> None:
        self.prompt = ""

    def run_json(self, prompt, workspace, **kwargs):
        self.prompt = prompt
        return {
            "final_research_question": "How does measurement error affect wage estimates?",
            "research_track": "theoretical",
            "proposed_empirical_strategy": "",
            "treatment": "",
            "outcome": "",
            "controls": "",
            "geography": "",
            "time_period": "",
            "unit_of_analysis": "",
            "data_requirements": "No empirical data required.",
            "theoretical_contribution": "Clarify measurement error mechanisms.",
            "reasoning": "The available evidence supports a synthesis.",
        }


def test_research_design_prompt_includes_user_context_once(tmp_path: Path):
    ws = tmp_path / "ws"
    quality = ws / "quality_reports"
    quality.mkdir(parents=True)
    (quality / "project_spec_seed.md").write_text("# Seed\n")
    (quality / "paper_summaries.md").write_text("# Summaries\n")
    (quality / "lit_review_topic.md").write_text("# Lit Review\n")
    (quality / "user_context.md").write_text(
        "# User Context\n\nfocus on measurement error\n"
    )
    (ws / "CLAUDE.md").write_text("**Author:** A\n")
    state = RunState(
        workspace_path=str(ws),
        budget_mode="fast-and-dirty",
        gap_topic="Initial topic",
        gap_topic_slug="topic",
        lit_review_report_path="quality_reports/lit_review_topic.md",
    )
    runner = CapturingRunner()

    research_design.run(
        state,
        runner,
        get_budget("fast-and-dirty"),
        EventEmitter(ws / "events.jsonl", stream=io.StringIO(), run_id="run-1"),
    )

    assert runner.prompt.count("focus on measurement error") == 1
    assert "USER CONTEXT\n---" not in runner.prompt
    assert "USER STEERING CONTEXT BEGIN" in runner.prompt
