"""Callback bus for receiving and dispatching Westminster task completion events."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from westminster.models import CallbackDelivery, TaskStatus
from westminster.store import WestminsterStore

CallbackListener = Callable[[str, dict[str, Any]], Awaitable[None] | None]


class CallbackBus:
    """Manages inbound task completion callbacks and outbound webhook/listener fan-out."""

    def __init__(self, store: WestminsterStore) -> None:
        self.store = store
        self._listeners: list[CallbackListener] = []

    def add_listener(self, listener: CallbackListener) -> None:
        self._listeners.append(listener)

    async def emit(
        self,
        event_name: str,
        payload: dict[str, Any],
        *,
        job_id: str | None = None,
        meeting_id: str | None = None,
        task_id: str | None = None,
    ) -> CallbackDelivery:
        """Record an event and fan out to in-process listeners and registered webhooks."""
        delivery = self.store.record_callback_delivery(
            event_name=event_name,
            payload=payload,
            meeting_id=meeting_id,
            task_id=task_id,
            status="recorded",
        )

        # In-process async/sync listeners
        for listener in list(self._listeners):
            try:
                res = listener(event_name, payload)
                if asyncio.iscoroutine(res):
                    await res
            except Exception as exc:
                self.store.record_callback_delivery(
                    event_name=f"{event_name}:listener_error",
                    payload={"error": str(exc), "original": payload},
                    meeting_id=meeting_id,
                    task_id=task_id,
                    status="failed",
                    error=str(exc),
                )

        # Outbound HTTP webhooks
        subs = self.store.list_callback_subscriptions(job_id=job_id, meeting_id=meeting_id)
        matching_subs = [
            s for s in subs if "*" in s.events or event_name in s.events
        ]
        if matching_subs:
            async with httpx.AsyncClient(timeout=10.0) as client:
                for sub in matching_subs:
                    headers = {"Content-Type": "application/json"}
                    if sub.secret:
                        headers["X-Westminster-Secret"] = sub.secret
                    body = {
                        "event": event_name,
                        "delivery_id": delivery.delivery_id,
                        "job_id": job_id,
                        "meeting_id": meeting_id,
                        "task_id": task_id,
                        "payload": payload,
                    }
                    try:
                        resp = await client.post(sub.url, json=body, headers=headers)
                        resp.raise_for_status()
                        self.store.record_callback_delivery(
                            event_name=f"{event_name}:webhook",
                            payload={"url": sub.url, "status_code": resp.status_code},
                            meeting_id=meeting_id,
                            task_id=task_id,
                            status="delivered",
                        )
                    except Exception as exc:
                        self.store.record_callback_delivery(
                            event_name=f"{event_name}:webhook",
                            payload={"url": sub.url},
                            meeting_id=meeting_id,
                            task_id=task_id,
                            status="failed",
                            error=str(exc),
                        )
        return delivery

    async def ingest_external_completion(
        self,
        *,
        task_id: str | None = None,
        meeting_id: str | None = None,
        seat_name: str | None = None,
        status: str = "completed",
        response_text: str | None = None,
        external_session_id: str | None = None,
        external_turn_id: str | None = None,
        error: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Receive a completion callback from an external hook (e.g. Antigravity Stop hook, Codex hook)."""
        resolved_meeting_id = meeting_id
        resolved_seat_name = seat_name or "external"
        resolved_seat_id: str | None = None
        resolved_provider: str | None = None
        round_num = 0
        job_id: str | None = None

        if task_id:
            run = self.store.get_turn_run(task_id)
            if run:
                resolved_meeting_id = resolved_meeting_id or run.meeting_id
                resolved_seat_name = seat_name or run.seat_name
                resolved_seat_id = run.seat_id
                resolved_provider = run.provider.value
                round_num = run.round_num
                final_status = (
                    TaskStatus.FAILED if status.lower() == "failed" else TaskStatus.COMPLETED
                )
                self.store.finish_turn_run(
                    task_id,
                    status=final_status,
                    external_session_id=external_session_id,
                    external_turn_id=external_turn_id,
                    response_text=response_text,
                    error=error,
                )

        event = None
        if resolved_meeting_id:
            mtg = self.store.get_meeting(resolved_meeting_id)
            if mtg:
                job_id = mtg.job_id
                round_num = round_num or mtg.current_round
                if response_text:
                    event = self.store.append_event(
                        resolved_meeting_id,
                        round_num,
                        "speech",
                        resolved_seat_name,
                        response_text,
                        seat_id=resolved_seat_id,
                        provider=resolved_provider,
                        metadata={
                            "via": "external_callback",
                            "task_id": task_id,
                            "external_session_id": external_session_id,
                            "external_turn_id": external_turn_id,
                            **(metadata or {}),
                        },
                    )
                else:
                    event = self.store.append_event(
                        resolved_meeting_id,
                        round_num,
                        "callback",
                        resolved_seat_name,
                        f"收到外部完成回调 (status={status}, task_id={task_id or 'N/A'})",
                        seat_id=resolved_seat_id,
                        provider=resolved_provider,
                        metadata=metadata or {},
                    )

        payload = {
            "task_id": task_id,
            "meeting_id": resolved_meeting_id,
            "seat_name": resolved_seat_name,
            "status": status,
            "external_session_id": external_session_id,
            "external_turn_id": external_turn_id,
            "event_seq": event.seq if event else None,
            "response_preview": (response_text or "")[:300],
            "error": error,
            "metadata": metadata or {},
        }
        delivery = await self.emit(
            "external_turn_completed",
            payload,
            job_id=job_id,
            meeting_id=resolved_meeting_id,
            task_id=task_id,
        )
        return {
            "ok": True,
            "delivery_id": delivery.delivery_id,
            "event_seq": event.seq if event else None,
            "task_id": task_id,
        }
