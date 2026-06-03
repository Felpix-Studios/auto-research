# auto-research — Feature Spec

This document is the implementation source-of-truth for the auto-research project.
It covers Phases 0–3, supersedes the prior `plan.md` / `NEXT_SESSION.md` documents,
and is referenced by the canonical `CLAUDE.md`.

---

## 0. Product overview

A native macOS app that automates social-science research paper generation using
one of several model providers. The default remains the existing Claude Code CLI
path driving the `social-science-research` plugin, with additional support for
Codex CLI, the Anthropic API, and the OpenAI API.

The user creates "threads" — each thread is one research project. They name it,
provide PDFs, a research idea, or both, pick a budget mode, and hit Start. The
app spawns a Python subprocess (the "engine") that orchestrates the plugin to:

1. Read PDFs when present and identify or seed a tractable topic.
2. Run literature review and refine the research design.
3. Run `/data-finder`, selected-language `/data-analysis` (R by default, or Python), and analysis review when public automatable data exist.
4. Fall back to a theoretical/literature-synthesis paper when empirical support is not automatable.
5. Draft, proofread/revise, review/revise, final-polish, and report.
6. Produce a `.tex` manuscript + `CAVEATS.md` + `run-report.md`.

Multiple threads can run concurrently. Each thread shows live progress (current
stage, tokens used, cost, event stream). Right-click a thread → "Show in Finder"
opens its workspace folder in the macOS Finder.

**Non-goals (explicitly out of scope for v0):**
- Dataset-only mode (cut)
- Provider-specific cloud billing controls beyond model selection and credential storage
- Cross-platform support (macOS 14+ only)
- Hand-tuned high-quality papers (success = end-to-end run completes cleanly)

---

## 1. Architecture

```
┌──────────────────────────────────────────────────────────┐
│  AutoResearch.app  (SwiftUI, macOS 14+)                  │
│  ├─ ThreadStore (manages all threads, scans library dir)│
│  ├─ Thread × N (one per project, ObservableObject)      │
│  └─ EngineProcess (Process wrapper, parses JSON events) │
└─────────────────────────┬────────────────────────────────┘
                          │ stdio: JSON lines per event
                          │ launched as Process:
                          │   $PYTHON -m auto_research.engine run ...
┌─────────────────────────▼────────────────────────────────┐
│  Python engine  (auto_research.*)                        │
│  ├─ orchestrator.py  (state machine: stage → stage)     │
│  ├─ stages/*.py      (one module per workflow stage)    │
│  ├─ runners/       (Claude Code, Codex CLI, API runners)│
│  ├─ state.py         (RunState, persisted to state.json)│
│  ├─ budget.py        (3 preset modes)                   │
│  ├─ events.py        (EventEmitter → stdout + jsonl)    │
│  ├─ workspace.py     (creates folder, seeds templates)  │
│  ├─ ingest/papers.py (PDF → structured summary)         │
│  └─ reporters/       (final_report.md + CAVEATS.md)     │
└─────────────────────────┬────────────────────────────────┘
                          │ per-stage provider call
                          │   claude --print ...                  (default)
                          │   codex exec --json ...
                          │   Anthropic Messages API + tools
                          │   OpenAI Responses API + tools
┌─────────────────────────▼────────────────────────────────┐
│  selected model provider + Social Science Research skills│
└──────────────────────────────────────────────────────────┘
```

### Provider modes

| Key | Label | Requirements |
|---|---|---|
| `claude_code_cli` | Claude Code CLI | Executable `claude`; Claude plugin enabled. |
| `codex_cli` | Codex CLI | Executable `codex`; Social Science Research Codex plugin source configured. |
| `anthropic_api` | Anthropic API | `ANTHROPIC_API_KEY` in macOS Keychain or process environment. |
| `openai_api` | OpenAI API | `OPENAI_API_KEY` in macOS Keychain or process environment. |

The provider is persisted per workspace in `state.json` as `provider_mode`.
Existing workspaces without this field load as `claude_code_cli`.

The analysis language is also persisted per workspace in `state.json` as
`analysis_language`, with normalized values `r` and `python`. Existing
workspaces with no value or legacy `R` load as `r`.

### Process model
- One `AutoResearch.app` process (Swift).
- One Python subprocess per running thread (started via `Process()`).
- Each Python process spawns short-lived `claude -p` subprocesses per stage.
- Concurrency is unlimited (per user spec); the only natural cap is what
  claude itself enforces.

### State persistence
- All run state lives in the workspace folder, not in the app's preferences.
- Closing and reopening the app rediscovers threads by scanning the library
  directory for subfolders with `state.json`.

### IPC contract
- **Swift → Python:** command-line args + workspace path. No stdin.
- **Python → Swift:** JSON-line events to stdout, one event per line.
- **Persistent state:** `<workspace>/state.json` + `<workspace>/events.jsonl`.
  The app reads these on cold start to restore state for finished/crashed threads.

---

## 2. Workspace layout (per thread)

