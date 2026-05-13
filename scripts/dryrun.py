#!/usr/bin/env python3
"""Phase 0 dry-run: validate plugin behavior by hand.

Given a directory of PDFs and a topic string, walks through each social-science-research
plugin skill via `claude -p`, logging every invocation, exit code, files produced, and
cost (read from claude's own stream-json output) to a `runbook-log.md`.

This is the throw-away prototype that informs the real engine. It uses the same subprocess
machinery the engine will use, but linearly and with verbose logging.

Usage:
  python scripts/dryrun.py \
    --pdfs /path/to/papers/ \
    --workspace /tmp/auto-research-dryrun-1 \
    --topic "deep work and remote productivity" \
    --field econ \
    --author "Kevin Li"

Outputs everything under <workspace>/. Read <workspace>/runbook-log.md when done.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = REPO_ROOT / "templates"


@dataclass
class StageReport:
    name: str
    cmd: list[str]
    duration_s: float
    exit_code: int
    cost_usd: float
    tokens_in: int
    tokens_out: int
    files_produced: list[str]
    notes: str = ""


def utcnow_iso() -> str:
    return datetime.now(UTC).isoformat()


def snapshot_workspace_files(workspace: Path) -> set[Path]:
    return {p.relative_to(workspace) for p in workspace.rglob("*") if p.is_file()}


def run_claude(prompt: str, workspace: Path, timeout_s: int = 1800) -> tuple[int, float, float, int, int, list[dict], str]:
    """Run `claude -p` and parse stream-json. Return (exit_code, duration_s, cost_usd, tokens_in, tokens_out, all_events, stderr)."""
    cmd = [
        "claude",
        "--print",
        "--output-format", "stream-json",
        "--verbose",
        "--permission-mode", "acceptEdits",
        "--add-dir", str(workspace),
        prompt,
    ]
    t0 = time.time()
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=str(workspace)
    )
    all_events: list[dict] = []
    cost_usd = 0.0
    tokens_in = tokens_out = 0
    try:
        for line in proc.stdout:  # type: ignore[union-attr]
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            all_events.append(ev)
            if ev.get("type") == "result":
                cost_usd = float(ev.get("total_cost_usd", 0.0) or 0.0)
                usage = ev.get("usage", {}) or {}
                tokens_in = int(usage.get("input_tokens", 0) or 0)
                tokens_out = int(usage.get("output_tokens", 0) or 0)
        proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        proc.kill()
    duration = time.time() - t0
    stderr = proc.stderr.read() if proc.stderr else ""  # type: ignore[union-attr]
    return proc.returncode, duration, cost_usd, tokens_in, tokens_out, all_events, stderr


def setup_workspace(workspace: Path, pdfs_src: Path, field: str, author: str, project_name: str) -> None:
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "references" / "papers").mkdir(parents=True, exist_ok=True)
    (workspace / "quality_reports").mkdir(parents=True, exist_ok=True)
    (workspace / "manuscripts").mkdir(parents=True, exist_ok=True)
    (workspace / "scripts").mkdir(parents=True, exist_ok=True)
    (workspace / "output" / "tables").mkdir(parents=True, exist_ok=True)
    (workspace / "output" / "figures").mkdir(parents=True, exist_ok=True)
    (workspace / "output" / "analysis").mkdir(parents=True, exist_ok=True)
    (workspace / "output" / "diagnostics").mkdir(parents=True, exist_ok=True)
    (workspace / ".claude").mkdir(exist_ok=True)

    # Copy PDFs
    pdf_paths = sorted(p for p in pdfs_src.glob("*.pdf"))
    if not pdf_paths:
        raise FileNotFoundError(f"No PDFs found in {pdfs_src}")
    for p in pdf_paths:
        shutil.copy2(p, workspace / "references" / "papers" / p.name)

    # Seed domain-profile.md from template
    template_path = TEMPLATES_DIR / f"domain-profile-{field}.md"
    if template_path.exists():
        shutil.copy2(template_path, workspace / "references" / "domain-profile.md")
    else:
        (workspace / "references" / "domain-profile.md").write_text(
            f"# Domain Profile\n\n## Field\n{field}\n\n## Top 5 Journals\n- TBD\n",
        )

    # Seed CLAUDE.md
    project_claude_template = TEMPLATES_DIR / "project-claude-md.md"
    if project_claude_template.exists():
        body = project_claude_template.read_text().format(
            project_name=project_name, author=author, institution=""
        )
    else:
        body = f"# {project_name}\n\n**Author:** {author}\n**Institution:** \n"
    (workspace / "CLAUDE.md").write_text(body)

    # Empty bib
    (workspace / "Bibliography_base.bib").touch()

    # Plugin enable
    (workspace / ".claude" / "settings.json").write_text(
        json.dumps({"enabledPlugins": {"social-science-research@kevinli": True}}, indent=2)
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Phase 0 manual dry-run.")
    parser.add_argument("--pdfs", required=True, type=Path)
    parser.add_argument("--workspace", required=True, type=Path)
    parser.add_argument("--topic", required=True)
    parser.add_argument("--field", choices=["econ", "polisci"], default="econ")
    parser.add_argument("--author", default="Kevin Li")
    parser.add_argument("--project-name", default="dryrun-1")
    parser.add_argument("--skip-setup", action="store_true", help="Reuse existing workspace")
    args = parser.parse_args()

    workspace: Path = args.workspace.resolve()
    if not args.skip_setup:
        if workspace.exists():
            print(f"workspace {workspace} already exists; use --skip-setup or delete it")
            return 1
        setup_workspace(workspace, args.pdfs.resolve(), args.field, args.author, args.project_name)

    log: list[StageReport] = []

    rigor = "be thorough but practical"
    fanout = 3
    bypass_suffix = (
        "Do not propose an outline first; draft directly from the spec. "
        "Apply all editorial choices without asking. Produce the .tex file in one pass."
    )

    stages: list[tuple[str, str]] = [
        ("lit_review", f"/lit-review {args.topic} (dispatch {fanout} librarians; {rigor})"),
        ("data_finder", f"/data-finder {args.topic}"),
        ("write_paper", f"/write-paper from spec. {bypass_suffix}"),
        ("quality_gate", "/quality-gate"),
        ("review_paper", "/review-paper"),
        ("revise_paper", "/revise-paper. Apply all proposed revisions without asking."),
        ("proofread", "/proofread all"),
        ("validate_bib", "/validate-bib"),
    ]

    note = (
        "NOTE: gap_finder + spec_writer must be hand-written before lit_review for the plugin to "
        "have a project spec. The script writes a placeholder spec automatically below."
    )

    # Hand-write a placeholder project spec so plugin skills have context
    topic_slug = args.topic.lower().replace(" ", "-")[:40]
    spec_path = workspace / "quality_reports" / f"project_spec_{topic_slug}.md"
    spec_path.write_text(
        f"# Research Project: {args.topic}\n\n"
        f"**Date:** {datetime.now(UTC).date().isoformat()}\n"
        f"**Researcher:** {args.author}\n\n"
        f"## Research Question\n\n[Placeholder — refine after gap_finder.]\n\n"
        f"## Motivation\n\n{args.topic}\n\n"
        f"## Research Questions\n\n### RQ1: [TBD] — Priority: ★★★\n\n"
        f"**Type:** Theoretical / Synthesis\n\n"
        f"**Identification Strategy:** Theoretical fallback (data acquisition deferred)\n\n"
        f"## Priority Empirical Strategy\n\nTheoretical synthesis paper. No empirical work.\n"
    )

    for name, prompt in stages:
        print(f"\n==== {name} ====", flush=True)
        before = snapshot_workspace_files(workspace)
        ec, dur, cost, ti, to_, _events, _err = run_claude(prompt, workspace, timeout_s=1800)
        after = snapshot_workspace_files(workspace)
        produced = sorted(str(p) for p in (after - before))
        report = StageReport(
            name=name,
            cmd=["claude", "--print", "...", prompt[:80] + ("…" if len(prompt) > 80 else "")],
            duration_s=dur,
            exit_code=ec,
            cost_usd=cost,
            tokens_in=ti,
            tokens_out=to_,
            files_produced=produced,
        )
        log.append(report)
        print(
            f"  exit={ec}  duration={dur:.1f}s  cost=${cost:.4f}  files_produced={len(produced)}",
            flush=True,
        )
        if ec != 0:
            report.notes = "non-zero exit — abandoning subsequent stages may be wise"

    # Write runbook log
    runbook = workspace / "runbook-log.md"
    lines = [
        "# Dry-run runbook log",
        f"**Started:** {utcnow_iso()}",
        f"**Workspace:** `{workspace}`",
        f"**Topic:** {args.topic}",
        f"**Field:** {args.field}",
        "",
        note,
        "",
        "## Stages",
        "",
    ]
    total_cost = 0.0
    total_dur = 0.0
    for r in log:
        total_cost += r.cost_usd
        total_dur += r.duration_s
        lines += [
            f"### {r.name}",
            f"- exit_code: `{r.exit_code}`",
            f"- duration: {r.duration_s:.1f}s",
            f"- cost: ${r.cost_usd:.4f}",
            f"- tokens_in/out: {r.tokens_in}/{r.tokens_out}",
            f"- files produced ({len(r.files_produced)}):",
            *[f"  - `{p}`" for p in r.files_produced[:30]],
            *([f"  - … and {len(r.files_produced)-30} more"] if len(r.files_produced) > 30 else []),
            *([f"- notes: {r.notes}"] if r.notes else []),
            "",
        ]
    lines += [
        "## Totals",
        f"- total_duration_s: {total_dur:.1f}",
        f"- total_cost_usd: ${total_cost:.4f}",
        "",
        "## Open questions to fold into the engine",
        "- Does the prose-track bypass suffix actually skip outline approval in /write-paper?",
        "- Does /revise-paper apply all changes without asking when prompted to?",
        "- Are file output names as plugin-contract.md predicts?",
        "- What does adversarial-reviewer's fatal_flaws output look like? Parseable?",
        "- What's the claude `result` event schema across CLI versions?",
    ]
    runbook.write_text("\n".join(lines))
    print(f"\nWrote {runbook}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
