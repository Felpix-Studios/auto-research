from pathlib import Path

from auto_research import engine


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
