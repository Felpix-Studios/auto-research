"""Budget mode configurations. Prompt-content only — no CLI flag effects."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BudgetConfig:
    key: str
    name: str
    lit_review_fanout: int
    qa_rounds: int
    analysis_rounds: int
    data_backtracks: int
    rigor_hint: str
    description: str


# Display names ("Low" / "Medium" / "High") must stay in sync with Swift BudgetMode.displayName.
BUDGETS: dict[str, BudgetConfig] = {
    "fast-and-dirty": BudgetConfig(
        key="fast-and-dirty",
        name="Low",
        lit_review_fanout=2,
        qa_rounds=1,
        analysis_rounds=1,
        data_backtracks=0,
        rigor_hint="be quick; prefer breadth over depth; skip optional fan-outs",
        description="Quick exploratory pass — 2 librarians, 1 review-revise round, breadth over depth. ~5-10 min, $0.50-$2.",
    ),
    "caffeinated-post-doc": BudgetConfig(
        key="caffeinated-post-doc",
        name="Medium",
        lit_review_fanout=3,
        qa_rounds=2,
        analysis_rounds=2,
        data_backtracks=1,
        rigor_hint="be thorough but practical; pursue the obvious threads",
        description="Balanced rigor — 3 librarians, 2 review-revise rounds, pursue the obvious threads. ~15-30 min, $5-$15.",
    ),
    "tenure-track-professor": BudgetConfig(
        key="tenure-track-professor",
        name="High",
        lit_review_fanout=5,
        qa_rounds=3,
        analysis_rounds=3,
        data_backtracks=2,
        rigor_hint="be exhaustive; pursue every citation chain and adversarial angle; leave no stone unturned",
        description="Exhaustive, publication-grade — 5 librarians plus citation chains, 3 review-revise rounds, every adversarial angle. ~45-90 min, $30+.",
    ),
}


def get(mode: str) -> BudgetConfig:
    if mode not in BUDGETS:
        raise ValueError(f"Unknown budget mode: {mode!r}. Valid: {sorted(BUDGETS)}")
    return BUDGETS[mode]
