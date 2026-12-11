"""Lazy-import-safe answer generation contracts and helpers."""

from .context import ContextTurn, ConversationContext
from .session_context import ContextDocument, SessionContext, SessionContextError

__all__ = [
    "ContextDocument",
    "ContextTurn",
    "ConversationContext",
    "SessionContext",
    "SessionContextError",
]
