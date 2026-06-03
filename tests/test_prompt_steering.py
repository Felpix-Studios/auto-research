import io
import json
from pathlib import Path

from auto_research.budget import get as get_budget
from auto_research.claude_runner import ClaudeResult
from auto_research.events import EventEmitter
from auto_research.schemas import DATA_SELECTION_SCHEMA
from auto_research.stage_policy import CLAUDE_IDLE_TIMEOUT_S
from auto_research.stages import analysis, data_acquirer, lit_review
from auto_research.state import RunState


def _emitter(ws: Path) -> EventEmitter:
    return EventEmitter(ws / "events.jsonl", stream=io.StringIO(), run_id="run-1")


def _events(ws: Path) -> list[dict]:
    path = ws / "events.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


def _state(ws: Path) -> RunState:
    return RunState(
        workspace_path=str(ws),
        budget_mode="fast-and-dirty",
        research_track="empirical",
        gap_topic="Do LLMs exhibit systematic political bias?",
        gap_topic_slug="llm-bias",
    )


def test_data_finder_prompt_contains_bounded_contract_and_retry_modes(tmp_path: Path):
    state = _state(tmp_path)
    budget = get_budget("fast-and-dirty")

    first = data_acquirer._build_data_finder_prompt(
        state,
        budget,
        tmp_path,
        extra_context=None,
        attempt=1,
    )
    second = data_acquirer._build_data_finder_prompt(
        state,
        budget,
        tmp_path,
        extra_context=None,
        attempt=2,
    )
    third = data_acquirer._build_data_finder_prompt(
        state,
        budget,
        tmp_path,
        extra_context="reviewer concern",
        attempt=3,
    )

    assert "AutoResearch bounded execution contract" in first
    assert "Fast triage before Explorer fanout" in first
    assert "Use at most 3 WebSearch calls and 2 WebFetch calls" in first
    assert "Critique at most 5 candidates" in first
    assert "Synthetic/generated data handling" in first
    assert "identification-compatible" in first
    assert "claim strength as exploratory/descriptive" in first
    assert "Budget guidance for data-finder" in first
    assert "R ingest recipe" in first
    assert 'analysis_language="r"' in first
    assert "Current IPUMS API collection map" in first
    assert "collection=cps" in first
    assert "collection=usa" in first
    assert "collection=international" in first
    assert "collection=nhgis" in first
    assert "collection=ihgis" in first
    assert 'source_kind="ipums_microdata"' in first
    assert 'source_kind="ipums_nhgis"' in first
    assert 'source_kind="ipums_ihgis"' in first
    assert "Microdata requests require exact `collection`, exact `samples`, exact `variables`" in first
    assert "NHGIS/IHGIS extract requests require" in first
    assert "follow citation chains" not in first
    assert "Retry mode: prior data-finder attempt" in second
    assert "Recovery mode: complete the required data-selection decision" in third
    assert "reviewer concern" in third


def test_data_finder_prompt_uses_selected_analysis_language(tmp_path: Path):
    budget = get_budget("fast-and-dirty")
    r_state = _state(tmp_path)
    py_state = _state(tmp_path)
    py_state.analysis_language = "python"

    r_prompt = data_acquirer._build_data_finder_prompt(
        r_state,
        budget,
        tmp_path,
        extra_context=None,
        attempt=1,
    )
    py_prompt = data_acquirer._build_data_finder_prompt(
        py_state,
        budget,
        tmp_path,
        extra_context=None,
        attempt=1,
    )

    assert "R ingest recipe" in r_prompt
    assert 'analysis_language="r"' in r_prompt
    assert "Python ingest recipe" in py_prompt
    assert 'analysis_language="python"' in py_prompt


def test_data_finder_omits_spec_markdown_when_spec_manifest_present(tmp_path: Path):
    quality = tmp_path / "quality_reports"
    sidecars = quality / "sidecars"
    specs = quality / "specs"
    sidecars.mkdir(parents=True)
    specs.mkdir(parents=True)
    spec_body = "# Spec\n\nUNIQUE FULL SPEC BODY SHOULD NOT BE INJECTED\n"
    (specs / "project_spec_topic.md").write_text(spec_body)
    (sidecars / "spec_manifest.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "sidecar_type": "spec_manifest",
                "stage": "research_design",
                "status": "ok",
                "source_markdown": "quality_reports/specs/project_spec_topic.md",
                "payload": {
                    "research_question": "Does X affect Y?",
                    "research_track": "empirical",
                    "scope_constraints": {"geography": "US"},
                },
            }
        )
        + "\n"
    )

    prompt = data_acquirer._build_data_finder_prompt(
        _state(tmp_path),
        get_budget("fast-and-dirty"),
        tmp_path,
        extra_context=None,
        attempt=1,
    )

    assert "Does X affect Y?" in prompt
    assert "UNIQUE FULL SPEC BODY SHOULD NOT BE INJECTED" not in prompt


