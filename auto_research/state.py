"""RunState dataclass — the engine's single mutable record, persisted to state.json."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from auto_research.analysis_language import normalize_analysis_language


class ThreadStatus(StrEnum):
    IDLE = "idle"
    STARTING = "starting"
    RUNNING = "running"
    PAUSING = "pausing"
    PAUSED = "paused"
    CANCELLING = "cancelling"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    DONE = "done"
    FAILED = "failed"


def utcnow_iso() -> str:
    return datetime.now(UTC).isoformat()


@dataclass
class RunState:
    workspace_path: str
    budget_mode: str
    provider_mode: str = "claude_code_cli"
    provider_model_overrides: dict[str, str] = field(default_factory=dict)
    plugin_source_mode: str = "bundled"
    plugin_source_path: str | None = None
    plugin_version: str | None = None
    plugin_tree_hash: str | None = None
    plugin_adapter_mode: str | None = None
    run_id: str | None = None
    status: str = ThreadStatus.IDLE.value
    current_stage: str | None = None
    stages_completed: list[str] = field(default_factory=list)
    cost_usd: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    reasoning_output_tokens: int = 0
    web_search_requests: int = 0
    cost_kind: str = "unavailable"
    billing_mode: str = "unknown"
    api_rate_estimate_usd: float = 0.0
    provider_reported_cost_usd: float = 0.0
    qa_rounds_run: int = 0
    quality_gate_score: int | None = None
    fatal_flaws_count: int | None = None
    started_at: str | None = None
    finished_at: str | None = None
    error: str | None = None
    pause_requested_at: str | None = None
    paused_at: str | None = None
    resume_markdown_path: str | None = None
    user_context_revision: int = 0
    manuscript_path: str | None = None
    manuscript_pdf_path: str | None = None
    gap_topic: str | None = None
    gap_topic_slug: str | None = None
    research_idea: str | None = None
    used_theoretical_fallback: bool = False
    paper_summaries_path: str | None = None
    project_spec_path: str | None = None
    research_track: str | None = None
    lit_review_report_path: str | None = None
    data_finder_report_path: str | None = None
    data_selection_path: str | None = None
    data_available: bool | None = None
    data_automatable: bool | None = None
    data_source: str | None = None
    analysis_language: str = "r"
    analysis_rounds_run: int = 0
    analysis_review_report_paths: list[str] = field(default_factory=list)
    analysis_review_critical_count: int | None = None
    analysis_review_high_count: int | None = None
    r_review_report_paths: list[str] = field(default_factory=list)
    r_review_critical_count: int | None = None
    r_review_high_count: int | None = None
    data_backtracks_run: int = 0
    data_search_redos_run: int = 0
    data_acquisition_attempts: int = 0
    data_urls_attempted: list[str] = field(default_factory=list)
    data_access_status: str | None = None
    data_access_manifest_path: str | None = None
    ipums_extract_id: str | None = None
    ipums_data_path: str | None = None
    real_data_verified: bool = False
    sidecar_paths: dict[str, str] = field(default_factory=dict)
    validation_status: str | None = None
    allow_generated_data_collection: bool = False

    def to_dict(self) -> dict:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)

    @classmethod
    def from_dict(cls, data: dict) -> RunState:
        valid = set(cls.__dataclass_fields__.keys())
        values = {k: v for k, v in data.items() if k in valid}
        values["analysis_language"] = normalize_analysis_language(values.get("analysis_language")).value
        state = cls(**values)
        if not state.analysis_review_report_paths and state.r_review_report_paths:
            state.analysis_review_report_paths = list(state.r_review_report_paths)
        if state.analysis_review_critical_count is None:
            state.analysis_review_critical_count = state.r_review_critical_count
        if state.analysis_review_high_count is None:
            state.analysis_review_high_count = state.r_review_high_count
        return state

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=str(path.parent),
            text=True,
        )
        try:
            with os.fdopen(fd, "w") as f:
                f.write(self.to_json())
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except FileNotFoundError:
                pass
            raise

    @classmethod
    def load(cls, path: Path) -> RunState:
        return cls.from_dict(json.loads(path.read_text()))

    @classmethod
    def load_or_create(cls, workspace: Path, mode: str) -> RunState:
        state_path = workspace / "state.json"
        if state_path.exists():
            return cls.load(state_path)
        return cls(workspace_path=str(workspace), budget_mode=mode)
