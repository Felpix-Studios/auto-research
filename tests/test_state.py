from pathlib import Path

from auto_research.state import RunState, ThreadStatus


def test_runstate_defaults():
    s = RunState(workspace_path="/tmp/ws", budget_mode="fast-and-dirty")
    assert s.status == ThreadStatus.IDLE.value
    assert s.stages_completed == []
    assert s.cost_usd == 0.0
    assert s.manuscript_path is None
    assert s.analysis_language == "r"
    assert s.analysis_rounds_run == 0
    assert s.analysis_review_report_paths == []
    assert s.r_review_report_paths == []


def test_runstate_roundtrip(tmp_path: Path):
    s = RunState(
        workspace_path=str(tmp_path),
        budget_mode="caffeinated-post-doc",
        status=ThreadStatus.RUNNING.value,
        stages_completed=["ingest", "gap_finder"],
        cost_usd=1.23,
        gap_topic="something interesting",
        gap_topic_slug="something-interesting",
        research_idea="Does zoning reform affect rents?",
    )
    sp = tmp_path / "state.json"
    s.save(sp)
    loaded = RunState.load(sp)
    assert loaded == s


def test_load_or_create_creates(tmp_path):
    s = RunState.load_or_create(tmp_path, "fast-and-dirty")
    assert s.budget_mode == "fast-and-dirty"
    assert s.status == ThreadStatus.IDLE.value


def test_load_or_create_loads(tmp_path):
    s = RunState(workspace_path=str(tmp_path), budget_mode="x", cost_usd=5.5)
    s.save(tmp_path / "state.json")
    again = RunState.load_or_create(tmp_path, "ignored")
    assert again.cost_usd == 5.5


def test_runstate_tolerates_extra_fields(tmp_path):
    """Future-proof: state.json may contain fields we don't know about."""
    import json

    data = {
        "workspace_path": str(tmp_path),
        "budget_mode": "fast-and-dirty",
        "unknown_field_from_the_future": 42,
    }
    (tmp_path / "state.json").write_text(json.dumps(data))
    s = RunState.load(tmp_path / "state.json")
    assert s.workspace_path == str(tmp_path)


def test_runstate_loads_existing_files_without_new_fields(tmp_path):
    import json

    data = {
        "workspace_path": str(tmp_path),
        "budget_mode": "fast-and-dirty",
        "status": "done",
        "stages_completed": ["ingest", "gap_finder"],
    }
    (tmp_path / "state.json").write_text(json.dumps(data))

    s = RunState.load(tmp_path / "state.json")

    assert s.research_track is None
    assert s.data_available is None
    assert s.analysis_language == "r"
    assert s.analysis_review_report_paths == []
    assert s.r_review_report_paths == []


def test_runstate_normalizes_analysis_language_variants(tmp_path):
    import json

    for raw, expected in [
        (None, "r"),
        ("R", "r"),
        ("r", "r"),
        ("Python", "python"),
        ("python", "python"),
    ]:
        data = {
            "workspace_path": str(tmp_path),
            "budget_mode": "fast-and-dirty",
        }
        if raw is not None:
            data["analysis_language"] = raw
        (tmp_path / "state.json").write_text(json.dumps(data))
        state = RunState.load(tmp_path / "state.json")
        assert state.analysis_language == expected


def test_runstate_backfills_generic_analysis_review_fields_from_legacy_r(tmp_path):
    import json

    data = {
        "workspace_path": str(tmp_path),
        "budget_mode": "fast-and-dirty",
        "analysis_language": "R",
        "r_review_report_paths": ["quality_reports/test_r_review.md"],
        "r_review_critical_count": 1,
        "r_review_high_count": 2,
    }
    (tmp_path / "state.json").write_text(json.dumps(data))

    state = RunState.load(tmp_path / "state.json")

    assert state.analysis_language == "r"
    assert state.analysis_review_report_paths == ["quality_reports/test_r_review.md"]
    assert state.analysis_review_critical_count == 1
    assert state.analysis_review_high_count == 2