Generated by `workspace.py`. Plugin-compatible (matches conventions from
`plugin-contract.md`):

```
<library>/<slug>/
├── CLAUDE.md                        # project name + author + institution
├── Bibliography_base.bib            # (empty; populated by /lit-review extraction)
├── .claude/
│   └── settings.json                # enables social-science-research plugin
├── .auto_research/
│   └── plugin/social-science-research/ # materialized bundled plugin copy
├── state.json                       # RunState, updated after each stage
├── events.jsonl                     # one JSON event per line
├── run-report.md                    # final summary (emitted at end)
├── CAVEATS.md                       # adversarial-reviewer survivors
├── references/
│   ├── domain-profile.md            # seeded from templates/domain-profile-*.md
│   └── papers/                      # user-dropped PDFs
├── data/
│   ├── raw/                         # verified downloaded/local source files
│   └── processed/                   # cleaned intermediates from ingest scripts
├── quality_reports/
│   ├── paper_summaries.md           # from ingest stage
│   ├── identified_gaps.md           # from topic_seed
│   ├── project_spec_<topic>.md      # from spec_seed/research_design
│   ├── specs/project_spec_<topic>.md # plugin-preferred spec copy
│   ├── lit_review_<topic>.md        # from /lit-review
│   ├── research_design_<topic>.json # empirical/theoretical decision
│   ├── data_exploration_<topic>.md  # from /data-finder from spec
│   ├── data_selection_<topic>.json  # structured data decision
│   ├── data_fallback_<topic>.md     # if no automatable public data
│   ├── *_r_review.md                # from /review-r all in R mode
│   ├── *_python_review.md           # from internal Python analysis review
│   ├── paper_review_*.md            # from /review-paper
│   ├── quality_gate_*.md            # from /quality-gate
│   ├── revision_summary_*.md        # from /revise-paper
│   └── *_proofread.md               # from /proofread
├── scripts/
│   ├── ingest/                      # non-tabular/API extraction scripts
│   ├── R/                           # from /data-analysis in R mode (default)
│   └── python/                      # from /data-analysis in Python mode
├── output/                          # from /data-analysis
│   ├── tables/
│   ├── figures/
│   ├── diagnostics/
│   └── analysis/
└── manuscripts/
    └── <slug>-draft.tex
```

---

## 3. Budget modes

Budget modes control librarian fanout, final manuscript review-revise loops, analysis repair depth, and default Claude models. Repair/error-continuation policy is shared across modes so every mode keeps trying to finish the manuscript or paper idea with honest caveats instead of stopping on bounded analysis issues. There are no hard cost caps and no `--max-budget-usd`.

| Key | Display name | Lit-review fanout | QA rounds | Analysis repair attempts | Data backtracks | Default models |
|---|---|---:|---:|---:|---:|---|
| `fast-and-dirty` | Low | 2 librarians + citation chains | 2 | 1 | 1 | Sonnet 4.6 for every call |
| `caffeinated-post-doc` | Medium | 4 librarians + citation chains | 3 | 2 | 1 | Sonnet 4.6 for PDF ingest and librarians; Opus 4.8 elsewhere |
| `tenure-track-professor` | High | 5 librarians + citation chains | 4 | 3 | 1 | Opus 4.8 for every call |

Where these surface:
- **Lit-review fanout** — appended to the `/lit-review` slash-command prompt (e.g. "dispatch 4 librarians and follow citation chains"). The plugin's lit-review skill respects this guidance when fanning out.
- **QA rounds** — controls only the final manuscript review loop: Low 2, Medium 3, High 4.
- **Analysis repair attempts** — Low tries the initial generation plus one repair, Medium plus two repairs, and High plus three repairs before continuing with caveats.
- **Data backtracks** — shared across modes. Review-triggered data/analysis backtracking is capped at 1.
- **Default models** — mapped to Claude CLI `--model` flags. Explicit app/CLI model overrides still win.

Cost is **read** from claude's stream-json output (`result.total_cost_usd`) and surfaced in the UI for visibility, but the engine never enforces a cap. The user controls cost via their existing `claude` configuration.

---

## 4. Full workflow

### Stage 1 — `ingest`
**Local code (no claude).** Reads every `.pdf` in `references/papers/`. For each:
- `pymupdf` extracts text.
- One `claude -p` call per paper produces `{title, authors, year, abstract, methods, key_findings, identified_gaps}` JSON.
- Aggregated into `quality_reports/paper_summaries.md`.

If no PDFs exist but `research_idea` exists, skip PDF ingest and continue. If a `.bib` file is present at workspace root, it's parsed and merged into `Bibliography_base.bib`.

### Stage 2 — `topic_seed`
**One claude call when summaries exist.** Prompt = paper summaries + optional research idea + "Identify 3 unaddressed gaps in this literature." Output → `quality_reports/identified_gaps.md` + `state.gap_topic`.

With uploaded papers, choose a tractable gap from the summaries, steered by the research idea if present. With a question only, use the research idea directly as the seed topic.

