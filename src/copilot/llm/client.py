"""Optional Anthropic streaming adapter with privacy-safe error mapping."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
import logging
from typing import Protocol

from .prompts import LLMRequest


_logger = logging.getLogger("copilot.llm")


@dataclass(frozen=True, slots=True)
class TextDelta:
    text: str


@dataclass(frozen=True, slots=True)
class Completion:
    stop_reason: str | None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


class LLMError(Exception):
    def __init__(self, kind: str, transient: bool, safe_message: str) -> None:
        super().__init__(safe_message)
        self.kind = kind
        self.transient = transient
        self.safe_message = safe_message


class LLMClient(Protocol):
    def stream(
        self,
        request: LLMRequest,
    ) -> AsyncIterator[TextDelta | Completion]: ...

    async def close(self) -> None: ...


def _status_code(error: Exception) -> int | None:
    status = getattr(error, "status_code", None)
    if isinstance(status, int):
        return status
    response = getattr(error, "response", None)
    status = getattr(response, "status_code", None)
    return status if isinstance(status, int) else None


def _error_code(error: Exception) -> str:
    body = getattr(error, "body", None)
    if not isinstance(body, Mapping):
        return ""
    details = body.get("error", body)
    if not isinstance(details, Mapping):
        return ""
    code = details.get("type") or details.get("code")
    return code if isinstance(code, str) else ""


def _map_error(error: Exception) -> LLMError:
    status = _status_code(error)
    class_name = type(error).__name__.casefold()
    code = _error_code(error).casefold()
    if (
        "timeout" in class_name
        or "connection" in class_name
        or isinstance(error, TimeoutError)
    ):
        return LLMError("connection", True, "Cannot reach Claude.")
    if (
        status == 402
        or "billing" in class_name
        or "spend" in class_name
        or "billing" in code
        or "spend" in code
    ):
        return LLMError(
            "billing",
            False,
            "Anthropic billing is unavailable or the spend limit was reached. "
            "Check your Anthropic account.",
        )
    if (
        status == 429
        or (status is not None and status >= 500)
        or "overloaded" in class_name
        or "overloaded" in code
    ):
        return LLMError("busy", True, "Claude is temporarily busy. Please try again.")
    if status == 401 or "authentication" in class_name or "unauthorized" in class_name:
        return LLMError(
            "authentication",
            False,
            "Anthropic rejected the API key. Open Settings and replace the "
            "Anthropic API key.",
        )
    if status == 403 or "permission" in class_name or "forbidden" in class_name:
        return LLMError(
            "permission",
            False,
            "The Anthropic API key does not have permission to use this model. "
            "Open Settings and replace the key.",
        )
    if (
        status in {400, 404}
        or "badrequest" in class_name
        or "notfound" in class_name
    ):
        return LLMError(
            "request",
            False,
            "Claude rejected the request. Open Settings and check the Claude "
            "model name.",
        )
    return LLMError(
        "unknown",
        False,
        "Claude could not complete the request. Please try again.",
    )


class AnthropicClient:
    """Adapt Anthropic's async streaming API to the provider-neutral contract."""

    def __init__(
        self,
        api_key: str,
        *,
        sdk_module=None,
        timeout_factory=None,
    ) -> None:
        if sdk_module is None:
            import anthropic as sdk_module
        if timeout_factory is None:
            timeout_factory = getattr(sdk_module, "Timeout", None)
            if timeout_factory is None:
                timeout_factory = lambda total, connect: {
                    "total": total,
                    "connect": connect,
                }

        self._client = sdk_module.AsyncAnthropic(
            api_key=api_key,
            max_retries=0,
            timeout=timeout_factory(10.0, connect=3.0),
        )

    async def stream(
        self,
        request: LLMRequest,
    ) -> AsyncIterator[TextDelta | Completion]:
        try:
            async with self._client.messages.stream(
                model=request.model,
                max_tokens=request.max_tokens,
                thinking={"type": "disabled"},
                system=[
                    {
                        "type": "text",
                        "text": request.system_prefix,
                        "cache_control": {"type": "ephemeral"},
                    }
                ],
                messages=[{"role": "user", "content": request.user_text}],
            ) as stream:
                async for text in stream.text_stream:
                    if text:
                        yield TextDelta(text)
                message = await stream.get_final_message()
            usage = getattr(message, "usage", None)
            content = getattr(message, "content", ())
            refused = any(
                getattr(block, "type", None) == "refusal" for block in content
            )
            yield Completion(
                stop_reason="refusal" if refused else getattr(message, "stop_reason", None),
                input_tokens=getattr(usage, "input_tokens", 0) or 0,
                output_tokens=getattr(usage, "output_tokens", 0) or 0,
                cache_read_tokens=getattr(usage, "cache_read_input_tokens", 0) or 0,
                cache_write_tokens=getattr(usage, "cache_creation_input_tokens", 0)
                or 0,
            )
        except LLMError:
            raise
        except Exception as exc:
            mapped = _map_error(exc)
            _logger.warning(
                "Anthropic request failed class=%s status=%s",
                type(exc).__name__,
                _status_code(exc),
            )
            raise mapped from exc

    async def close(self) -> None:
        await self._client.close()
