"""JSON extraction helpers for legacy Claude text outputs."""

from __future__ import annotations

import json
import re
from typing import Any

_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL | re.IGNORECASE)


def strip_json_fence(text: str) -> str:
    match = _FENCE_RE.match(text.strip())
    return match.group(1).strip() if match else text.strip()


def extract_first_json_object(text: str) -> dict[str, Any]:
    """Decode the first complete JSON object in text.

    This deliberately avoids a greedy ``{.*}`` regex, which breaks when Claude's
    stream contains the same JSON in both assistant text and the final result.
    """
    text = strip_json_fence(text)
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(text):
        if ch != "{":
            continue
        try:
            value, _end = decoder.raw_decode(text[idx:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    raise ValueError("no JSON object found in response")

