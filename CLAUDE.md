# auto-research

**Author:** Kevin Li
**Purpose:** Native macOS app + Python engine that drives Social Science Research workflows through Claude Code CLI, Codex CLI, Anthropic API, or OpenAI API to auto-generate social-science research papers end-to-end.

---

## What this project is

A SwiftUI macOS app (`AutoResearch.app`) that wraps a Python orchestration engine. Each "thread" in the app is one research project. The user names it, supplies PDFs, a research idea, or both, picks a budget mode, and hits Start. The engine identifies or seeds a topic, runs `/lit-review`, designs an empirical or theoretical track, runs `/data-finder` and R `/data-analysis` when public automatable data exist, drafts via `/write-paper`, runs proofread/review loops, and emits a `.tex` + `CAVEATS.md` + `run-report.md`.

The app spawns one Python subprocess per running thread. Multiple threads can run concurrently. Python uses the per-workspace `provider_mode`: Claude Code CLI by default, Codex CLI when selected, or direct Anthropic/OpenAI API runners with a workspace-scoped tool harness.

---

## Where to look

- **`SPEC.md`** — the implementation source of truth. Read this first for any code change.
- **`plugin-contract.md`** — distilled reference for the social-science-research plugin and Codex skill port.
- **`provider-contract.md`** — provider modes, runner result schema, credentials, events, and direct API tool policy.
- **`/Users/kevin/Developer/2026/social-science-research/`** — the plugin being driven. Its own `CLAUDE.md` is canonical for plugin internals; `plugin-contract.md` is the operational subset auto-research needs.

---

## Architecture invariants (locked)

1. **Workspace-per-thread.** Each thread = one folder under `~/Documents/auto-research/`. Self-contained, reproducible, deletable.
2. **State on disk.** Every provider call is stage-scoped. The orchestrator owns state in `state.json` + `events.jsonl` inside the workspace.
3. **Bypass only truly interactive setup skills.** `/research-setup` and `/new-project` are wizards, so the engine writes their artifacts directly (`references/domain-profile.md`, `quality_reports/project_spec_*.md`). The current plugin supports `/data-finder from spec`, and the engine invokes it non-interactively.
4. **Prose-track bypass via prompting.** `/write-paper` and `/revise-paper` are designed to wait for human approval. The engine adds a prompt suffix instructing them to apply changes without asking. (Validated empirically in Phase 0 dry-run.)
5. **Fire-and-forget per thread.** Once a thread starts, it runs to completion, failure, or budget cap with no checkpoints.
6. **Honest fallbacks.** If a clean empirical claim isn't supported by public, automatable data, degrade to a theoretical/literature-synthesis paper. Never produce a confidently-wrong empirical claim.
7. **Provider mode is per thread.** Old workspaces default to `claude_code_cli`; new workspaces store the selected mode in `state.json`.
8. **macOS 14+ only.** No cross-platform support in v0.

---

## Stopping rule

A thread exits when any of:
- `/quality-gate` score ≥ 90 **AND** `/review-paper` adversarial-reviewer reports zero fatal flaws (success path) — break out of the manuscript review loop, proceed to final polish
- The manuscript review loop hits `budget.qa_rounds` without converging (graceful degrade — proceed to final polish with CAVEATS)
- A non-recoverable stage error occurs (status = failed)

No budget-exhausted exit. Cost is informational only.

In all cases, `run-report.md` and `CAVEATS.md` are emitted before the engine exits.

---

## Code layout

```
auto-research/
├── pyproject.toml                  # Python package metadata
├── SPEC.md                         # implementation source of truth
├── CLAUDE.md                       # this file
├── plugin-contract.md              # plugin reference
├── README.md
├── auto_research/                  # Python engine
│   ├── engine.py                   # argparse CLI entry (run / init / version)
│   ├── orchestrator.py             # state machine
│   ├── state.py                    # RunState dataclass
│   ├── budget.py                   # 3 preset modes
│   ├── events.py                   # EventEmitter (stdout + jsonl)
│   ├── claude_runner.py            # compatibility re-export for legacy imports
│   ├── runners/                    # Claude Code, Codex CLI, Anthropic/OpenAI API runners
│   ├── workspace.py                # workspace setup from templates
│   ├── ingest/papers.py            # PDF → structured summary
│   ├── stages/*.py                 # one file per workflow stage
│   └── reporters/final_report.py   # run-report.md + CAVEATS.md
├── templates/                      # seeded into per-thread workspaces
│   ├── domain-profile-econ.md
│   ├── domain-profile-polisci.md
│   └── project-claude-md.md
├── macos/                          # SwiftUI app
│   ├── Package.swift
│   └── Sources/AutoResearch/
│       ├── AutoResearchApp.swift
│       ├── ContentView.swift
│       ├── Models/
│       ├── ViewModels/
│       └── Views/
├── scripts/
│   └── dryrun.py                   # Phase 0 manual dry-run automation
├── tests/                          # pytest, includes fake-claude integration fixture
└── DRYRUN.md                       # how to run the dry-run
```

---

## Conventions

- **Python 3.11+**, type hints required, `ruff` for lint, `pytest` for tests.
- **No CLI framework dependencies.** Engine entry is plain argparse — invoked by the SwiftUI app via `Process`, not by humans.
- **No global state.** Everything threads through `RunState`.
- **Every claude subprocess call has a timeout.** No budget flags — cost is informational only and the user controls it via their existing claude config.
- **Stages are pure-ish:** input = `RunState` + workspace files, output = `RunState'` + new workspace files. No side effects beyond the workspace.
- **Events** are one JSON object per line to stdout, plus appended to `<workspace>/events.jsonl`.
- **Stage modules** export `run(state, runner, budget, emit) -> RunState`.
- **Swift:** macOS 14+ target, SPM-based (no Xcode project files in git), MVVM with `@StateObject` / `@ObservedObject`.

---

## Plugin interaction reminders

In Claude Code mode, the engine calls `claude` like this:

```bash
claude --print "<prompt or /slash-command>" \
  --output-format stream-json \
  --verbose \
  --permission-mode acceptEdits \
  --add-dir <workspace>
```

Codex CLI mode uses `codex exec --json`. Direct API modes load the Social Science Research Codex skill Markdown and use the local workspace tool harness. Budget modes still shape prompt content and review loop counts; provider model overrides are optional settings.

**Skills the engine invokes (non-interactive):** `/lit-review`, `/data-finder from spec`, `/data-analysis`, `/review-r all`, `/write-paper`, `/quality-gate`, `/review-paper`, `/revise-paper`, `/proofread`, `/validate-bib`.

**Skills the engine does NOT invoke** (it writes their artifacts directly): `/research-setup`, `/new-project`.

For details on each skill's I/O contract, hooks, and gotchas, see `plugin-contract.md`.
