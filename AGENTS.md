# AutoResearch Agent Guidance

## Purpose

AutoResearch is a native macOS SwiftUI app plus a Python orchestration engine that drives end-to-end social-science research workflows. It can run through Claude Code CLI, Codex CLI, Anthropic API, or OpenAI API providers. The product goal is to take a user research idea, PDFs, or both; create one project workspace; run the Social Science Research workflow; and emit a manuscript plus caveats and run evidence.

## Source Of Truth

Read these in this order when changing behavior:

1. `SPEC.md` - implementation source of truth for current app and engine behavior.
2. `provider-contract.md` - provider modes, runner result schema, credentials, events, and direct API tool policy.
3. `plugin-contract.md` - Social Science Research plugin contracts and skill/file expectations.
4. `CLAUDE.md` and `AGENTS.md` - agent operating guidance for this checkout.
5. `plan.md`, `NEXT_SESSION.md`, and `DRYRUN.md` are historical or task-specific unless the user explicitly points to them.

Do not assume older plans are current when `SPEC.md` or code disagree.

## Live Runs And Test Runs

When the app is actually running, or when the user asks you to examine test runs, start in:

```text
/Users/kevin/Documents/auto-research/
```

Do not start in the source checkout for run forensics. The app stores one project workspace per thread under the Documents library. Inspect the specific run folder under `/Users/kevin/Documents/auto-research/<run>/`.

Prioritize durable run evidence:

- `state.json`
- `events.jsonl`
- `control/runtime.json`
- `control/live_activity.json`
- `control/cost_forecast.json`
- `control/inbox/`
- `traces/<run_id>/...`
- `run-report.md`
- `CAVEATS.md`
- `quality_reports/sidecars/*.json`

Never infer that a run is live from `state.json` alone. Confirm with `control/runtime.json`, heartbeat freshness, process checks, or:

```bash
python3 -m auto_research.engine status --workspace <workspace>
```

## Repo Layout

