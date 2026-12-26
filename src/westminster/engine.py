"""Core ParliamentEngine orchestrating jobs, seats, meetings, routing, callbacks, and weighted voting."""

from __future__ import annotations

from datetime import datetime, timezone
import asyncio
import json
import os
import re
from pathlib import Path
from typing import Any

from westminster.adapters.antigravity import AntigravityAcpAdapter
from westminster.adapters.base import DeltaCallback, SeatAdapter
from westminster.adapters.codex import CodexAppServerAdapter
from westminster.adapters.human import HumanAdapter
from westminster.adapters.mock import MockAdapter
from westminster.callbacks import CallbackBus
from westminster.models import (
    CallbackSubscription,
    DeliveryMode,
    Job,
    Meeting,
    MeetingEvent,
    Motion,
    ProviderKind,
    RoutingRule,
    Seat,
    TaskStatus,
    TurnRun,
    VoteRecord,
    VoteTally,
)
from westminster.router import (
    build_role_system_instructions,
    build_turn_prompt,
    filter_events_for_seat,
)
from westminster.store import WestminsterStore

ABSTAIN_CHOICES = {"弃权", "abstain", "Abstain", "ABSTAIN"}


def default_data_dir() -> Path:
    env_dir = os.environ.get("WESTMINSTER_DATA_DIR")
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return (Path.home() / ".westminster").resolve()


def _parse_vote_json(raw_text: str, allowed_options: list[str]) -> tuple[str, str]:
    """Extract (choice, reason) robustly from an AI vote response."""
    text = raw_text.strip()
    # Strip markdown code fence if present
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
    candidate = fenced.group(1) if fenced else text
    try:
        data = json.loads(candidate)
        if isinstance(data, dict):
            choice = str(data.get("choice", "")).strip()
            reason = str(data.get("reason", "")).strip()
            if choice in allowed_options:
                return choice, reason
    except json.JSONDecodeError:
        pass

    # Fallback: try matching any JSON object inside text
    brace = re.search(r"\{.*\}", text, flags=re.DOTALL)
    if brace:
        try:
            data = json.loads(brace.group(0))
            if isinstance(data, dict):
                choice = str(data.get("choice", "")).strip()
                reason = str(data.get("reason", "")).strip()
                if choice in allowed_options:
                    return choice, reason
        except json.JSONDecodeError:
            pass

    # Final fallback: check which option appears first in text
    for opt in allowed_options:
        if opt in text:
            return opt, text[:300]

    # If nothing matched and an abstain option exists, default safely to abstain
    for opt in allowed_options:
        if opt in ABSTAIN_CHOICES:
            return opt, f"(无法解析明确选项，按弃权处理) {text[:240]}"
    return allowed_options[0], f"(回退选项) {text[:240]}"


