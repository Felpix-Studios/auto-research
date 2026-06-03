"""Anthropic Messages API runner."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from auto_research.runners.api_base import DirectAPIRunner
from auto_research.runners.base import ProviderMode, RunnerProfile, RunnerResult
from auto_research.runners.common import result_from_text
from auto_research.usage_accounting import BillingMode, CostKind, account_usage


class AnthropicAPIRunner(DirectAPIRunner):
    def __init__(self, **kwargs: Any) -> None:
        client = kwargs.pop("client", None)
        super().__init__(
            provider=ProviderMode.ANTHROPIC_API,
            default_model=kwargs.pop("default_model", None)
            or os.environ.get("AUTO_RESEARCH_ANTHROPIC_MODEL", "claude-sonnet-4-6"),
            **kwargs,
        )
        self._client = client

    def _client_instance(self) -> Any:
        if self._client is not None:
            return self._client
        try:
            import anthropic
        except ImportError as e:
            raise RuntimeError("anthropic package is required for anthropic_api mode") from e
        self._client = anthropic.Anthropic(api_key=self.api_key or None)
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
        messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
        tool_defs = [_anthropic_tool_schema(defn) for defn in tools.definitions]
        text_parts: list[str] = []
        events: list[dict[str, Any]] = []
        input_tokens = output_tokens = cache_read_tokens = cache_creation_tokens = web_search_requests = tool_calls = 0
        t0 = time.time()
        for _turn in range(20):
            response = client.messages.create(
                model=profile.model or self.default_model,
                max_tokens=8192,
                system=_system_content(profile),
                messages=messages,
                tools=tool_defs,
            )
            events.append(_dump_obj(response))
            usage = getattr(response, "usage", None)
            if usage is not None:
                input_tokens += int(getattr(usage, "input_tokens", 0) or 0)
                output_tokens += int(getattr(usage, "output_tokens", 0) or 0)
                cache_read_tokens += int(getattr(usage, "cache_read_input_tokens", 0) or 0)
                cache_creation_tokens += int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
                server_tool_use = getattr(usage, "server_tool_use", None) or {}
                web_search_requests += int(_get(server_tool_use, "web_search_requests") or 0)
            content = list(getattr(response, "content", []) or [])
            messages.append({"role": "assistant", "content": [_block_to_param(block) for block in content]})
            tool_results: list[dict[str, Any]] = []
            for block in content:
                block_type = _get(block, "type")
                if block_type == "text":
                    text = str(_get(block, "text") or "")
                    if text:
                        text_parts.append(text)
                elif block_type == "tool_use":
                    tool_calls += 1
                    name = str(_get(block, "name") or "")
                    tool_input = _get(block, "input") or {}
                    if not isinstance(tool_input, dict):
                        tool_input = {}
                    result = tools.run(name, tool_input)
                    tool_results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": str(_get(block, "id") or ""),
                            "content": result.as_text(),
                            "is_error": not result.ok,
                        }
                    )
            if not tool_results:
                break
            messages.append({"role": "user", "content": tool_results})
        final_text = "\n".join(part for part in text_parts if part).strip()
        accounting = account_usage(
            provider=self.provider,
            model=profile.model or self.default_model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_creation_tokens=cache_creation_tokens,
            web_search_requests=web_search_requests,
            cost_kind=CostKind.CALCULATED_API.value,
            billing_mode=BillingMode.API_KEY.value,
            source="anthropic_api.messages.usage",
            raw_usage={
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cache_read_input_tokens": cache_read_tokens,
                "cache_creation_input_tokens": cache_creation_tokens,
                "web_search_requests": web_search_requests,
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


def _system_prompt(profile: RunnerProfile) -> str:
    base = (
        "You are an autonomous research workflow runner inside AutoResearch. "
        "Use tools to read and write only the current workspace. "
        "Never reveal or request API keys. Keep chat output short and put substantive work in files."
    )
    if profile.system_prompt:
        return profile.system_prompt + "\n\n" + base
    return base


def _system_content(profile: RunnerProfile) -> str | list[dict[str, Any]]:
    text = _system_prompt(profile)
    if os.environ.get("AUTO_RESEARCH_ANTHROPIC_PROMPT_CACHE", "1").strip().lower() in {
        "0",
        "false",
        "no",
        "off",
    }:
        return text
    return [
        {
            "type": "text",
            "text": text,
            "cache_control": {"type": "ephemeral"},
        }
    ]


def _anthropic_tool_schema(defn: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": defn["name"],
        "description": defn.get("description", ""),
        "input_schema": defn.get("parameters") or {"type": "object"},
    }


def _block_to_param(block: Any) -> dict[str, Any]:
    if isinstance(block, dict):
        return block
    data = _dump_obj(block)
    return data if isinstance(data, dict) else {"type": "text", "text": str(block)}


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
