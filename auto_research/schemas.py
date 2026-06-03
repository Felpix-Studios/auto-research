"""JSON schemas for Claude Code structured output calls."""

from __future__ import annotations

from typing import Any

PAPER_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "filename": {"type": "string"},
        "title": {"type": "string"},
        "authors": {"type": "array", "items": {"type": "string"}},
        "year": {"type": "string"},
        "abstract": {"type": "string"},
        "methods": {"type": "string"},
        "key_findings": {"type": "string"},
        "identified_gaps": {"type": "string"},
    },
    "required": [
        "filename",
        "title",
        "authors",
        "year",
        "abstract",
        "methods",
        "key_findings",
        "identified_gaps",
    ],
    "additionalProperties": False,
}


def paper_summary_schema(min_items: int = 1) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "papers": {
                "type": "array",
                "items": PAPER_ITEM_SCHEMA,
                "minItems": min_items,
            }
        },
        "required": ["papers"],
        "additionalProperties": False,
    }


GAP_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "gaps": {
            "type": "array",
            "minItems": 3,
            "items": {
                "type": "object",
                "properties": {
                    "gap_description": {"type": "string"},
                    "why_unaddressed": {"type": "string"},
                    "why_important": {"type": "string"},
                    "suggested_method": {"type": "string"},
                },
                "required": [
                    "gap_description",
                    "why_unaddressed",
                    "why_important",
                    "suggested_method",
                ],
                "additionalProperties": False,
            },
        },
        "chosen_index": {"type": "integer"},
    },
    "required": ["gaps", "chosen_index"],
    "additionalProperties": False,
}


RESEARCH_DESIGN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "research_question": {"type": "string"},
        "research_track": {"type": "string", "enum": ["empirical", "theoretical"]},
        "empirical_strategy": {"type": "string"},
        "treatment": {"type": "string"},
        "outcome": {"type": "string"},
        "controls": {"type": "string"},
        "geography": {"type": "string"},
        "time_period": {"type": "string"},
        "unit_of_analysis": {"type": "string"},
        "data_requirements": {"type": "string"},
        "theoretical_fallback_reason": {"type": "string"},
    },
    "required": ["research_question", "research_track", "data_requirements"],
    "additionalProperties": False,
}

DATA_SELECTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "data_available": {"type": "boolean"},
        "automatable": {"type": "boolean"},
        "best_dataset": {"type": "string"},
        "access_type": {"type": "string", "enum": ["public", "restricted", "none"]},
        "source_url_or_path": {"type": "string"},
        "analysis_goal": {"type": "string"},
        "analysis_language": {"type": "string", "enum": ["r", "python"]},
        "ingest_recipe": {"type": "string"},
        "reasoning": {"type": "string"},
        "source_kind": {
            "type": "string",
            "enum": [
                "generic_http",
                "bls_oews",
                "bls_timeseries",
                "ipums_microdata",
                "ipums_nhgis",
                "ipums_ihgis",
                "local_file",
                "other",
            ],
        },
        "fallback_candidates": {
            "type": "array",
            "items": {"type": "object"},
        },
        "candidate_datasets": {
            "type": "array",
            "items": {"type": "object"},
        },
        "required_sources": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "role": {"type": "string"},
                    "name": {"type": "string"},
                    "access_type": {
                        "type": "string",
                        "enum": [
                            "public_api",
                            "public_download",
                            "replication_archive",
                            "local_file",
                            "restricted",
                            "manual",
                            "none",
                            "unknown",
                        ],
                    },
                    "source_kind": {
                        "type": "string",
                        "enum": [
                            "generic_http",
                            "bls_oews",
                            "bls_timeseries",
                            "ipums_microdata",
                            "ipums_nhgis",
                            "ipums_ihgis",
                            "local_file",
                            "other",
                        ],
                    },
                    "url_or_path": {"type": "string"},
                    "required": {"type": "boolean"},
                    "notes": {"type": "string"},
                },
                "required": ["role", "name", "url_or_path"],
                "additionalProperties": True,
            },
        },
        "ipums_extract_request": {
            "type": "object",
            "properties": {
                "collection": {"type": "string"},
                "samples": {
                    "oneOf": [
                        {"type": "array", "items": {"type": "string"}},
                        {"type": "object"},
                    ]
                },
                "variables": {
                    "oneOf": [
                        {"type": "array", "items": {"type": "string"}},
                        {"type": "object"},
                    ]
                },
                "data_format": {"type": "string"},
                "dataFormat": {"type": "string"},
                "data_structure": {"type": "object"},
                "dataStructure": {"type": "object"},
                "description": {"type": "string"},
            },
            "additionalProperties": True,
        },
    },
    "required": ["data_available", "automatable", "best_dataset", "access_type", "analysis_goal", "reasoning"],
    "additionalProperties": False,
}