### Stage 3 — `spec_seed`
**Local code.** Bypasses `/new-project`. Writes an initial `quality_reports/project_spec_<topic>.md` and the same content to `quality_reports/specs/project_spec_<topic>.md`. This seed spec does not default to a theoretical paper; it records the topic and defers the track decision.

### Stage 4 — `lit_review`
**Plugin skill.** Invokes `/lit-review <topic>` with the budget fanout guidance. Requires a new `quality_reports/lit_review_*.md`. The orchestrator extracts BibTeX entries from the report and appends validated new entries to `Bibliography_base.bib`.

### Stage 5 — `research_design`
**One structured claude call.** Reads paper summaries, the seed spec, the lit-review report, and user context. Writes `quality_reports/research_design_<topic>.json` and rewrites both spec copies with:
- final research question
- `research_track`: `empirical` or `theoretical`
- proposed empirical strategy if empirical
- treatment/outcome/control/geography/time/unit fields when known
- data requirements

If the refined question is theoretical, set `used_theoretical_fallback = True` and skip data stages.

### Stage 6 — `data_finder`
**Plugin skill.** If empirical, invokes `/data-finder from spec`. Prompt suffix requires the latest spec, no user questions, conservative defaults, ranked candidates, recommended path, access path, and an ingest recipe for the selected analysis language. Requires a new `quality_reports/data_exploration_*.md`.

The stage then extracts `data_available`, `automatable`, `best_dataset`, `access_type`, `source_url_or_path`, `analysis_goal`, `analysis_language`, `ingest_recipe`, and `reasoning` to `quality_reports/data_selection_<topic>.json`. If no public/automatable dataset is selected, it writes `quality_reports/data_fallback_<topic>.md`, rewrites the spec as theoretical/lit-synthesis, and sets `used_theoretical_fallback = True`.

### Stage 7 — `analysis_loop`
**Plugin skill plus selected-language review.** If fallback is active, skip. Otherwise invoke `/data-analysis <dataset/source/analysis goal>` with the per-workspace language:
- use R or Python exactly as selected and do not ask language-selection questions
- use the `/data-finder` recommended dataset and selected-language ingest recipe
- handle API/non-tabular ingestion when needed
- save slow extraction/API scripts under `scripts/ingest/`
- save cleaned derivative intermediates under `data/processed/`
- write scripts under `scripts/R/` for R mode or `scripts/python/` for Python mode
- import/source the engine contract at `scripts/R/00_engine_contract.R` or `scripts/python/00_engine_contract.py`
- write `99_run_all.R|run_all.R` or `99_run_all.py|run_all.py`
- produce `output/tables/`, `output/figures/`, `output/diagnostics/`, and `output/analysis/`

Verify at least one selected-language script and at least one final output artifact under `output/`. Processed files under `data/processed/` are intermediate inputs and do not satisfy the final artifact gate. `output/analysis/data_provenance.json` must record at least one verified original raw/source input from `data_access_manifest` and any derivative `data/processed/` file used by analysis. In R mode, invoke `/review-r all` and parse `quality_reports/*_r_review.md`; in Python mode, run AutoResearch's internal noninteractive Python analysis review and parse `quality_reports/*_python_review.md`. Both modes write `analysis_review_manifest_round_<N>.json`; R mode also writes legacy `r_review_manifest_round_<N>.json`. Critical or High findings trigger a bounded `/data-analysis` repair loop. If severe review findings remain after the repair budget, classify the blocker, emit `analysis_review_unresolved`, keep the review report as a caveat, and continue to drafting instead of aborting the run. If analysis cannot produce usable artifacts, data cannot be verified after the empirical retry limit, or analysis review cannot complete after the repair budget, emit `analysis_unresolved` or `stage_degraded` and continue to drafting as a transparent empirical paper idea/proposal rather than inventing results.

### Stage 8 — `draft`
**Plugin skill.** Invokes `/write-paper` with the prompt suffix:
```
do not propose an outline for review first; draft directly from the spec.
apply all editorial choices without asking. produce the .tex file in one pass.
```

For empirical papers, the prompt requires real references to files under `output/`. For fallback papers, it explicitly forbids invented data, estimates, tables, or figures. Verifies `manuscripts/<slug>-draft.tex` exists with non-trivial size.

### Stage 9 — `proofread_revise`
Invokes `/proofread <paper-path>` before substantive review. If a proofread report is produced, invokes `/revise-paper <proofread_report>` with the auto-apply suffix.

### Stage 10 — `manuscript_review_loop`
For `i in range(budget.qa_rounds)`:
1. `/quality-gate <paper-path>` → parse score from output report.
2. `/review-paper <paper-path>` → parse `fatal_flaws` count from adversarial-reviewer subreport.
3. Structured triage decides whether comments require new data or new analysis.
4. If `score >= 90 AND fatal_flaws == 0`: break.
5. If new data/analysis is required, every mode allows the same bounded backtrack budget; when exhausted, record a caveat and proceed to revision.
6. `/revise-paper <review-path>` with prompt suffix:
   ```
   apply all proposed revisions without asking. do not stop for confirmation.
   ```

