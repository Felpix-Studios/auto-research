# AutoResearch Provider Contract

AutoResearch supports four provider modes:

| Mode | Label | Execution path |
|---|---|---|
| `claude_code_cli` | Claude Code | Existing `claude --print --output-format stream-json` integration with the Claude plugin. |
| `codex_cli` | Codex CLI | `codex exec --json` with workspace-materialized Social Science Research plugin wiring. |
| `anthropic_api` | Anthropic API | Anthropic Messages API plus AutoResearch workspace tools. |
| `openai_api` | OpenAI API | OpenAI Responses API plus AutoResearch workspace tools. |

`claude_code_cli` is the default for old and new workspaces unless the user selects another mode in the app.

The selected analysis language is provider-neutral. The engine accepts
`--analysis-language {r,python}` on `init` and `run`, persists the normalized
value in `state.json`, and passes the same selected-language prompt contract to
all provider modes.

## Runner Result

All runners return a provider-neutral result with the same fields the legacy Claude path exposed:

- `exit_code`
- `final_text`, `assistant_text`, `result_text`
- `structured_output`
- `cost_usd`
- `tokens_in`, `tokens_out`, `cache_read_tokens`, `cache_creation_tokens`
- `model_usage`
- `profile`, `model`
- `provider`, `provider_label`
- `slash_commands`, `plugins` when the runner can inspect plugin/skill availability
- `stderr`, `errors`, `transient_class`
- `trace_path`

For backward compatibility, event names remain `claude_call_started`, `claude_call_finished`, `claude_retry`, `claude_tool_call`, and related legacy names. New events must include `provider` and `provider_label` whenever they describe a model invocation.

## Credentials

Provider credentials are supplied by the app from macOS Keychain to the Python engine process environment:

- `ANTHROPIC_API_KEY` for `anthropic_api`
- `OPENAI_API_KEY` for `openai_api`
- `IPUMS_API_KEY` for data-provider access

Secrets must not be written to:

- workspace files
- traces
- `state.json`
- `events.jsonl`
- generated prompts
- command output logs

Direct API model tools receive a sanitized environment with these variables removed.

## Workspace Tools

Direct API runners expose workspace-scoped tools:

- `list_files`
- `read_file`
- `write_file`
- `replace_in_file`
- `append_file`
- `web_search`
- `web_fetch`
- `download_file`
- `run_command`

Every path is resolved under the workspace root. Escaping the workspace is rejected.

Model tool writes are denied for:

- `.claude/settings.json`
- `.agents/plugins/marketplace.json`
- `.codex/hooks.json`
- `Bibliography_base.bib`

`Bibliography_base.bib` remains owned by Python post-processing.

`run_command` accepts argv arrays only. No shell strings are accepted. Allowed executables are:

- configured Python
- `python`
- `python3`
- `Rscript`
- `quarto`
- `latexmk`
- `bibtex`
- `kpsewhich`

## Direct API Prompt Caching

The Anthropic API runner marks the stable system instruction block with
`cache_control: {"type": "ephemeral"}` by default. Because Anthropic prompt
caching uses the prefix order `tools`, `system`, then `messages`, this caches
the reusable workspace tool definitions plus AutoResearch system policy while
leaving the dynamic per-stage user prompt uncached. Set
`AUTO_RESEARCH_ANTHROPIC_PROMPT_CACHE=0` to disable this behavior.

The OpenAI Responses API runner does not send provider-specific cache controls.
It relies on OpenAI's automatic prompt-cache accounting and records
`cached_tokens` as `cache_read_tokens` when reported.

## Plugin Compatibility

Bundled plugin mode is the default. AutoResearch resolves the canonical Social
Science Research snapshot from `auto_research/bundled_plugins/social-science-research/`
or from the packaged app resource override, then materializes it into each
workspace at `.auto_research/plugin/social-science-research`.

Claude Code installed-plugin mode can use native Claude slash commands. Claude
bundled mode, Codex CLI mode, and direct API modes rewrite slash-style stage
prompts into explicit bundled skill prompts. The prompt adapter prepends the
stage's relevant skill, agent, rule, reference, and template files and maps
`${CLAUDE_PLUGIN_ROOT}` / `${CLAUDE_SKILL_DIR}` to the materialized workspace
plugin copy.

The optional installed plugin path defaults to:

`/Users/kevin/Developer/2026/social-science-research`

The macOS app exposes this path in Settings so development installations can use
a live upstream checkout. If the installed path is missing, the engine falls
back to the bundled snapshot.
