# social-science-research — Plugin Contract

Distilled reference for the plugin auto-research orchestrates. The upstream plugin source lives at `/Users/kevin/Developer/2026/social-science-research/`, while AutoResearch runs from the bundled snapshot under `auto_research/bundled_plugins/social-science-research/` by default. The upstream plugin's own guidance has the full inter-component dependency map; this file is the subset auto-research depends on.

---

## How auto-research invokes the plugin and skill ports

AutoResearch has four provider modes. The original Claude Code mode remains
the default. Installed-plugin Claude mode can use native slash commands; bundled
Claude mode, Codex CLI mode, and direct API modes use AutoResearch's bundled
prompt adapter. The adapter materializes the bundled plugin into each workspace
at `.auto_research/plugin/social-science-research`, loads the relevant
skill/rule/agent/reference Markdown, and executes the same file-based workflow
through the selected provider.

See `provider-contract.md` for runner result fields, events, credentials, and
tool sandbox policy.

## Claude Code invocation

```bash
claude -p "<prompt>" \
  --output-format stream-json \
  --permission-mode acceptEdits \
  --add-dir <run-workspace>
```

Each call is a fresh CLI session. State persists only via files written to the workspace.

**Critical:** the plugin must be enabled in the claude session that runs in the workspace. Either:
- Plugin is enabled globally for the user (current state — Kevin developed it locally), OR
- Each workspace gets a `.claude/settings.json` with `enabledPlugins` listing `social-science-research`

The orchestrator should write a workspace `.claude/settings.json` defensively so runs are reproducible regardless of global state.

---

## Skills — INTERACTIVE (orchestrator must NOT invoke; write artifacts directly instead)

| Skill | What it would write | Orchestrator's substitute |
|-------|--------------------|--------------------------|
| `/research-setup` | `references/domain-profile.md`, project `CLAUDE.md` | `workspace.py` writes both from `templates/domain-profile-{econ,polisci}.md` and a hardcoded project `CLAUDE.md` template |
| `/new-project` | `quality_reports/project_spec_<topic>.md` | `stages/spec_writer.py` writes seed/refined/fallback specs directly from topic seed, lit review, research-design, and data-selection outputs |

---

## Skills — NON-INTERACTIVE (orchestrator invokes via `claude -p`)

For each: input precondition (files that must exist), output postcondition (files that must appear), key dependencies.

### `/lit-review <topic>`
- **Reads:** `quality_reports/project_spec_*.md`, `references/papers/`, `Bibliography_base.bib`, `references/domain-profile.md`
- **Writes:** `quality_reports/lit_review_<topic>.md`
- **External calls:** WebSearch, WebFetch, Semantic Scholar API
- **Postcondition:** new `lit_review_*.md` file exists, contains BibTeX entries
- **Gotcha:** Wants to add bib entries. The protect-files hook blocks claude from editing `Bibliography_base.bib` directly — see Hooks section. Orchestrator must extract bib entries from the report and append them in Python.

### `/data-finder from spec`
- **Reads:** latest `quality_reports/specs/project_spec_*.md` or top-level `quality_reports/project_spec_*.md`, `references/domain-profile.md`, optional user context
- **Writes:** `quality_reports/data_exploration_<topic>.md`
- **Launches agents:** `explorer`, `explorer-critic`
- **Postcondition:** new `data_exploration_*.md` file exists with ranked candidates, recommended path forward, access path, selected `analysis_language`, and selected-language ingest recipe
- **Gotcha:** Auto-research only treats original empirical estimates as supported when the selected data are public and automatable. Restricted/manual-access data keep the run empirical but continue as a caveated proposal/analysis note after bounded retries rather than silently switching to theory.

