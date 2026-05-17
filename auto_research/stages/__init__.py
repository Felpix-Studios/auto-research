"""Stages: one module per workflow step.

Each module exposes ``run(state, runner, budget, emit) -> RunState``. The orchestrator
handles error catching, persistence, and event emission boilerplate.
"""

from auto_research.stages import (  # noqa: F401
    analysis,
    data_acquirer,
    data_resolver,
    draft,
    gap_finder,
    ingest,
    lit_review,
    polish,
    qa_loop,
    research_design,
    spec_writer,
)
