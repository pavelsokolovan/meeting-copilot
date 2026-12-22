"""Bounded in-memory conversation context without provider dependencies."""

from collections import deque
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True, slots=True)
class ContextTurn:
    turn_id: int
    speaker: Literal["THEM", "ME"]
    text: str
    t_start: float
    t_end: float


class ConversationContext:
    """Keep recent turns and return a deterministic pre-question history."""

    def __init__(self, max_turns: int, max_chars: int = 4000) -> None:
        if max_turns < 0:
            raise ValueError("max_turns must be non-negative")
        if max_chars < 1:
            raise ValueError("max_chars must be positive")
        self.max_turns = max_turns
        self.max_chars = max_chars
        self._turns: deque[ContextTurn] = deque(maxlen=max_turns * 8 + 1)

    def add_turn(
        self,
        speaker: Literal["THEM", "ME"],
        text: str,
        t_start: float,
        t_end: float,
        *,
        turn_id: int | None = None,
    ) -> ContextTurn:
        if speaker not in {"THEM", "ME"}:
            raise ValueError(f"Unsupported speaker: {speaker}")
        if turn_id is None:
            turn_id = self._turns[-1].turn_id + 1 if self._turns else 1
        turn = ContextTurn(turn_id, speaker, text, t_start, t_end)
        self._turns.append(turn)
        return turn

    def history_before(
        self,
        turn_id: int,
        exclude_turn_ids: tuple[int, ...] = (),
        limit: int | None = None,
    ) -> tuple[ContextTurn, ...]:
        if limit is not None and limit < 0:
            raise ValueError("limit must be non-negative")
        selected = sorted(
            (
                turn
                for turn in self._turns
                if turn.turn_id < turn_id
                and turn.turn_id not in exclude_turn_ids
            ),
            key=lambda turn: turn.turn_id,
        )
        joined: list[ContextTurn] = []
        for turn in selected:
            if joined and joined[-1].speaker == turn.speaker == "ME":
                previous = joined[-1]
                joined[-1] = ContextTurn(
                    previous.turn_id,
                    "ME",
                    f"{previous.text} {turn.text}",
                    previous.t_start,
                    turn.t_end,
                )
            else:
                joined.append(turn)
        count = self.max_turns if limit is None else limit
        selected = joined[-count:] if count else []
        while selected and len(self.render(selected)) > self.max_chars:
            selected.pop(0)
        return tuple(selected)

    def recent_turns(self, limit: int) -> tuple[ContextTurn, ...]:
        if limit < 0:
            raise ValueError("limit must be non-negative")
        if limit == 0:
            return ()
        return tuple(sorted(self._turns, key=lambda turn: turn.turn_id)[-limit:])

    @staticmethod
    def render(turns: tuple[ContextTurn, ...] | list[ContextTurn]) -> str:
        return "\n".join(f"{turn.speaker}: {turn.text}" for turn in turns)

    def reset(self) -> None:
        self._turns.clear()