### `/data-analysis <description>`
- **Reads:** selected-language dataset path/access recipe from `/data-finder`, data-analysis sibling files under `${CLAUDE_SKILL_DIR}/references/` and `${CLAUDE_SKILL_DIR}/templates/`, and R conventions when running R
- **Writes:** `scripts/ingest/<name>_ingest.R|.py` for slow extraction when needed, `data/processed/<name>.csv|.parquet` for cleaned intermediates, selected-language scripts under `scripts/R/` or `scripts/python/`, and artifacts under `output/analysis/`, `output/diagnostics/`, `output/figures/`, `output/tables/`
- **Postcondition:** at least one selected-language script and at least one output artifact exist
- **Gotcha:** AutoResearch defaults to R but may select Python per workspace. The orchestrator supplies `scripts/R/00_engine_contract.R` or `scripts/python/00_engine_contract.py`, requires a run-all script in the selected script directory, and verifies artifacts before drafting. `data/processed/*` files are useful intermediates but do not count as final analysis outputs. Provenance must include at least one verified original raw/source input plus any derivative processed file used by analysis. Degraded real-data artifacts may still be passed forward with explicit caveats and disabled clean causal claims.

### `/review-r all`
- **Reads:** `scripts/R/*.R`, `output/**`
- **Writes:** `quality_reports/*_r_review.md`
- **Launches agent:** `r-reviewer`
- **Postcondition:** new R review report exists
- **Gotcha:** `/review-r` is R-only. Critical or High findings trigger a bounded `/data-analysis` fix loop: Low 1 repair, Medium 2 repairs, High 3 repairs. Substantive identification/causal-credibility blockers should be classified separately from transient execution failures and may proceed with caveats.

### AutoResearch Python analysis review
- **Reads:** `scripts/python/*.py`, Python run-all script, `output/**`, logs, diagnostics, tables, figures, and `output/analysis/data_provenance.json`
- **Writes:** `quality_reports/*_python_review.md` and `quality_reports/python_review_summary_round_<N>.json`
- **Launches agent:** no slash command; AutoResearch runs a noninteractive provider prompt with `skills/data-analysis`, `rules/analysis-verification.md`, `rules/quality-gates.md`, Python identification references, and the verifier context
- **Postcondition:** new Python review report and `analysis_review_manifest_round_<N>.json` exist
- **Gotcha:** Python mode never calls `/review-r`. It uses the same Critical/High summary schema and bounded repair behavior as R mode.

### `/write-paper`
- **Reads:** `CLAUDE.md`, `quality_reports/specs/`, `quality_reports/lit_review_*.md`, `output/tables/**`, `output/figures/**`, `output/**/*.rds|*.pkl|*.parquet`
- **Writes:** `manuscripts/<project-name>-draft.tex` (or `.qmd`)
- **Postcondition:** `.tex` file exists with `\input{}` / `\includegraphics{}` referencing real output files
- **Gotcha:** Will produce a thin paper if outputs are missing. Orchestrator must verify outputs exist before invoking.

### `/quality-gate`
- **Reads:** paper draft (`manuscripts/**/*.tex|*.qmd`), `output/tables/**`, `output/figures/**`, `output/**/*.rds`, `Bibliography_base.bib`
- **Writes:** `quality_reports/quality_gate_<YYYY-MM-DD>_<paper-name>.md`
- **Launches agent:** `verifier`
- **Postcondition:** new `quality_gate_*.md` file with traceability check per claim
- **Score parsing:** report contains a 0-100 score per `rules/quality-gates.md` rubric — orchestrator parses this to decide stopping

### `/review-paper <paper-path>`
- **Reads:** target paper, `references/papers/`, `rules/`, `Bibliography_base.bib`
- **Writes:** `quality_reports/paper_review_<name>.md`
- **Launches agents in parallel:** `domain-reviewer`, `adversarial-reviewer`, `fresh-eyes-reviewer`
- **Postcondition:** new `paper_review_*.md` containing all three subreports
- **Adversarial-reviewer output:** structured list of `fatal_flaws`, `over_claims`, `alternative_explanations`, `weakest_link`, plus a two-paragraph rejection letter. Orchestrator parses `fatal_flaws` count for stopping rule.

