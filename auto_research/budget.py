"""Budget mode configurations."""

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
    ingest_model: str
    reasoning_model: str
    plugin_model: str
    librarian_model: str
    rigor_hint: str
    description: str


SONNET_46 = "claude-sonnet-4-6"
OPUS_47 = "claude-opus-4-7"
COMMON_ANALYSIS_REPAIR_ATTEMPTS = 1
COMMON_DATA_BACKTRACKS = 1


# Display names ("Low" / "Medium" / "High") must stay in sync with Swift BudgetMode.displayName.
BUDGETS: dict[str, BudgetConfig] = {
    "fast-and-dirty": BudgetConfig(
        key="fast-and-dirty",
        name="Low",
        lit_review_fanout=2,
        qa_rounds=2,
        analysis_rounds=COMMON_ANALYSIS_REPAIR_ATTEMPTS,
        data_backtracks=COMMON_DATA_BACKTRACKS,
        ingest_model=SONNET_46,
        reasoning_model=SONNET_46,
        plugin_model=SONNET_46,
        librarian_model=SONNET_46,
        rigor_hint="finish the full manuscript workflow automatically; follow citation chains; preserve honest caveats instead of stopping on fixable issues",
        description="Low — 2 librarians plus citation chains, 2 review-revise loops, Sonnet 4.6 for every Claude call.",
    ),
    "caffeinated-post-doc": BudgetConfig(
        key="caffeinated-post-doc",
        name="Medium",
        lit_review_fanout=4,
        qa_rounds=3,
        analysis_rounds=COMMON_ANALYSIS_REPAIR_ATTEMPTS,
        data_backtracks=COMMON_DATA_BACKTRACKS,
        ingest_model=SONNET_46,
        reasoning_model=OPUS_47,
        plugin_model=OPUS_47,
        librarian_model=SONNET_46,
        rigor_hint="finish the full manuscript workflow automatically; follow citation chains; preserve honest caveats instead of stopping on fixable issues",
        description="Medium — 4 librarians plus citation chains, 3 review-revise loops, Sonnet 4.6 for PDF ingest and librarians, Opus 4.7 elsewhere.",
    ),
    "tenure-track-professor": BudgetConfig(
        key="tenure-track-professor",
        name="High",
        lit_review_fanout=5,
        qa_rounds=4,
        analysis_rounds=COMMON_ANALYSIS_REPAIR_ATTEMPTS,
        data_backtracks=COMMON_DATA_BACKTRACKS,
        ingest_model=OPUS_47,
        reasoning_model=OPUS_47,
        plugin_model=OPUS_47,
        librarian_model=OPUS_47,
        rigor_hint="finish the full manuscript workflow automatically; follow citation chains; preserve honest caveats instead of stopping on fixable issues",
        description="High — 5 librarians plus citation chains, 4 review-revise loops, Opus 4.7 for every Claude call.",
    ),
}


def get(mode: str) -> BudgetConfig:
    if mode not in BUDGETS:
        raise ValueError(f"Unknown budget mode: {mode!r}. Valid: {sorted(BUDGETS)}")
    return BUDGETS[mode]
