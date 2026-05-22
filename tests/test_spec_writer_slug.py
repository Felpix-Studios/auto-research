from auto_research.events import EventEmitter
from auto_research.stages import spec_writer
from auto_research.stages.spec_writer import _slugify
from auto_research.state import RunState


def test_slugify_preserves_complete_topic_under_limit() -> None:
    assert (
        _slugify("Do LLMs exhibit systematic political bias?")
        == "do-llms-exhibit-systematic-political-bias"
    )


def test_slugify_cuts_long_slugs_at_word_boundary() -> None:
    raw = (
        "Research question about institutional trust and model evaluation in public "
        "administration accountability transparency and governance"
    )
    slug = _slugify(raw)
    assert len(slug) <= 80
    assert not slug.endswith("-")
    assert slug == "research-question-about-institutional-trust-and-model-evaluation-in-public"


def test_slugify_strips_edges_and_collapses_punctuation() -> None:
    assert _slugify(" -- What!!!  counts as   evidence??? -- ") == "what-counts-as-evidence"


def test_slugify_falls_back_to_hard_cut_when_no_boundary() -> None:
    slug = _slugify("x" * 100)
    assert slug == "x" * 80


def test_spec_writer_writes_single_canonical_spec_and_alias_stub(tmp_path):
    state = RunState(
        workspace_path=str(tmp_path),
        budget_mode="fast-and-dirty",
        gap_topic_slug="topic",
        gap_topic="Does X affect Y?",
    )
    design = {
        "final_research_question": "Does X affect Y?",
        "research_track": "empirical",
        "proposed_empirical_strategy": "Difference-in-differences.",
    }

    result = spec_writer.write_spec(
        state,
        tmp_path,
        design,
        EventEmitter(),
        spec_mode="refined_research_design",
    )

    canonical = tmp_path / "quality_reports" / "specs" / "project_spec_topic.md"
    alias = tmp_path / "quality_reports" / "project_spec_topic.md"
    assert result.project_spec_path == "quality_reports/specs/project_spec_topic.md"
    assert "## Research Question" in canonical.read_text()
    alias_text = alias.read_text()
    assert "Project Spec Alias" in alias_text
    assert "Canonical spec: `quality_reports/specs/project_spec_topic.md`" in alias_text
    assert "## Empirical Strategy" not in alias_text


def test_duplicate_identical_specs_are_migrated_to_alias_stub(tmp_path):
    quality = tmp_path / "quality_reports"
    specs = quality / "specs"
    specs.mkdir(parents=True)
    body = "# Research Project: Test\n\n## Research Question\n\nDoes X affect Y?\n"
    (quality / "project_spec_topic.md").write_text(body)
    (specs / "project_spec_topic.md").write_text(body)

    canonical = spec_writer.migrate_duplicate_specs(tmp_path, EventEmitter())

    assert canonical == specs / "project_spec_topic.md"
    alias_text = (quality / "project_spec_topic.md").read_text()
    assert "Project Spec Alias" in alias_text
    assert body != alias_text


def test_duplicate_conflicting_specs_emit_conflict(tmp_path):
    class Recorder:
        def __init__(self):
            self.events = []

        def emit(self, event_type, **fields):
            self.events.append({"type": event_type, **fields})

    quality = tmp_path / "quality_reports"
    specs = quality / "specs"
    specs.mkdir(parents=True)
    (quality / "project_spec_topic.md").write_text("# Top\n")
    (specs / "project_spec_topic.md").write_text("# Canonical\n")
    recorder = Recorder()

    canonical = spec_writer.migrate_duplicate_specs(tmp_path, recorder)

    assert canonical == specs / "project_spec_topic.md"
    assert any(event["type"] == "duplicate_spec_conflict" for event in recorder.events)
    assert (quality / "project_spec_topic.md").read_text() == "# Top\n"
