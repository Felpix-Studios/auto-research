"""Budget mode configurations."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class LitReviewPlan:
    total_librarian_agents: int
    anchor_papers: int
    discovery_summary: str
    prompt_instruction: str


@dataclass(frozen=True)
class BudgetConfig:
    key: str
    name: str
    lit_review_fanout: int
    lit_review_plan: LitReviewPlan
    qa_max_attempts: int
    qa_score_threshold: int
    analysis_rounds: int
    data_backtracks: int
    data_search_redos: int
    ingest_model: str
    reasoning_model: str
    plugin_model: str
    librarian_model: str
    analysis_model: str
    writing_model: str
    rigor_hint: str
    description: str

    @property
    def qa_rounds(self) -> int:
        """Back-compat alias: number of allowed manuscript-review revision attempts."""
        return self.qa_max_attempts


SONNET_46 = "claude-sonnet-4-6"
OPUS_48 = "claude-opus-4-8"
LOW_ANALYSIS_REPAIR_ATTEMPTS = 1
MEDIUM_ANALYSIS_REPAIR_ATTEMPTS = 2
HIGH_ANALYSIS_REPAIR_ATTEMPTS = 3
COMMON_DATA_BACKTRACKS = 1
COMMON_DATA_SEARCH_REDOS = 1
QA_SCORE_THRESHOLD_DEFAULT = 90


# Display names ("Low" / "Medium" / "High") must stay in sync with Swift BudgetMode.displayName.
BUDGETS: dict[str, BudgetConfig] = {
    "fast-and-dirty": BudgetConfig(
        key="fast-and-dirty",
        name="Low",
        lit_review_fanout=3,
        lit_review_plan=LitReviewPlan(
            total_librarian_agents=3,
            anchor_papers=3,
            discovery_summary="Top journals, then backward and forward citation chains",
            prompt_instruction=(
                "Use 1 librarian agent to browse the angle of top journals. "
                "Identify roughly the top 3 most relevant papers. "
                "Run 1 librarian agent on backwards citation chains for these papers and "
                "1 librarian agent on forwards citation chains for these papers. "
                "In total, you should deploy 3 librarian agents."
            ),
        ),
        qa_max_attempts=3,
        qa_score_threshold=QA_SCORE_THRESHOLD_DEFAULT,
        analysis_rounds=LOW_ANALYSIS_REPAIR_ATTEMPTS,
        data_backtracks=COMMON_DATA_BACKTRACKS,
        data_search_redos=COMMON_DATA_SEARCH_REDOS,
        ingest_model=SONNET_46,
        reasoning_model=SONNET_46,
        plugin_model=SONNET_46,
        librarian_model=SONNET_46,
        analysis_model=SONNET_46,
        writing_model=SONNET_46,
        rigor_hint="finish the full manuscript workflow automatically; preserve honest caveats instead of stopping on fixable issues",
        description="Low - 3 lit-review librarian agents, up to 3 review-revise attempts, lean reasoning profile for all workflow calls.",
    ),
    "caffeinated-post-doc": BudgetConfig(
        key="caffeinated-post-doc",
        name="Medium",
        lit_review_fanout=4,
        lit_review_plan=LitReviewPlan(
            total_librarian_agents=4,
            anchor_papers=5,
            discovery_summary="Top journals plus NBER/SSRN/IZA-type sources, then citation chains",
            prompt_instruction=(
                "Use 1 librarian agent to browse the angle of top journals and "
                "1 librarian agent to browse NBER + SSRN + IZA type sources. "
                "From these 2 agents, identify roughly the top 5 most relevant papers. "
                "Run 1 librarian agent on backwards citation chains for these papers and "
                "1 librarian agent on forwards citation chains for these papers. "
                "In total, you should deploy 4 librarian agents."
            ),
        ),
        qa_max_attempts=5,
        qa_score_threshold=QA_SCORE_THRESHOLD_DEFAULT,
        analysis_rounds=MEDIUM_ANALYSIS_REPAIR_ATTEMPTS,
        data_backtracks=COMMON_DATA_BACKTRACKS,
        data_search_redos=COMMON_DATA_SEARCH_REDOS,
        ingest_model=SONNET_46,
        reasoning_model=SONNET_46,
        plugin_model=SONNET_46,
        librarian_model=SONNET_46,
        analysis_model=OPUS_48,
        writing_model=OPUS_48,
        rigor_hint="finish the full manuscript workflow automatically; preserve honest caveats instead of stopping on fixable issues",
        description="Medium - 4 lit-review librarian agents, up to 5 review-revise attempts, up to 2 analysis repairs, deeper reasoning for data analysis and drafting; standard profile elsewhere.",
    ),
    "tenure-track-professor": BudgetConfig(
        key="tenure-track-professor",
        name="High",
        lit_review_fanout=5,
        lit_review_plan=LitReviewPlan(
            total_librarian_agents=5,
            anchor_papers=7,
            discovery_summary="Top journals, NBER/SSRN/IZA-type sources, secondary/adjacent journals, then citation chains",
            prompt_instruction=(
                "Use default behavior with 1 agent browsing top journals, "
                "1 agent browsing NBER + SSRN + IZA type sources, and "
                "1 agent browsing secondary + adjacent journals. "
                "Identify roughly the top 7 most relevant papers and call "
                "1 agent doing backwards citation chain and "
                "1 agent doing forwards citation chain on them."
            ),
        ),
        qa_max_attempts=8,
        qa_score_threshold=QA_SCORE_THRESHOLD_DEFAULT,
        analysis_rounds=HIGH_ANALYSIS_REPAIR_ATTEMPTS,
        data_backtracks=COMMON_DATA_BACKTRACKS,
        data_search_redos=COMMON_DATA_SEARCH_REDOS,
        ingest_model=OPUS_48,
        reasoning_model=OPUS_48,
        plugin_model=OPUS_48,
        librarian_model=OPUS_48,
        analysis_model=OPUS_48,
        writing_model=OPUS_48,
        rigor_hint="finish the full manuscript workflow automatically; preserve honest caveats instead of stopping on fixable issues",
        description="High - 5 lit-review librarian agents, up to 8 review-revise attempts, up to 3 analysis repairs, deeper reasoning profile for all workflow calls.",
    ),
}


def get(mode: str) -> BudgetConfig:
    if mode not in BUDGETS:
        raise ValueError(f"Unknown budget mode: {mode!r}. Valid: {sorted(BUDGETS)}")
    return BUDGETS[mode]
