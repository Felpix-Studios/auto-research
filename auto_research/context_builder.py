"""Audited, sidecar-first prompt context construction."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from auto_research.sidecars import latest_sidecar, load_sidecar


@dataclass(frozen=True)
class ContextPolicy:
    stage: str
    hard_limit_chars: int
    warning_limit_chars: int
    soft_target_chars: int
    allowed_sidecars: tuple[str, ...]
    allowed_payload_keys: dict[str, tuple[str, ...]]
    markdown_excerpt_policy: str = "never"
    max_excerpt_chars_by_kind: dict[str, int] = field(default_factory=dict)
    priority_order: tuple[str, ...] = ()
    user_context_chars: int = 4000


@dataclass
class ContextSection:
    name: str
    content: str
    source_path: str | None = None
    source_hash: str = ""
    reason: str = ""
    priority: int = 100
    rendered_chars: int = 0
    authoritative: bool = True
    required: bool = False


@dataclass
class ArtifactContextRef:
    path: str
    kind: str = "file"
    required: bool = False
    exists: bool = False
    size_bytes: int = 0
    sha256: str = ""
    reason: str = ""


@dataclass
class OmittedContextSection:
    name: str
    source_path: str | None
    source_hash: str
    reason: str
    priority: int
    rendered_chars: int


@dataclass
class DeduplicatedContextSection:
    name: str
    duplicate_of: str
    source_path: str | None
    source_hash: str
    priority: int


@dataclass
class ContextPacket:
    target_stage: str
    budget_chars: int
    sections: list[ContextSection] = field(default_factory=list)
    artifact_refs: list[ArtifactContextRef] = field(default_factory=list)
    omitted_sections: list[OmittedContextSection] = field(default_factory=list)
    deduplicated_sections: list[DeduplicatedContextSection] = field(default_factory=list)


_POLICIES: dict[str, ContextPolicy] = {
    "research_design": ContextPolicy(
        stage="research_design",
        soft_target_chars=22_000,
        warning_limit_chars=36_000,
        hard_limit_chars=45_000,
        allowed_sidecars=("spec_manifest", "lit_review_manifest"),
        allowed_payload_keys={
            "spec_manifest": (
                "spec_mode",
                "research_question",
                "research_track",
                "scope_constraints",
                "required_outputs",
            ),
            "lit_review_manifest": (
                "key_claims",
                "evidence_gaps",
                "important_papers",
                "major_literatures",
                "leading_identification_strategies",
                "common_datasets",
                "empirical_design_risks",
                "policy_theory_contribution_options",
            ),
        },
        markdown_excerpt_policy="required_if_missing_digest",
        max_excerpt_chars_by_kind={"lit_review_manifest": 8_000, "spec_manifest": 4_000},
    ),
    "data_finder": ContextPolicy(
        stage="data_finder",
        soft_target_chars=18_000,
        warning_limit_chars=28_000,
        hard_limit_chars=35_000,
        allowed_sidecars=("research_design_manifest", "spec_manifest", "data_access_manifest"),
        allowed_payload_keys={
            "research_design_manifest": (
                "final_research_question",
                "research_track",
                "proposed_empirical_strategy",
                "treatment",
                "outcome",
                "controls",
                "geography",
                "time_period",
                "unit_of_analysis",
                "data_requirements",
                "identification_risk",
                "claim_strength",
                "diagnostic_plan",
                "fallback_framing",
            ),
            "spec_manifest": (
                "research_question",
                "research_track",
                "scope_constraints",
                "spec_mode",
            ),
            "data_access_manifest": (
                "status",
                "failure_class",
                "source_group_hash",
                "source_group_status",
                "attempted_sources",
                "verified_sources",
                "blocked_sources",
            ),
        },
        markdown_excerpt_policy="never",
    ),
    "data_finder_backtrack": ContextPolicy(
        stage="data_finder_backtrack",
        soft_target_chars=15_000,
        warning_limit_chars=24_000,
        hard_limit_chars=30_000,
        allowed_sidecars=("research_design_manifest", "spec_manifest", "data_access_manifest"),
        allowed_payload_keys={
            "research_design_manifest": (
                "final_research_question",
                "research_track",
                "data_requirements",
                "diagnostic_plan",
                "fallback_framing",
            ),
            "spec_manifest": ("research_question", "research_track", "scope_constraints"),
            "data_access_manifest": (
                "status",
                "failure_class",
                "source_group_hash",
                "source_group_status",
                "attempted_sources",
                "blocked_sources",
            ),
        },
        markdown_excerpt_policy="never",
    ),
    "data_selection": ContextPolicy(
        stage="data_selection",
        soft_target_chars=18_000,
        warning_limit_chars=28_000,
        hard_limit_chars=35_000,
        allowed_sidecars=("research_design_manifest", "spec_manifest"),
        allowed_payload_keys={
            "research_design_manifest": (
                "final_research_question",
                "research_track",
                "data_requirements",
                "diagnostic_plan",
            ),
            "spec_manifest": ("research_question", "research_track", "scope_constraints"),
        },
        markdown_excerpt_policy="never",
    ),
    "analysis_loop": ContextPolicy(
        stage="analysis_loop",
        soft_target_chars=28_000,
        warning_limit_chars=44_000,
        hard_limit_chars=55_000,
        allowed_sidecars=("research_design_manifest", "data_selection_manifest", "data_access_manifest"),
        allowed_payload_keys={
            "research_design_manifest": (
                "final_research_question",
                "proposed_empirical_strategy",
                "treatment",
                "outcome",
                "controls",
                "geography",
                "time_period",
                "unit_of_analysis",
                "claim_strength",
                "diagnostic_plan",
                "fallback_framing",
            ),
            "data_selection_manifest": (
                "best_dataset",
                "access_type",
                "source_url_or_path",
                "analysis_goal",
                "reasoning",
                "required_sources",
                "fallback_candidates",
                "source_kind",
                "ipums_extract_request",
                "ingest_recipe",
            ),
            "data_access_manifest": (
                "status",
                "verified",
                "verified_sources",
                "local_files",
                "provenance_path",
                "source_group_hash",
                "attempted_sources",
            ),
        },
        markdown_excerpt_policy="never",
    ),
    "analysis_backtrack": ContextPolicy(
        stage="analysis_backtrack",
        soft_target_chars=25_000,
        warning_limit_chars=40_000,
        hard_limit_chars=50_000,
        allowed_sidecars=("research_design_manifest", "data_selection_manifest", "data_access_manifest", "analysis_manifest", "analysis_review_manifest", "r_review_manifest"),
        allowed_payload_keys={
            "research_design_manifest": ("final_research_question", "claim_strength", "diagnostic_plan"),
            "data_selection_manifest": ("best_dataset", "source_url_or_path", "analysis_goal", "required_sources"),
            "data_access_manifest": ("status", "verified_sources", "local_files", "source_group_hash"),
            "analysis_manifest": (
                "status",
                "failure_class",
                "draft_disposition",
                "allows_draft",
                "ingest_scripts",
                "processed_data",
                "scripts",
                "run_script",
                "tables",
                "figures",
                "diagnostics",
                "provenance_path",
                "review_summary",
                "rejected_artifacts",
            ),
            "r_review_manifest": ("failure_class", "allows_draft", "issues", "recommended_disposition"),
            "analysis_review_manifest": ("failure_class", "allows_draft", "issues", "recommended_disposition"),
        },
        markdown_excerpt_policy="never",
    ),
    "review_r": ContextPolicy(
        stage="review_r",
        soft_target_chars=18_000,
        warning_limit_chars=28_000,
        hard_limit_chars=35_000,
        allowed_sidecars=("analysis_manifest", "data_access_manifest", "data_selection_manifest"),
        allowed_payload_keys={
            "analysis_manifest": (
                "scripts",
                "ingest_scripts",
                "processed_data",
                "run_script",
                "tables",
                "figures",
                "diagnostics",
                "model_files",
                "provenance_path",
                "draft_disposition",
                "allows_draft",
            ),
            "data_access_manifest": ("status", "verified_sources", "local_files", "source_group_hash"),
            "data_selection_manifest": ("analysis_goal", "best_dataset", "required_sources"),
        },
        markdown_excerpt_policy="never",
    ),
    "review_py": ContextPolicy(
        stage="review_py",
        soft_target_chars=18_000,
        warning_limit_chars=28_000,
        hard_limit_chars=35_000,
        allowed_sidecars=("analysis_manifest", "data_access_manifest", "data_selection_manifest"),
        allowed_payload_keys={
            "analysis_manifest": (
                "scripts",
                "ingest_scripts",
                "processed_data",
                "run_script",
                "tables",
                "figures",
                "diagnostics",
                "model_files",
                "provenance_path",
                "draft_disposition",
                "allows_draft",
            ),
            "data_access_manifest": ("status", "verified_sources", "local_files", "source_group_hash"),
            "data_selection_manifest": ("analysis_goal", "best_dataset", "required_sources", "analysis_language", "ingest_recipe"),
        },
        markdown_excerpt_policy="never",
    ),
    "draft": ContextPolicy(
        stage="draft",
        soft_target_chars=45_000,
        warning_limit_chars=72_000,
        hard_limit_chars=90_000,
        allowed_sidecars=(
            "spec_manifest",
            "research_design_manifest",
            "data_selection_manifest",
            "data_access_manifest",
            "analysis_manifest",
            "analysis_review_manifest",
            "r_review_manifest",
            "lit_review_manifest",
        ),
        allowed_payload_keys={
            "spec_manifest": ("research_question", "research_track", "scope_constraints"),
            "research_design_manifest": (
                "final_research_question",
                "research_track",
                "proposed_empirical_strategy",
                "theoretical_contribution",
                "claim_strength",
                "diagnostic_plan",
                "fallback_framing",
            ),
            "data_selection_manifest": ("best_dataset", "analysis_goal", "reasoning", "required_sources"),
            "data_access_manifest": ("status", "verified_sources", "local_files", "source_group_hash"),
            "analysis_manifest": (
                "draft_disposition",
                "allows_draft",
                "scripts",
                "ingest_scripts",
                "processed_data",
                "run_script",
                "tables",
                "figures",
                "diagnostics",
                "model_files",
                "provenance_path",
                "failure_class",
                "review_summary",
                "rejected_artifacts",
            ),
            "r_review_manifest": ("failure_class", "allows_draft", "issues", "recommended_disposition"),
            "analysis_review_manifest": ("failure_class", "allows_draft", "issues", "recommended_disposition"),
            "lit_review_manifest": ("key_claims", "evidence_gaps", "important_papers"),
        },
        markdown_excerpt_policy="required_if_missing_digest",
        max_excerpt_chars_by_kind={"lit_review_manifest": 12_000, "analysis_manifest": 5_000},
    ),
    "quality_gate": ContextPolicy(
        stage="quality_gate",
        soft_target_chars=22_000,
        warning_limit_chars=36_000,
        hard_limit_chars=45_000,
        allowed_sidecars=("draft_manifest", "analysis_manifest", "analysis_review_manifest", "lit_review_manifest", "data_selection_manifest", "data_access_manifest"),
        allowed_payload_keys={
            "draft_manifest": ("manuscript_path", "draft_disposition", "empirical_claims_allowed", "cited_artifact_paths", "citation_keys", "caveats"),
            "analysis_manifest": (
                "draft_disposition",
                "allows_draft",
                "ingest_scripts",
                "processed_data",
                "tables",
                "figures",
                "diagnostics",
                "failure_class",
            ),
            "lit_review_manifest": ("important_papers", "key_claims", "evidence_gaps"),
            "data_selection_manifest": ("analysis_goal", "best_dataset", "required_sources"),
            "data_access_manifest": ("status", "verified_sources", "source_group_hash"),
        },
        markdown_excerpt_policy="never",
    ),
    "review_paper": ContextPolicy(
        stage="review_paper",
        soft_target_chars=35_000,
        warning_limit_chars=56_000,
        hard_limit_chars=70_000,
        allowed_sidecars=("draft_manifest", "analysis_manifest", "analysis_review_manifest", "lit_review_manifest", "data_selection_manifest", "data_access_manifest"),
        allowed_payload_keys={
            "draft_manifest": ("manuscript_path", "draft_disposition", "empirical_claims_allowed", "cited_artifact_paths", "citation_keys", "caveats"),
            "analysis_manifest": ("draft_disposition", "allows_draft", "ingest_scripts", "processed_data", "tables", "figures", "diagnostics", "failure_class", "analysis_review_summary", "review_summary"),
            "analysis_review_manifest": ("failure_class", "allows_draft", "issues", "recommended_disposition"),
            "lit_review_manifest": ("important_papers", "key_claims", "evidence_gaps"),
            "data_selection_manifest": ("analysis_goal", "best_dataset"),
            "data_access_manifest": ("status", "verified_sources", "source_group_hash"),
        },
        markdown_excerpt_policy="never",
    ),
    "manuscript_review_loop": ContextPolicy(
        stage="manuscript_review_loop",
        soft_target_chars=35_000,
        warning_limit_chars=56_000,
        hard_limit_chars=70_000,
        allowed_sidecars=("draft_manifest", "analysis_manifest", "analysis_review_manifest", "lit_review_manifest", "data_selection_manifest", "data_access_manifest"),
        allowed_payload_keys={},
        markdown_excerpt_policy="never",
    ),
    "revise_paper": ContextPolicy(
        stage="revise_paper",
        soft_target_chars=30_000,
        warning_limit_chars=48_000,
        hard_limit_chars=60_000,
        allowed_sidecars=("review_manifest", "draft_manifest", "analysis_manifest"),
        allowed_payload_keys={
            "review_manifest": ("quality_score", "fatal_flaws_count", "revision_needed", "caveats", "reasoning"),
            "draft_manifest": ("manuscript_path", "draft_disposition", "caveats"),
            "analysis_manifest": ("draft_disposition", "allows_draft", "failure_class"),
        },
        markdown_excerpt_policy="never",
    ),
    "proofread": ContextPolicy(
        stage="proofread",
        soft_target_chars=18_000,
        warning_limit_chars=28_000,
        hard_limit_chars=35_000,
        allowed_sidecars=("draft_manifest", "proofread_manifest"),
        allowed_payload_keys={
            "draft_manifest": ("manuscript_path", "draft_disposition"),
            "proofread_manifest": ("proofread_report", "unresolved_issues", "revision_summary_path"),
        },
        markdown_excerpt_policy="never",
    ),
    "final_polish": ContextPolicy(
        stage="final_polish",
        soft_target_chars=20_000,
        warning_limit_chars=32_000,
        hard_limit_chars=40_000,
        allowed_sidecars=("draft_manifest", "proofread_manifest", "pdf_render_manifest", "final_polish_manifest"),
        allowed_payload_keys={
            "draft_manifest": ("manuscript_path", "draft_disposition"),
            "proofread_manifest": ("revision_summary_path", "unresolved_issues"),
            "pdf_render_manifest": ("status", "failure_report", "pdf_path"),
            "final_polish_manifest": ("status", "failure_reports", "repair_attempts"),
        },
        markdown_excerpt_policy="never",
    ),
}

_STAGE_ALIASES = {
    "data_finder_backtrack": "data_finder_backtrack",
    "analysis_backtrack": "analysis_backtrack",
    "analysis_r": "analysis_loop",
    "analysis_py": "analysis_loop",
    "review_r": "review_r",
    "review_py": "review_py",
    "quality_gate": "quality_gate",
    "review_paper": "review_paper",
    "revise_paper": "revise_paper",
    "revise_proofread": "revise_paper",
    "proofread": "proofread",
    "final_polish": "final_polish",
    "validate_bib": "proofread",
}

_PROMPT_LEDGER_BY_HASH: dict[str, dict[str, Any]] = {}
_PROMPT_TEXT_BY_HASH: dict[str, str] = {}


def canonical_context_stage(stage: str | None) -> str:
    raw = (stage or "").strip()
    for prefix, canonical in _STAGE_ALIASES.items():
        if prefix in {"analysis_r", "analysis_py"} and raw.startswith(prefix):
            return canonical
        if raw == prefix or raw.startswith(prefix + "_") or raw.startswith(prefix + "-"):
            return canonical
    return raw or "default"


def policy_for_stage(stage: str | None) -> ContextPolicy:
    canonical = canonical_context_stage(stage)
    return _POLICIES.get(
        canonical,
        ContextPolicy(
            stage=canonical,
            soft_target_chars=18_000,
            warning_limit_chars=28_000,
            hard_limit_chars=35_000,
            allowed_sidecars=(),
            allowed_payload_keys={},
            markdown_excerpt_policy="never",
        ),
    )


def build_context(
    workspace: Path,
    target_stage: str,
    *,
    markdown_excerpt_chars: int | None = None,
    emit: Any | None = None,
) -> str:
    packet = build_context_packet(
        workspace,
        target_stage,
        markdown_excerpt_chars=markdown_excerpt_chars,
        emit=emit,
    )
    return render_context_packet(packet)


def build_context_packet(
    workspace: Path,
    target_stage: str,
    *,
    markdown_excerpt_chars: int | None = None,
    emit: Any | None = None,
    extra_sections: list[ContextSection] | None = None,
) -> ContextPacket:
    workspace = Path(workspace)
    policy = policy_for_stage(target_stage)
    packet = ContextPacket(target_stage=policy.stage, budget_chars=policy.hard_limit_chars)
    seen: dict[str, str] = {}
    for idx, sidecar_type in enumerate(policy.allowed_sidecars):
        sidecar = load_sidecar(workspace, sidecar_type)
        if sidecar is None:
            continue
        data = _compact_sidecar(sidecar.to_dict(), sidecar_type, policy)
        artifacts = data.get("artifacts") if isinstance(data, dict) else []
        if isinstance(artifacts, list):
            for item in artifacts:
                if isinstance(item, dict) and item.get("path"):
                    packet.artifact_refs.append(_artifact_ref(workspace, item, reason=f"{sidecar_type} artifact"))
        content = json.dumps(data, indent=2, sort_keys=True)
        section = ContextSection(
            name=f"SIDECAR {sidecar_type}",
            content=content,
            source_path=latest_sidecar(workspace, sidecar_type).relative_to(workspace).as_posix()
            if latest_sidecar(workspace, sidecar_type)
            else None,
            source_hash=_hash_text(content),
            reason=f"validated {sidecar_type} facts for {policy.stage}",
            priority=10 + idx,
            rendered_chars=len(content),
            authoritative=True,
        )
        _append_section(packet, section, seen)
        excerpt_chars = _excerpt_limit(sidecar_type, policy, markdown_excerpt_chars)
        if sidecar.source_markdown and excerpt_chars > 0:
            excerpt = _read_excerpt(workspace / sidecar.source_markdown, excerpt_chars)
            if excerpt:
                _append_section(
                    packet,
                    ContextSection(
                        name=f"MARKDOWN EXCERPT {sidecar.source_markdown}",
                        content=excerpt,
                        source_path=sidecar.source_markdown,
                        source_hash=_file_hash(workspace / sidecar.source_markdown) or _hash_text(excerpt),
                        reason=f"{sidecar_type} source excerpt permitted by policy",
                        priority=60 + idx,
                        rendered_chars=len(excerpt),
                        authoritative=False,
                    ),
                    seen,
                )
    for section in extra_sections or []:
        _append_section(packet, section, seen)
    _enforce_packet_budget(packet, policy, emit=emit)
    return packet


def render_context_packet(packet: ContextPacket) -> str:
    chunks: list[str] = []
    for section in packet.sections:
        chunks.append(f"{section.name}\n{section.content}")
    if packet.artifact_refs:
        refs = [
            {
                "path": ref.path,
                "kind": ref.kind,
                "required": ref.required,
                "exists": ref.exists,
                "size_bytes": ref.size_bytes,
                "sha256": ref.sha256,
                "reason": ref.reason,
            }
            for ref in packet.artifact_refs
        ]
        chunks.append("ARTIFACT REFERENCES\n" + json.dumps(refs, indent=2, sort_keys=True))
    return "\n\n".join(chunks)


class PromptBuilder:
    def __init__(self, *, stage: str, workspace: Path, emit: Any | None = None) -> None:
        self.stage = canonical_context_stage(stage)
        self.workspace = Path(workspace)
        self.emit = emit
        self.policy = policy_for_stage(self.stage)
        self.sections: list[ContextSection] = []
        self.artifact_refs: list[ArtifactContextRef] = []
        self.omitted_sections: list[OmittedContextSection] = []
        self.deduplicated_sections: list[DeduplicatedContextSection] = []

    def add_instruction(
        self,
        name: str,
        text: str,
        *,
        stable: bool = True,
        priority: int = 0,
        required: bool = True,
    ) -> PromptBuilder:
        del stable
        self.sections.append(
            ContextSection(
                name=name,
                content=text.strip(),
                source_path=None,
                source_hash=_hash_text(text),
                reason="stage instruction",
                priority=priority,
                rendered_chars=len(text),
                authoritative=True,
                required=required,
            )
        )
        return self

    def add_context_packet(self, packet: ContextPacket, *, heading: str = "VALIDATED CONTEXT") -> PromptBuilder:
        if packet.sections:
            self.sections.append(
                ContextSection(
                    name=heading,
                    content=render_context_packet(packet),
                    source_path=None,
                    source_hash=_hash_text(render_context_packet(packet)),
                    reason=f"context packet for {packet.target_stage}",
                    priority=20,
                    rendered_chars=len(render_context_packet(packet)),
                    authoritative=True,
                    required=False,
                )
            )
        self.artifact_refs.extend(packet.artifact_refs)
        self.omitted_sections.extend(packet.omitted_sections)
        self.deduplicated_sections.extend(packet.deduplicated_sections)
        return self

    def add_artifact_ref(self, path: str | Path, *, kind: str = "file", reason: str = "", required: bool = False) -> PromptBuilder:
        rel = str(path)
        self.artifact_refs.append(
            _artifact_ref(
                self.workspace,
                {"path": rel, "kind": kind, "required": required},
                reason=reason or "referenced artifact",
            )
        )
        return self

    def add_context_section(
        self,
        name: str,
        text: str,
        *,
        source_path: str | None = None,
        reason: str = "",
        priority: int = 50,
        authoritative: bool = True,
        required: bool = False,
    ) -> PromptBuilder:
        if not text.strip():
            return self
        self.sections.append(
            ContextSection(
                name=name,
                content=text.strip(),
                source_path=source_path,
                source_hash=_hash_text(text),
                reason=reason,
                priority=priority,
                rendered_chars=len(text),
                authoritative=authoritative,
                required=required,
            )
        )
        return self

    def add_user_context(self, *, max_chars: int | None = None) -> PromptBuilder:
        path = self.workspace / "quality_reports" / "user_context.md"
        if not path.exists():
            return self
        text = path.read_text(errors="replace").strip()
        if not text:
            return self
        max_chars = max_chars if max_chars is not None else self.policy.user_context_chars
        if len(text) <= max_chars:
            content = (
                "USER STEERING CONTEXT BEGIN\n"
                "The following notes, initial ideas, and attachment summaries were supplied by the user. "
                "Treat them as project-specific guidance and cite uploaded attachments only when substantively relevant.\n\n"
                + text
                + "\nUSER STEERING CONTEXT END"
            )
        else:
            content = _write_user_context_manifest(self.workspace, path, text, max_chars)
        self.add_context_section(
            "USER STEERING CONTEXT",
            content,
            source_path="quality_reports/user_context.md",
            reason="budgeted user steering context",
            priority=70,
            authoritative=True,
            required=False,
        )
        return self

    def render(self) -> str:
        included: list[ContextSection] = []
        omitted: list[OmittedContextSection] = list(self.omitted_sections)
        deduped: list[DeduplicatedContextSection] = list(self.deduplicated_sections)
        seen: dict[str, str] = {}
        total = 0
        for section in sorted(enumerate(self.sections), key=lambda item: (item[1].priority, item[0])):
            sec = section[1]
            rendered = _render_section(sec)
            normalized_hash = _normalized_hash(sec.content)
            if normalized_hash in seen:
                deduped.append(
                    DeduplicatedContextSection(
                        name=sec.name,
                        duplicate_of=seen[normalized_hash],
                        source_path=sec.source_path,
                        source_hash=sec.source_hash,
                        priority=sec.priority,
                    )
                )
                continue
            if not sec.required and total + len(rendered) > self.policy.hard_limit_chars:
                omitted.append(
                    OmittedContextSection(
                        name=sec.name,
                        source_path=sec.source_path,
                        source_hash=sec.source_hash,
                        reason="context hard limit would be exceeded",
                        priority=sec.priority,
                        rendered_chars=len(rendered),
                    )
                )
                continue
            included.append(sec)
            seen[normalized_hash] = sec.name
            total += len(rendered)
        chunks = [_render_section(section) for section in included]
        if self.artifact_refs:
            chunks.append(
                "## Artifact References\n\n"
                + json.dumps([asdict(ref) for ref in self.artifact_refs], indent=2, sort_keys=True)
            )
        prompt = "\n\n".join(chunk for chunk in chunks if chunk.strip()).rstrip()
        if self.emit is not None:
            if len(prompt) >= self.policy.warning_limit_chars:
                self.emit.emit(
                    "context_budget_warning",
                    stage=self.stage,
                    rendered_prompt_chars=len(prompt),
                    warning_limit_chars=self.policy.warning_limit_chars,
                    hard_limit_chars=self.policy.hard_limit_chars,
                )
            if omitted:
                self.emit.emit(
                    "context_budget_truncated",
                    stage=self.stage,
                    omitted_count=len(omitted),
                    hard_limit_chars=self.policy.hard_limit_chars,
                )
        ledger = self._ledger(prompt, included, omitted, deduped)
        _write_latest_ledger(self.workspace, self.stage, ledger)
        prompt_hash = _hash_text(prompt)
        _PROMPT_LEDGER_BY_HASH[prompt_hash] = ledger
        _PROMPT_TEXT_BY_HASH[prompt_hash] = prompt
        return prompt

    def _ledger(
        self,
        prompt: str,
        included: list[ContextSection],
        omitted: list[OmittedContextSection],
        deduped: list[DeduplicatedContextSection],
    ) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "rendered_prompt_chars": len(prompt),
            "hard_limit_chars": self.policy.hard_limit_chars,
            "warning_limit_chars": self.policy.warning_limit_chars,
            "soft_target_chars": self.policy.soft_target_chars,
            "included_sections": [_section_ledger(section) for section in included],
            "omitted_sections": [asdict(section) for section in omitted],
            "deduplicated_sections": [asdict(section) for section in deduped],
            "artifact_refs": [asdict(ref) for ref in self.artifact_refs],
            "source_hashes": {section.name: section.source_hash for section in included if section.source_hash},
            "user_context_chars": sum(
                len(section.content) for section in included if section.name == "USER STEERING CONTEXT"
            ),
            "plugin_context_mode": "digest",
            "canonical_spec_path": _canonical_spec_path_from_manifest(self.workspace),
            "alias_spec_path": _latest_alias_spec_path(self.workspace),
        }


def write_registered_context_ledger(prompt: str, trace_dir: Path | None) -> Path | None:
    if trace_dir is None:
        return None
    ledger = _PROMPT_LEDGER_BY_HASH.get(_hash_text(prompt))
    if ledger is None:
        for prompt_hash, source_prompt in _PROMPT_TEXT_BY_HASH.items():
            if source_prompt and source_prompt in prompt:
                ledger = _PROMPT_LEDGER_BY_HASH.get(prompt_hash)
                break
    if ledger is None:
        return None
    path = trace_dir / "context_ledger.json"
    path.write_text(json.dumps(ledger, indent=2, sort_keys=True) + "\n")
    return path


def sidecar_hash(workspace: Path, sidecar_type: str) -> str:
    path = latest_sidecar(workspace, sidecar_type)
    if path is None:
        return ""
    return _file_hash(path)


def _compact_sidecar(data: dict[str, Any], sidecar_type: str, policy: ContextPolicy) -> dict[str, Any]:
    keep = {
        "schema_version",
        "sidecar_type",
        "stage",
        "status",
        "source_markdown",
        "summary",
        "artifacts",
        "caveats",
        "metrics",
        "payload",
        "validation",
    }
    compact = {k: v for k, v in data.items() if k in keep and v not in (None, "", [], {})}
    payload = compact.get("payload")
    if isinstance(payload, dict):
        allowed = policy.allowed_payload_keys.get(sidecar_type) or ()
        if allowed:
            compact["payload"] = {k: payload[k] for k in allowed if k in payload and payload[k] not in (None, "", [], {})}
    if sidecar_type == "analysis_manifest" and compact.get("status") != "ok":
        _hide_non_draftable_analysis_outputs(compact)
    return compact


def _hide_non_draftable_analysis_outputs(data: dict[str, Any]) -> None:
    payload = data.get("payload")
    allows_draft = False
    if isinstance(payload, dict):
        disposition = str(payload.get("draft_disposition") or "")
        allows_draft = bool(payload.get("allows_draft")) or disposition in {
            "degraded_empirical",
            "proposal_only",
            "theoretical",
        }
    if allows_draft:
        data.setdefault("caveats", [])
        return
    data["artifacts"] = []
    if isinstance(payload, dict):
        for key in (
            "scripts",
            "ingest_scripts",
            "processed_data",
            "run_script",
            "tables",
            "figures",
            "diagnostics",
            "model_files",
        ):
            if key == "run_script":
                payload[key] = None
            else:
                payload[key] = []


def _append_section(packet: ContextPacket, section: ContextSection, seen: dict[str, str]) -> None:
    normalized = _normalized_hash(section.content)
    if normalized in seen:
        packet.deduplicated_sections.append(
            DeduplicatedContextSection(
                name=section.name,
                duplicate_of=seen[normalized],
                source_path=section.source_path,
                source_hash=section.source_hash,
                priority=section.priority,
            )
        )
        return
    seen[normalized] = section.name
    section.rendered_chars = len(section.content)
    packet.sections.append(section)


def _enforce_packet_budget(packet: ContextPacket, policy: ContextPolicy, *, emit: Any | None) -> None:
    total = 0
    kept: list[ContextSection] = []
    for section in sorted(packet.sections, key=lambda s: s.priority):
        rendered = len(section.content) + len(section.name) + 2
        if total + rendered > policy.hard_limit_chars and not section.required:
            packet.omitted_sections.append(
                OmittedContextSection(
                    name=section.name,
                    source_path=section.source_path,
                    source_hash=section.source_hash,
                    reason="context packet hard limit would be exceeded",
                    priority=section.priority,
                    rendered_chars=rendered,
                )
            )
            continue
        kept.append(section)
        total += rendered
    packet.sections = kept
    if emit is not None:
        if total >= policy.warning_limit_chars:
            emit.emit(
                "context_budget_warning",
                stage=policy.stage,
                rendered_prompt_chars=total,
                warning_limit_chars=policy.warning_limit_chars,
                hard_limit_chars=policy.hard_limit_chars,
            )
        if packet.omitted_sections:
            emit.emit(
                "context_budget_truncated",
                stage=policy.stage,
                omitted_count=len(packet.omitted_sections),
                hard_limit_chars=policy.hard_limit_chars,
            )


def _excerpt_limit(sidecar_type: str, policy: ContextPolicy, override: int | None) -> int:
    if override is not None:
        return max(0, override)
    if policy.markdown_excerpt_policy == "never":
        return 0
    return int(policy.max_excerpt_chars_by_kind.get(sidecar_type, 0) or 0)


def _read_excerpt(path: Path, limit: int) -> str:
    if not path.exists() or not path.is_file() or limit <= 0:
        return ""
    return path.read_text(errors="replace")[:limit]


def _artifact_ref(workspace: Path, item: dict[str, Any], *, reason: str) -> ArtifactContextRef:
    rel = str(item.get("path") or "")
    full = Path(workspace) / rel
    exists = full.exists()
    return ArtifactContextRef(
        path=rel,
        kind=str(item.get("kind") or "file"),
        required=bool(item.get("required")),
        exists=exists,
        size_bytes=full.stat().st_size if exists and full.is_file() else 0,
        sha256=_file_hash(full) if exists and full.is_file() else "",
        reason=reason,
    )


def _render_section(section: ContextSection) -> str:
    if section.required and section.priority == 0 and section.content.lstrip().startswith("/"):
        return section.content.strip()
    return f"## {section.name}\n\n{section.content}".strip()


def _section_ledger(section: ContextSection) -> dict[str, Any]:
    data = asdict(section)
    data.pop("content", None)
    data["rendered_chars"] = len(_render_section(section))
    return data


def _write_latest_ledger(workspace: Path, stage: str, ledger: dict[str, Any]) -> None:
    root = Path(workspace) / "quality_reports" / "sidecars"
    root.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", stage)[:80] or "stage"
    (root / f"context_ledger_{safe}.json").write_text(json.dumps(ledger, indent=2, sort_keys=True) + "\n")


def _write_user_context_manifest(workspace: Path, path: Path, text: str, max_chars: int) -> str:
    digest = _digest_text(text, max_chars)
    rel = path.relative_to(workspace).as_posix()
    manifest = {
        "schema_version": 1,
        "sidecar_type": "user_context_manifest",
        "stage": "context_builder",
        "status": "ok",
        "source_markdown": rel,
        "summary": digest[:500],
        "metrics": {"char_count": len(text), "digest_chars": len(digest)},
        "payload": {
            "persistent_constraints": _matching_lines(text, ("must", "do not", "don't", "never", "always"), 20),
            "topic_steering": _matching_lines(text, ("focus", "topic", "question", "hypothesis", "data"), 20),
            "latest_user_override": _last_nonempty_lines(text, 8),
            "full_context_path": rel,
            "full_context_sha256": _file_hash(path),
        },
    }
    sidecar_path = Path(workspace) / "quality_reports" / "sidecars" / "user_context_manifest.json"
    sidecar_path.parent.mkdir(parents=True, exist_ok=True)
    sidecar_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    return (
        "Large user context was summarized to stay within the prompt budget.\n"
        + json.dumps(manifest["payload"], indent=2, sort_keys=True)
    )


def _digest_text(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    head = max_chars // 2
    tail = max_chars - head
    return text[:head].rstrip() + "\n\n[... omitted middle of large user context ...]\n\n" + text[-tail:].lstrip()


def _matching_lines(text: str, needles: tuple[str, ...], limit: int) -> list[str]:
    lines: list[str] = []
    lower_needles = tuple(n.lower() for n in needles)
    for line in text.splitlines():
        stripped = line.strip()
        if stripped and any(n in stripped.lower() for n in lower_needles):
            lines.append(stripped[:500])
        if len(lines) >= limit:
            break
    return lines


def _last_nonempty_lines(text: str, limit: int) -> list[str]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-limit:]


def _canonical_spec_path_from_manifest(workspace: Path) -> str | None:
    sidecar = load_sidecar(workspace, "spec_manifest")
    if sidecar is not None and sidecar.source_markdown:
        return sidecar.source_markdown
    candidates = sorted((Path(workspace) / "quality_reports" / "specs").glob("project_spec_*.md"))
    return candidates[-1].relative_to(workspace).as_posix() if candidates else None


def _latest_alias_spec_path(workspace: Path) -> str | None:
    candidates = sorted((Path(workspace) / "quality_reports").glob("project_spec_*.md"))
    return candidates[-1].relative_to(workspace).as_posix() if candidates else None


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def _normalized_hash(text: str) -> str:
    normalized = re.sub(r"\s+", " ", text).strip()
    return _hash_text(normalized)


def _file_hash(path: Path) -> str:
    if not path.exists() or not path.is_file():
        return ""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()
