"""Base interface for all Westminster seat runtime adapters."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from westminster.models import Job, Seat

DeltaCallback = Callable[[str], Awaitable[None] | None]


@dataclass
class TurnResult:
    text: str
    external_session_id: str | None = None
    external_turn_id: str | None = None
    status: str = "completed"
    waiting_human: bool = False
    usage: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)


class SeatAdapter(ABC):
    """Protocol-agnostic runtime adapter for executing a turn on a Westminster seat."""

    @abstractmethod
    async def send_turn(
        self,
        *,
        job: Job,
        seat: Seat,
        all_seats: list[Seat],
        prompt: str,
        system_instructions: str,
        output_schema: dict[str, Any] | None = None,
        on_delta: DeltaCallback | None = None,
    ) -> TurnResult:
        """Send a turn prompt to the seat and wait for completion."""

    async def close(self) -> None:
        """Cleanly shut down any managed background subprocesses."""
        return None
