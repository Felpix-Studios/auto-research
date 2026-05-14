"""Prompt helpers for user steering notes and uploaded attachment summaries."""

from __future__ import annotations

from pathlib import Path

CONTEXT_PATH = Path("quality_reports/user_context.md")


def context_text(workspace: Path) -> str:
    path = Path(workspace) / CONTEXT_PATH
    if not path.exists():
        return ""
    return path.read_text().strip()


def context_suffix(workspace: Path) -> str:
    text = context_text(workspace)
    if not text:
        return ""
    return (
        "\n\nUSER STEERING CONTEXT BEGIN\n"
        "The following notes, initial ideas, and attachment summaries were supplied by the user "
        "during or after project creation. Treat them as project-specific guidance and cite uploaded "
        "attachments only when substantively relevant.\n\n"
        f"{text}\n"
        "USER STEERING CONTEXT END\n"
    )


def append_context_to_prompt(prompt: str, workspace: Path) -> str:
    suffix = context_suffix(workspace)
    if not suffix:
        return prompt
    return prompt.rstrip() + suffix
