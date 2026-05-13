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

