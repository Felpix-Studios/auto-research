import json
import shutil
from pathlib import Path

from auto_research.plugin_bundle import (
    PluginSourceMode,
    bundled_plugin_root,
    compute_plugin_tree_hash,
    load_stage_plugin_context,
    materialize_plugin_for_workspace,
    resolve_plugin_bundle,
    validate_plugin_bundle,
)


def test_bundled_plugin_root_resolves_package_snapshot():
    root = bundled_plugin_root()
    assert (root / ".claude-plugin" / "plugin.json").exists()
    bundle = resolve_plugin_bundle("bundled")
    assert bundle.source_mode == PluginSourceMode.BUNDLED
    assert bundle.version == "1.0.4"
    assert bundle.tree_hash


def test_bundled_plugin_root_resolves_env_override(tmp_path: Path, monkeypatch):
    src = bundled_plugin_root()
    override = tmp_path / "bundle"
    shutil.copytree(src, override, ignore=shutil.ignore_patterns(".DS_Store"))
    monkeypatch.setenv("AUTO_RESEARCH_PLUGIN_BUNDLE_ROOT", str(override))

    bundle = resolve_plugin_bundle("bundled")

    assert bundle.root == override.resolve()
    assert bundle.source_mode == PluginSourceMode.BUNDLED


def test_tree_hash_excludes_ds_store(tmp_path: Path):
    src = bundled_plugin_root()
    copy = tmp_path / "bundle"
    shutil.copytree(src, copy, ignore=shutil.ignore_patterns(".DS_Store"))
    before = compute_plugin_tree_hash(copy)
    (copy / ".DS_Store").write_text("local finder metadata")
    after = compute_plugin_tree_hash(copy)
    assert after == before


def test_bundle_validation_requires_canonical_files(tmp_path: Path):
    bad = tmp_path / "bad"
    bad.mkdir()
    issues = validate_plugin_bundle(bad)
    assert any(issue.code == "missing_required_path" for issue in issues)
    assert not validate_plugin_bundle(bundled_plugin_root())


def test_bundle_validation_requires_data_analysis_sibling_files(tmp_path: Path):
    src = bundled_plugin_root()
    copy = tmp_path / "bundle"
    shutil.copytree(src, copy, ignore=shutil.ignore_patterns(".DS_Store"))
    target = copy / "skills" / "data-analysis" / "references" / "ingest-recipes.md"
    target.unlink()

    issues = validate_plugin_bundle(copy)

    assert any(
        issue.code == "missing_required_path"
        and issue.path == "skills/data-analysis/references/ingest-recipes.md"
        for issue in issues
    )


def test_missing_installed_override_falls_back_to_bundled(tmp_path: Path):
    bundle = resolve_plugin_bundle("installed", tmp_path / "missing")
    assert bundle.source_mode == PluginSourceMode.BUNDLED
    assert bundle.requested_source_mode == PluginSourceMode.INSTALLED
    assert bundle.fallback_reason


def test_materialize_plugin_for_workspace_writes_managed_copy(tmp_path: Path):
    bundle = resolve_plugin_bundle("bundled")
    target = materialize_plugin_for_workspace(tmp_path, bundle)

    assert target == tmp_path / ".auto_research" / "plugin" / "social-science-research"
    assert (target / ".claude-plugin" / "plugin.json").exists()
    assert (target / ".codex-plugin" / "plugin.json").exists()
    assert (target / "skills" / "data-analysis" / "references" / "identification-r.md").exists()
    assert (target / "skills" / "data-analysis" / "references" / "identification-py.md").exists()
    assert (target / "skills" / "data-analysis" / "templates" / "analysis-script.R").exists()
    assert (target / "skills" / "data-analysis" / "templates" / "analysis-script.py").exists()
    marketplace = json.loads((tmp_path / ".agents" / "plugins" / "marketplace.json").read_text())
    assert marketplace["plugins"][0]["source"]["path"] == "./.auto_research/plugin/social-science-research"
    manifest = json.loads((tmp_path / ".auto_research" / "plugin" / "manifest.json").read_text())
    assert manifest["tree_hash"] == bundle.tree_hash
    assert manifest["source_mode"] == "bundled"


