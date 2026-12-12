"""Session-scoped reference material held only in memory."""

from dataclasses import dataclass
from pathlib import Path


MAX_CONTEXT_CHARS = 40_000
_SUPPORTED_SUFFIXES = {".txt", ".md"}


class SessionContextError(ValueError):
    """An actionable error while adding material to a session."""


@dataclass(frozen=True, slots=True)
class ContextDocument:
    name: str
    text: str


class SessionContext:
    """Keep user-selected documents in memory for the current session."""

    def __init__(self) -> None:
        self._documents: list[ContextDocument] = []
        self._size_chars = 0

    @property
    def size_chars(self) -> int:
        return self._size_chars

    def add_file(self, path: Path) -> None:
        file_path = Path(path)
        name = file_path.name
        if file_path.suffix.lower() not in _SUPPORTED_SUFFIXES:
            raise SessionContextError(
                f"{name}: unsupported file type; paste the text instead."
            )
        try:
            text = file_path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError) as exc:
            raise SessionContextError(f"{name}: could not read UTF-8 text.") from exc
        self._add(name, text)

    def add_text(self, text: str, name: str = "pasted") -> None:
        self._add(name, text)

    def _add(self, name: str, text: str) -> None:
        if not text.strip():
            raise SessionContextError(f"{name}: text is empty.")
        new_size = self._size_chars + len(text)
        if new_size > MAX_CONTEXT_CHARS:
            raise SessionContextError(
                f"{name}: adding {len(text)} characters would exceed the "
                f"{MAX_CONTEXT_CHARS}-character session context limit "
                f"(currently {self._size_chars})."
            )
        self._documents.append(ContextDocument(name, text))
        self._size_chars = new_size

    def clear(self) -> None:
        self._documents.clear()
        self._size_chars = 0

    def remove(self, index: int) -> ContextDocument:
        if not 0 <= index < len(self._documents):
            raise IndexError("session context document index is out of range")
        document = self._documents.pop(index)
        self._size_chars -= len(document.text)
        return document

    def documents(self) -> tuple[ContextDocument, ...]:
        return tuple(self._documents)