### `/revise-paper <review-path>`
- **Reads:** review report from `/review-paper` or `/proofread`, manuscript in `manuscripts/`
- **Writes:** edits to manuscript, `quality_reports/revision_summary_<paper-name>.md`
- **Postcondition:** manuscript modified, revision summary exists
- **Gotcha:** Section-by-section, was designed for human approval. In auto mode, prompt should say "apply all revisions without asking for approval."

### `/proofread <paper-path>`
- **Reads:** target file (`.tex`, `.qmd`, or `.md`)
- **Writes:** `quality_reports/<filename>_proofread.md` (manuscript) or `<filename>_report.md` (slides) or `<filename>_qmd_report.md` (Quarto)
- **Launches agent:** `proofreader`
- **Postcondition:** report file exists

### `/validate-bib`
- **Reads:** `manuscripts/**/*.tex`, `Quarto/**/*.qmd`, `Bibliography_base.bib`
- **Writes:** nothing (report printed to stdout)
- **Postcondition:** stdout contains list of missing entries + unused references
- **Gotcha:** Output is stream-json text, not a file. Orchestrator parses from stream.

---

## Agents (auto-research never invokes directly — these run inside skills)

Important to know they exist because their output is what the orchestrator parses out of skill reports.

| Agent | Launched by | Output (in the skill's report) |
|-------|-------------|-------------------------------|
| `librarian` | `/lit-review` | BibTeX entries by search angle |
| `explorer` | `/data-finder` | Dataset candidates with metadata |
| `explorer-critic` | `/data-finder` | Ranked + graded dataset list |
| `proofreader` | `/proofread` | Grammar/typo/layout findings |
| `domain-reviewer` | `/review-paper` | 5-lens substantive review |
| `adversarial-reviewer` | `/review-paper` | fatal_flaws, over_claims, alt_explanations, weakest_link, rejection_letter |
| `fresh-eyes-reviewer` | `/review-paper` | First-read clarity, undefined terms, re-read zones, memorability |
| `r-reviewer` | `/review-r` | R code quality report |
| `verifier` | `/quality-gate` | Per-claim traceability pass/fail |

---

## Hooks (these run inside the workspace's claude session — gotchas)

### `protect-files.sh` (PostToolUse on Edit/Write)
**Blocks edits to:** `Bibliography_base.bib`, `settings.json` (configurable via `PROTECTED_PATTERNS` array in the script).

**Implication for auto-research:**
- Claude (running inside the workspace session) cannot write to `Bibliography_base.bib`
- The orchestrator's *own* Python code can write to it freely (file I/O bypasses the hook entirely)
- Strategy: orchestrator owns `Bibliography_base.bib`. After `/lit-review` runs, orchestrator parses its report for bib entries and appends them in Python.

### `pre-compact.py` (PreCompact)
Snapshots state to `~/.claude/sessions/<project-hash>/pre-compact-state.json` before context compaction. Reads `quality_reports/plans/` and `quality_reports/session_logs/`.

**Implication:** mostly benign. Will fire during long claude sessions inside the workspace. Doesn't affect auto-research orchestration directly.

### `post-compact-restore.py` (SessionStart, matcher: compact|resume)
Restores context after compaction. Reads the snapshot and prints recovery message.

**Implication:** if the orchestrator's per-stage `claude -p` calls are short enough, compaction won't happen mid-stage. Keep stage prompts focused so they finish in well under the context limit.

---

## Rules (auto-loaded by claude based on path matchers — orchestrator doesn't load them, but should know what they enforce)

| Rule | Triggered by | What it enforces |
|------|--------------|------------------|
| `r-code-conventions.md` | `**/*.R` in context | R style, reproducibility, RDS pattern, visual identity colors |
| `quality-gates.md` | `**/*.tex`, `**/*.qmd`, `**/*.R`, `**/*.py`, `**/*.ipynb`, `manuscripts/**` | The 0-100 scoring rubric (80=commit, 90=PR, 95=excellence) |
| `proofreading-protocol.md` | `manuscripts/**/*.tex`, `manuscripts/**/*.qmd`, `Quarto/**/*.qmd` | Proofreading checklist + report naming |
| `workflow-overview.md` | `**/*` (always) | 5-step research workflow, skill/agent map |
| `plan-first-workflow.md` | always | Plan mode first, then execute |
| `analysis-verification.md` | `scripts/**/*.R`, `scripts/**/*.py`, `notebooks/**/*.ipynb`, `output/**` | Must actually run scripts and verify outputs |
| `replication-protocol.md` | `scripts/**/*.R`, `scripts/**/*.py`, `notebooks/**/*.ipynb` | Tolerance bands + Stata/R/Python translation pitfalls |
| `orchestrator-protocol.md` | always | The autonomous-loop protocol claude itself follows when running stages |

The most relevant for auto-research: `quality-gates.md` defines the 0-100 score the stopping rule depends on. `orchestrator-protocol.md` describes the loop claude already runs internally — auto-research's own orchestrator wraps a layer above it.

---

## File path conventions (the workspace layout claude expects)

```
<workspace>/
├── CLAUDE.md
├── references/
│   ├── domain-profile.md
│   └── papers/                 # input PDFs (Mode A)
├── data/
│   ├── raw/                     # verified downloaded/local source files
│   └── processed/               # cleaned intermediates from ingest scripts
├── Bibliography_base.bib       # owned by orchestrator
├── .auto_research/plugin/social-science-research/
│   └── ...                      # materialized bundled plugin snapshot
├── quality_reports/            # plugin writes here
│   ├── specs/                  # project_spec_*.md (also at top level — both work)
│   ├── plans/                  # plan files (claude writes via plan-first-workflow rule)
│   ├── session_logs/
│   ├── project_spec_*.md
│   ├── lit_review_*.md
│   ├── data_exploration_*.md
│   ├── paper_review_*.md
│   ├── quality_gate_*.md
│   └── revision_summary_*.md
├── scripts/ingest/             # non-tabular/API extraction scripts
├── scripts/{R,python}/         # /data-analysis writes
├── output/{analysis,diagnostics,figures,tables}/
└── manuscripts/                # /write-paper writes
```

---

## `${CLAUDE_PLUGIN_ROOT}` and `${CLAUDE_SKILL_DIR}`

When skills reference templates or seed files, they use `${CLAUDE_PLUGIN_ROOT}` for the plugin root and `${CLAUDE_SKILL_DIR}` for the active skill directory. In bundled AutoResearch workspaces these resolve conceptually to:

- `${CLAUDE_PLUGIN_ROOT}` → `.auto_research/plugin/social-science-research`
- `${CLAUDE_SKILL_DIR}` → `.auto_research/plugin/social-science-research/skills/<skill-name>`

The data-analysis skill now reads sibling files from `${CLAUDE_SKILL_DIR}/references/` and `${CLAUDE_SKILL_DIR}/templates/`. The prompt adapter must make those files available to non-Claude providers and should point models to the materialized workspace plugin copy.

---

## What auto-research must NOT do

1. Don't try to invoke the interactive setup skills (`/research-setup`, `/new-project`) — they wait for stdin and will hang
2. Don't have claude write to `Bibliography_base.bib` — `protect-files.sh` will block it
3. Don't assume cross-stage memory in the claude session — every `claude -p` is fresh
4. Don't invoke agents directly via `Task` — they're launched by skills, not by the user
5. Don't write to `~/.claude/` from the orchestrator — that's user/global state, not workspace state

---

## What auto-research CAN rely on

1. The plugin externalizes everything to files in the workspace
2. Skills are predictable: same input → same output file paths (parameterized by topic slug)
3. `acceptEdits` permission mode means no permission prompts will hang the session
4. Stream-json output gives token counts and tool-use events in real time
5. The plugin's own quality-gate already enforces the 80/90/95 rubric — auto-research just needs to parse the score