Records final score, fatal_flaws count, qa_rounds executed in state.

### Stage 11 — `final_polish`
- final `/proofread <paper-path>` (report-only).
- `/validate-bib` (one-shot, report parsed from stdout).

### Stage 12 — `report`
**Local code.** Aggregates events.jsonl, writes:
- `run-report.md`: per-stage durations, tokens, costs, files produced.
- `CAVEATS.md`: fallback reasons, analysis-review issues, surviving adversarial-reviewer concerns, proofreader findings, and validate-bib findings.

---

## 5. Stopping rule

Exit conditions (checked after each stage):
1. **Success:** Last stage (`report`) completes.
2. **Stage failure:** Any stage raises an exception that the orchestrator can't recover. `state.status = "failed"`, `state.error` populated.
3. **Manuscript review converged:** Inside `manuscript_review_loop`, score ≥ 90 AND fatal_flaws == 0 — break out of the loop, proceed to final polish.
4. **Max review rounds:** `manuscript_review_loop` hits `budget.qa_rounds` without converging. State proceeds to final polish with CAVEATS.

There is no budget-exhausted exit. Cost is informational only.

In all exit cases, `run-report.md` and (if applicable) `CAVEATS.md` are written before the engine exits.

---

## 6. Event stream

Schema for events emitted on stdout (one line, JSON object):

```json
{"type": "engine_start", "ts": "...", "workspace": "/path", "mode": "fast-and-dirty"}
{"type": "stage_start", "ts": "...", "stage": "lit_review"}
{"type": "claude_invocation", "ts": "...", "stage": "lit_review", "prompt_preview": "/lit-review ..."}
{"type": "claude_done", "ts": "...", "stage": "lit_review", "exit_code": 0, "duration_s": 124.3, "cost_usd": 0.18, "tokens_in": 12000, "tokens_out": 3400}
{"type": "stage_end", "ts": "...", "stage": "lit_review", "duration_s": 125.0, "outputs": ["quality_reports/lit_review_topic.md"]}
{"type": "info", "ts": "...", "message": "Used theoretical fallback; skipping analysis"}
{"type": "qa_iteration", "ts": "...", "round": 1, "score": 78, "fatal_flaws": 2}
{"type": "error", "ts": "...", "stage": "draft", "message": "claude exited 1: ...", "fatal": true}
{"type": "engine_done", "ts": "...", "status": "done", "manuscript_path": "manuscripts/test-draft.tex"}
```

`cost_usd` and `tokens_in/out` are extracted from claude's own `result` event in its stream-json output, when present. The engine doesn't act on them — they exist for UI display only.

Every event has at minimum `type` and `ts` (ISO 8601 UTC). Other fields are
event-type-specific. The Swift side uses `type` to dispatch.

### Retry and live-progress events

The runner emits additional events around transient failures and during long-running claude invocations. These give the UI both retry visibility and a heartbeat of what the assistant is doing inside a single `claude_invocation` → `claude_done` window.

```json
{"type": "claude_retry", "ts": "...", "stage": "lit_review", "attempt": 1, "transient_class": "overloaded", "prev_trace_path": "traces/lit_review-attempt-1", "backoff_s": 12.5}
{"type": "claude_text", "ts": "...", "stage": "lit_review", "excerpt": "Dispatching 3 librarian agents to survey AER, QJE, JPE...", "attempt": 2}
{"type": "claude_tool_call", "ts": "...", "stage": "lit_review", "tool_name": "WebSearch", "input_preview": "query=minimum wage employment 2020-2024", "attempt": 1}
{"type": "claude_tool_result", "ts": "...", "stage": "lit_review", "tool_name": "WebSearch", "ok": true, "attempt": 1}
{"type": "claude_subagent", "ts": "...", "stage": "lit_review", "subagent_label": "librarian", "prompt_preview": "Search AER 2018-2024 for papers on...", "attempt": 1}
{"type": "claude_progress", "ts": "...", "stage": "lit_review", "elapsed_s": 45.2, "tool_calls": 7, "text_chars": 3200, "attempt": 1}
```

Field semantics:

- **`claude_retry`** — emitted between retry attempts of a failing claude invocation.
  - `stage`: stage name.
  - `attempt`: 1-based attempt number that just failed.
  - `transient_class`: one of `idle_timeout`, `idle_timeout_local`, `overloaded`, `rate_limit`, `network`, `server_error`.
  - `prev_trace_path`: relative path to the previous attempt's trace dir.
  - `backoff_s`: seconds before the next attempt starts.

- **`claude_text`** — throttled (≥10s) excerpt of recent assistant text.
  - `stage`, `excerpt` (≤160 chars), `attempt`.

- **`claude_tool_call`** — assistant invoked a tool.
  - `stage`, `tool_name`, `input_preview` (compact `key=value` or JSON tail, ≤120 chars), `attempt`.

