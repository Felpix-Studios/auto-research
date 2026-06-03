"""Engine CLI entry point. Invoked by the SwiftUI app via `python -m auto_research.engine ...`.

Two subcommands:
  init   — set up a workspace folder from templates
  run    — drive the orchestrator over an existing workspace
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from auto_research import __version__, runtime
from auto_research.analysis_language import AnalysisLanguage
from auto_research.budget import BUDGETS
from auto_research.control import queue_input, request_cancel, request_pause
from auto_research.costing import budget_estimates, budget_estimates_for_all
from auto_research.orchestrator import run as orchestrator_run
from auto_research.runners.base import ProviderMode
from auto_research.runners.factory import provider_availability
from auto_research.state import RunState
from auto_research.workspace import create_workspace, write_state_initial


def cmd_init(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).resolve()
    create_workspace(
        workspace,
        field=args.field,
        author=args.author,
        project_name=args.project_name,
        institution=args.institution,
        field_label=args.field_label,
        research_idea=args.research_idea,
        codex_plugin_source_path=args.codex_plugin_source_path,
        plugin_source_mode=args.plugin_source_mode,
        installed_plugin_path=args.installed_plugin_path,
    )
    write_state_initial(
        workspace,
        args.mode,
        research_idea=args.research_idea,
        provider_mode=args.provider_mode,
        analysis_language=args.analysis_language,
    )
    print(f"initialized workspace at {workspace}", file=sys.stderr)
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    if args.allow_generated_data_collection:
        print(
            "warning: --allow-generated-data-collection is deprecated and ignored; empirical runs require verified real data",
            file=sys.stderr,
        )
    return orchestrator_run(
        Path(args.workspace).resolve(),
        args.mode,
        provider_mode=args.provider_mode,
        claude_bin=args.claude_bin,
        codex_bin=args.codex_bin,
        restart=args.restart,
        resume=args.resume,
        ingest_model=args.ingest_model,
        reasoning_model=args.reasoning_model,
        plugin_model=args.plugin_model,
        analysis_model=args.analysis_model,
        writing_model=args.writing_model,
        codex_model=args.codex_model,
        codex_plugin_source_path=args.codex_plugin_source_path,
        plugin_source_mode=args.plugin_source_mode,
        installed_plugin_path=args.installed_plugin_path,
        analysis_language=args.analysis_language,
        python_path=sys.executable,
        allow_generated_data_collection=args.allow_generated_data_collection,
    )


def cmd_pause(args: argparse.Namespace) -> int:
    request_pause(Path(args.workspace).resolve())
    return 0


def cmd_cancel(args: argparse.Namespace) -> int:
    request_cancel(Path(args.workspace).resolve())
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).resolve()
    state = RunState.load_or_create(workspace, mode="caffeinated-post-doc")
    effective_status, is_live, runtime_record = runtime.effective_status(workspace, state)
    print(
        json.dumps(
            {
                "state": state.to_dict(),
                "runtime": runtime_record,
                "effective_status": effective_status,
                "is_live": is_live,
            },
            default=str,
            indent=2,
            sort_keys=True,
        )
    )
    return 0


def cmd_queue_input(args: argparse.Namespace) -> int:
    queue_input(
        Path(args.workspace).resolve(),
        message=args.message or "",
        attachments=[Path(p) for p in (args.attachment or [])],
    )
    return 0


def cmd_cost_estimates(args: argparse.Namespace) -> int:
    if args.mode == "all":
        payload = budget_estimates_for_all(research_track=args.research_track)
    else:
        payload = budget_estimates(args.mode, research_track=args.research_track)
    if args.format == "json":
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        if args.mode == "all":
            for mode, estimate in payload["modes"].items():
                print(f"{mode}: {estimate['cost_label']}")
        else:
            print(payload["cost_label"])
    return 0


def cmd_providers(args: argparse.Namespace) -> int:
    payload = provider_availability(
        claude_bin=args.claude_bin,
        codex_bin=args.codex_bin,
        codex_plugin_source_path=args.codex_plugin_source_path,
        plugin_source_mode=args.plugin_source_mode,
        installed_plugin_path=args.installed_plugin_path,
    )
    if args.format == "json":
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        for row in payload["providers"]:
            status = "enabled" if row["enabled"] else f"disabled: {row['reason']}"
            print(f"{row['mode']}: {status}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="auto-research-engine")
    parser.add_argument("--version", action="version", version=f"auto-research {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="set up a workspace folder")
    p_init.add_argument("--workspace", required=True)
    p_init.add_argument("--field", choices=["econ", "polisci", "sociology", "other"], required=True)
    p_init.add_argument("--field-label", default="")
    p_init.add_argument("--author", required=True)
    p_init.add_argument("--project-name", required=True)
    p_init.add_argument("--research-idea", default="")
    p_init.add_argument("--institution", default="")
    p_init.add_argument("--mode", choices=sorted(BUDGETS), default="caffeinated-post-doc")
    p_init.add_argument(
        "--analysis-language",
        choices=[lang.value for lang in AnalysisLanguage],
        default=AnalysisLanguage.R.value,
    )
    p_init.add_argument(
        "--provider-mode",
        choices=[mode.value for mode in ProviderMode],
        default=ProviderMode.CLAUDE_CODE_CLI.value,
    )
    p_init.add_argument("--codex-plugin-source-path", default=None)
    p_init.add_argument("--plugin-source-mode", choices=["bundled", "installed"], default="bundled")
    p_init.add_argument("--installed-plugin-path", default=None)
    p_init.set_defaults(func=cmd_init)

    p_run = sub.add_parser("run", help="drive a configured workspace")
    p_run.add_argument("--workspace", required=True)
    p_run.add_argument("--mode", choices=sorted(BUDGETS), required=True)
    p_run.add_argument(
        "--provider-mode",
        choices=[mode.value for mode in ProviderMode],
        default=None,
    )
    p_run.add_argument("--claude-bin", default="claude")
    p_run.add_argument("--codex-bin", default="codex")
    p_run.add_argument("--restart", action="store_true")
    p_run.add_argument("--resume", action="store_true")
    p_run.add_argument("--ingest-model", default=None)
    p_run.add_argument("--reasoning-model", default=None)
    p_run.add_argument("--plugin-model", default=None)
    p_run.add_argument("--analysis-model", default=None)
    p_run.add_argument("--writing-model", default=None)
    p_run.add_argument("--codex-model", default=None)
    p_run.add_argument(
        "--analysis-language",
        choices=[lang.value for lang in AnalysisLanguage],
        default=None,
    )
    p_run.add_argument("--codex-plugin-source-path", default=None)
    p_run.add_argument("--plugin-source-mode", choices=["bundled", "installed"], default="bundled")
    p_run.add_argument("--installed-plugin-path", default=None)
    p_run.add_argument("--allow-generated-data-collection", action="store_true")
    p_run.set_defaults(func=cmd_run)

    p_pause = sub.add_parser("pause", help="request a cooperative pause at the next stage boundary")
    p_pause.add_argument("--workspace", required=True)
    p_pause.set_defaults(func=cmd_pause)

    p_cancel = sub.add_parser("cancel", help="cancel a running workspace immediately")
    p_cancel.add_argument("--workspace", required=True)
    p_cancel.set_defaults(func=cmd_cancel)

    p_status = sub.add_parser("status", help="print durable workspace status as JSON")
    p_status.add_argument("--workspace", required=True)
    p_status.set_defaults(func=cmd_status)

    p_queue = sub.add_parser("queue-input", help="queue user steering text and attachments")
    p_queue.add_argument("--workspace", required=True)
    p_queue.add_argument("--message", default="")
    p_queue.add_argument("--attachment", action="append", default=[])
    p_queue.set_defaults(func=cmd_queue_input)

    p_cost = sub.add_parser("cost-estimates", help="print static budget cost estimates")
    p_cost.add_argument("--mode", choices=[*sorted(BUDGETS), "all"], required=True)
    p_cost.add_argument("--research-track", choices=["empirical", "theoretical"], default="empirical")
    p_cost.add_argument("--format", choices=["json", "text"], default="json")
    p_cost.set_defaults(func=cmd_cost_estimates)

    p_providers = sub.add_parser("providers", help="print provider availability")
    p_providers.add_argument("--format", choices=["json", "text"], default="json")
    p_providers.add_argument("--claude-bin", default="claude")
    p_providers.add_argument("--codex-bin", default="codex")
    p_providers.add_argument("--codex-plugin-source-path", default=None)
    p_providers.add_argument("--plugin-source-mode", choices=["bundled", "installed"], default="bundled")
    p_providers.add_argument("--installed-plugin-path", default=None)
    p_providers.set_defaults(func=cmd_providers)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
