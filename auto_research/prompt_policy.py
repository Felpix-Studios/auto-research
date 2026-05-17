"""Shared prompt suffixes for cost-conscious agent behavior."""

from auto_research.stage_policy import output_budget_text

ARTIFACT_FIRST_SUFFIX = (
    "Keep chat output concise. Do not paste full scripts, tables, long reports, "
    "or manuscript sections into the chat response. Write substantive content to "
    "the requested files and return only a short completion summary with paths."
)


def stage_output_contract(stage: str) -> str:
    text = output_budget_text(stage)
    return f"\n\n{text}" if text else ""