def test_analysis_prompt_has_single_data_selection_representation(tmp_path: Path):
    quality = tmp_path / "quality_reports"
    sidecars = quality / "sidecars"
    quality.mkdir(parents=True)
    sidecars.mkdir()
    selection = {
        "data_available": True,
        "automatable": True,
        "best_dataset": "Test data",
        "access_type": "public_download",
        "source_url_or_path": "https://example.com/data.csv",
        "analysis_goal": "Estimate the wage effect.",
        "reasoning": "Use real data.",
        "required_sources": [],
    }
    (quality / "data_selection_topic.json").write_text(json.dumps(selection))
    (quality / "data_exploration_topic.md").write_text("UNIQUE DATA FINDER REPORT BODY")
    (sidecars / "data_selection_manifest.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "sidecar_type": "data_selection_manifest",
                "stage": "data_finder",
                "status": "ok",
                "payload": selection,
            }
        )
        + "\n"
    )
    state = _state(tmp_path)
    state.data_selection_path = "quality_reports/data_selection_topic.json"
    state.data_finder_report_path = "quality_reports/data_exploration_topic.md"
    state.data_source = "https://example.com/data.csv"

    prompt = analysis._analysis_prompt(state, tmp_path, get_budget("fast-and-dirty"), 1, None)

    assert prompt.count("Estimate the wage effect.") >= 1
    assert "UNIQUE DATA FINDER REPORT BODY" not in prompt
    assert "Data Selection Digest" in prompt


def test_data_selection_schema_accepts_required_source_contract():
    properties = DATA_SELECTION_SCHEMA["properties"]

    assert "required_sources" in properties
    assert "candidate_datasets" in properties
    source_schema = properties["required_sources"]["items"]
    assert source_schema["required"] == [
        "role",
        "name",
        "access_type",
        "source_kind",
        "url_or_path",
        "required",
    ]
    source_kinds = set(source_schema["properties"]["source_kind"]["enum"])
    assert {"ipums_microdata", "ipums_nhgis", "ipums_ihgis"}.issubset(source_kinds)


def test_lit_review_prompt_contains_low_effort_librarian_plan(tmp_path: Path):
    state = _state(tmp_path)
    prompt = lit_review._build_lit_review_prompt(
        state,
        get_budget("fast-and-dirty"),
        tmp_path,
        topic=state.gap_topic,
    )

    assert prompt.startswith("/lit-review Do LLMs exhibit systematic political bias?")
    assert "AutoResearch effort-specific lit-review contract" in prompt
    assert "Effort mode: Low." in prompt
    assert "Requested total librarian agents: 3." in prompt
    assert "Anchor-paper target: roughly 3 most relevant papers" in prompt
    assert "autoresearch-paper-sources" in prompt
    assert "Do not invent URLs" in prompt
    assert "Use 1 librarian agent to browse the angle of top journals" in prompt
    assert "top 3 most relevant papers" in prompt
    assert "1 librarian agent on backwards citation chains" in prompt
    assert "1 librarian agent on forwards citation chains" in prompt
    assert "In total, you should deploy 3 librarian agents." in prompt
    assert "NBER + SSRN + IZA" not in prompt
    assert "secondary + adjacent journals" not in prompt
    assert "Do not dispatch optional exploratory Librarian agents beyond the selected effort-specific plan" in prompt
    assert "Pass the following bounded-output instruction verbatim" in prompt
    assert "Use the roughly 3 anchor papers selected by the first-pass discovery agents" in prompt
    assert "Do not discard relevant papers found within the bounded search" in prompt
    assert "finish the full manuscript workflow automatically; follow citation chains" not in prompt


def test_lit_review_prompt_contains_medium_effort_librarian_plan(tmp_path: Path):
    state = _state(tmp_path)
    prompt = lit_review._build_lit_review_prompt(
        state,
        get_budget("caffeinated-post-doc"),
        tmp_path,
        topic=state.gap_topic,
    )

    assert prompt.startswith("/lit-review Do LLMs exhibit systematic political bias?")
    assert "AutoResearch effort-specific lit-review contract" in prompt
    assert "Effort mode: Medium." in prompt
    assert "Requested total librarian agents: 4." in prompt
    assert "Anchor-paper target: roughly 5 most relevant papers" in prompt
    assert "Use 1 librarian agent to browse the angle of top journals" in prompt
    assert "1 librarian agent to browse NBER + SSRN + IZA type sources" in prompt
    assert "From these 2 agents, identify roughly the top 5 most relevant papers." in prompt
    assert "1 librarian agent on backwards citation chains" in prompt
    assert "1 librarian agent on forwards citation chains" in prompt
    assert "In total, you should deploy 4 librarian agents." in prompt
    assert "Use the roughly 5 anchor papers selected by the first-pass discovery agents" in prompt


