from pathlib import Path

from auto_research import engine
from auto_research.state import RunState


def test_init_analysis_language_python_persists(tmp_path: Path):
    ws = tmp_path / "ws"

    rc = engine.main(
        [
            "init",
            "--workspace",
            str(ws),
            "--field",
            "econ",
            "--author",
            "A",
            "--project-name",
            "P",
            "--mode",
            "fast-and-dirty",
            "--analysis-language",
            "python",
        ]
    )

    assert rc == 0
    assert RunState.load(ws / "state.json").analysis_language == "python"


def test_run_analysis_language_override_flows_to_orchestrator(monkeypatch, tmp_path: Path):
    captured = {}

    def fake_run(workspace, mode, **kwargs):
        captured["workspace"] = workspace
        captured["mode"] = mode
        captured["analysis_language"] = kwargs.get("analysis_language")
        return 0

    monkeypatch.setattr(engine, "orchestrator_run", fake_run)

    rc = engine.main(
        [
            "run",
            "--workspace",
            str(tmp_path),
            "--mode",
            "fast-and-dirty",
            "--analysis-language",
            "python",
        ]
    )

    assert rc == 0
    assert captured["analysis_language"] == "python"


def test_allow_generated_data_flag_is_ignored(monkeypatch, tmp_path: Path, capsys):
    captured = {}

    def fake_run(workspace, mode, **kwargs):
        captured["workspace"] = workspace
        captured["mode"] = mode
        captured["allow_generated_data_collection"] = kwargs.get("allow_generated_data_collection")
        return 0

    monkeypatch.setattr(engine, "orchestrator_run", fake_run)

    rc = engine.main(
        [
            "run",
            "--workspace",
            str(tmp_path),
            "--mode",
            "fast-and-dirty",
            "--allow-generated-data-collection",
        ]
    )

    assert rc == 0
    assert captured["allow_generated_data_collection"] is True
    assert "deprecated and ignored" in capsys.readouterr().err
