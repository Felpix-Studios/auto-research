"""Budget mode configurations. Prompt-content only — no CLI flag effects."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BudgetConfig:
    key: str
    name: str
    lit_review_fanout: int
    qa_rounds: int
    rigor_hint: str
    description: str


BUDGETS: dict[str, BudgetConfig] = {
    "fast-and-dirty": BudgetConfig(
        key="fast-and-dirty",
        name="Fast and Dirty",
        lit_review_fanout=2,
        qa_rounds=1,
        rigor_hint="be quick; prefer breadth over depth; skip optional fan-outs",
        description="Cheapest, fastest pass. One QA round, two librarians.",
    ),
    "caffeinated-post-doc": BudgetConfig(
        key="caffeinated-post-doc",
        name="Caffeinated Post-Doc",
        lit_review_fanout=3,
        qa_rounds=2,
        rigor_hint="be thorough but practical; pursue the obvious threads",
        description="Standard run. Three librarians, two review-revise rounds.",
    ),
    "tenure-track-professor": BudgetConfig(
        key="tenure-track-professor",
        name="Tenure-Track Professor",
        lit_review_fanout=5,
        qa_rounds=3,
        rigor_hint="be exhaustive; pursue every citation chain and adversarial angle; leave no stone unturned",
        description="Maximum effort. Five librarians including citation chains, three review-revise rounds.",
    ),
}


def get(mode: str) -> BudgetConfig:
    if mode not in BUDGETS:
        raise ValueError(f"Unknown budget mode: {mode!r}. Valid: {sorted(BUDGETS)}")
    return BUDGETS[mode]
