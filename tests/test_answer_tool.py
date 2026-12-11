from argparse import Namespace

import pytest

import tools.answer as answer_tool
from copilot.llm.client import Completion, LLMError, TextDelta
from copilot.llm.prompts import ModePrompt


class FakeClient:
    def __init__(self, *, failure=False):
        self.failure = failure
        self.closed = False
        self.requests = []

    def stream(self, request):
        self.requests.append(request)

        async def generate():
            if self.failure:
                raise LLMError("busy", True, "Claude is busy.")
            yield TextDelta("A short answer.")
            yield Completion("end_turn", 10, 4)

        return generate()

    async def close(self):
        self.closed = True


def _args(**overrides):
    values = {
        "config": answer_tool.ROOT / "config.toml",
        "text": ["Earlier detail", "What is the plan?"],
        "wav": None,
        "live": False,
        "language": "en",
        "mode": None,
        "backend": None,
        "model": None,
        "context_file": [],
        "context_text": ["Plan costs $25."],
        "realtime": False,
    }
    values.update(overrides)
    return Namespace(**values)


@pytest.mark.asyncio
async def test_typed_question_streams_and_closes_client(monkeypatch, capsys):
    client = FakeClient()
    monkeypatch.setattr(answer_tool, "get_anthropic_api_key", lambda _path: "test-key")
    monkeypatch.setattr(answer_tool, "AnthropicClient", lambda _key: client)
    monkeypatch.setattr(
        answer_tool,
        "load_prompt",
        lambda _path, mode: ModePrompt(mode, "Answer using notes."),
    )
    monkeypatch.setattr(answer_tool, "setup_logging", lambda: None)

    result = await answer_tool.run(_args())

    output = capsys.readouterr().out
    assert result == 0
    assert "mode=meeting_copilot" in output
    assert "Text and supplied context are sent to Anthropic." in output
    assert "A short answer." in output
    assert "Earlier detail" in client.requests[0].user_text
    assert "Plan costs $25." not in client.requests[0].user_text
    assert "Plan costs $25." in client.requests[0].system_prefix
    assert client.closed


@pytest.mark.asyncio
async def test_request_error_returns_exit_code_two(monkeypatch, capsys):
    client = FakeClient(failure=True)
    monkeypatch.setattr(answer_tool, "get_anthropic_api_key", lambda _path: "test-key")
    monkeypatch.setattr(answer_tool, "AnthropicClient", lambda _key: client)
    monkeypatch.setattr(
        answer_tool,
        "load_prompt",
        lambda *_args: ModePrompt("sales", "Answer using notes."),
    )
    monkeypatch.setattr(answer_tool, "setup_logging", lambda: None)

    result = await answer_tool.run(_args(text=["What is the plan?"]))

    assert result == 2
    assert "LLM error: Claude is busy." in capsys.readouterr().err
    assert client.closed


@pytest.mark.asyncio
async def test_missing_key_disables_llm_and_returns_two(monkeypatch, capsys):
    monkeypatch.setattr(answer_tool, "get_anthropic_api_key", lambda _path: None)

    result = await answer_tool.run(_args())

    output = capsys.readouterr()
    assert result == 2
    assert "LLM disabled: ANTHROPIC_API_KEY is missing." in output.err