def test_lit_review_prompt_contains_high_effort_librarian_plan(tmp_path: Path):
    state = _state(tmp_path)
    prompt = lit_review._build_lit_review_prompt(
        state,
        get_budget("tenure-track-professor"),
        tmp_path,
        topic=state.gap_topic,
    )

    assert prompt.startswith("/lit-review Do LLMs exhibit systematic political bias?")
    assert "AutoResearch effort-specific lit-review contract" in prompt
    assert "Effort mode: High." in prompt
    assert "Requested total librarian agents: 5." in prompt
    assert "Anchor-paper target: roughly 7 most relevant papers" in prompt
    assert "Use default behavior" in prompt
    assert "1 agent browsing top journals" in prompt
    assert "1 agent browsing NBER + SSRN + IZA type sources" in prompt
    assert "1 agent browsing secondary + adjacent journals" in prompt
    assert "top 7 most relevant papers" in prompt
    assert "1 agent doing backwards citation chain" in prompt
    assert "1 agent doing forwards citation chain" in prompt
    assert "Use the roughly 7 anchor papers selected by the first-pass discovery agents" in prompt


class RetryDataRunner:
    def __init__(self) -> None:
        self.calls = 0
        self.prompts: list[str] = []
        self.kwargs: list[dict] = []
        self.sleeps: list[float] = []

    def run(self, prompt: str, workspace: Path, **kwargs) -> ClaudeResult:
        self.calls += 1
        self.prompts.append(prompt)
        self.kwargs.append(kwargs)
        if self.calls == 1:
            return ClaudeResult(
                exit_code=1,
                transient_class="idle_timeout",
                slash_commands=["social-science-research:data-finder"],
                trace_path="traces/run-1/0001_data_finder",
            )
        quality = workspace / "quality_reports"
        quality.mkdir(parents=True, exist_ok=True)
        (quality / "data_exploration_llm-bias.md").write_text("# Data Exploration\n")
        (quality / "data_selection_llm-bias.json").write_text(
            json.dumps(
                {
                    "data_available": True,
                    "automatable": True,
                    "best_dataset": "Public Test Dataset",
                    "access_type": "public_download",
                    "source_url_or_path": "https://example.com/public.csv",
                    "analysis_goal": "Analyze public data.",
                    "reasoning": "Public and scriptable.",
                }
            )
        )
        return ClaudeResult(exit_code=0, slash_commands=["social-science-research:data-finder"])

    def _sleep_with_cancel(self, duration_s: float) -> None:
        self.sleeps.append(duration_s)


def test_data_finder_retries_transient_without_wall_timeout(tmp_path: Path):
    state = _state(tmp_path)
    runner = RetryDataRunner()

    result = data_acquirer.run(state, runner, get_budget("fast-and-dirty"), _emitter(tmp_path))

    assert result.data_finder_report_path == "quality_reports/data_exploration_llm-bias.md"
    assert runner.calls == 2
    assert runner.kwargs[0]["stage"] == "data_finder"
    assert runner.kwargs[0]["timeout_s"] is None
    assert runner.kwargs[0]["idle_timeout_s"] == CLAUDE_IDLE_TIMEOUT_S
    assert runner.kwargs[0]["max_retries"] == 0
    assert "Retry mode: prior data-finder attempt" in runner.prompts[1]
    assert runner.sleeps == [30.0]
    events = _events(tmp_path)
    retry = next(e for e in events if e["type"] == "stage_retrying")
    assert retry["transient_class"] == "idle_timeout"
    assert retry["next_backoff_s"] == 30.0


class PartialDataRunner:
    def run(self, prompt: str, workspace: Path, **kwargs) -> ClaudeResult:
        quality = workspace / "quality_reports"
        quality.mkdir(parents=True, exist_ok=True)
        (quality / "data_selection_llm-bias.json").write_text(
            json.dumps(
                {
                    "data_available": True,
                    "automatable": True,
                    "best_dataset": "Sidecar Only Dataset",
                    "access_type": "public_download",
                    "source_url_or_path": "https://example.com/data.csv",
                    "analysis_goal": "Analyze sidecar data.",
                    "reasoning": "The JSON decision is valid.",
                }
            )
        )
        return ClaudeResult(
            exit_code=1,
            transient_class="wall_clock",
            slash_commands=["social-science-research:data-finder"],
            trace_path="traces/run-1/0001_data_finder",
        )


