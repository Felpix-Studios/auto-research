"""Engine CLI entry point. Invoked by the SwiftUI app via `python -m auto_research.engine ...`.

Two subcommands:
  init   — set up a workspace folder from templates
  run    — drive the orchestrator over an existing workspace
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from auto_research import __version__
from auto_research.budget import BUDGETS
from auto_research.orchestrator import run as orchestrator_run
from auto_research.workspace import create_workspace, write_state_initial


def cmd_init(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).resolve()
    create_workspace(
        workspace,
        field=args.field,
        author=args.author,
        project_name=args.project_name,
        institution=args.institution,
    )
    write_state_initial(workspace, args.mode)
    print(f"initialized workspace at {workspace}", file=sys.stderr)
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    return orchestrator_run(
        Path(args.workspace).resolve(),
        args.mode,
        claude_bin=args.claude_bin,
        restart=args.restart,
        resume=args.resume,
        ingest_model=args.ingest_model,
        reasoning_model=args.reasoning_model,
        plugin_model=args.plugin_model,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="auto-research-engine")
    parser.add_argument("--version", action="version", version=f"auto-research {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="set up a workspace folder")
    p_init.add_argument("--workspace", required=True)
    p_init.add_argument("--field", choices=["econ", "polisci"], required=True)
    p_init.add_argument("--author", required=True)
    p_init.add_argument("--project-name", required=True)
    p_init.add_argument("--institution", default="")
    p_init.add_argument("--mode", choices=sorted(BUDGETS), default="caffeinated-post-doc")
    p_init.set_defaults(func=cmd_init)

    p_run = sub.add_parser("run", help="drive a configured workspace")
    p_run.add_argument("--workspace", required=True)
    p_run.add_argument("--mode", choices=sorted(BUDGETS), required=True)
    p_run.add_argument("--claude-bin", default="claude")
    p_run.add_argument("--restart", action="store_true")
    p_run.add_argument("--resume", action="store_true")
    p_run.add_argument("--ingest-model", default=None)
    p_run.add_argument("--reasoning-model", default=None)
    p_run.add_argument("--plugin-model", default=None)
    p_run.set_defaults(func=cmd_run)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