- **`claude_tool_result`** — tool returned a result.
  - `stage`, `tool_name` (best-effort from id correlation), `ok` (bool), `attempt`.

- **`claude_subagent`** — plugin spawned a Task subagent.
  - `stage`, `subagent_label` (subagent_type or description), `prompt_preview` (≤200 chars), `attempt`.

- **`claude_progress`** — throttled (≥15s) heartbeat.
  - `stage`, `elapsed_s`, `tool_calls`, `text_chars`, `attempt`.

### Additions to existing events

Existing event types carry extra fields when they relate to a retried or classified failure:

- **`error`** also carries:
  - `error_class`: `transient` | `auth` | `semantic` | `unknown`.
  - `transient_class`: present when `error_class` is `transient`; one of the values listed above.
  - `last_completed_stage`: most-recently completed stage at time of error.
  - `suggested_action`: `resume` | `restart` | `fix_permissions` — UI guidance.

- **`claude_done`** also carries:
  - `transient_class`: present iff the attempt failed transiently.
  - `attempt`: present iff > 1 (i.e. this was a retry).

- **`engine_done`** also carries:
  - `last_completed_stage`.

---

## 7. Python engine — file by file

```
auto_research/
├── __init__.py                # version
├── engine.py                  # argparse CLI entry
├── orchestrator.py            # state machine driver
├── state.py                   # RunState dataclass
├── budget.py                  # BudgetConfig + BUDGETS dict
├── events.py                  # EventEmitter
├── claude_runner.py           # subprocess wrapper for claude -p
├── workspace.py               # workspace init from templates
├── ingest/
│   ├── __init__.py
│   └── papers.py              # PDF → summary
├── stages/
│   ├── __init__.py
│   ├── ingest.py
│   ├── gap_finder.py
│   ├── spec_writer.py
│   ├── lit_review.py
│   ├── research_design.py
│   ├── data_acquirer.py
│   ├── analysis.py
│   ├── draft.py
│   ├── qa_loop.py
│   └── polish.py
└── reporters/
    ├── __init__.py
    └── final_report.py
```

### `engine.py`
Argparse subcommands:
- `auto-research-engine init --workspace <path> --field {econ,polisci} --author "<name>" --project-name "<name>" [--analysis-language {r,python}]`
- `auto-research-engine run --workspace <path> --mode {fast-and-dirty,caffeinated-post-doc,tenure-track-professor} [--analysis-language {r,python}]`
- `auto-research-engine version`

`init` calls `workspace.create_workspace(...)` and persists `analysis_language` (default `r`). `run` calls `orchestrator.run(...)`; an explicit `--analysis-language` overrides the persisted workspace value for that run.

### `state.py`
```python
from dataclasses import dataclass, field, asdict
from enum import Enum

class ThreadStatus(str, Enum):
    IDLE = "idle"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"

@dataclass
class RunState:
    workspace_path: str
    budget_mode: str
    status: str = "idle"
    current_stage: str | None = None
    stages_completed: list[str] = field(default_factory=list)
    cost_usd: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    qa_rounds_run: int = 0
    quality_gate_score: int | None = None
    fatal_flaws_count: int | None = None
    started_at: str | None = None
    finished_at: str | None = None
    error: str | None = None
    manuscript_path: str | None = None
    gap_topic: str | None = None
    used_theoretical_fallback: bool = False
    paper_summaries_path: str | None = None
    project_spec_path: str | None = None
    research_track: str | None = None
    lit_review_report_path: str | None = None
    data_finder_report_path: str | None = None
    data_selection_path: str | None = None
    data_available: bool | None = None
    data_automatable: bool | None = None
    data_source: str | None = None
    analysis_language: str = "r"
    analysis_rounds_run: int = 0
    analysis_review_report_paths: list[str] = field(default_factory=list)
    analysis_review_critical_count: int | None = None
    analysis_review_high_count: int | None = None
    r_review_report_paths: list[str] = field(default_factory=list)
    r_review_critical_count: int | None = None
    r_review_high_count: int | None = None
    data_backtracks_run: int = 0
```

Methods: `to_json() -> str`, `from_json(s: str) -> RunState`, `save(path)`, `load(path)`.

### `budget.py`
Single source of truth for the three modes. Frozen dataclass `BudgetConfig` with fields: `key`, `name`, `lit_review_fanout: int`, `qa_rounds: int`, `analysis_rounds: int`, `data_backtracks: int`, `ingest_model: str`, `reasoning_model: str`, `plugin_model: str`, `librarian_model: str`, `rigor_hint: str`, and `description: str`. Dict `BUDGETS` mapping key → config.

### `events.py`
`EventEmitter` class. Writes to stdout + appends to `<workspace>/events.jsonl`. Auto-fills `ts`.

