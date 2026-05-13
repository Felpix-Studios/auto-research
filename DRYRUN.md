# Dry-run guide (Phase 0)

`scripts/dryrun.py` is the early-prototype validation step. It exercises every plugin skill the engine will later automate, logs everything, and produces a `runbook-log.md` you can use to refine Phase 1.

## Prerequisites

- `claude` CLI on PATH and authenticated
- social-science-research plugin enabled (either globally or via the per-workspace `.claude/settings.json` the script writes)
- Python 3.11+
- A folder of 3–10 PDFs on a single topic

## Run

```bash
python scripts/dryrun.py \
  --pdfs /path/to/your/papers/ \
  --workspace /tmp/auto-research-dryrun-1 \
  --topic "your topic, e.g. deep work and remote productivity" \
  --field econ \
  --author "Your Name"
```

`--field` picks which template (`templates/domain-profile-econ.md` or `-polisci.md`) seeds the workspace. `--workspace` must not already exist (pass `--skip-setup` to reuse one).

## What it does

1. Creates a plugin-compatible workspace folder.
2. Copies the PDFs to `references/papers/`.
3. Seeds `references/domain-profile.md`, `CLAUDE.md`, `Bibliography_base.bib`, `.claude/settings.json`.
4. Hand-writes a placeholder `quality_reports/project_spec_<topic>.md` so the plugin skills have context.
5. Invokes each plugin skill in order via `claude --print` and captures stream-json output.
6. Writes `<workspace>/runbook-log.md` summarizing every stage.

## Reading the log

The log captures duration, exit code, cost (from claude's `result` event), tokens, and which files each stage produced. Use it to answer:

- Does the prose-track bypass suffix actually work? (Look at the `/write-paper` and `/revise-paper` outputs and whether they paused.)
- Are file output names consistent with `plugin-contract.md`?
- Does adversarial-reviewer's fatal_flaws section parse cleanly?
- Where are the surprises that the engine's stages need to handle?

Fold the answers into the Phase 1 stage implementations.
