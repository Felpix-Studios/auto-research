from types import SimpleNamespace

from auto_research.runners.anthropic_api import AnthropicAPIRunner
from auto_research.runners.openai_api import OpenAIAPIRunner


class FakeAnthropicMessages:
    def __init__(self, responses=None):
        self.responses = list(responses or [])

    def create(self, **kwargs):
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
