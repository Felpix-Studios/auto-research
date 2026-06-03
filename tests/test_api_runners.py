from types import SimpleNamespace

import pytest

from auto_research.runners.anthropic_api import AnthropicAPIRunner
from auto_research.runners.openai_api import OpenAIAPIRunner


class FakeAnthropicMessages:
    def __init__(self, responses=None):
        self.responses = list(responses or [])
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.responses:
            return self.responses.pop(0)
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text='{"ok": true}')],
            usage=SimpleNamespace(input_tokens=3, output_tokens=4),
        )


class FakeAnthropicClient:
    def __init__(self, responses=None):
        self.messages = FakeAnthropicMessages(responses)


def test_anthropic_runner_parses_text_json(tmp_path):
    runner = AnthropicAPIRunner(client=FakeAnthropicClient())
    data = runner.run_json("return ok", tmp_path, {"type": "object", "properties": {"ok": {"type": "boolean"}}})
    assert data == {"ok": True}


def test_anthropic_runner_executes_tool_loop(tmp_path):
    client = FakeAnthropicClient(
        [
            SimpleNamespace(
                content=[
                    SimpleNamespace(
                        type="tool_use",
                        id="toolu_1",
                        name="write_file",
                        input={"path": "quality_reports/test.md", "content": "hello", "overwrite": True},
                    )
                ],
                usage=SimpleNamespace(input_tokens=1, output_tokens=1),
            ),
            SimpleNamespace(
                content=[SimpleNamespace(type="text", text="done")],
                usage=SimpleNamespace(input_tokens=1, output_tokens=1),
            ),
        ]
    )
    runner = AnthropicAPIRunner(client=client)
    result = runner.run("write a report", tmp_path)
    assert result.exit_code == 0
    assert (tmp_path / "quality_reports" / "test.md").read_text() == "hello"


def test_anthropic_runner_calculates_api_rate_cost(tmp_path):
    client = FakeAnthropicClient(
        [
            SimpleNamespace(
                content=[SimpleNamespace(type="text", text="done")],
                usage=SimpleNamespace(
                    input_tokens=1_000_000,
                    output_tokens=1_000_000,
                    cache_read_input_tokens=100_000,
                    cache_creation_input_tokens=100_000,
                ),
            )
        ]
    )
    runner = AnthropicAPIRunner(client=client, default_model="claude-sonnet-4-6")
    result = runner.run("write a report", tmp_path)

    assert result.cost_kind == "calculated_api"
    assert result.billing_mode == "api_key"
    assert result.cost_usd == result.api_rate_estimate_usd
    assert result.cost_usd == pytest.approx(800_000 * 3 / 1_000_000 + 1_000_000 * 15 / 1_000_000 + 0.03 + 0.375)
    assert result.cache_read_tokens == 100_000
    assert result.cache_creation_tokens == 100_000


