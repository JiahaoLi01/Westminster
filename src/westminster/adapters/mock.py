"""Deterministic mock adapter for fast unit & integration tests."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from typing import Any

from westminster.adapters.base import DeltaCallback, ProgressCallback, SeatAdapter, TurnResult
from westminster.models import Job, Seat

MockResponder = Callable[[Seat, str, dict[str, Any] | None], str]


class MockAdapter(SeatAdapter):
    """In-memory adapter recording received prompts and returning deterministic replies."""

    def __init__(self, responder: MockResponder | None = None) -> None:
        self._responder = responder
        self.calls: list[dict[str, Any]] = []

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
        on_progress: ProgressCallback | None = None,
    ) -> TurnResult:
        session_id = seat.external_session_id or f"mock_sess_{uuid.uuid4().hex[:8]}"
        turn_id = f"mock_turn_{len(self.calls) + 1}"
        self.calls.append(
            {
                "seat_name": seat.name,
                "session_id": session_id,
                "prompt": prompt,
                "system_instructions": system_instructions,
                "output_schema": output_schema,
            }
        )
        if self._responder:
            reply = self._responder(seat, prompt, output_schema)
        elif output_schema is not None:
            reply = json.dumps(
                {"choice": "赞成", "reason": f"{seat.name} 同意该提案。"},
                ensure_ascii=False,
            )
        else:
            reply = f"[{seat.name}] 已收到上下文并基于「{seat.responsibility}」发表意见（turn={turn_id}）。"

        if on_delta:
            res = on_delta(reply)
            if hasattr(res, "__await__"):
                await res

        return TurnResult(
            text=reply,
            external_session_id=session_id,
            external_turn_id=turn_id,
            status="completed",
        )