class ParliamentEngine:
    """Central Westminster coordinator."""

    def __init__(
        self,
        data_dir: str | Path | None = None,
        *,
        adapters: dict[ProviderKind, SeatAdapter] | None = None,
    ) -> None:
        self.store = WestminsterStore(data_dir or default_data_dir())
        self.callbacks = CallbackBus(self.store)
        self.adapters: dict[ProviderKind, SeatAdapter] = adapters or {
            ProviderKind.CODEX: CodexAppServerAdapter(),
            ProviderKind.ANTIGRAVITY: AntigravityAcpAdapter(),
            ProviderKind.HUMAN: HumanAdapter(),
            ProviderKind.MOCK: MockAdapter(),
        }
        self._bg_tasks: dict[str, asyncio.Task[TurnRun]] = {}

    async def close(self) -> None:
        pending = [task for task in list(self._bg_tasks.values()) if not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        seen: set[int] = set()
        for adapter in self.adapters.values():
            if id(adapter) not in seen:
                seen.add(id(adapter))
                await adapter.close()

    # ---------- Jobs & Seats ----------

    def create_job(
        self,
        name: str,
        cwd: str,
        description: str = "",
        speaker_name: str = "议长",
        speaker_metadata: dict[str, Any] | None = None,
    ) -> Job:
        return self.store.create_job(
            name=name,
            cwd=cwd,
            description=description,
            speaker_name=speaker_name,
            speaker_metadata=speaker_metadata,
        )

    def get_job(self, job_id: str) -> Job:
        job = self.store.get_job(job_id)
        if not job:
            raise ValueError(f"Job not found: {job_id}")
        return job

    def list_jobs(self) -> list[Job]:
        return self.store.list_jobs()

    def add_seat(
        self,
        job_id: str,
        name: str,
        provider: str | ProviderKind,
        responsibility: str,
        *,
        vote_weight: float | None = None,
        model: str | None = None,
        cwd: str | None = None,
        sandbox: str | None = None,
        approval_policy: str | None = None,
        extra_config: dict[str, Any] | None = None,
    ) -> Seat:
        self.get_job(job_id)
        kind = provider if isinstance(provider, ProviderKind) else ProviderKind(provider)
        return self.store.add_seat(
            job_id=job_id,
            name=name,
            provider=kind,
            responsibility=responsibility,
            vote_weight=vote_weight,
            model=model,
            cwd=cwd,
            sandbox=sandbox,
            approval_policy=approval_policy,
            extra_config=extra_config,
        )

    def list_seats(self, job_id: str) -> list[Seat]:
        return self.store.list_seats(job_id)

    def resolve_seat(self, job_id: str, seat_name_or_id: str) -> Seat:
        seat = self.store.get_seat(seat_name_or_id)
        if seat and seat.job_id == job_id:
            return seat
        seat = self.store.get_seat_by_name(job_id, seat_name_or_id)
        if seat:
            return seat
        raise ValueError(f"Seat '{seat_name_or_id}' not found in job '{job_id}'")

    def set_seat_weight(self, job_id: str, seat_name_or_id: str, vote_weight: float) -> Seat:
        seat = self.resolve_seat(job_id, seat_name_or_id)
        return self.store.update_seat_weight(seat.seat_id, vote_weight)

    def reset_seat_session(
        self,
        job_id: str,
        seat_name_or_id: str,
        *,
        meeting_id: str | None = None,
        reset_cursor: bool = False,
    ) -> dict[str, Any]:
        """Clear a seat's external provider session id so the next turn starts with fresh context."""
        seat = self.resolve_seat(job_id, seat_name_or_id)
        old_session = seat.external_session_id
        if old_session:
            adapter = self.adapters.get(seat.provider)
            if adapter is not None:
                adapter.drop_session(old_session)
        self.store.update_seat_session(seat.seat_id, None)
        cleared_runs = self.store.fail_running_turns_for_seat(
            seat.seat_id,
            meeting_id=meeting_id,
            error="Session reset by user",
        )
        if meeting_id and reset_cursor:
            self.store.set_seat_cursor(meeting_id, seat.seat_id, 0)
        updated = self.resolve_seat(job_id, seat.seat_id)
        return {
            "seat": updated.model_dump(),
            "previous_session_id": old_session,
            "cleared_running_turns": cleared_runs,
        }

    # ---------- Meetings & Routing ----------

    def start_meeting(
        self,
        job_id: str,
        title: str,
        agenda: str,
        *,
        speaker_order: list[str] | None = None,
        delivery_mode: str | DeliveryMode = DeliveryMode.PACKAGED_PUSH,
        routing_rule: RoutingRule | dict[str, Any] | None = None,
    ) -> Meeting:
        job = self.get_job(job_id)
        seats = self.store.list_seats(job_id)
        if not seats:
            raise ValueError(f"Job '{job_id}' has no seats yet. Add seats before starting a meeting.")

        if speaker_order:
            resolved_names = [self.resolve_seat(job_id, s).name for s in speaker_order]
        else:
            # Default order: AI seats in creation order, human seat at end (or speak anytime).
            resolved_names = [s.name for s in seats]

        mode = (
            delivery_mode
            if isinstance(delivery_mode, DeliveryMode)
            else DeliveryMode(delivery_mode)
        )
        rule = (
            routing_rule
            if isinstance(routing_rule, RoutingRule)
            else RoutingRule.model_validate(routing_rule or {})
        )

        meeting = self.store.create_meeting(
            job_id=job_id,
            title=title,
            agenda=agenda,
            speaker_order=resolved_names,
            delivery_mode=mode,
            routing_rule=rule,
        )
        self.store.append_event(
            meeting.meeting_id,
            round_num=0,
            event_type="agenda",
            seat_name=job.speaker_name,
            content=f"会议开始：{title}\n议题：{agenda}",
            metadata={"delivery_mode": mode.value, "speaker_order": resolved_names},
        )
        return meeting

    def get_meeting(self, meeting_id: str) -> Meeting:
        meeting = self.store.get_meeting(meeting_id)
        if not meeting:
            raise ValueError(f"Meeting not found: {meeting_id}")
        return meeting

    def list_meetings(self, job_id: str | None = None) -> list[Meeting]:
        return self.store.list_meetings(job_id=job_id)

    def set_routing_rule(
        self,
        meeting_id: str,
        *,
        delivery_mode: str | DeliveryMode | None = None,
        routing_rule: RoutingRule | dict[str, Any] | None = None,
        speaker_order: list[str] | None = None,
    ) -> Meeting:
        meeting = self.get_meeting(meeting_id)
        mode = None
        if delivery_mode is not None:
            mode = (
                delivery_mode
                if isinstance(delivery_mode, DeliveryMode)
                else DeliveryMode(delivery_mode)
            )
        rule = None
        if routing_rule is not None:
            rule = (
                routing_rule
                if isinstance(routing_rule, RoutingRule)
                else RoutingRule.model_validate(routing_rule)
            )
        order = None
        if speaker_order is not None:
            order = [self.resolve_seat(meeting.job_id, s).name for s in speaker_order]
        return self.store.update_meeting(
            meeting_id,
            delivery_mode=mode,
            routing_rule=rule,
            speaker_order=order,
        )

    def post_speaker_note(
        self,
        meeting_id: str,
        content: str,
        *,
        target_seats: list[str] | None = None,
    ) -> MeetingEvent:
        meeting = self.get_meeting(meeting_id)
        job = self.get_job(meeting.job_id)
        targets = [self.resolve_seat(meeting.job_id, t).name for t in (target_seats or [])]
        return self.store.append_event(
            meeting_id,
            round_num=meeting.current_round,
            event_type="system",
            seat_name=job.speaker_name,
            content=content,
            target_seats=targets,
        )

    # ---------- Incremental Retrieval ----------

    def get_updates(
        self,
        meeting_id: str,
        *,
        seat_name: str | None = None,
        since_seq: int | None = None,
        advance_cursor: bool = True,
    ) -> dict[str, Any]:
        """Incremental pull endpoint for both Speaker and participant AIs."""
        meeting = self.get_meeting(meeting_id)
        job = self.get_job(meeting.job_id)
        latest_seq = self.store.get_latest_seq(meeting_id)

        if seat_name:
            seat = self.resolve_seat(meeting.job_id, seat_name)
            cursor = (
                since_seq
                if since_seq is not None
                else self.store.get_seat_cursor(meeting_id, seat.seat_id)
            )
            raw_events = self.store.list_events(meeting_id, since_seq=cursor)
            events = filter_events_for_seat(
                raw_events, seat, meeting.routing_rule, speaker_name=job.speaker_name
            )
            if advance_cursor and latest_seq > cursor:
                self.store.set_seat_cursor(meeting_id, seat.seat_id, latest_seq)
        else:
            cursor = since_seq if since_seq is not None else 0
            events = self.store.list_events(meeting_id, since_seq=cursor)

        return {
            "meeting_id": meeting_id,
            "seat_name": seat_name,
            "since_seq": cursor,
            "latest_seq": latest_seq,
            "count": len(events),
            "transcript_path": meeting.transcript_path,
            "events": [e.model_dump() for e in events],
        }

    # ---------- Turn Execution & Callbacks ----------

    async def call_seat(
        self,
        meeting_id: str,
        seat_name: str,
        *,
        instruction: str | None = None,
        target_seats: list[str] | None = None,
        round_num: int | None = None,
        wait: bool = True,
        output_schema: dict[str, Any] | None = None,
        record_as_speech: bool = True,
        on_delta: DeltaCallback | None = None,
    ) -> TurnRun:
        """Dispatch a turn to a specific seat (sync or async background with callback)."""
        meeting = self.get_meeting(meeting_id)
        job = self.get_job(meeting.job_id)
        all_seats = self.store.list_seats(meeting.job_id)
        seat = self.resolve_seat(meeting.job_id, seat_name)
        resolved_round = round_num if round_num is not None else max(meeting.current_round, 1)
        if resolved_round > meeting.current_round:
            meeting = self.store.update_meeting(meeting_id, current_round=resolved_round)

        last_read_seq = self.store.get_seat_cursor(meeting_id, seat.seat_id)
        latest_seq = self.store.get_latest_seq(meeting_id)
        raw_unread = self.store.list_events(meeting_id, since_seq=last_read_seq)
        visible_unread = filter_events_for_seat(
            raw_unread, seat, meeting.routing_rule, speaker_name=job.speaker_name
        )

        system_instructions = build_role_system_instructions(job, seat, all_seats)
        prompt = build_turn_prompt(
            job=job,
            meeting=meeting,
            seat=seat,
            round_num=resolved_round,
            unread_events=visible_unread,
            last_read_seq=last_read_seq,
            latest_seq=latest_seq,
            instruction=instruction,
            include_role_header=False,
            all_seats=all_seats,
        )

        initial_status = (
            TaskStatus.WAITING_HUMAN if seat.provider == ProviderKind.HUMAN else TaskStatus.RUNNING
        )
        run = self.store.create_turn_run(
            meeting_id=meeting_id,
            seat=seat,
            round_num=resolved_round,
            prompt_preview=prompt,
            status=initial_status,
        )

        async def _execute() -> TurnRun:
            adapter = self.adapters.get(seat.provider)
            if adapter is None:
                err_msg = f"No adapter registered for provider '{seat.provider.value}'"
                failed = self.store.finish_turn_run(
                    run.task_id, status=TaskStatus.FAILED, error=err_msg
                )
                await self.callbacks.emit(
                    "turn_failed",
                    failed.model_dump(),
                    job_id=job.job_id,
                    meeting_id=meeting_id,
                    task_id=run.task_id,
                )
                return failed

            try:
                loop = asyncio.get_running_loop()
                thinking_chunks: list[str] = []
                text_chunks: list[str] = []
                live_status = "正在思考…"
                last_flush = 0.0
                dirty = False

                def _flush_progress(force: bool = False) -> None:
                    nonlocal last_flush, dirty
                    if not dirty and not force:
                        return
                    now_t = loop.time()
                    if not force and (now_t - last_flush) < 0.35:
                        return
                    last_flush = now_t
                    dirty = False
                    thought_str = "".join(thinking_chunks)[-8000:]
                    resp_str = "".join(text_chunks) if text_chunks else None
                    try:
                        self.store.update_turn_progress(
                            run.task_id,
                            thinking_text=thought_str,
                            response_text=resp_str,
                            live_status=live_status,
                        )
                    except Exception:
                        pass

                def _on_progress(kind: str, chunk: str) -> None:
                    nonlocal live_status, dirty
                    if kind == "thought":
                        thinking_chunks.append(chunk)
                        if not text_chunks:
                            live_status = "正在思考…"
                        dirty = True
                        _flush_progress(False)
                    elif kind == "tool":
                        line = f"\n▸ {chunk}\n"
                        thinking_chunks.append(line)
                        live_status = f"执行：{chunk[:48]}"
                        dirty = True
                        _flush_progress(True)
                    elif kind == "status":
                        live_status = chunk[:60]
                        dirty = True
                        _flush_progress(True)
                    elif kind == "text":
                        text_chunks.append(chunk)
                        live_status = "正在撰写发言…"
                        dirty = True
                        _flush_progress(False)

                result = await adapter.send_turn(
                    job=job,
                    seat=seat,
                    all_seats=all_seats,
                    prompt=prompt,
                    system_instructions=system_instructions,
                    output_schema=output_schema,
                    on_delta=on_delta,
                    on_progress=_on_progress,
                )
                final_thinking = "".join(thinking_chunks)[-8000:]

                if result.external_session_id and result.external_session_id != seat.external_session_id:
                    self.store.update_seat_session(seat.seat_id, result.external_session_id)

                if result.waiting_human:
                    self.store.update_meeting(meeting_id, status="waiting_human")
                    parked = self.store.finish_turn_run(
                        run.task_id,
                        status=TaskStatus.WAITING_HUMAN,
                        response_text=result.text,
                    )
                    await self.callbacks.emit(
                        "human_turn_requested",
                        parked.model_dump(),
                        job_id=job.job_id,
                        meeting_id=meeting_id,
                        task_id=run.task_id,
                    )
                    return parked

                # Advance read cursor for packaged_push (for incremental_pull, cursor advances
                # when the seat calls get_updates or after completing its turn).
                if meeting.delivery_mode == DeliveryMode.PACKAGED_PUSH and latest_seq > last_read_seq:
                    self.store.set_seat_cursor(meeting_id, seat.seat_id, latest_seq)

                event_seq = None
                if record_as_speech:
                    targets = [
                        self.resolve_seat(meeting.job_id, t).name for t in (target_seats or [])
                    ]
                    ev = self.store.append_event(
                        meeting_id,
                        round_num=resolved_round,
                        event_type="speech",
                        seat_id=seat.seat_id,
                        seat_name=seat.name,
                        provider=seat.provider.value,
                        content=result.text,
                        target_seats=targets,
                        metadata={
                            "task_id": run.task_id,
                            "external_session_id": result.external_session_id,
                            "external_turn_id": result.external_turn_id,
                            "usage": result.usage,
                        },
                    )
                    event_seq = ev.seq
                    # Mark up to and including own speech as read so next delta skips past it.
                    self.store.set_seat_cursor(meeting_id, seat.seat_id, ev.seq)

                finished = self.store.finish_turn_run(
                    run.task_id,
                    status=TaskStatus.COMPLETED,
                    external_session_id=result.external_session_id,
                    external_turn_id=result.external_turn_id,
                    thinking_text=final_thinking,
                    response_text=result.text,
                )
                await self.callbacks.emit(
                    "turn_completed",
                    {
                        **finished.model_dump(),
                        "event_seq": event_seq,
                        "usage": result.usage,
                    },
                    job_id=job.job_id,
                    meeting_id=meeting_id,
                    task_id=run.task_id,
                )
                return finished
            except asyncio.CancelledError:
                self.store.finish_turn_run(
                    run.task_id,
                    status=TaskStatus.FAILED,
                    error="Task cancelled",
                )
                raise
            except Exception as exc:
                failed = self.store.finish_turn_run(
                    run.task_id,
                    status=TaskStatus.FAILED,
                    error=str(exc),
                )
                await self.callbacks.emit(
                    "turn_failed",
                    failed.model_dump(),
                    job_id=job.job_id,
                    meeting_id=meeting_id,
                    task_id=run.task_id,
                )
                return failed

        if wait:
            return await _execute()

        bg = asyncio.create_task(_execute())
        self._bg_tasks[run.task_id] = bg
        bg.add_done_callback(lambda _t, tid=run.task_id: self._bg_tasks.pop(tid, None))
        return run

    async def wait_task(self, task_id: str, *, timeout: float | None = None) -> TurnRun:
        bg = self._bg_tasks.get(task_id)
        if bg:
            try:
                if timeout is not None and timeout > 0:
                    return await asyncio.wait_for(asyncio.shield(bg), timeout=timeout)
                return await asyncio.shield(bg)
            except asyncio.TimeoutError:
                run = self.store.get_turn_run(task_id)
                if run:
                    return run
                raise ValueError(f"Task not found: {task_id}")
        run = self.store.get_turn_run(task_id)
        if not run:
            raise ValueError(f"Task not found: {task_id}")
        return run

    async def run_round(
        self,
        meeting_id: str,
        *,
        instruction: str | None = None,
        seats: list[str] | None = None,
        include_human: bool = False,
        parallel: bool = False,
    ) -> dict[str, Any]:
        """Run one full speaking round across the ordered seats."""
        meeting = self.get_meeting(meeting_id)
        next_round = meeting.current_round + 1
        meeting = self.store.update_meeting(meeting_id, current_round=next_round)

        order = seats if seats is not None else meeting.speaker_order
        target_seats = [self.resolve_seat(meeting.job_id, s) for s in order]

        runs: list[TurnRun] = []
        skipped_humans: list[str] = []

        if parallel:
            coros = []
            for seat in target_seats:
                if seat.provider == ProviderKind.HUMAN and not include_human:
                    skipped_humans.append(seat.name)
                    continue
                coros.append(
                    self.call_seat(
                        meeting_id,
                        seat.name,
                        instruction=instruction,
                        round_num=next_round,
                        wait=True,
                    )
                )
            if coros:
                runs = list(await asyncio.gather(*coros))
        else:
            for seat in target_seats:
                if seat.provider == ProviderKind.HUMAN and not include_human:
                    skipped_humans.append(seat.name)
                    continue
                run = await self.call_seat(
                    meeting_id,
                    seat.name,
                    instruction=instruction,
                    round_num=next_round,
                    wait=True,
                )
                runs.append(run)
                if run.status == TaskStatus.WAITING_HUMAN:
                    break

        await self.callbacks.emit(
            "round_completed",
            {
                "meeting_id": meeting_id,
                "round_num": next_round,
                "turns": [r.model_dump() for r in runs],
                "skipped_humans": skipped_humans,
            },
            job_id=meeting.job_id,
            meeting_id=meeting_id,
        )
        return {
            "meeting_id": meeting_id,
            "round_num": next_round,
            "turns": [r.model_dump() for r in runs],
            "skipped_humans": skipped_humans,
            "latest_seq": self.store.get_latest_seq(meeting_id),
            "transcript_path": meeting.transcript_path,
        }

    # ---------- Human Speech ----------

    async def human_speak(
        self,
        meeting_id: str,
        content: str,
        *,
        seat_name: str | None = None,
        target_seats: list[str] | None = None,
    ) -> dict[str, Any]:
        """Allow the human seat to speak at any time (or fulfill a parked human turn)."""
        meeting = self.get_meeting(meeting_id)
        seats = self.store.list_seats(meeting.job_id)

        human_seat: Seat | None = None
        if seat_name:
            human_seat = self.resolve_seat(meeting.job_id, seat_name)
        else:
            for s in seats:
                if s.provider == ProviderKind.HUMAN:
                    human_seat = s
                    break
        if human_seat is None:
            # Lazily create a default human seat with higher voting weight (3.0) if none exists.
            human_seat = self.add_seat(
                meeting.job_id,
                name="人类代表",
                provider=ProviderKind.HUMAN,
                responsibility="保留人类发言权与高权重最终裁决投票权。",
                vote_weight=3.0,
            )

        targets = [self.resolve_seat(meeting.job_id, t).name for t in (target_seats or [])]
        ev = self.store.append_event(
            meeting_id,
            round_num=meeting.current_round,
            event_type="human_speech",
            seat_id=human_seat.seat_id,
            seat_name=human_seat.name,
            provider=ProviderKind.HUMAN.value,
            content=content,
            target_seats=targets,
            metadata={"vote_weight": human_seat.vote_weight},
        )
        self.store.set_seat_cursor(meeting_id, human_seat.seat_id, ev.seq)

        # Complete any waiting human turn run
        completed_task_id = None
        for r in reversed(self.store.list_turn_runs(meeting_id)):
            if r.seat_id == human_seat.seat_id and r.status == TaskStatus.WAITING_HUMAN:
                self.store.finish_turn_run(
                    r.task_id,
                    status=TaskStatus.COMPLETED,
                    response_text=content,
                )
                completed_task_id = r.task_id
                break

        if meeting.status == "waiting_human":
            self.store.update_meeting(meeting_id, status="active")

        await self.callbacks.emit(
            "human_spoke",
            {
                "meeting_id": meeting_id,
                "seat_name": human_seat.name,
                "event_seq": ev.seq,
                "task_id": completed_task_id,
                "content": content,
            },
            job_id=meeting.job_id,
            meeting_id=meeting_id,
            task_id=completed_task_id,
        )
        return {
            "event": ev.model_dump(),
            "seat": human_seat.model_dump(),
            "completed_task_id": completed_task_id,
        }

    # ---------- Motions & Weighted Voting ----------

    def propose_motion(
        self,
        meeting_id: str,
        title: str,
        description: str = "",
        *,
        proposer: str = "议长",
        options: list[str] | None = None,
        pass_option: str = "赞成",
        pass_threshold: float = 0.5,
    ) -> Motion:
        meeting = self.get_meeting(meeting_id)
        motion = self.store.create_motion(
            meeting_id=meeting_id,
            title=title,
            description=description,
            proposer=proposer,
            options=options,
            pass_option=pass_option,
            pass_threshold=pass_threshold,
        )
        self.store.append_event(
            meeting_id,
            round_num=meeting.current_round,
            event_type="motion",
            seat_name=proposer,
            content=(
                f"发起动议 [{motion.motion_id}]：{motion.title}\n"
                f"说明：{motion.description or '（无）'}\n"
                f"选项：{', '.join(motion.options)}（通过条件：{motion.pass_option} 加权占比 > {motion.pass_threshold:.0%}）"
            ),
            metadata={"motion_id": motion.motion_id},
        )
        return motion

    def cast_vote(
        self,
        motion_id: str,
        seat_name: str,
        choice: str,
        reason: str = "",
    ) -> VoteRecord:
        motion = self.store.get_motion(motion_id)
        if not motion:
            raise ValueError(f"Motion not found: {motion_id}")
        meeting = self.get_meeting(motion.meeting_id)
        seat = self.resolve_seat(meeting.job_id, seat_name)
        vote = self.store.record_vote(motion, seat, choice, reason)
        self.store.append_event(
            meeting.meeting_id,
            round_num=meeting.current_round,
            event_type="vote",
            seat_id=seat.seat_id,
            seat_name=seat.name,
            provider=seat.provider.value,
            content=(
                f"对动议 [{motion.motion_id}]「{motion.title}」投票：**{vote.choice}** "
                f"（权重 {vote.weight:g}）\n理由：{vote.reason or '（无）'}"
            ),
            metadata={"motion_id": motion.motion_id, "choice": vote.choice, "weight": vote.weight},
        )
        return vote

    async def call_ai_votes(
        self,
        motion_id: str,
        *,
        seats: list[str] | None = None,
        parallel: bool = True,
    ) -> dict[str, Any]:
        """Ask AI seats to cast structured votes on a motion while keeping human voting open."""
        motion = self.store.get_motion(motion_id)
        if not motion:
            raise ValueError(f"Motion not found: {motion_id}")
        meeting = self.get_meeting(motion.meeting_id)
        all_seats = self.store.list_seats(meeting.job_id)

        if seats:
            target_seats = [self.resolve_seat(meeting.job_id, s) for s in seats]
        else:
            target_seats = [s for s in all_seats if s.provider != ProviderKind.HUMAN]

        vote_schema: dict[str, Any] = {
            "type": "object",
            "properties": {
                "choice": {"type": "string", "enum": motion.options},
                "reason": {"type": "string"},
            },
            "required": ["choice", "reason"],
            "additionalProperties": False,
        }
        vote_instruction = (
            f"现在对动议「{motion.title}」（ID: {motion.motion_id}）进行正式记名投票。\n"
            f"动议说明：{motion.description or '（无）'}\n"
            f"可选选项：{json.dumps(motion.options, ensure_ascii=False)}\n"
            "请站在你的岗位立场表决，并严格按 JSON 格式返回 {\"choice\": \"<选项>\", \"reason\": \"<简短理由>\"}。"
        )

        async def _vote_one(seat: Seat) -> VoteRecord:
            run = await self.call_seat(
                meeting.meeting_id,
                seat.name,
                instruction=vote_instruction,
                wait=True,
                output_schema=vote_schema,
                record_as_speech=False,
            )
            if run.status != TaskStatus.COMPLETED:
                raise RuntimeError(f"Vote failed for seat {seat.name}: {run.error}")
            choice, reason = _parse_vote_json(run.response_text or "", motion.options)
            return self.cast_vote(motion.motion_id, seat.name, choice, reason)

        ai_seats = [s for s in target_seats if s.provider != ProviderKind.HUMAN]
        if parallel:
            recorded = list(await asyncio.gather(*(_vote_one(s) for s in ai_seats)))
        else:
            recorded = []
            for s in ai_seats:
                recorded.append(await _vote_one(s))

        tally = await self.tally_votes(motion.motion_id, finalize=False)
        return {
            "motion_id": motion.motion_id,
            "recorded_votes": [v.model_dump() for v in recorded],
            "tally": tally.model_dump(),
        }

    def _compute_tally(self, motion_id: str) -> tuple[Motion, Meeting, VoteTally]:
        motion = self.store.get_motion(motion_id)
        if not motion:
            raise ValueError(f"Motion not found: {motion_id}")
        meeting = self.get_meeting(motion.meeting_id)
        all_seats = self.store.list_seats(meeting.job_id)
        votes = self.store.list_votes(motion_id)

        weighted_totals: dict[str, float] = {opt: 0.0 for opt in motion.options}
        raw_counts: dict[str, int] = {opt: 0 for opt in motion.options}
        voted_ids: set[str] = set()
        human_voted = False

        for v in votes:
            weighted_totals[v.choice] = round(weighted_totals.get(v.choice, 0.0) + v.weight, 4)
            raw_counts[v.choice] = raw_counts.get(v.choice, 0) + 1
            voted_ids.add(v.seat_id)
            if v.provider == ProviderKind.HUMAN:
                human_voted = True

        total_weight_cast = round(sum(weighted_totals.values()), 4)
        abstain_weight = sum(
            w for opt, w in weighted_totals.items() if opt in ABSTAIN_CHOICES
        )
        effective_weight = round(max(total_weight_cast - abstain_weight, 0.0), 4)
        pass_weight = weighted_totals.get(motion.pass_option, 0.0)
        support_ratio = round(pass_weight / effective_weight, 4) if effective_weight > 0 else 0.0
        passed = effective_weight > 0 and support_ratio > motion.pass_threshold
        missing = [s.name for s in all_seats if s.seat_id not in voted_ids]

        tally = VoteTally(
            motion_id=motion.motion_id,
            title=motion.title,
            status=motion.status,
            pass_option=motion.pass_option,
            pass_threshold=motion.pass_threshold,
            weighted_totals=weighted_totals,
            raw_counts=raw_counts,
            total_weight_cast=total_weight_cast,
            effective_weight=effective_weight,
            support_ratio=support_ratio,
            passed=passed,
            human_voted=human_voted,
            missing_seats=missing,
            votes=votes,
        )
        return motion, meeting, tally

    async def tally_votes(self, motion_id: str, *, finalize: bool = False) -> VoteTally:
        motion, meeting, tally = self._compute_tally(motion_id)

        if finalize:
            status = "passed" if tally.passed else "rejected"
            self.store.update_motion_status(motion_id, status)
            tally.status = status
            self.store.append_event(
                meeting.meeting_id,
                round_num=meeting.current_round,
                event_type="system",
                seat_name="Westminster",
                content=(
                    f"动议 [{motion.motion_id}]「{motion.title}」计票结案：**{status.upper()}**\n"
                    f"加权票数：{json.dumps(tally.weighted_totals, ensure_ascii=False)}\n"
                    f"原始票数：{json.dumps(tally.raw_counts, ensure_ascii=False)}\n"
                    f"有效支持率：{tally.support_ratio:.1%}（阈值 > {motion.pass_threshold:.0%}，人类已投票={tally.human_voted}）"
                ),
                metadata={"motion_id": motion.motion_id, "status": status},
            )
            await self.callbacks.emit(
                "motion_tallied",
                tally.model_dump(),
                job_id=meeting.job_id,
                meeting_id=meeting.meeting_id,
            )
        return tally

    # ---------- Save / Export / Archive & GUI View ----------

    def archive_meeting(self, meeting_id: str, *, archived: bool = True) -> Meeting:
        new_status = "archived" if archived else "active"
        return self.store.update_meeting(meeting_id, status=new_status)

    def get_full_meeting_view(self, meeting_id: str) -> dict[str, Any]:
        """Return complete meeting state, full event timeline, enriched motions, and snapshots for the GUI."""
        meeting = self.get_meeting(meeting_id)
        job = self.get_job(meeting.job_id)
        seats = self.store.list_seats(meeting.job_id)
        cursors = {s.name: self.store.get_seat_cursor(meeting_id, s.seat_id) for s in seats}
        events = self.store.list_events(meeting_id, since_seq=0)
        runs = self.store.list_turn_runs(meeting_id)
        active_runs = [r for r in runs if r.status in (TaskStatus.RUNNING, TaskStatus.WAITING_HUMAN)]
        motions_raw = self.store.list_motions(meeting_id)
        motions_enriched = []
        for m in motions_raw:
            _, _, tally = self._compute_tally(m.motion_id)
            motions_enriched.append(
                {
                    **m.model_dump(),
                    "tally": tally.model_dump(),
                }
            )
        snapshots = self.store.list_meeting_snapshots(meeting_id)
        deliveries = self.store.list_callback_deliveries(meeting_id=meeting_id, limit=30)
        return {
            "job": job.model_dump(),
            "meeting": meeting.model_dump(),
            "seats": [s.model_dump() for s in seats],
            "seat_cursors": cursors,
            "events": [e.model_dump() for e in events],
            "latest_seq": self.store.get_latest_seq(meeting_id),
            "turn_runs": [r.model_dump() for r in runs[-40:]],
            "active_runs": [r.model_dump() for r in active_runs],
            "motions": motions_enriched,
            "snapshots": [s.model_dump() for s in snapshots],
            "recent_callbacks": [d.model_dump() for d in deliveries],
        }

    def export_meeting_json(self, meeting_id: str) -> dict[str, Any]:
        view = self.get_full_meeting_view(meeting_id)
        return {
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "format_version": 1,
            **view,
        }

    def export_meeting_markdown(self, meeting_id: str) -> str:
        view = self.get_full_meeting_view(meeting_id)
        job = view["job"]
        mtg = view["meeting"]
        seats = view["seats"]
        events = view["events"]
        motions = view["motions"]
        exported_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

        lines: list[str] = [
            f"# {mtg['title']}",
            "",
            f"- **会议 ID**: `{mtg['meeting_id']}`",
            f"- **所属工作**: {job['name']} (`{job['job_id']}`)",
            f"- **工作目录**: `{job['cwd']}`",
            f"- **会议状态**: `{mtg['status']}` | **总轮次**: Round {mtg['current_round']} | **转发模式**: `{mtg['delivery_mode']}`",
            f"- **创建时间**: {mtg['created_at']}",
            f"- **导出时间**: {exported_at}",
            "",
            "## 一、会议议题",
            "",
            mtg["agenda"],
            "",
            "## 二、参会席位与权重",
            "",
            "| 席位 | 引擎 | 权限 | 投票权重 | 职责 |",
            "| :--- | :--- | :--- | :---: | :--- |",
        ]
        for s in seats:
            lines.append(
                f"| {s['name']} | `{s['provider']}` | `{s['sandbox']}` | **{s['vote_weight']:g}** | {s['responsibility']} |"
            )

        lines.extend(["", "## 三、讨论记录", ""])
        current_round_heading: int | None = None
        for ev in events:
            rnum = ev["round_num"]
            if rnum != current_round_heading:
                current_round_heading = rnum
                round_label = "开场与议程" if rnum == 0 else f"Round {rnum}"
                lines.append(f"### {round_label}")
                lines.append("")
            provider_badge = f" (`{ev['provider']}`)" if ev.get("provider") else ""
            target_badge = (
                f" → {', '.join(ev['target_seats'])}" if ev.get("target_seats") else ""
            )
            lines.append(
                f"#### [#{ev['seq']}] {ev['seat_name']}{provider_badge}{target_badge} · `{ev['event_type']}`"
            )
            lines.append(f"_{ev['created_at']}_")
            lines.append("")
            lines.append(ev["content"].strip())
            lines.append("")

        if motions:
            lines.extend(["## 四、动议与加权表决结果", ""])
            for m in motions:
                t = m["tally"]
                lines.append(f"### {m['title']} (`{m['motion_id']}` · `{t['status']}`)")
                if m.get("description"):
                    lines.append(f"> {m['description']}")
                lines.append("")
                lines.append(
                    f"- **加权票数**: `{json.dumps(t['weighted_totals'], ensure_ascii=False)}`"
                )
                lines.append(
                    f"- **原始票数**: `{json.dumps(t['raw_counts'], ensure_ascii=False)}`"
                )
                lines.append(
                    f"- **有效支持率**: **{t['support_ratio']:.1%}**（阈值 > {t['pass_threshold']:.0%}，"
                    f"人类已投票: {'是' if t['human_voted'] else '否'}，结果: **{'通过' if t['passed'] else '未通过'}**）"
                )
                lines.append("")
                if t["votes"]:
                    lines.append("| 席位 | 引擎 | 投票 | 权重 | 理由 |")
                    lines.append("| :--- | :--- | :---: | :---: | :--- |")
                    for v in t["votes"]:
                        reason_clean = (v.get("reason") or "").replace("\n", " ")
                        lines.append(
                            f"| {v['seat_name']} | `{v['provider']}` | **{v['choice']}** | {v['weight']:g} | {reason_clean} |"
                        )
                    lines.append("")

        return "\n".join(lines).rstrip() + "\n"

    def save_meeting(
        self,
        meeting_id: str,
        *,
        label: str = "",
        output_dir: str | None = None,
        archive: bool = False,
    ) -> dict[str, Any]:
        """Save a permanent, self-contained Markdown + JSON snapshot of a meeting."""
        meeting = self.get_meeting(meeting_id)
        job = self.get_job(meeting.job_id)
        if archive:
            meeting = self.archive_meeting(meeting_id, archived=True)

        md_text = self.export_meeting_markdown(meeting_id)
        json_data = self.export_meeting_json(meeting_id)
        event_count = len(json_data["events"])

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_title = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", meeting.title).strip(" ._")[:48] or "meeting"
        stem = f"{stamp}_{safe_title}_{meeting.meeting_id}"

        # Determine primary save directory (prefer job workspace/westminster_meetings)
        if output_dir:
            primary_dir = Path(output_dir).expanduser().resolve()
        else:
            job_cwd = Path(job.cwd)
            if job_cwd.exists() and job_cwd.is_dir():
                primary_dir = job_cwd / "westminster_meetings"
            else:
                primary_dir = self.store.exports_dir
        primary_dir.mkdir(parents=True, exist_ok=True)

        md_path = primary_dir / f"{stem}.md"
        json_path = primary_dir / f"{stem}.json"
        md_path.write_text(md_text, encoding="utf-8")
        json_path.write_text(json.dumps(json_data, ensure_ascii=False, indent=2), encoding="utf-8")

        # Also mirror into Westminster's central exports dir if primary was workspace dir
        if primary_dir != self.store.exports_dir:
            (self.store.exports_dir / f"{stem}.md").write_text(md_text, encoding="utf-8")
            (self.store.exports_dir / f"{stem}.json").write_text(
                json.dumps(json_data, ensure_ascii=False, indent=2), encoding="utf-8"
            )

        snapshot = self.store.record_meeting_snapshot(
            meeting_id=meeting.meeting_id,
            job_id=job.job_id,
            label=label or (f"归档快照 ({stamp})" if archive else f"会议保存 ({stamp})"),
            markdown_path=str(md_path),
            json_path=str(json_path),
            event_count=event_count,
        )
        return {
            "snapshot": snapshot.model_dump(),
            "meeting_status": meeting.status,
            "markdown_path": str(md_path),
            "json_path": str(json_path),
        }

    # ---------- Callbacks & State ----------

    def register_callback(
        self,
        url: str,
        *,
        job_id: str | None = None,
        meeting_id: str | None = None,
        events: list[str] | None = None,
        secret: str | None = None,
    ) -> CallbackSubscription:
        return self.store.add_callback_subscription(
            url=url,
            job_id=job_id,
            meeting_id=meeting_id,
            events=events,
            secret=secret,
        )

    def get_meeting_state(self, meeting_id: str) -> dict[str, Any]:
        meeting = self.get_meeting(meeting_id)
        job = self.get_job(meeting.job_id)
        seats = self.store.list_seats(meeting.job_id)
        cursors = {
            s.name: self.store.get_seat_cursor(meeting_id, s.seat_id) for s in seats
        }
        runs = self.store.list_turn_runs(meeting_id)
        motions = self.store.list_motions(meeting_id)
        deliveries = self.store.list_callback_deliveries(meeting_id=meeting_id, limit=20)
        return {
            "job": job.model_dump(),
            "meeting": meeting.model_dump(),
            "seats": [s.model_dump() for s in seats],
            "seat_cursors": cursors,
            "latest_seq": self.store.get_latest_seq(meeting_id),
            "turn_runs": [r.model_dump() for r in runs[-20:]],
            "motions": [m.model_dump() for m in motions],
            "recent_callbacks": [d.model_dump() for d in deliveries],
        }
