"""Tests for live thought/tool streaming and one-click seat session reset."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from westminster.adapters.base import DeltaCallback, ProgressCallback, SeatAdapter, TurnResult
from westminster.engine import ParliamentEngine
from westminster.http_api import create_http_app
from westminster.models import Job, ProviderKind, Seat, TaskStatus


class _StreamingTestAdapter(SeatAdapter):
    def __init__(self) -> None:
        self.dropped: list[str] = []
        self.observed_during_run: list[dict[str, Any]] = []
        self._engine: ParliamentEngine | None = None

    def drop_session(self, session_id: str) -> None:
        self.dropped.append(session_id)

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
        if on_progress:
            on_progress("thought", "先看第一张图的高光分布。")
            on_progress("tool", "read_file: xin_2a_before_after.png")
            await asyncio.sleep(0.05)
            on_progress("text", "Shader 已达标，")
            await asyncio.sleep(0.4)
            on_progress("text", "建议封板。")
        if self._engine:
            runs = self._engine.store.list_turn_runs(self._meeting_id)
            if runs:
                self.observed_during_run.append(runs[-1].model_dump())
        return TurnResult(
            text="Shader 已达标，建议封板。",
            external_session_id=seat.external_session_id or "fresh-session-001",
            status="completed",
        )


def test_live_thought_and_tool_streaming_updates_fingerprint_and_turn_run(tmp_path: Path) -> None:
    adapter = _StreamingTestAdapter()
    eng = ParliamentEngine(data_dir=tmp_path, adapters={ProviderKind.ANTIGRAVITY: adapter})
    adapter._engine = eng
    job = eng.create_job("LookDev", str(tmp_path))
    eng.add_seat(job.job_id, "主美", "antigravity", "视觉终审")
    mtg = eng.start_meeting(job.job_id, "例会", "审图")
    adapter._meeting_id = mtg.meeting_id

    fp_before = eng.store.get_change_fingerprint(mtg.meeting_id)
    run = asyncio.run(eng.call_seat(mtg.meeting_id, "主美", instruction="请审图", wait=True))
    fp_after = eng.store.get_change_fingerprint(mtg.meeting_id)

    assert fp_after != fp_before
    assert run.status == TaskStatus.COMPLETED
    assert "先看第一张图的高光分布" in run.thinking_text
    assert "read_file: xin_2a_before_after.png" in run.thinking_text
    assert run.live_status == ""
    assert adapter.observed_during_run, "Expected live progress persisted while running"
    snap = adapter.observed_during_run[0]
    assert snap["status"] == "running"
    assert "read_file: xin_2a_before_after.png" in snap["thinking_text"]
    assert snap["live_status"] == "正在撰写发言…"


def test_reset_seat_session_clears_session_drops_cache_and_fails_wedged_runs(tmp_path: Path) -> None:
    adapter = _StreamingTestAdapter()
    eng = ParliamentEngine(data_dir=tmp_path, adapters={ProviderKind.ANTIGRAVITY: adapter})
    adapter._engine = eng
    job = eng.create_job("LookDev", str(tmp_path))
    seat = eng.add_seat(job.job_id, "主美", "antigravity", "视觉终审")
    mtg = eng.start_meeting(job.job_id, "例会", "审图")
    eng.store.update_seat_session(seat.seat_id, "old-bloated-session-xyz")

    # Simulate a stuck running turn
    stuck = eng.store.create_turn_run(mtg.meeting_id, eng.resolve_seat(job.job_id, "主美"), 1, "stuck")
    fp_before = eng.store.get_change_fingerprint(mtg.meeting_id)

    app = create_http_app(eng)
    client = TestClient(app)
    resp = client.post(
        f"/api/jobs/{job.job_id}/seats/主美/reset-session",
        json={"meeting_id": mtg.meeting_id},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["previous_session_id"] == "old-bloated-session-xyz"
    assert body["seat"]["external_session_id"] is None
    assert body["cleared_running_turns"] == 1
    assert adapter.dropped == ["old-bloated-session-xyz"]

    updated_run = eng.store.get_turn_run(stuck.task_id)
    assert updated_run is not None
    assert updated_run.status == TaskStatus.FAILED
    assert eng.store.get_change_fingerprint(mtg.meeting_id) != fp_before