def test_stage_context_uses_canonical_claude_bundle():
    bundle = resolve_plugin_bundle("bundled")
    context = load_stage_plugin_context(bundle, "analysis_loop", provider_mode="openai_api")

    assert "skills/data-analysis/SKILL.md" in context.prompt_text
    assert "rules/r-code-conventions.md" in context.prompt_text
    assert "agents/r-reviewer.md" in context.prompt_text
    assert "skills/data-analysis/references/ingest-recipes.md" in context.prompt_text
    assert "Identification Diagnostics" in context.prompt_text
    assert "when_to_use" in context.prompt_text
    assert "Compact Plugin Contract Digest" in context.prompt_text
    assert "AutoResearch Noninteractive Adapter" in context.prompt_text
    assert context.skill_paths == ["skills/data-analysis/SKILL.md", "skills/review-r/SKILL.md"]
    assert "skills/data-analysis/references/identification-r.md" in context.reference_paths
    assert "skills/data-analysis/templates/analysis-script.R" in context.template_paths


def test_python_review_stage_context_uses_analysis_verification_bundle():
    bundle = resolve_plugin_bundle("bundled")
    context = load_stage_plugin_context(bundle, "review_py", provider_mode="openai_api")

    assert "skills/data-analysis/SKILL.md" in context.prompt_text
    assert "rules/analysis-verification.md" in context.prompt_text
    assert "rules/quality-gates.md" in context.prompt_text
    assert "skills/data-analysis/references/identification-py.md" in context.reference_paths
    assert "skills/data-analysis/templates/analysis-script.py" in context.template_paths
    assert "agents/r-reviewer.md" not in context.agent_paths


def test_analysis_context_uses_language_specific_references():
    bundle = resolve_plugin_bundle("bundled")

    r_context = load_stage_plugin_context(bundle, "analysis_r1", provider_mode="openai_api")
    py_context = load_stage_plugin_context(bundle, "analysis_py1", provider_mode="openai_api")

    assert "skills/data-analysis/references/identification-r.md" in r_context.prompt_text
    assert "skills/data-analysis/templates/analysis-script.R" in r_context.prompt_text
    assert "skills/data-analysis/references/identification-py.md" not in r_context.prompt_text
    assert "skills/data-analysis/templates/analysis-script.py" not in r_context.prompt_text

    assert "skills/data-analysis/references/identification-py.md" in py_context.prompt_text
    assert "skills/data-analysis/templates/analysis-script.py" in py_context.prompt_text
    assert "skills/data-analysis/references/identification-r.md" not in py_context.prompt_text
    assert "skills/data-analysis/templates/analysis-script.R" not in py_context.prompt_text
    assert "skills/review-r/SKILL.md" not in py_context.prompt_text
    assert "rules/r-code-conventions.md" not in py_context.prompt_text
    assert "agents/r-reviewer.md" not in py_context.agent_paths
    assert py_context.skill_paths == ["skills/data-analysis/SKILL.md"]


def test_stage_context_full_mode_injects_skill_text():
    bundle = resolve_plugin_bundle("bundled")

    context = load_stage_plugin_context(
        bundle,
        "analysis_loop",
        provider_mode="openai_api",
        context_mode="full",
    )

    assert "Compact Plugin Contract Digest" not in context.prompt_text
    assert "## skills/data-analysis/SKILL.md" in context.prompt_text
    assert "## skills/data-analysis/references/identification-r.md" in context.prompt_text
    assert "## agents/r-reviewer.md" in context.prompt_text


def test_tree_hash_excludes_generated_plugin_dirs(tmp_path: Path):
    src = bundled_plugin_root()
    copy = tmp_path / "bundle"
    shutil.copytree(src, copy, ignore=shutil.ignore_patterns(".DS_Store"))
    before = compute_plugin_tree_hash(copy)
    (copy / "quality_reports").mkdir()
    (copy / "quality_reports" / "dogfood.md").write_text("generated")
    (copy / "scripts").mkdir()
    (copy / "scripts" / "scratch.R").write_text("generated")
    (copy / "hooks" / "__pycache__").mkdir(exist_ok=True)
    (copy / "hooks" / "__pycache__" / "hook.pyc").write_text("cache")

    after = compute_plugin_tree_hash(copy)

    assert after == before