R_REVIEW_SUMMARY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "critical_count": {"type": "integer"},
        "high_count": {"type": "integer"},
        "medium_count": {"type": "integer"},
        "low_count": {"type": "integer"},
        "summary": {"type": "string"},
    },
    "required": ["critical_count", "high_count", "medium_count", "low_count", "summary"],
    "additionalProperties": False,
}

REVIEW_TRIAGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "needs_new_data": {"type": "boolean"},
        "needs_new_analysis": {"type": "boolean"},
        "fatal_flaws_count": {"type": "integer"},
        "triage_reasoning": {"type": "string"},
    },
    "required": ["needs_new_data", "needs_new_analysis", "fatal_flaws_count", "triage_reasoning"],
    "additionalProperties": False,
}

DATA_DECISION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "decision": {
            "type": "string",
            "enum": ["public_api", "replication_archive", "theoretical_fallback"],
        },
        "reasoning": {"type": "string"},
        "dataset_candidates": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "provider": {"type": "string"},
                    "access": {"type": "string", "enum": ["public", "restricted"]},
                    "url": {"type": "string"},
                    "why_relevant": {"type": "string"},
                },
                "required": ["name", "provider", "access", "why_relevant"],
                "additionalProperties": False,
            },
        },
        "fetch_plan": {"type": "string"},
    },
    "required": ["decision", "reasoning", "dataset_candidates", "fetch_plan"],
    "additionalProperties": False,
}


RESEARCH_DESIGN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "final_research_question": {"type": "string"},
        "research_track": {"type": "string", "enum": ["empirical", "theoretical"]},
        "proposed_empirical_strategy": {"type": "string"},
        "treatment": {"type": "string"},
        "outcome": {"type": "string"},
        "controls": {"type": "string"},
        "geography": {"type": "string"},
        "time_period": {"type": "string"},
        "unit_of_analysis": {"type": "string"},
        "data_requirements": {"type": "string"},
        "theoretical_contribution": {"type": "string"},
        "identification_risk": {
            "type": "string",
            "enum": ["low", "medium", "high", "not_applicable"],
        },
        "claim_strength": {
            "type": "string",
            "enum": ["causal", "descriptive", "exploratory", "proposal", "theoretical"],
        },
        "diagnostic_plan": {"type": "string"},
        "fallback_framing": {"type": "string"},
        "reasoning": {"type": "string"},
    },
    "required": [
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
        "theoretical_contribution",
        "reasoning",
    ],
    "additionalProperties": False,
}


