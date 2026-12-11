"""Load static mode prompts and build deterministic Anthropic requests."""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ..events import QuestionDetected
from .context import ContextTurn
from .session_context import ContextDocument


Mode = Literal[
    "meeting_copilot",
    "sales",
    "language_helper",
    "interview_practice",
    "notes",
]
_LANGUAGE_NAMES = {
    "pl": "Polish",
    "en": "English",
    "ru": "Russian",
    "uk": "Ukrainian",
}


class PromptError(ValueError):
    """A missing or invalid mode prompt."""


@dataclass(frozen=True, slots=True)
class ModePrompt:
    mode: Mode
    text: str


@dataclass(frozen=True, slots=True)
class LLMRequest:
    model: str
    max_tokens: int
    system_prefix: str
    user_text: str


def load_prompt(config_path: str | Path, mode: Mode) -> ModePrompt:
    path = Path(config_path).resolve().parent / "prompts" / f"{mode}.md"
    try:
        text = path.read_text(encoding="utf-8-sig").strip()
    except OSError as exc:
        raise PromptError(f"Could not read mode prompt: {path}") from exc
    except UnicodeError as exc:
        raise PromptError(f"Mode prompt is not valid UTF-8: {path}") from exc
    if not text:
        raise PromptError(f"Mode prompt is empty: {path}")
    return ModePrompt(mode=mode, text=text)


def _neutralize(text: str) -> str:
    return text.replace("<", "&lt;").replace(">", "&gt;")


def _attribute_text(text: str) -> str:
    return _neutralize(text).replace('"', "&quot;")


def build_request(
    *,
    prompt: ModePrompt,
    model: str,
    max_tokens: int,
    documents: tuple[ContextDocument, ...],
    history: tuple[ContextTurn, ...],
    question: QuestionDetected,
    user_language: str = "en",
    style: Literal["same", "shorter", "longer"] = "same",
) -> LLMRequest:
    prefix = prompt.text
    if documents:
        rendered_documents = "\n\n".join(
            f'<document name="{_attribute_text(document.name)}">'
            f"\n{_neutralize(document.text)}\n</document>"
            for document in documents
        )
        prefix = f"{prefix}\n\n{rendered_documents}"

    pieces: list[str] = []
    if history:
        conversation = "\n".join(
            f"{turn.speaker}: {_neutralize(turn.text)}" for turn in history
        )
        pieces.extend(("<conversation>", conversation, "</conversation>"))
    pieces.append(
        f'<question lang="{_neutralize(question.lang)}">'
        f"{_neutralize(question.text)}</question>"
    )

    if prompt.mode == "language_helper":
        call_language = _LANGUAGE_NAMES.get(question.lang, question.lang)
        target_language = _LANGUAGE_NAMES.get(user_language, user_language)
        if user_language == question.lang:
            pieces.append(f"Suggest the reply in {call_language}.")
        else:
            pieces.append(
                f"Translate the question into {target_language}. "
                f"Suggest the reply in {call_language}."
            )
    else:
        call_language = _LANGUAGE_NAMES.get(question.lang, question.lang)
        pieces.append(f"Answer in {call_language}.")

    request_tokens = max_tokens
    if style == "shorter":
        pieces.append("At most 2 bullets, 25 words.")
    elif style == "longer":
        pieces.append("Up to 6 bullets, 150 words.")
        request_tokens *= 2

    return LLMRequest(
        model=model,
        max_tokens=request_tokens,
        system_prefix=prefix,
        user_text="\n".join(pieces),
    )