### `claude_runner.py`
```python
@dataclass
class ClaudeResult:
    exit_code: int
    cost_usd: float        # read from result event; 0 if absent
    tokens_in: int
    tokens_out: int
    duration_s: float
    final_text: str        # last assistant message text
    all_events: list[dict]
    stderr: str

class ClaudeRunner:
    def __init__(self, claude_bin: str = "claude"):
        self.claude_bin = claude_bin
    
    def run(
        self,
        prompt: str,
        workspace: Path,
        timeout_s: int = 1800,
        emit: EventEmitter | None = None,
        stage: str | None = None,
    ) -> ClaudeResult:
        ...
```

Always invokes:
```
claude --dangerously-skip-permissions --print --output-format stream-json --verbose \
  --permission-mode acceptEdits --add-dir <workspace> --model <budget/default/override> "<prompt>"
```

No `--max-budget-usd` and no `--effort`. Parses stream-json line by line. Recognized event types include `system`, `assistant`, `user`, `result`. The `result` event carries `total_cost_usd`, `usage.input_tokens`, `usage.output_tokens` — these are stored for display but never trigger control flow.

### `workspace.py`
```python
def create_workspace(
    path: Path,
    field: str,                # "econ" | "polisci"
    author: str,
    project_name: str,
    institution: str = "",
) -> None:
    ...
```
Creates all directories. Seeds `CLAUDE.md`, `references/domain-profile.md` (from templates), empty `Bibliography_base.bib`, `.claude/settings.json`.

### `ingest/papers.py`
- `extract_paper_text(pdf: Path) -> str` (truncated to 30k chars)
- `summarize_paper(pdf: Path, runner, budget) -> dict`
- `parse_bib_files(workspace: Path) -> list[dict]` (looks for any `*.bib` in workspace root, merges into Bibliography_base.bib)

### `stages/*.py`
Every stage exposes:
```python
def run(state: RunState, runner: ClaudeRunner, budget: BudgetConfig, emit: EventEmitter) -> RunState:
    ...
```

The orchestrator handles state.save(), error catching, event emission boilerplate.

### `orchestrator.py`
```python
STAGES = [
    ("ingest",                 stages.ingest.run),
    ("topic_seed",             stages.gap_finder.run),
    ("spec_seed",              stages.spec_writer.run),
    ("lit_review",             stages.lit_review.run),
    ("research_design",        stages.research_design.run),
    ("data_finder",            stages.data_acquirer.run),
    ("analysis_loop",          stages.analysis.run),
    ("draft",                  stages.draft.run),
    ("proofread_revise",       stages.polish.proofread_revise),
    ("manuscript_review_loop", stages.qa_loop.run),
    ("final_polish",           stages.polish.final_polish),
    ("report",                 reporters.final_report.run),
]

def run(workspace: Path, mode: str, claude_bin: str = "claude") -> int:
    state = RunState.load_or_create(workspace, mode)
    budget = BUDGETS[mode]
    emit = EventEmitter(workspace / "events.jsonl")
    runner = ClaudeRunner(claude_bin)
    
    emit.emit("engine_start", workspace=str(workspace), mode=mode)
    state.status = ThreadStatus.RUNNING.value
    state.started_at = utcnow_iso()
    state.save(...)
    
    for name, fn in STAGES:
        if name in state.stages_completed:
            emit.emit("info", message=f"Skipping {name} (already completed)")
            continue
        state.current_stage = name
        state.save(...)
        emit.emit("stage_start", stage=name)
        try:
            t0 = time.time()
            state = fn(state, runner, budget, emit)
            state.stages_completed.append(name)
            emit.emit("stage_end", stage=name, duration_s=time.time() - t0)
        except StageError as e:
            emit.emit("error", stage=name, message=str(e), fatal=e.fatal)
            if e.fatal:
                state.status = ThreadStatus.FAILED.value
                state.error = str(e)
                break
        except Exception as e:
            emit.emit("error", stage=name, message=f"unexpected: {e}", fatal=True)
            state.status = ThreadStatus.FAILED.value
            state.error = str(e)
            break
        finally:
            state.save(...)
    
    if state.status != ThreadStatus.FAILED.value:
        state.status = ThreadStatus.DONE.value
    state.finished_at = utcnow_iso()
    state.save(...)
    emit.emit("engine_done", status=state.status, manuscript_path=state.manuscript_path)
    return 0 if state.status == ThreadStatus.DONE.value else 1
```

### `reporters/final_report.py`
Walks `events.jsonl`, computes:
- per-stage duration and cost
- list of files produced
- final QA score + fatal_flaws count
- extracts surviving adversarial-reviewer concerns from the latest `paper_review_*.md`

Writes `run-report.md` and `CAVEATS.md`.

---

## 8. Templates

### `templates/domain-profile-econ.md`
Pre-filled with: top 5 econ journals (AER, QJE, JPE, Econometrica, ReStud),
secondary journals, NBER/SSRN/IZA, common public datasets (CPS, ACS, FRED,
World Bank, IPUMS, etc.), placeholder color palette.

