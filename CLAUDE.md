# auto-research

**Author:** Kevin Li
**Purpose:** Native macOS app + Python engine that drives the `social-science-research` Claude Code plugin to auto-generate political-science / economics research papers from a directory of PDFs, end-to-end, with no human in the loop.

---

## What this project is

A SwiftUI macOS app (`AutoResearch.app`) that wraps a Python orchestration engine. Each "thread" in the app is one research project. The user names it, drops in 3–10 PDF papers, picks a budget mode, and hits Start. The engine identifies a literature gap, runs `/lit-review`, drafts a paper via `/write-paper`, runs the QA loop, and emits a `.tex` + `CAVEATS.md` + `run-report.md`.

The app spawns one Python subprocess per running thread. Multiple threads can run concurrently. Python shells out to the `claude` CLI (no Anthropic API access; auth is handled by the user's existing claude installation).

---

## Where to look

- **`SPEC.md`** — the implementation source of truth. Read this first for any code change.
- **`plugin-contract.md`** — distilled reference for the social-science-research plugin (inputs, outputs, hooks, file conventions). Authoritative for plugin behavior.
- **`/Users/kevin/Developer/2026/social-science-research/`** — the plugin being driven. Its own `CLAUDE.md` is canonical for plugin internals; `plugin-contract.md` is the operational subset auto-research needs.

---

## Architecture invariants (locked)

1. **Workspace-per-thread.** Each thread = one folder under `~/Documents/auto-research/`. Self-contained, reproducible, deletable.
2. **State on disk.** Every `claude -p` is a fresh session. The orchestrator owns state in `state.json` + `events.jsonl` inside the workspace.
3. **Bypass interactive skills.** `/research-setup`, `/new-project`, `/data-finder` are wizards — the engine writes their artifacts directly (`references/domain-profile.md`, `quality_reports/project_spec_*.md`, `quality_reports/data_exploration_*.md`).
4. **Prose-track bypass via prompting.** `/write-paper` and `/revise-paper` are designed to wait for human approval. The engine adds a prompt suffix instructing them to apply changes without asking. (Validated empirically in Phase 0 dry-run.)
5. **Fire-and-forget per thread.** Once a thread starts, it runs to completion, failure, or budget cap with no checkpoints.
6. **Honest fallbacks.** If a clean causal claim isn't supported (no public data, no replication archive), degrade to a theoretical paper. Never produce a confidently-wrong empirical claim.
7. **`claude` CLI only.** No direct Anthropic API. The user's claude install handles auth.
8. **macOS 14+ only.** No cross-platform support in v0.

---

## Stopping rule

A thread exits when any of:
- `/quality-gate` score ≥ 90 **AND** `/review-paper` adversarial-reviewer reports zero fatal flaws (success path) — break out of QA loop, proceed to polish
- QA loop hits `budget.qa_rounds` without converging (graceful degrade — proceed to polish with CAVEATS)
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
│   ├── claude_runner.py            # claude -p subprocess wrapper, stream-json parser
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

The engine calls `claude` like this:

```bash
claude --print "<prompt or /slash-command>" \
  --output-format stream-json \
  --verbose \
  --permission-mode acceptEdits \
  --add-dir <workspace>
```

No `--model`, no `--max-budget-usd`, no `--effort`. The user's own claude configuration controls model selection and cost. Budget modes shape **prompt content** (lit-review fanout, QA loop iterations, rigor hints) — not CLI flags.

**Skills the engine invokes (non-interactive):** `/lit-review`, `/data-analysis`, `/write-paper`, `/quality-gate`, `/review-paper`, `/revise-paper`, `/proofread`, `/validate-bib`.

**Skills the engine does NOT invoke** (it writes their artifacts directly): `/research-setup`, `/new-project`, `/data-finder`.

For details on each skill's I/O contract, hooks, and gotchas, see `plugin-contract.md`.