def test_data_finder_salvages_valid_partial_artifacts_after_nonzero_exit(tmp_path: Path):
    state = _state(tmp_path)

    result = data_acquirer.run(state, PartialDataRunner(), get_budget("fast-and-dirty"), _emitter(tmp_path))

    assert result.data_finder_report_path == "quality_reports/data_exploration_llm-bias.md"
    assert (tmp_path / result.data_finder_report_path).exists()
    events = _events(tmp_path)
    assert any(e["type"] == "artifact_salvaged" for e in events)
    recovered = next(e for e in events if e["type"] == "stage_recovered")
    assert recovered["transient_class"] == "wall_clock"


class GeneratedDataRunner:
    def run(self, prompt: str, workspace: Path, **kwargs) -> ClaudeResult:
        quality = workspace / "quality_reports"
        quality.mkdir(parents=True, exist_ok=True)
        (quality / "data_selection_llm-bias.json").write_text(
            json.dumps(
                {
                    "data_available": True,
                    "automatable": True,
                    "best_dataset": "LLM API response collection",
                    "access_type": "public_api",
                    "source_url_or_path": "https://api.example.com",
                    "analysis_goal": "Collect model responses from an LLM API.",
                    "reasoning": "generated_or_api_experiment using prompt/API parameters.",
                    "data_path_type": "generated_or_api_experiment",
                }
            )
        )
        return ClaudeResult(exit_code=0, slash_commands=["social-science-research:data-finder"])


def test_data_finder_generated_api_without_opt_in_marks_automatable_false(tmp_path: Path):
    state = _state(tmp_path)
    state.allow_generated_data_collection = True

    result = data_acquirer.run(state, GeneratedDataRunner(), get_budget("fast-and-dirty"), _emitter(tmp_path))

    assert result.research_track == "empirical"
    assert result.used_theoretical_fallback is False
    assert result.data_available is True
    assert result.data_automatable is False
    assert list((tmp_path / "quality_reports").glob("synthetic_data_selection_rejected_*.md"))
    assert not list((tmp_path / "quality_reports").glob("data_fallback_*.md"))
    selection = json.loads((tmp_path / result.data_selection_path).read_text())
    assert selection["automatable"] is False
    assert selection["access_type"] == "manual"


class RetryLitRunner:
    def __init__(self) -> None:
        self.calls = 0
        self.kwargs: list[dict] = []
        self.sleeps: list[float] = []

    def run(self, prompt: str, workspace: Path, **kwargs) -> ClaudeResult:
        self.calls += 1
        self.kwargs.append(kwargs)
        if self.calls == 1:
            return ClaudeResult(
                exit_code=1,
                transient_class="idle_timeout",
                slash_commands=["social-science-research:lit-review"],
                trace_path="traces/run-1/0001_lit_review",
            )
        quality = workspace / "quality_reports"
        quality.mkdir(parents=True, exist_ok=True)
        (quality / "lit_review_llm-bias.md").write_text(
            "# Lit Review\n\nText.\n\n```bibtex\n@article{test2026, title={T}, author={A}, year={2026}}\n```\n"
        )
        return ClaudeResult(exit_code=0, slash_commands=["social-science-research:lit-review"])

    def _sleep_with_cancel(self, duration_s: float) -> None:
        self.sleeps.append(duration_s)


def test_lit_review_retries_transient_and_uses_no_wall_timeout(tmp_path: Path):
    state = _state(tmp_path)
    runner = RetryLitRunner()

    result = lit_review.run(state, runner, get_budget("fast-and-dirty"), _emitter(tmp_path))

    assert result.lit_review_report_path == "quality_reports/lit_review_llm-bias.md"
    assert runner.calls == 2
    assert runner.kwargs[0]["stage"] == "lit_review"
    assert runner.kwargs[0]["timeout_s"] is None
    assert runner.kwargs[0]["idle_timeout_s"] == CLAUDE_IDLE_TIMEOUT_S
    assert runner.kwargs[0]["max_retries"] == 0
    assert runner.sleeps == [30.0]
    events = _events(tmp_path)
    assert any(e["type"] == "stage_retrying" and e["stage"] == "lit_review" for e in events)
    assert not any(e["type"] == "plugin_prompt_warning" for e in events)