DATA_SELECTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "data_available": {"type": "boolean"},
        "automatable": {"type": "boolean"},
        "best_dataset": {"type": "string"},
        "access_type": {
            "type": "string",
            "enum": [
                "public_api",
                "public_download",
                "replication_archive",
                "local_file",
                "restricted",
                "manual",
                "none",
                "unknown",
            ],
        },
        "source_url_or_path": {"type": "string"},
        "analysis_goal": {"type": "string"},
        "analysis_language": {"type": "string", "enum": ["r", "python"]},
        "ingest_recipe": {"type": "string"},
        "reasoning": {"type": "string"},
        "source_kind": {
            "type": "string",
            "enum": [
                "generic_http",
                "bls_oews",
                "bls_timeseries",
                "ipums_microdata",
                "ipums_nhgis",
                "ipums_ihgis",
                "local_file",
                "other",
            ],
        },
        "fallback_candidates": {
            "type": "array",
            "items": {"type": "object"},
        },
        "candidate_datasets": {
            "type": "array",
            "items": {"type": "object"},
        },
        "required_sources": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "role": {"type": "string"},
                    "name": {"type": "string"},
                    "access_type": {
                        "type": "string",
                        "enum": [
                            "public_api",
                            "public_download",
                            "replication_archive",
                            "local_file",
                            "restricted",
                            "manual",
                            "none",
                            "unknown",
                        ],
                    },
                    "source_kind": {
                        "type": "string",
                        "enum": [
                            "generic_http",
                            "bls_oews",
                            "bls_timeseries",
                            "ipums_microdata",
                            "ipums_nhgis",
                            "ipums_ihgis",
                            "local_file",
                            "other",
                        ],
                    },
                    "url_or_path": {"type": "string"},
                    "required": {"type": "boolean"},
                    "notes": {"type": "string"},
                },
                "required": [
                    "role",
                    "name",
                    "access_type",
                    "source_kind",
                    "url_or_path",
                    "required",
                ],
                "additionalProperties": True,
            },
        },
        "ipums_extract_request": {
            "type": "object",
            "properties": {
                "collection": {"type": "string"},
                "samples": {
                    "oneOf": [
                        {"type": "array", "items": {"type": "string"}},
                        {"type": "object"},
                    ]
                },
                "variables": {
                    "oneOf": [
                        {"type": "array", "items": {"type": "string"}},
                        {"type": "object"},
                    ]
                },
                "data_format": {"type": "string"},
                "dataFormat": {"type": "string"},
                "data_structure": {"type": "object"},
                "dataStructure": {"type": "object"},
                "description": {"type": "string"},
            },
            "additionalProperties": True,
        },
    },
    "required": [
        "data_available",
        "automatable",
        "best_dataset",
        "access_type",
        "source_url_or_path",
        "analysis_goal",
        "reasoning",
    ],
    "additionalProperties": False,
}


R_REVIEW_SUMMARY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "critical_count": {"type": "integer", "minimum": 0},
        "high_count": {"type": "integer", "minimum": 0},
        "medium_count": {"type": "integer", "minimum": 0},
        "low_count": {"type": "integer", "minimum": 0},
        "requires_rerun": {"type": "boolean"},
        "issues": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "severity": {
                        "type": "string",
                        "enum": ["Critical", "High", "Medium", "Low"],
                    },
                    "summary": {"type": "string"},
                    "category": {
                        "type": "string",
                        "enum": [
                            "execution",
                            "data_provenance",
                            "identification",
                            "manuscript_handoff",
                            "artifact_size",
                            "style",
                            "other",
                        ],
                    },
                    "transient": {"type": "boolean"},
                    "allows_draft": {"type": "boolean"},
                    "requires_new_data": {"type": "boolean"},
                    "requires_new_analysis": {"type": "boolean"},
                    "recommended_disposition": {
                        "type": "string",
                        "enum": [
                            "rerun_analysis",
                            "rerun_data",
                            "proceed_with_caveats",
                            "stop_for_attention",
                        ],
                    },
                },
                "required": ["severity", "summary"],
                "additionalProperties": False,
            },
        },
        "reasoning": {"type": "string"},
    },
    "required": [
        "critical_count",
        "high_count",
        "medium_count",
        "low_count",
        "requires_rerun",
        "issues",
        "reasoning",
    ],
    "additionalProperties": False,
}


REVIEW_TRIAGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "quality_score": {"type": "integer", "minimum": 0, "maximum": 100},
        "fatal_flaws_count": {"type": "integer", "minimum": 0},
        "requires_new_data": {"type": "boolean"},
        "requires_new_analysis": {"type": "boolean"},
        "revision_needed": {"type": "boolean"},
        "caveats": {"type": "array", "items": {"type": "string"}},
        "reasoning": {"type": "string"},
    },
    "required": [
        "quality_score",
        "fatal_flaws_count",
        "requires_new_data",
        "requires_new_analysis",
        "revision_needed",
        "caveats",
        "reasoning",
    ],
    "additionalProperties": False,
}