```text
auto-research/
|-- auto_research/                                  # Python package and engine
|   |-- engine.py                                  # argparse CLI entry
|   |-- orchestrator.py                            # stage machine, retries, runtime state
|   |-- state.py                                   # RunState persisted to state.json
|   |-- runtime.py                                 # live process binding and heartbeat
|   |-- control.py                                 # pause, cancel, queued steering
|   |-- costing.py / usage_accounting.py           # estimates and usage accounting
|   |-- plugin_bundle.py                           # bundled/installed plugin resolution
|   |-- stages/                                    # current workflow stages
|   |-- runners/                                   # Claude, Codex, Anthropic, OpenAI runners
|   |-- data_sources/                              # engine-owned data connectors
|   |-- bundled_plugins/social-science-research/   # canonical bundled plugin snapshot
|   `-- reporters/final_report.py                  # run-report.md, CAVEATS.md, final sidecar
|-- templates/                                     # per-workspace seed files
|-- macos/                                         # SwiftPM macOS app
|   |-- Package.swift
|   |-- Sources/AutoResearch/
|   `-- scripts/build-app.sh
|-- tests/                                         # pytest suite
|-- SPEC.md
|-- provider-contract.md
|-- plugin-contract.md
|-- CLAUDE.md
`-- AGENTS.md
```

There is no root `README.md` in the current checkout.

## Current Workflow

The orchestrator stage list is:

1. `ingest`
2. `topic_seed`
3. `spec_seed`
4. `lit_review`
5. `research_design`
6. `data_finder`
7. `data_resolver`
8. `analysis_loop`
9. `draft`
10. `proofread_revise`
11. `manuscript_review_loop`
12. `final_polish`

Final reporting is local Python work after the stages. It writes `run-report.md`, `CAVEATS.md`, and final sidecars.

Important stage aliases in older docs or events:

- `gap_finder` means `topic_seed`.
- `spec_writer` means `spec_seed`.
- `data_acquirer` means `data_finder`.
- `data_access` means `data_resolver`.
- `analysis` means `analysis_loop`.
- `qa_loop` means `manuscript_review_loop`.
- `polish` or `render_pdf` usually means `final_polish`.

## Runtime Invariants

- One app thread equals one workspace folder.
- Workspaces live under `~/Documents/auto-research/` by default.
- State is disk-authoritative inside each workspace.
- Swift launches one Python subprocess per active thread.
- The engine persists user-visible state in `state.json` and events in `events.jsonl`.
- `control/runtime.json` is only the live engine process binding, child process binding, active stage, and heartbeat record.
- Pause, cancel, resume, and queued steering are represented by files under `control/`.
- Queued steering and PDF attachments enter through `control/inbox/` and are folded into `quality_reports/user_context.md` or attachment summaries at stage boundaries.
- The app rediscovers threads by scanning the library directory for workspaces with `state.json`.

Statuses include `idle`, `starting`, `running`, `pausing`, `paused`, `cancelling`, `cancelled`, `interrupted`, `done`, and `failed`.

## Provider State

Provider modes:

- `claude_code_cli`
- `codex_cli`
- `anthropic_api`
- `openai_api`

Claude Code CLI remains the default for old and new workspaces unless the user chooses another provider. API modes require credentials in the engine environment:

- `ANTHROPIC_API_KEY` for `anthropic_api`
- `OPENAI_API_KEY` for `openai_api`
- `IPUMS_API_KEY` for IPUMS data access

Secrets must not be written to workspace files, traces, prompts, command output logs, `state.json`, or `events.jsonl`.

Provider events intentionally keep legacy names such as `claude_call_started`, `claude_call_finished`, `claude_retry`, and `claude_tool_call`. New provider-aware events must include `provider` and `provider_label` when they describe model invocation.

Current local provider availability can be checked with:

```bash
python3 -m auto_research.engine providers --format text
```

## Plugin State

Bundled plugin mode is the default. The canonical bundled plugin snapshot lives at:

```text
auto_research/bundled_plugins/social-science-research/
```

Each workspace materializes the selected plugin into:

```text
.auto_research/plugin/social-science-research
```

Installed plugin mode is optional. If the installed plugin path is missing, the engine falls back to bundled mode.

The engine bypasses interactive setup skills and writes their artifacts directly:

- `/research-setup`
- `/new-project`

The engine invokes these non-interactive workflow skills through provider adapters:

- `/lit-review`
- `/data-finder from spec`
- `/data-analysis`
- `/review-r all`
- `/write-paper`
- `/quality-gate`
- `/review-paper`
- `/revise-paper`
- `/proofread`
- `/validate-bib`

Claude Code mode can use native slash commands. Codex CLI and direct API modes rewrite slash-style prompts into bundled Social Science Research skill, rule, and agent context.

## Data And Empirical Constraints

Empirical runs require verified real external data. Synthetic, mocked, simulated, fabricated, placeholder, model-generated, or internally generated empirical observations are invalid.

The empirical path is:

1. `research_design` decides `research_track`.
2. `data_finder` finds a bounded public, automatable data path and writes data-selection artifacts.
3. `data_resolver` verifies every required real source and writes `quality_reports/sidecars/data_access_manifest.json`.
4. `analysis_loop` stages analysis work in a temporary workspace, runs or verifies R artifacts, blocks synthetic data, validates provenance, promotes accepted artifacts, and runs `/review-r`.
5. If data or analysis cannot cleanly support a claim, the run continues with explicit caveats or a demoted proposal rather than inventing results.

Do not reintroduce generated empirical data as a convenience path. `--allow-generated-data-collection` is deprecated and ignored.

## Workspace Outputs

Common workspace outputs include:

- `references/papers/` - source PDFs and queued attachment copies.
- `quality_reports/project_spec_*.md` and `quality_reports/specs/project_spec_*.md`.
- `quality_reports/lit_review_*.md`.
- `quality_reports/data_exploration_*.md`.
- `quality_reports/data_selection_*.json`.
- `quality_reports/sidecars/*.json`.
- `scripts/R/*.R`.
- `output/tables/`, `output/figures/`, `output/diagnostics/`, and `output/analysis/`.
- `manuscripts/<slug>-draft.tex`.
- `manuscripts/<slug>-draft.pdf` when final LaTeX compilation succeeds.
- `run-report.md`.
- `CAVEATS.md`.

`Bibliography_base.bib` is owned by Python post-processing. Do not ask model providers to edit it directly.

## CLI Commands

General help:

```bash
python3 -m auto_research.engine --help
```

Provider probe:

```bash
python3 -m auto_research.engine providers --format text
```

Static cost estimates:

```bash
python3 -m auto_research.engine cost-estimates --mode all --format json
```

Workspace status:

```bash
python3 -m auto_research.engine status --workspace <workspace>
```

Pause, cancel, or queue steering:

```bash
python3 -m auto_research.engine pause --workspace <workspace>
python3 -m auto_research.engine cancel --workspace <workspace>
python3 -m auto_research.engine queue-input --workspace <workspace> --message "<message>"
python3 -m auto_research.engine queue-input --workspace <workspace> --attachment <pdf-path>
```

Initialize and run manually:

```bash
python3 -m auto_research.engine init \
  --workspace <workspace> \
  --field econ \
  --author "<author>" \
  --project-name "<project>" \
  --mode caffeinated-post-doc \
  --provider-mode claude_code_cli

python3 -m auto_research.engine run \
  --workspace <workspace> \
  --mode caffeinated-post-doc \
  --provider-mode claude_code_cli
```

## macOS App Workflow

The app is an SPM-based macOS 14+ SwiftUI app under `macos/`. The canonical package command is:

```bash
cd macos && ./scripts/build-app.sh
```

The packaged app is:

```text
/Users/kevin/Developer/2026/auto-research/macos/dist/AutoResearch.app
```

Open it with:

```bash
open /Users/kevin/Developer/2026/auto-research/macos/dist/AutoResearch.app
```

For rebuild/open requests, quit any running `AutoResearch` process first, rebuild from `macos/`, open the packaged app, and verify the new process. The build script also packages the bundled Social Science Research plugin into app resources.

The app default library directory is:

```text
~/Documents/auto-research
```

The app needs a Python interpreter that can import `auto_research` from outside the repo root. If importability fails, install the engine in editable mode in the selected Python environment.

## Validation Commands

Use the narrowest validation that covers the change. Common checks:

```bash
python3 -m pytest -q
python3 -m ruff check .
cd macos && swift test
cd macos && ./scripts/build-app.sh
python3 -m auto_research.engine providers --format text
python3 -m auto_research.engine --help
```

For documentation-only edits to these guidance files, at minimum verify:

```bash
cmp -s CLAUDE.md AGENTS.md
rg -n "/Users/kevin/Documents/auto-research|control/runtime.json|data_resolver|queue-input|bundled" CLAUDE.md AGENTS.md
python3 -m auto_research.engine --help
git diff -- CLAUDE.md AGENTS.md
```

## Agent Operating Rules

- For code changes, read `SPEC.md` and the relevant source files first.
- For provider changes, read `provider-contract.md` and the runner implementation first.
- For plugin workflow changes, read `plugin-contract.md`, the bundled plugin files, and the relevant stage implementation first.
- For run investigations, inspect durable artifacts in `/Users/kevin/Documents/auto-research/<run>/`.
- For app rebuild/open requests, quit the running app, rebuild from `macos/`, open `macos/dist/AutoResearch.app`, and verify the process.
- Preserve user run workspaces unless the user explicitly asks to reset them.
- Do not write to global Claude, Codex, or plugin state unless the user explicitly asks.
- Do not treat cost as a hard stop. Cost is accounting and UI information unless a future source-of-truth document says otherwise.
- Do not rely on cross-stage model memory. Each provider call must receive the needed workspace context.
- Keep provider prompts artifact-first and non-interactive. Skills that normally ask for approval must be prompted to apply changes without stopping.
