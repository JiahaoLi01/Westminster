"""Human seat adapter — preserves human voice and weighted voting without heavy UI."""

from __future__ import annotations

from typing import Any

from westminster.adapters.base import DeltaCallback, ProgressCallback, SeatAdapter, TurnResult
from westminster.models import Job, Seat


class HumanAdapter(SeatAdapter):
    """Parks a turn for human speech when explicitly called in a round."""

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
        return TurnResult(
            text=(
                f"已轮到人类席位【{seat.name}】（投票权重 {seat.vote_weight:g}）发言。"
                "请通过议长调用 `human_speak` 或在终端执行 `westminster say` 提交人类意见。"
            ),
            status="waiting_human",
            waiting_human=True,
        )