def test_anthropic_runner_caches_stable_tools_and_system_prefix(tmp_path):
    client = FakeAnthropicClient()
    runner = AnthropicAPIRunner(client=client)

    result = runner.run("write a report", tmp_path)

    assert result.exit_code == 0
    call = client.messages.calls[0]
    assert isinstance(call["system"], list)
    assert call["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "AutoResearch" in call["system"][0]["text"]
    assert "write a report" in call["messages"][0]["content"]
    assert "cache_control" not in call["messages"][0]
    assert call["tools"]


def test_anthropic_prompt_cache_can_be_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTO_RESEARCH_ANTHROPIC_PROMPT_CACHE", "0")
    client = FakeAnthropicClient()
    runner = AnthropicAPIRunner(client=client)

    result = runner.run("write a report", tmp_path)

    assert result.exit_code == 0
    assert isinstance(client.messages.calls[0]["system"], str)


class FakeResponses:
    def __init__(self, responses=None):
        self.responses = list(responses or [])
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.responses:
            return self.responses.pop(0)
        return SimpleNamespace(
            id="resp_1",
            output_text='{"ok": true}',
            output=[],
            usage=SimpleNamespace(
                input_tokens=5,
                output_tokens=6,
                input_tokens_details=SimpleNamespace(cached_tokens=0),
            ),
        )


class FakeOpenAIClient:
    def __init__(self, responses=None):
        self.responses = FakeResponses(responses)


def test_openai_runner_parses_text_json(tmp_path):
    runner = OpenAIAPIRunner(client=FakeOpenAIClient())
    data = runner.run_json("return ok", tmp_path, {"type": "object", "properties": {"ok": {"type": "boolean"}}})
    assert data == {"ok": True}


def test_openai_runner_executes_tool_loop(tmp_path):
    client = FakeOpenAIClient(
        [
            SimpleNamespace(
                id="resp_1",
                output_text="",
                output=[
                    SimpleNamespace(
                        type="function_call",
                        name="write_file",
                        call_id="call_1",
                        arguments='{"path":"quality_reports/test.md","content":"hello","overwrite":true}',
                    )
                ],
                usage=SimpleNamespace(input_tokens=1, output_tokens=1, input_tokens_details={}),
            ),
            SimpleNamespace(
                id="resp_2",
                output_text="done",
                output=[],
                usage=SimpleNamespace(input_tokens=1, output_tokens=1, input_tokens_details={}),
            ),
        ]
    )
    runner = OpenAIAPIRunner(client=client)
    result = runner.run("write a report", tmp_path)
    assert result.exit_code == 0
    assert (tmp_path / "quality_reports" / "test.md").read_text() == "hello"


def test_openai_runner_calculates_api_rate_cost_with_cached_and_reasoning(tmp_path):
    client = FakeOpenAIClient(
        [
            SimpleNamespace(
                id="resp_1",
                output_text="done",
                output=[],
                usage=SimpleNamespace(
                    input_tokens=100_000,
                    output_tokens=10_000,
                    input_tokens_details=SimpleNamespace(cached_tokens=20_000),
                    output_tokens_details=SimpleNamespace(reasoning_tokens=4_000),
                ),
            )
        ]
    )
    runner = OpenAIAPIRunner(client=client, default_model="gpt-5.4")
    result = runner.run("write a report", tmp_path)

    assert result.cost_kind == "calculated_api"
    assert result.billing_mode == "api_key"
    assert result.reasoning_output_tokens == 4_000
    assert result.cost_usd == pytest.approx(80_000 * 2.5 / 1_000_000 + 20_000 * 0.25 / 1_000_000 + 10_000 * 15 / 1_000_000)
    assert result.model_usage["gpt-5.4"]["reasoningOutputTokens"] == 4_000


def test_openai_runner_uses_low_reasoning_effort(tmp_path):
    client = FakeOpenAIClient()
    runner = OpenAIAPIRunner(
        client=client,
        plugin_model="gpt-5.5",
        reasoning_efforts={"plugin_skill": "low"},
    )
    result = runner.run("write a report", tmp_path, profile="plugin_skill")
    assert result.exit_code == 0
    call = client.responses.calls[0]
    assert call["model"] == "gpt-5.5"
    assert call["reasoning"] == {"effort": "low"}


def test_openai_runner_uses_high_reasoning_for_medium_analysis(tmp_path):
    client = FakeOpenAIClient()
    runner = OpenAIAPIRunner(
        client=client,
        analysis_model="gpt-5.5",
        reasoning_efforts={"plugin_skill": "medium", "plugin_analysis": "high"},
    )
    result = runner.run("analyze", tmp_path, profile="plugin_analysis")
    assert result.exit_code == 0
    call = client.responses.calls[0]
    assert call["model"] == "gpt-5.5"
    assert call["reasoning"] == {"effort": "high"}


def test_openai_runner_preserves_model_override_with_high_effort(tmp_path):
    client = FakeOpenAIClient()
    runner = OpenAIAPIRunner(
        client=client,
        plugin_model="custom-openai-model",
        reasoning_efforts={"plugin_skill": "high"},
    )
    result = runner.run("write", tmp_path, profile="plugin_skill")
    assert result.exit_code == 0
    call = client.responses.calls[0]
    assert call["model"] == "custom-openai-model"
    assert call["reasoning"] == {"effort": "high"}
