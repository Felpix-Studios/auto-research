#!/usr/bin/env python3
"""Fake `claude` binary for integration tests.

Reads its own arguments (in particular --add-dir and the trailing prompt), emits a
plausible stream-json sequence, possibly writes some fake output files into the
workspace based on whether the prompt is a slash command, and exits 0.

The shape of the emitted stream-json mirrors what the real `claude --print --output-format
stream-json --verbose` produces:

  {"type": "system", "subtype": "init", ...}
  {"type": "assistant", "message": {"content": [{"type": "text", "text": "..."}], ...}}
  {"type": "result", "subtype": "success", "result": "<final text>", "total_cost_usd": 0.001,
   "usage": {"input_tokens": 100, "output_tokens": 200}}

The exact response text is controlled by env var `FAKE_CLAUDE_RESPONSE` if set,
otherwise a sensible default based on the prompt is produced.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path


def parse_args(argv: list[str]) -> tuple[Path | None, str]:
    """Return (add_dir, prompt). Very minimal parser."""
    add_dir: Path | None = None
    prompt = ""
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--add-dir":
            add_dir = Path(argv[i + 1])
            i += 2
        elif a in ("--print", "--verbose"):
            i += 1
        elif a in ("--output-format", "--permission-mode", "--model"):
            i += 2
        elif a.startswith("--"):
            # generic flag with value
            if i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                i += 2
            else:
                i += 1
        else:
            prompt = a
            i += 1
    return add_dir, prompt


def write_file(workspace: Path, rel: str, content: str) -> None:
    p = workspace / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)


def emit(ev: dict) -> None:
    print(json.dumps(ev), flush=True)


def main() -> int:
    add_dir, prompt = parse_args(sys.argv[1:])
    if not prompt:
        prompt = sys.stdin.read()
    response = os.environ.get("FAKE_CLAUDE_RESPONSE")
    structured = os.environ.get("FAKE_CLAUDE_STRUCTURED_OUTPUT")
    if os.environ.get("FAKE_CLAUDE_ECHO_PROMPT"):
        response = prompt
    workspace = add_dir or Path.cwd()

    # Synthesize files based on the slash command
    if response is None:
        response = _synth_response(workspace, prompt)

    emit({
        "type": "system",
        "subtype": "init",
        "session_id": "fake",
        "claude_code_version": "fake",
        "slash_commands": [
            "social-science-research:lit-review",
            "social-science-research:write-paper",
            "social-science-research:quality-gate",
            "social-science-research:review-paper",
            "social-science-research:revise-paper",
            "social-science-research:proofread",
            "social-science-research:validate-bib",
        ],
        "plugins": [{"name": "social-science-research", "source": "fake"}],
    })
    emit({
        "type": "assistant",
        "message": {
            "content": [{"type": "text", "text": response}],
        },
    })
    result_event = {
        "type": "result",
        "subtype": "success",
        "result": response,
        "total_cost_usd": 0.001,
        "usage": {"input_tokens": 100, "output_tokens": 200},
    }
    if structured:
        result_event["structured_output"] = json.loads(structured)
    emit(result_event)
    return 0


def _synth_response(workspace: Path, prompt: str) -> str:
    p = prompt.strip()
    lower = p.lower()

    # Batched paper summary prompt — return JSON object with papers array
    if "papers json begins" in lower and '"filename"' in lower:
        filenames = re.findall(r'"filename":\s*"([^"]+)"', p)
        data = {
            "papers": [
                {
                    "filename": filename,
                    "title": f"Fake Title {idx}",
                    "authors": ["Doe, J.", "Smith, A."],
                    "year": "2024",
                    "abstract": "A fake abstract for testing.",
                    "methods": "Fake methods.",
                    "key_findings": "Fake findings.",
                    "identified_gaps": "Fake gap.",
                }
                for idx, filename in enumerate(filenames, start=1)
            ],
        }
        return json.dumps(data)

    # Paper summary prompt — return JSON
    if "json object with these keys" in lower and "title" in lower:
        data = {
            "title": "Fake Title",
            "authors": ["Doe, J.", "Smith, A."],
            "year": "2024",
            "abstract": "A fake abstract for testing.",
            "methods": "Fake methods.",
            "key_findings": "Fake findings.",
            "identified_gaps": "Fake gap.",
        }
        return json.dumps(data)

    # gap_finder prompt
    if "unaddressed" in lower and "gaps" in lower:
        return json.dumps({
            "gaps": [
                {
                    "gap_description": "Test gap one.",
                    "why_unaddressed": "Because.",
                    "why_important": "Important.",
                    "suggested_method": "Theoretical synthesis.",
                },
                {
                    "gap_description": "Test gap two.",
                    "why_unaddressed": "Because.",
                    "why_important": "Important.",
                    "suggested_method": "Empirical.",
                },
            ],
            "chosen_index": 0,
        })

    # data_acquirer prompt
    if "deciding how to address this research gap" in lower:
        return json.dumps({
            "decision": "theoretical_fallback",
            "reasoning": "Test reasoning.",
            "dataset_candidates": [],
            "fetch_plan": "Synthesis.",
        })

    # Slash commands — write expected outputs into workspace
    if p.startswith("/lit-review"):
        write_file(
            workspace,
            "quality_reports/lit_review_test.md",
            "# Lit Review (fake)\n\nFake report.",
        )
        return "Lit review written."

    if p.startswith("/write-paper"):
        write_file(
            workspace,
            "manuscripts/test-draft.tex",
            "\\documentclass{article}\n\\begin{document}\nFake paper.\n\\end{document}\n",
        )
        return "Draft written."

    if p.startswith("/quality-gate"):
        write_file(
            workspace,
            "quality_reports/quality_gate_2026-05-12_test.md",
            "# Quality Gate\n\n**Score: 95/100**\n\nVerdict: PASS\n",
        )
        return "Quality gate report written."

    if p.startswith("/review-paper"):
        write_file(
            workspace,
            "quality_reports/paper_review_test.md",
            "# Paper Review\n\n## Fatal Flaws\n\nNone identified.\n\n## Over-Claims\n\nN/A\n",
        )
        return "Review written."

    if p.startswith("/revise-paper"):
        write_file(
            workspace,
            "quality_reports/revision_summary_test.md",
            "# Revision Summary\n\nNo changes.",
        )
        return "Revision applied."

    if p.startswith("/proofread"):
        write_file(
            workspace,
            "quality_reports/test-draft_proofread.md",
            "# Proofread\n\nNo issues.",
        )
        return "Proofread done."

    if p.startswith("/validate-bib"):
        return "Bibliography OK."

    return "OK."


if __name__ == "__main__":
    sys.exit(main())