### `templates/domain-profile-polisci.md`
Top 5 polisci journals (APSR, AJPS, JOP, World Politics, Comparative Political
Studies), CCES/ANES/V-Dem/Polity/MID, key researchers.

### `templates/project-claude-md.md`
4-line placeholder with `{project_name}`, `{author}`, `{institution}` slots.

---

## 9. SwiftUI app — file by file

```
macos/
├── Package.swift                    # SPM manifest, macOS 14+, executable target
└── Sources/
    └── AutoResearch/
        ├── AutoResearchApp.swift     # @main
        ├── ContentView.swift         # NavigationSplitView
        ├── Models/
        │   ├── Thread.swift
        │   ├── ThreadStatus.swift
        │   ├── BudgetMode.swift
        │   ├── EngineEvent.swift     # Codable
        │   └── AnyCodable.swift
        ├── ViewModels/
        │   ├── ThreadStore.swift
        │   ├── EngineProcess.swift
        │   └── AppSettings.swift
        ├── Views/
        │   ├── Sidebar.swift
        │   ├── ThreadDetail.swift
        │   ├── NewThreadSheet.swift
        │   ├── StatusIndicator.swift
        │   ├── EventListView.swift
        │   ├── FileDropZone.swift
        │   ├── BudgetPicker.swift
        │   ├── StatRow.swift
        │   ├── SettingsView.swift
        │   └── OnboardingView.swift
        └── Resources/
            └── (none for v0)
```

### `AutoResearchApp.swift`
```swift
@main
struct AutoResearchApp: App {
    @StateObject private var settings = AppSettings()
    @StateObject private var threadStore: ThreadStore
    
    init() {
        let s = AppSettings()
        _settings = StateObject(wrappedValue: s)
        _threadStore = StateObject(wrappedValue: ThreadStore(settings: s))
    }
    
    var body: some Scene {
        WindowGroup {
            ContentView()
                .environmentObject(settings)
                .environmentObject(threadStore)
                .frame(minWidth: 900, minHeight: 600)
        }
        
        Settings {
            SettingsView()
                .environmentObject(settings)
        }
    }
}
```

### `ContentView.swift`
Three-column `NavigationSplitView`. Sidebar left, ThreadDetail right.

### `Thread.swift`
`ObservableObject`. Owns one workspace. Watches its `state.json` and tails `events.jsonl`. `start(settings:)` creates an `EngineProcess`. `cancel()` terminates it. `showInFinder()` calls `NSWorkspace.shared.selectFile(...)`.

### `EngineProcess.swift`
Wraps `Process`. Runs `<pythonPath> -m auto_research.engine run --workspace <path> --mode <mode>`. Reads stdout via `FileHandle.readabilityHandler`, splits on `\n`, JSON-decodes each line into `EngineEvent`, publishes via callback.

### `EngineEvent.swift`
Codable struct. Has `type: String`, `ts: String`, and `data: [String: AnyCodable]` for everything else.

### `AnyCodable.swift`
Small helper for heterogeneous JSON.

### `ThreadStore.swift`
- Default library: `~/Documents/auto-research/`.
- On init: scans subdirs, loads each as a Thread.
- `createThread(name, pdfURLs, budgetMode)`: creates the workspace folder, copies PDFs into `references/papers/`, runs `engine.py init`, appends to `threads`.

### `AppSettings.swift`
`@AppStorage`-backed. Stores:
- `claudePath` (default `/usr/local/bin/claude` or `which claude` result)
- `pythonPath` (default `which python3`)
- `engineModulePath` (default points to the auto-research package install)
- `defaultBudgetMode`
- `libraryDirectoryPath`

### `Sidebar.swift`
List of threads. Each row: `StatusIndicator` (colored dot) + name. Context menu: Show in Finder / Cancel / Delete.

Toolbar: "+ New Thread" button → presents `NewThreadSheet`.

### `ThreadDetail.swift`
Top bar: name + status badge.
Stat row: tokens, cost, current stage.
`EventListView`: scrolling list of recent events, newest at top.
If status == .done: "Open Manuscript" button (opens `manuscripts/<slug>-draft.tex` in default app).
If status == .failed: error message displayed prominently.

### `NewThreadSheet.swift`
Modal:
- Name field
- Field picker (econ / polisci)
- Budget mode picker (3 cards)
- `FileDropZone` for PDFs (drag-and-drop or file picker)
- Cancel / Create & Start buttons

### `FileDropZone.swift`
NSItemProvider-based drag-and-drop. Accepts `.pdf` UTType. Falls back to NSOpenPanel button.

### `BudgetPicker.swift`
Three horizontal cards. Selected card highlighted. Each shows display name + description + rough cost.

### `StatusIndicator.swift`
12pt colored circle. Color from `ThreadStatus.color`. Animated pulse if `.running`.

### `EventListView.swift`
LazyVStack inside ScrollView. Each event formatted by type. Recent first.

### `SettingsView.swift`
Form with paths + default budget. "Reveal in Finder" buttons next to path fields.

