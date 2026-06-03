from pathlib import Path

from auto_research.runners.tools import WorkspaceTools


def test_tool_harness_rejects_path_traversal(tmp_path: Path):
    tools = WorkspaceTools(tmp_path)
    result = tools.run("read_file", {"path": "../secret.txt"})
    assert not result.ok
    assert "escapes workspace" in result.content


def test_tool_harness_rejects_protected_write(tmp_path: Path):
    tools = WorkspaceTools(tmp_path)
    result = tools.run("write_file", {"path": "Bibliography_base.bib", "content": "x"})
    assert not result.ok
    assert "protected file" in result.content


def test_tool_harness_reads_materialized_plugin_files(tmp_path: Path):
    plugin_file = (
        tmp_path
        / ".auto_research"
        / "plugin"
        / "social-science-research"
        / "skills"
        / "data-analysis"
        / "references"
        / "identification-r.md"
    )
    plugin_file.parent.mkdir(parents=True)
    plugin_file.write_text("# Identification Diagnostics\n")
    tools = WorkspaceTools(tmp_path)

    result = tools.run(
        "read_file",
        {"path": ".auto_research/plugin/social-science-research/skills/data-analysis/references/identification-r.md"},
    )

    assert result.ok
    assert "Identification Diagnostics" in result.content


def test_tool_harness_rejects_materialized_plugin_writes(tmp_path: Path):
    tools = WorkspaceTools(tmp_path)
    result = tools.run(
        "write_file",
        {
            "path": ".auto_research/plugin/social-science-research/skills/data-analysis/references/identification-r.md",
            "content": "x",
        },
    )
    assert not result.ok
    assert "protected plugin copy" in result.content


def test_tool_harness_runs_allowed_command_without_secret_env(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "secret")
    tools = WorkspaceTools(tmp_path)
    result = tools.run(
        "run_command",
        {
            "argv": [
                "python3",
                "-c",
                "import os; print('OPENAI_API_KEY' in os.environ)",
            ]
        },
    )
    assert result.ok
    assert "False" in result.content


def test_tool_harness_rejects_disallowed_command(tmp_path: Path):
    tools = WorkspaceTools(tmp_path)
    result = tools.run("run_command", {"argv": ["sh", "-c", "echo no"]})
    assert not result.ok
    assert "command not allowed" in result.content
