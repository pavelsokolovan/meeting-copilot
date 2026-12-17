import io
import json
from types import SimpleNamespace
import wave
from urllib.parse import parse_qs, urlsplit

import pytest

from copilot.stt.deepgram_clip import DeepgramClipError, DeepgramClipTranscriber


def settings(*, auto_detect=False):
    return SimpleNamespace(
        deepgram_url="wss://api.eu.deepgram.com/v1/listen",
        deepgram_model="nova-3",
        language="pl",
        auto_detect_language=auto_detect,
    )


class Response:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        pass

    def read(self):
        return json.dumps(self.body).encode()


@pytest.mark.asyncio
async def test_fixed_language_request_contains_wav_and_expected_parameters():
    captured = {}

    def open_request(request, *, timeout):
        captured["request"] = request
        captured["timeout"] = timeout
        return Response(
            {
                "results": {
                    "channels": [{"alternatives": [{"transcript": "hello"}]}]
                }
            }
        )

    sent = []
    transcriber = DeepgramClipTranscriber(
        settings(),
        "secret",
        opener=open_request,
        on_sent=lambda: sent.append(True),
    )

    text, language = await transcriber.transcribe_clip(b"\x01\x00" * 320)

    request = captured["request"]
    query = parse_qs(urlsplit(request.full_url).query)
    assert urlsplit(request.full_url).scheme == "https"
    assert query["model"] == ["nova-3"]
    assert query["language"] == ["pl"]
    assert query["smart_format"] == ["true"]
    assert query["punctuate"] == ["true"]
    assert query["mip_opt_out"] == ["true"]
    assert request.get_header("Content-type") == "audio/wav"
    assert request.get_header("Authorization") == "Token secret"
    assert captured["timeout"] == 10.0
    with wave.open(io.BytesIO(request.data), "rb") as wav:
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        assert wav.getframerate() == 16_000
        assert wav.getnframes() == 320
    assert sent == [True]
    assert (text, language) == ("hello", "pl")


@pytest.mark.asyncio
async def test_auto_detect_uses_hints_and_first_supported_language_only():
    opener = lambda *_args, **_kwargs: Response(
        {
            "results": {
                "channels": [
                    {
                        "alternatives": [
                            {
                                "transcript": "привіт",
                                "languages": ["de", "uk"],
                            }
                        ]
                    }
                ]
            }
        }
    )
    transcriber = DeepgramClipTranscriber(
        settings(auto_detect=True), "key", opener=opener
    )

    text, language = await transcriber.transcribe_clip(b"\0\0" * 320)

    query = parse_qs(urlsplit(transcriber.url()).query)
    assert query["language"] == ["multi"]
    assert query["language_hint"] == ["en", "pl", "ru", "uk"]
    assert (text, language) == ("привіт", "pl")


@pytest.mark.asyncio
async def test_empty_and_failed_results_are_handled():
    empty = DeepgramClipTranscriber(
        settings(),
        "key",
        opener=lambda *_args, **_kwargs: Response(
            {
                "results": {
                    "channels": [{"alternatives": [{"transcript": ""}]}]
                }
            }
        ),
    )
    assert await empty.transcribe_clip(b"\0\0" * 320) == ("", "pl")

    def timeout(*_args, **_kwargs):
        raise TimeoutError

    failed = DeepgramClipTranscriber(settings(), "key", opener=timeout)
    with pytest.raises(DeepgramClipError, match="Could not transcribe"):
        await failed.transcribe_clip(b"\0\0" * 320)
