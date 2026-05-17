# AutoResearch Provider Contract

AutoResearch supports four provider modes:

| Mode | Label | Execution path |
|---|---|---|
| `claude_code_cli` | Claude Code | Existing `claude --print --output-format stream-json` integration with the Claude plugin. |
| `codex_cli` | Codex CLI | `codex exec --json` with repo-scoped Social Science Research Codex plugin wiring. |
| `anthropic_api` | Anthropic API | Anthropic Messages API plus AutoResearch workspace tools. |
| `openai_api` | OpenAI API | OpenAI Responses API plus AutoResearch workspace tools. |

`claude_code_cli` is the default for old and new workspaces unless the user selects another mode in the app.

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

## Plugin Compatibility

Claude Code mode uses Claude slash commands. Codex CLI mode rewrites slash-style prompts into explicit Codex skill prompts. Direct API modes load Social Science Research Codex plugin Markdown from the configured plugin source and prepend the relevant skill, agent, and rule files to the stage prompt.

The default Codex plugin source path is:

`/Users/kevin/Developer/2026/social-science-research-codex`

The macOS app exposes this path in Settings so other installations can use a different location.