### `OnboardingView.swift`
First-launch sheet. Checks:
- `claude --version` returns successfully
- Plugin is enabled: `claude plugin list` includes social-science-research (or workspace `.claude/settings.json` handles it)
- Python is available
- pymupdf is installed

Displays remediation steps if any check fails.

---

## 10. Python ↔ Swift wiring

The Python engine needs to be invocable as `python -m auto_research.engine run ...` regardless of where it's installed. The app must find the right Python and module path.

**Resolution order at launch:**
1. `AppSettings.pythonPath` if set explicitly by the user
2. `which python3` from a login shell
3. `/usr/local/bin/python3`
4. `/opt/homebrew/bin/python3`
5. Bail with onboarding error

Once Python is found, verify `python -c "import auto_research"` works. If not, onboarding instructs the user to `pip install -e /Users/kevin/Developer/2026/auto-research` (or wherever the package lives).

For v0, we assume the user runs both the macOS app and the python install from the same machine; the Python install is a separate `pip install` step. Distribution as a single `.app` with embedded Python is a Phase 3+ concern, deferred.

---

## 11. Testing

### Python tests (`tests/`)

- `test_state.py`: RunState round-trips through JSON, defaults are sane.
- `test_budget.py`: All 3 BUDGETS load, sum of per-stage slices ≤ total.
- `test_workspace.py`: `create_workspace` produces all expected files and dirs in a tmpdir.
- `test_events.py`: EventEmitter writes valid JSON lines, appends to file.
- `test_ingest.py`: `parse_bib_files` handles missing files, malformed entries.
- `test_orchestrator.py`: Full orchestrator run with a mock `ClaudeRunner` that returns canned stream-json. Verifies state transitions, event emission order, stopping rule.
- `tests/fixtures/fake_claude/`: a Python script that pretends to be the `claude` CLI. Reads its `--prompt`, looks up a canned response in a fixtures dir, prints stream-json one event per line, exits 0. Used to integration-test claude_runner.

### Swift tests
Out of scope for v0. Manual smoke testing only.

### Manual smoke test
1. `pip install -e /Users/kevin/Developer/2026/auto-research`
2. Open `macos/Package.swift` in Xcode
3. Build & Run
4. Create thread "smoke-1", drop 3 econ PDFs, pick Fast and Dirty, Start
5. Observe events stream
6. Wait for status = done (or fail with comprehensible error)
7. "Open Manuscript" produces a `.tex` file that looks plausible
8. "Show in Finder" opens `~/Documents/auto-research/smoke-1/`

---

## 12. Phase plan

### Phase 0 — Manual dry-run (one session, no engine code yet)
**Deliverable:** `scripts/dryrun.py` + `DRYRUN.md` + log of an actual hand-run.

`scripts/dryrun.py` is a single-file Python script that takes a directory of PDFs and a topic string, then walks through every plugin skill via `claude -p`, logging every invocation, exit code, files produced, and cost to a `runbook-log.md`. It's an early prototype of `claude_runner.py` — same subprocess logic, but linear and verbose.

After running it once, the log feeds back into Phase 1: confirms or invalidates assumptions about prose-track bypass, event schema, file naming conventions.

### Phase 1 — Python engine (headless)
Everything in §7 above. Order:
1. `pyproject.toml`, package skeleton
2. `state.py`, `budget.py`, `events.py`, `workspace.py`, templates
3. `claude_runner.py` with stream-json parsing
4. `ingest/papers.py`
5. All stages
6. `orchestrator.py`, `engine.py`
7. `reporters/final_report.py`
8. Tests with fake claude binary
9. End-to-end run on Phase 0 fixtures

### Phase 2 — SwiftUI shell
Everything in §9 above. Order:
1. Package.swift, AutoResearchApp, ContentView skeleton
2. Models (Thread, ThreadStatus, BudgetMode, EngineEvent, AnyCodable)
3. ViewModels (ThreadStore, EngineProcess, AppSettings)
4. Sidebar + ThreadDetail
5. NewThreadSheet + FileDropZone + BudgetPicker
6. StatusIndicator + EventListView + StatRow
7. Manual smoke test

### Phase 3 — Polish
1. Cancel button (in Sidebar context menu + ThreadDetail toolbar)
2. Error recovery (failed state reflected in UI, "Retry" button)
3. Budget-cap warnings (modal when approaching cap)
4. SettingsView
5. OnboardingView with claude/python/plugin checks
6. "Open in Finder", "Delete Thread", "Duplicate Thread" context-menu actions

---

## 13. Out of scope (don't implement now)

- Mode B (dataset → paper)
- Real data acquisition via HTTP APIs (the orchestrator just plans, doesn't fetch)
- Anthropic API direct calls (always shell out to claude CLI)
- Multi-user / sharing / collaboration
- Cloud-hosted runs
- iPad / iPhone variants
- Theme customization / dark mode tuning (use system theme)
- Internationalization (English only)
- Embedded Python distribution (user must `pip install` separately)
- Real-time per-thread cost graph (just current totals)
