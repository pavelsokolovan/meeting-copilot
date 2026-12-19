from types import SimpleNamespace

import pytest

from copilot.llm.client import (
    AnthropicClient,
    Completion,
    LLMError,
    TextDelta,
)
from copilot.llm.prompts import LLMRequest


class _FakeStream:
    def __init__(self, *, error=None, message=None):
        self.error = error
        self.message = message or SimpleNamespace(
            stop_reason="end_turn",
            content=[SimpleNamespace(type="text")],
            usage=SimpleNamespace(
                input_tokens=12,
                output_tokens=7,
                cache_read_input_tokens=5,
                cache_creation_input_tokens=3,
            ),
        )

    async def __aenter__(self):
        if self.error is not None:
            raise self.error
        return self

    async def __aexit__(self, *_args):
        return None

    async def _text(self):
        yield "Hello"
        yield " there"

    @property
    def text_stream(self):
        return self._text()

    async def get_final_message(self):
        return self.message


class _FakeMessages:
    def __init__(self, stream):
        self._stream = stream
        self.request = None

    def stream(self, **request):
        self.request = request
        return self._stream


class _FakeSDK:
    def __init__(self, stream):
        self.messages = _FakeMessages(stream)
        self.constructor = None

    def AsyncAnthropic(self, **kwargs):
        self.constructor = kwargs
        client = SimpleNamespace(messages=self.messages, close=self._close)
        return client

    async def _close(self):
        return None


def _request():
    return LLMRequest("claude-haiku-5-5", 300, "Prompt", "Question")


@pytest.mark.asyncio
async def test_anthropic_request_contract_and_usage_mapping():
    sdk = _FakeSDK(_FakeStream())
    client = AnthropicClient("private-key", sdk_module=sdk)

    result = [item async for item in client.stream(_request())]

    assert result == [
        TextDelta("Hello"),
        TextDelta(" there"),
        Completion("end_turn", 12, 7, 5, 3),
    ]
    assert sdk.constructor["api_key"] == "private-key"
    assert sdk.constructor["max_retries"] == 0
    assert sdk.constructor["timeout"] == {"total": 10.0, "connect": 3.0}
    sent = sdk.messages.request
    assert sent["thinking"] == {"type": "disabled"}
    assert "temperature" not in sent
    assert "top_p" not in sent
    assert "top_k" not in sent
    assert sent["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert sent["messages"] == [{"role": "user", "content": "Question"}]
    await client.close()


@pytest.mark.asyncio
async def test_non_text_refusal_block_sets_refusal_stop_reason():
    sdk = _FakeSDK(
        _FakeStream(
            message=SimpleNamespace(
                stop_reason="end_turn",
                content=[SimpleNamespace(type="refusal")],
                usage=SimpleNamespace(),
            )
        )
    )
    client = AnthropicClient("key", sdk_module=sdk)

    result = [item async for item in client.stream(_request())]

    assert result == [TextDelta("Hello"), TextDelta(" there"), Completion("refusal")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status_code", "transient", "message"),
    [
        (
            401,
            False,
            "Anthropic rejected the API key. Open Settings and replace the "
            "Anthropic API key.",
        ),
        (429, True, "Claude is temporarily busy. Please try again."),
        (
            400,
            False,
            "Claude rejected the request. Open Settings and check the Claude "
            "model name.",
        ),
    ],
)
async def test_sdk_errors_are_mapped_to_safe_messages(
    status_code,
    transient,
    message,
):
    error = RuntimeError("sensitive server body")
    error.status_code = status_code
    sdk = _FakeSDK(_FakeStream(error=error))
    client = AnthropicClient("key", sdk_module=sdk)

    with pytest.raises(LLMError) as caught:
        _ = [item async for item in client.stream(_request())]

    assert caught.value.transient is transient
    assert caught.value.safe_message == message
    assert "sensitive server body" not in caught.value.safe_message


@pytest.mark.asyncio
async def test_sdk_error_log_does_not_include_exception_body(caplog):
    error = RuntimeError("private response body")
    error.status_code = 401
    client = AnthropicClient("private-key", sdk_module=_FakeSDK(_FakeStream(error=error)))

    with pytest.raises(LLMError):
        _ = [item async for item in client.stream(_request())]

    assert "private response body" not in caplog.text
    assert "private-key" not in caplog.text


@pytest.mark.asyncio
async def test_installed_anthropic_sdk_can_construct_adapter_without_network():
    pytest.importorskip("anthropic")
    client = AnthropicClient("not-a-real-key")

    await client.close()
