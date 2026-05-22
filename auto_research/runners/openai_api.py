"""OpenAI Responses API runner."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from auto_research.runners.api_base import DirectAPIRunner
from auto_research.runners.base import ProviderMode, RunnerProfile, RunnerResult
from auto_research.runners.common import result_from_text
from auto_research.usage_accounting import BillingMode, CostKind, account_usage


class OpenAIAPIRunner(DirectAPIRunner):
    def __init__(self, *, reasoning_effort: str | None = None, **kwargs: Any) -> None:
        client = kwargs.pop("client", None)
        super().__init__(
            provider=ProviderMode.OPENAI_API,
            default_model=kwargs.pop("default_model", None)
            or os.environ.get("AUTO_RESEARCH_OPENAI_MODEL", "gpt-5.5"),
            **kwargs,
        )
        self.reasoning_effort = reasoning_effort or os.environ.get("AUTO_RESEARCH_OPENAI_REASONING", "medium")
        self._client = client

    def _client_instance(self) -> Any:
        if self._client is not None:
            return self._client
        try:
            from openai import OpenAI
        except ImportError as e:
            raise RuntimeError("openai package is required for openai_api mode") from e
        self._client = OpenAI(api_key=self.api_key or None)
        return self._client

    def _complete(
        self,
        prompt: str,
        workspace: Path,
        *,
        profile: RunnerProfile,
        timeout_s: int | None,
        trace_path: str | None,
    ) -> RunnerResult:
        del timeout_s
        client = self._client_instance()
        tools = self._tools(workspace)
        input_items: list[dict[str, Any] | str] = [
            {
                "role": "user",
                "content": [{"type": "input_text", "text": prompt}],
            }
        ]
        previous_response_id: str | None = None
        text_parts: list[str] = []
        events: list[dict[str, Any]] = []
        input_tokens = output_tokens = cached_tokens = reasoning_tokens = tool_calls = 0
        t0 = time.time()
        for _turn in range(20):
            kwargs: dict[str, Any] = {
                "model": profile.model or self.default_model,
                "instructions": _instructions(profile),
                "tools": tools.definitions,
                "input": input_items,
            }
            if previous_response_id:
                kwargs["previous_response_id"] = previous_response_id
            effort = profile.reasoning_effort or self.reasoning_effort
            if effort:
                kwargs["reasoning"] = {"effort": effort}
            response = client.responses.create(**kwargs)
            events.append(_dump_obj(response))
            previous_response_id = str(_get(response, "id") or previous_response_id or "")
            usage = _get(response, "usage")
            if usage is not None:
                input_tokens += int(_get(usage, "input_tokens") or 0)
                output_tokens += int(_get(usage, "output_tokens") or 0)
                details = _get(usage, "input_tokens_details") or {}
                cached_tokens += int(_get(details, "cached_tokens") or 0)
                output_details = _get(usage, "output_tokens_details") or {}
                reasoning_tokens += int(_get(output_details, "reasoning_tokens") or 0)
            output_text = str(_get(response, "output_text") or "")
            if output_text:
                text_parts.append(output_text)
            calls = _function_calls(response)
            if not calls:
                break
            output_items: list[dict[str, Any]] = []
            for call in calls:
                tool_calls += 1
                name = str(_get(call, "name") or "")
                call_id = str(_get(call, "call_id") or _get(call, "id") or "")
                args_raw = _get(call, "arguments") or "{}"
                try:
                    args = json.loads(args_raw) if isinstance(args_raw, str) else dict(args_raw)
                except Exception:
                    args = {}
                tool_result = tools.run(name, args)
                output_items.append(
                    {
                        "type": "function_call_output",
                        "call_id": call_id,
                        "output": tool_result.as_text(),
                    }
                )
            input_items = output_items
        final_text = "\n".join(part for part in text_parts if part).strip()
        accounting = account_usage(
            provider=self.provider,
            model=profile.model or self.default_model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cached_tokens,
            reasoning_output_tokens=reasoning_tokens,
            cost_kind=CostKind.CALCULATED_API.value,
            billing_mode=BillingMode.API_KEY.value,
            source="openai_api.responses.usage",
            raw_usage={
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cached_tokens": cached_tokens,
                "reasoning_output_tokens": reasoning_tokens,
                "tool_calls": tool_calls,
            },
        )
        return result_from_text(
            provider=self.provider,
            text=final_text,
            profile=profile,
            duration_s=time.time() - t0,
            cost_usd=accounting.cost_usd,
            tokens_in=accounting.tokens_in,
            tokens_out=accounting.tokens_out,
            cache_read_tokens=accounting.cache_read_tokens,
            cache_creation_tokens=accounting.cache_creation_tokens,
            reasoning_output_tokens=accounting.reasoning_output_tokens,
            web_search_requests=accounting.web_search_requests,
            cost_kind=accounting.cost_kind,
            billing_mode=accounting.billing_mode,
            api_rate_estimate_usd=accounting.api_rate_estimate_usd,
            provider_reported_cost_usd=accounting.provider_reported_cost_usd,
            model_usage=accounting.model_usage,
            raw_model_usage=accounting.raw_model_usage,
            price_source=accounting.price_source,
            price_source_url=accounting.price_source_url,
            price_checked_at=accounting.price_checked_at,
            all_events=events,
            trace_path=trace_path,
        )


def _instructions(profile: RunnerProfile) -> str:
    base = (
        "You are an autonomous research workflow runner inside AutoResearch. "
        "Use the provided tools to read and write only the current workspace. "
        "Never reveal or request API keys. Keep final chat output concise and write substantive artifacts to files."
    )
    if profile.system_prompt:
        return profile.system_prompt + "\n\n" + base
    return base


def _function_calls(response: Any) -> list[Any]:
    calls: list[Any] = []
    for item in list(_get(response, "output") or []):
        if _get(item, "type") == "function_call":
            calls.append(item)
    return calls


def _dump_obj(obj: Any) -> Any:
    if isinstance(obj, dict):
        return obj
    if hasattr(obj, "model_dump"):
        return obj.model_dump()
    if hasattr(obj, "dict"):
        return obj.dict()
    if hasattr(obj, "__dict__"):
        return dict(obj.__dict__)
    return {"value": str(obj)}


def _get(obj: Any, key: str) -> Any:
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)
