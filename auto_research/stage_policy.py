"""Stage policy helpers for timeouts and output budgets."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class OutputBudget:
    max_words: int | None = None
    max_findings: int | None = None
    max_candidate_datasets: int | None = None
    unlimited_papers_and_claims: bool = False


@dataclass(frozen=True)
class StagePolicy:
    timeout_s: int | None = None
    no_wall_timeout: bool = False
    idle_timeout_s: float | None = None
    max_retries: int | None = None
    output: OutputBudget | None = None


CLAUDE_IDLE_TIMEOUT_S = 30 * 60
ANALYSIS_IDLE_TIMEOUT_S = 60 * 60
DEFAULT_CLAUDE_WALL_TIMEOUT_S = 2 * 60 * 60
STRUCTURED_CLAUDE_WALL_TIMEOUT_S = 30 * 60


_POLICIES: dict[str, StagePolicy] = {
    "lit_review": StagePolicy(no_wall_timeout=True, idle_timeout_s=CLAUDE_IDLE_TIMEOUT_S, max_retries=0, output=OutputBudget(max_words=5000, unlimited_papers_and_claims=True)),
    "data_finder": StagePolicy(no_wall_timeout=True, idle_timeout_s=CLAUDE_IDLE_TIMEOUT_S, max_retries=0, output=OutputBudget(max_words=5000, max_candidate_datasets=10)),
    "data_finder_backtrack": StagePolicy(timeout_s=DEFAULT_CLAUDE_WALL_TIMEOUT_S, idle_timeout_s=CLAUDE_IDLE_TIMEOUT_S, max_retries=1, output=OutputBudget(max_words=5000, max_candidate_datasets=10)),
    "provider_docs": StagePolicy(timeout_s=STRUCTURED_CLAUDE_WALL_TIMEOUT_S, idle_timeout_s=CLAUDE_IDLE_TIMEOUT_S, max_retries=0, output=OutputBudget(max_words=1000)),
    "analysis_loop": StagePolicy(timeout_s=DEFAULT_CLAUDE_WALL_TIMEOUT_S, idle_timeout_s=ANALYSIS_IDLE_TIMEOUT_S),
    "analysis_backtrack": StagePolicy(timeout_s=DEFAULT_CLAUDE_WALL_TIMEOUT_S, idle_timeout_s=ANALYSIS_IDLE_TIMEOUT_S, max_retries=1),
    "draft": StagePolicy(timeout_s=DEFAULT_CLAUDE_WALL_TIMEOUT_S, idle_timeout_s=CLAUDE_IDLE_TIMEOUT_S),
    "review_r": StagePolicy(timeout_s=STRUCTURED_CLAUDE_WALL_TIMEOUT_S * 2, idle_timeout_s=CLAUDE_IDLE_TIMEOUT_S, output=OutputBudget(max_words=2500, max_findings=30)),
    "review_py": StagePolicy(timeout_s=STRUCTURED_CLAUDE_WALL_TIMEOUT_S * 2, idle_timeout_s=CLAUDE_IDLE_TIMEOUT_S, output=OutputBudget(max_words=2500, max_findings=30)),
    "analysis_review_summary": StagePolicy(timeout_s=STRUCTURED_CLAUDE_WALL_TIMEOUT_S * 2, idle_timeout_s=CLAUDE_IDLE_TIMEOUT_S, output=OutputBudget(max_words=1000)),
    "quality_gate": StagePolicy(timeout_s=STRUCTURED_CLAUDE_WALL_TIMEOUT_S * 2, idle_timeout_s=CLAUDE_IDLE_TIMEOUT_S, output=OutputBudget(max_words=1200)),
    "review_paper": StagePolicy(timeout_s=DEFAULT_CLAUDE_WALL_TIMEOUT_S, idle_timeout_s=CLAUDE_IDLE_TIMEOUT_S, output=OutputBudget(max_words=5000, max_findings=20)),
    "revise_paper": StagePolicy(timeout_s=DEFAULT_CLAUDE_WALL_TIMEOUT_S, idle_timeout_s=CLAUDE_IDLE_TIMEOUT_S, output=OutputBudget(max_words=1000)),
    "proofread": StagePolicy(timeout_s=STRUCTURED_CLAUDE_WALL_TIMEOUT_S * 2, idle_timeout_s=CLAUDE_IDLE_TIMEOUT_S, output=OutputBudget(max_words=1000)),
    "validate_bib": StagePolicy(timeout_s=STRUCTURED_CLAUDE_WALL_TIMEOUT_S * 2, idle_timeout_s=CLAUDE_IDLE_TIMEOUT_S),
}


def canonical_stage(stage: str | None) -> str:
    raw = (stage or "").strip()
    if raw.startswith("data_finder_backtrack"):
        return "data_finder_backtrack"
    if raw.startswith("provider_docs"):
        return "provider_docs"
    if raw.startswith("analysis_backtrack"):
        return "analysis_backtrack"
    if raw == "analysis_review_summary":
        return "analysis_review_summary"
    if raw.startswith("analysis_r") or raw.startswith("analysis_py"):
        return "analysis_loop"
    if raw == "draft":
        return "draft"
    if raw.startswith("review_r_"):
        return "review_r"
    if raw.startswith("review_py_"):
        return "review_py"
    if raw.startswith("quality_gate"):
        return "quality_gate"
    if raw.startswith("review_paper"):
        return "review_paper"
    if raw.startswith("revise_paper") or raw == "revise_proofread":
        return "revise_paper"
    if raw.startswith("proofread"):
        return "proofread"
    if raw == "validate_bib":
        return "validate_bib"
    return raw


def policy_for_stage(stage: str | None) -> StagePolicy:
    return _POLICIES.get(canonical_stage(stage), StagePolicy())


def runner_kwargs(stage: str | None) -> dict:
    canonical = canonical_stage(stage)
    policy = policy_for_stage(canonical)
    kwargs: dict[str, int | float | None] = {}
    if policy.no_wall_timeout:
        kwargs["timeout_s"] = None
    elif policy.timeout_s is not None:
        kwargs["timeout_s"] = policy.timeout_s
    if canonical in {"analysis_loop", "analysis_backtrack"}:
        kwargs["idle_timeout_s"] = _analysis_idle_timeout_s()
    elif policy.idle_timeout_s is not None:
        kwargs["idle_timeout_s"] = policy.idle_timeout_s
    if policy.max_retries is not None:
        kwargs["max_retries"] = policy.max_retries
    return kwargs


def _analysis_idle_timeout_s() -> int:
    raw = os.environ.get("AUTO_RESEARCH_ANALYSIS_IDLE_TIMEOUT_S", str(ANALYSIS_IDLE_TIMEOUT_S))
    try:
        value = int(raw)
    except ValueError:
        value = ANALYSIS_IDLE_TIMEOUT_S
    return max(1, value)


def output_budget_for_stage(stage: str | None) -> OutputBudget | None:
    return policy_for_stage(stage).output


def report_word_limit(stage: str | None) -> int | None:
    budget = output_budget_for_stage(stage)
    return budget.max_words if budget else None


def output_budget_text(stage: str | None) -> str:
    budget = output_budget_for_stage(stage)
    if budget is None:
        return ""
    lines = ["Output budget contract:"]
    if budget.max_words is not None:
        if canonical_stage(stage) == "revise_paper":
            lines.append(f"- Revision summary maximum: {budget.max_words} words.")
        else:
            lines.append(f"- Markdown report maximum: {budget.max_words} words.")
    if budget.max_candidate_datasets is not None:
        lines.append(f"- Candidate datasets maximum: {budget.max_candidate_datasets}.")
    if budget.max_findings is not None:
        lines.append(f"- Findings maximum: {budget.max_findings}; prioritize highest-severity findings.")
    if budget.unlimited_papers_and_claims:
        lines.append("- Do not discard relevant papers found within the bounded search merely to hit a count; synthesize them concisely.")
    lines.append("- Keep chat output to status and paths; put substantive content in artifacts.")
    lines.append("- Put compact machine-readable facts in the requested JSON sidecar when one is requested.")
    return "\n".join(lines)
