"""SQLite WAL storage & append-only Markdown/JSONL transcript manager."""

from __future__ import annotations

from contextlib import contextmanager
import json
import sqlite3
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from westminster.models import (
    CallbackDelivery,
    CallbackSubscription,
    DeliveryMode,
    Job,
    Meeting,
    MeetingEvent,
    MeetingSnapshot,
    Motion,
    ProviderKind,
    RoutingRule,
    Seat,
    TaskStatus,
    TurnRun,
    VoteRecord,
    utc_now_iso,
)


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


class WestminsterStore:
    """Thread-safe SQLite store with per-meeting monotonic sequence numbers."""

    def __init__(self, data_dir: str | Path) -> None:
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.transcripts_dir = self.data_dir / "transcripts"
        self.transcripts_dir.mkdir(parents=True, exist_ok=True)
        self.exports_dir = self.data_dir / "exports"
        self.exports_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "westminster.db"
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    cwd TEXT NOT NULL,
                    speaker_name TEXT NOT NULL DEFAULT '议长',
                    speaker_metadata TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS seats (
                    seat_id TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    responsibility TEXT NOT NULL,
                    vote_weight REAL NOT NULL DEFAULT 1.0,
                    model TEXT,
                    cwd TEXT,
                    sandbox TEXT NOT NULL DEFAULT 'read-only',
                    approval_policy TEXT NOT NULL DEFAULT 'never',
                    external_session_id TEXT,
                    extra_config TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    UNIQUE(job_id, name)
                );

                CREATE TABLE IF NOT EXISTS meetings (
                    meeting_id TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
                    title TEXT NOT NULL,
                    agenda TEXT NOT NULL,
                    delivery_mode TEXT NOT NULL DEFAULT 'packaged_push',
                    routing_rule TEXT NOT NULL DEFAULT '{}',
                    speaker_order TEXT NOT NULL DEFAULT '[]',
                    current_round INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'active',
                    transcript_path TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS meeting_events (
                    event_id TEXT PRIMARY KEY,
                    meeting_id TEXT NOT NULL REFERENCES meetings(meeting_id) ON DELETE CASCADE,
                    seq INTEGER NOT NULL,
                    round_num INTEGER NOT NULL,
                    event_type TEXT NOT NULL,
                    seat_id TEXT,
                    seat_name TEXT NOT NULL,
                    provider TEXT,
                    content TEXT NOT NULL,
                    target_seats TEXT NOT NULL DEFAULT '[]',
                    metadata TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    UNIQUE(meeting_id, seq)
                );

                CREATE TABLE IF NOT EXISTS seat_cursors (
                    meeting_id TEXT NOT NULL REFERENCES meetings(meeting_id) ON DELETE CASCADE,
                    seat_id TEXT NOT NULL REFERENCES seats(seat_id) ON DELETE CASCADE,
                    last_read_seq INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (meeting_id, seat_id)
                );

                CREATE TABLE IF NOT EXISTS turn_runs (
                    task_id TEXT PRIMARY KEY,
                    meeting_id TEXT NOT NULL REFERENCES meetings(meeting_id) ON DELETE CASCADE,
                    seat_id TEXT NOT NULL REFERENCES seats(seat_id) ON DELETE CASCADE,
                    seat_name TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    round_num INTEGER NOT NULL,
                    prompt_preview TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    external_session_id TEXT,
                    external_turn_id TEXT,
                    thinking_text TEXT NOT NULL DEFAULT '',
                    live_status TEXT NOT NULL DEFAULT '',
                    response_text TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT,
                    completed_at TEXT
                );

                CREATE TABLE IF NOT EXISTS motions (
                    motion_id TEXT PRIMARY KEY,
                    meeting_id TEXT NOT NULL REFERENCES meetings(meeting_id) ON DELETE CASCADE,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    proposer TEXT NOT NULL DEFAULT '议长',
                    options TEXT NOT NULL,
                    pass_option TEXT NOT NULL DEFAULT '赞成',
                    pass_threshold REAL NOT NULL DEFAULT 0.5,
                    status TEXT NOT NULL DEFAULT 'open',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS votes (
                    vote_id TEXT PRIMARY KEY,
                    motion_id TEXT NOT NULL REFERENCES motions(motion_id) ON DELETE CASCADE,
                    meeting_id TEXT NOT NULL REFERENCES meetings(meeting_id) ON DELETE CASCADE,
                    seat_id TEXT NOT NULL REFERENCES seats(seat_id) ON DELETE CASCADE,
                    seat_name TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    choice TEXT NOT NULL,
                    weight REAL NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    UNIQUE(motion_id, seat_id)
                );

                CREATE TABLE IF NOT EXISTS callback_subscriptions (
                    callback_id TEXT PRIMARY KEY,
                    job_id TEXT,
                    meeting_id TEXT,
                    url TEXT NOT NULL,
                    events TEXT NOT NULL,
                    secret TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS callback_deliveries (
                    delivery_id TEXT PRIMARY KEY,
                    event_name TEXT NOT NULL,
                    meeting_id TEXT,
                    task_id TEXT,
                    payload TEXT NOT NULL,
                    status TEXT NOT NULL,
                    error TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS meeting_snapshots (
                    snapshot_id TEXT PRIMARY KEY,
                    meeting_id TEXT NOT NULL REFERENCES meetings(meeting_id) ON DELETE CASCADE,
                    job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
                    label TEXT NOT NULL DEFAULT '',
                    markdown_path TEXT NOT NULL,
                    json_path TEXT NOT NULL,
                    event_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                """
            )
            cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(turn_runs)").fetchall()
            }
            if "thinking_text" not in cols:
                conn.execute("ALTER TABLE turn_runs ADD COLUMN thinking_text TEXT NOT NULL DEFAULT ''")
            if "live_status" not in cols:
                conn.execute("ALTER TABLE turn_runs ADD COLUMN live_status TEXT NOT NULL DEFAULT ''")
            if "updated_at" not in cols:
                conn.execute("ALTER TABLE turn_runs ADD COLUMN updated_at TEXT")

    # ---------- Jobs ----------

    def create_job(
        self,
        name: str,
        cwd: str,
        description: str = "",
        speaker_name: str = "议长",
        speaker_metadata: dict[str, Any] | None = None,
    ) -> Job:
        job = Job(
            job_id=_new_id("job"),
            name=name,
            description=description,
            cwd=str(Path(cwd).expanduser().resolve()),
            speaker_name=speaker_name,
            speaker_metadata=speaker_metadata or {},
        )
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO jobs (job_id, name, description, cwd, speaker_name, speaker_metadata, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job.job_id,
                    job.name,
                    job.description,
                    job.cwd,
                    job.speaker_name,
                    json.dumps(job.speaker_metadata, ensure_ascii=False),
                    job.status,
                    job.created_at,
                ),
            )
        return job

    def get_job(self, job_id: str) -> Job | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        if not row:
            return None
        return Job(
            job_id=row["job_id"],
            name=row["name"],
            description=row["description"],
            cwd=row["cwd"],
            speaker_name=row["speaker_name"],
            speaker_metadata=json.loads(row["speaker_metadata"]),
            status=row["status"],
            created_at=row["created_at"],
        )

    def list_jobs(self) -> list[Job]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM jobs ORDER BY created_at DESC").fetchall()
        return [
            Job(
                job_id=r["job_id"],
                name=r["name"],
                description=r["description"],
                cwd=r["cwd"],
                speaker_name=r["speaker_name"],
                speaker_metadata=json.loads(r["speaker_metadata"]),
                status=r["status"],
                created_at=r["created_at"],
            )
            for r in rows
        ]

    # ---------- Seats ----------

    def add_seat(
        self,
        job_id: str,
        name: str,
        provider: ProviderKind,
        responsibility: str,
        vote_weight: float | None = None,
        model: str | None = None,
        cwd: str | None = None,
        sandbox: str | None = None,
        approval_policy: str | None = None,
        extra_config: dict[str, Any] | None = None,
    ) -> Seat:
        # Human seats default to 3.0 voting weight; AI seats default to 1.0.
        resolved_weight = (
            vote_weight
            if vote_weight is not None
            else (3.0 if provider == ProviderKind.HUMAN else 1.0)
        )
        # Provider-specific default execution permissions:
        # - Antigravity: turbo (always-proceed / --dangerously-skip-permissions)
        # - Codex / GPT: danger-full-access + never prompt for approval
        if sandbox is None:
            if provider == ProviderKind.ANTIGRAVITY:
                resolved_sandbox = "turbo"
            elif provider == ProviderKind.CODEX:
                resolved_sandbox = "danger-full-access"
            else:
                resolved_sandbox = "read-only"
        else:
            resolved_sandbox = sandbox

        if approval_policy is None:
            if provider == ProviderKind.ANTIGRAVITY:
                resolved_approval = "always-proceed"
            else:
                resolved_approval = "never"
        else:
            resolved_approval = approval_policy

        resolved_extra = dict(extra_config or {})
        if provider == ProviderKind.ANTIGRAVITY and not resolved_extra.get("thought_level"):
            resolved_extra["thought_level"] = "xhigh"
        elif provider == ProviderKind.CODEX and not resolved_extra.get("effort"):
            resolved_extra["effort"] = "xhigh"

        seat = Seat(
            seat_id=_new_id("seat"),
            job_id=job_id,
            name=name,
            provider=provider,
            responsibility=responsibility,
            vote_weight=resolved_weight,
            model=model,
            cwd=str(Path(cwd).expanduser().resolve()) if cwd else None,
            sandbox=resolved_sandbox,
            approval_policy=resolved_approval,
            extra_config=resolved_extra,
        )
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO seats (
                    seat_id, job_id, name, provider, responsibility, vote_weight,
                    model, cwd, sandbox, approval_policy, external_session_id, extra_config, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    seat.seat_id,
                    seat.job_id,
                    seat.name,
                    seat.provider.value,
                    seat.responsibility,
                    seat.vote_weight,
                    seat.model,
                    seat.cwd,
                    seat.sandbox,
                    seat.approval_policy,
                    seat.external_session_id,
                    json.dumps(seat.extra_config, ensure_ascii=False),
                    seat.created_at,
                ),
            )
        return seat

    def _row_to_seat(self, r: sqlite3.Row) -> Seat:
        return Seat(
            seat_id=r["seat_id"],
            job_id=r["job_id"],
            name=r["name"],
            provider=ProviderKind(r["provider"]),
            responsibility=r["responsibility"],
            vote_weight=float(r["vote_weight"]),
            model=r["model"],
            cwd=r["cwd"],
            sandbox=r["sandbox"],
            approval_policy=r["approval_policy"],
            external_session_id=r["external_session_id"],
            extra_config=json.loads(r["extra_config"]),
            created_at=r["created_at"],
        )

    def get_seat(self, seat_id: str) -> Seat | None:
        with self._connect() as conn:
            r = conn.execute("SELECT * FROM seats WHERE seat_id = ?", (seat_id,)).fetchone()
        return self._row_to_seat(r) if r else None

    def get_seat_by_name(self, job_id: str, name: str) -> Seat | None:
        with self._connect() as conn:
            r = conn.execute(
                "SELECT * FROM seats WHERE job_id = ? AND name = ?", (job_id, name)
            ).fetchone()
        return self._row_to_seat(r) if r else None

    def list_seats(self, job_id: str) -> list[Seat]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM seats WHERE job_id = ? ORDER BY created_at ASC", (job_id,)
            ).fetchall()
        return [self._row_to_seat(r) for r in rows]

    def update_seat_session(self, seat_id: str, external_session_id: str | None) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE seats SET external_session_id = ? WHERE seat_id = ?",
                (external_session_id, seat_id),
            )

    def update_seat_weight(self, seat_id: str, vote_weight: float) -> Seat:
        with self._connect() as conn:
            conn.execute(
                "UPDATE seats SET vote_weight = ? WHERE seat_id = ?",
                (vote_weight, seat_id),
            )
        seat = self.get_seat(seat_id)
        if seat is None:
            raise ValueError(f"Seat not found: {seat_id}")
        return seat

    # ---------- Meetings ----------

    def create_meeting(
        self,
        job_id: str,
        title: str,
        agenda: str,
        speaker_order: list[str],
        delivery_mode: DeliveryMode = DeliveryMode.PACKAGED_PUSH,
        routing_rule: RoutingRule | None = None,
    ) -> Meeting:
        meeting_id = _new_id("mtg")
        transcript_path = str(self.transcripts_dir / f"{meeting_id}.md")
        rule = routing_rule or RoutingRule()
        meeting = Meeting(
            meeting_id=meeting_id,
            job_id=job_id,
            title=title,
            agenda=agenda,
            delivery_mode=delivery_mode,
            routing_rule=rule,
            speaker_order=speaker_order,
            current_round=0,
            status="active",
            transcript_path=transcript_path,
        )
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO meetings (
                    meeting_id, job_id, title, agenda, delivery_mode, routing_rule,
                    speaker_order, current_round, status, transcript_path, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    meeting.meeting_id,
                    meeting.job_id,
                    meeting.title,
                    meeting.agenda,
                    meeting.delivery_mode.value,
                    meeting.routing_rule.model_dump_json(),
                    json.dumps(meeting.speaker_order, ensure_ascii=False),
                    meeting.current_round,
                    meeting.status,
                    meeting.transcript_path,
                    meeting.created_at,
                ),
            )
        Path(transcript_path).write_text(
            f"# {meeting.title} (`{meeting.meeting_id}`)\n\n"
            f"- **Job**: `{meeting.job_id}`\n"
            f"- **Delivery Mode**: `{meeting.delivery_mode.value}`\n"
            f"- **Speaker Order**: {', '.join(meeting.speaker_order)}\n"
            f"- **Created**: {meeting.created_at}\n\n"
            f"## 议题\n\n{meeting.agenda}\n\n---\n\n",
            encoding="utf-8",
        )
        return meeting

    def _row_to_meeting(self, r: sqlite3.Row) -> Meeting:
        return Meeting(
            meeting_id=r["meeting_id"],
            job_id=r["job_id"],
            title=r["title"],
            agenda=r["agenda"],
            delivery_mode=DeliveryMode(r["delivery_mode"]),
            routing_rule=RoutingRule.model_validate_json(r["routing_rule"]),
            speaker_order=json.loads(r["speaker_order"]),
            current_round=int(r["current_round"]),
            status=r["status"],
            transcript_path=r["transcript_path"],
            created_at=r["created_at"],
        )

    def get_meeting(self, meeting_id: str) -> Meeting | None:
        with self._connect() as conn:
            r = conn.execute(
                "SELECT * FROM meetings WHERE meeting_id = ?", (meeting_id,)
            ).fetchone()
        return self._row_to_meeting(r) if r else None

    def list_meetings(self, job_id: str | None = None) -> list[Meeting]:
        with self._connect() as conn:
            if job_id:
                rows = conn.execute(
                    "SELECT * FROM meetings WHERE job_id = ? ORDER BY created_at DESC",
                    (job_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM meetings ORDER BY created_at DESC"
                ).fetchall()
        return [self._row_to_meeting(r) for r in rows]

    def update_meeting(
        self,
        meeting_id: str,
        *,
        current_round: int | None = None,
        status: str | None = None,
        delivery_mode: DeliveryMode | None = None,
        routing_rule: RoutingRule | None = None,
        speaker_order: list[str] | None = None,
    ) -> Meeting:
        meeting = self.get_meeting(meeting_id)
        if meeting is None:
            raise ValueError(f"Meeting not found: {meeting_id}")
        new_round = meeting.current_round if current_round is None else current_round
        new_status = meeting.status if status is None else status
        new_mode = meeting.delivery_mode if delivery_mode is None else delivery_mode
        new_rule = meeting.routing_rule if routing_rule is None else routing_rule
        new_order = meeting.speaker_order if speaker_order is None else speaker_order
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE meetings
                SET current_round = ?, status = ?, delivery_mode = ?, routing_rule = ?, speaker_order = ?
                WHERE meeting_id = ?
                """,
                (
                    new_round,
                    new_status,
                    new_mode.value,
                    new_rule.model_dump_json(),
                    json.dumps(new_order, ensure_ascii=False),
                    meeting_id,
                ),
            )
        updated = self.get_meeting(meeting_id)
        assert updated is not None
        return updated

    # ---------- Events & Incremental Cursors ----------

    def append_event(
        self,
        meeting_id: str,
        round_num: int,
        event_type: str,
        seat_name: str,
        content: str,
        *,
        seat_id: str | None = None,
        provider: str | None = None,
        target_seats: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> MeetingEvent:
        event_id = _new_id("evt")
        now = utc_now_iso()
        targets = target_seats or []
        meta = metadata or {}
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS max_seq FROM meeting_events WHERE meeting_id = ?",
                (meeting_id,),
            ).fetchone()
            next_seq = int(row["max_seq"]) + 1
            conn.execute(
                """
                INSERT INTO meeting_events (
                    event_id, meeting_id, seq, round_num, event_type,
                    seat_id, seat_name, provider, content, target_seats, metadata, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    meeting_id,
                    next_seq,
                    round_num,
                    event_type,
                    seat_id,
                    seat_name,
                    provider,
                    content,
                    json.dumps(targets, ensure_ascii=False),
                    json.dumps(meta, ensure_ascii=False),
                    now,
                ),
            )
        event = MeetingEvent(
            event_id=event_id,
            meeting_id=meeting_id,
            seq=next_seq,
            round_num=round_num,
            event_type=event_type,
            seat_id=seat_id,
            seat_name=seat_name,
            provider=provider,
            content=content,
            target_seats=targets,
            metadata=meta,
            created_at=now,
        )
        self._append_transcript_markdown(meeting_id, event)
        return event

    def _append_transcript_markdown(self, meeting_id: str, event: MeetingEvent) -> None:
        meeting = self.get_meeting(meeting_id)
        if not meeting or not meeting.transcript_path:
            return
        target_note = f" → {', '.join(event.target_seats)}" if event.target_seats else ""
        provider_note = f" ({event.provider})" if event.provider else ""
        block = (
            f"### [#{event.seq} | Round {event.round_num} | {event.event_type}] "
            f"{event.seat_name}{provider_note}{target_note}\n"
            f"_{event.created_at}_\n\n"
            f"{event.content.strip()}\n\n"
        )
        with Path(meeting.transcript_path).open("a", encoding="utf-8") as fh:
            fh.write(block)
        jsonl_path = Path(meeting.transcript_path).with_suffix(".jsonl")
        with jsonl_path.open("a", encoding="utf-8") as jh:
            jh.write(event.model_dump_json() + "\n")

    def list_events(
        self,
        meeting_id: str,
        *,
        since_seq: int = 0,
        limit: int | None = None,
    ) -> list[MeetingEvent]:
        query = (
            "SELECT * FROM meeting_events WHERE meeting_id = ? AND seq > ? ORDER BY seq ASC"
        )
        params: list[Any] = [meeting_id, since_seq]
        if limit is not None:
            query += " LIMIT ?"
            params.append(limit)
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [
            MeetingEvent(
                event_id=r["event_id"],
                meeting_id=r["meeting_id"],
                seq=int(r["seq"]),
                round_num=int(r["round_num"]),
                event_type=r["event_type"],
                seat_id=r["seat_id"],
                seat_name=r["seat_name"],
                provider=r["provider"],
                content=r["content"],
                target_seats=json.loads(r["target_seats"]),
                metadata=json.loads(r["metadata"]),
                created_at=r["created_at"],
            )
            for r in rows
        ]

    def get_latest_seq(self, meeting_id: str) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS max_seq FROM meeting_events WHERE meeting_id = ?",
                (meeting_id,),
            ).fetchone()
        return int(row["max_seq"])

    def get_seat_cursor(self, meeting_id: str, seat_id: str) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT last_read_seq FROM seat_cursors WHERE meeting_id = ? AND seat_id = ?",
                (meeting_id, seat_id),
            ).fetchone()
        return int(row["last_read_seq"]) if row else 0

    def set_seat_cursor(self, meeting_id: str, seat_id: str, seq: int) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO seat_cursors (meeting_id, seat_id, last_read_seq, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(meeting_id, seat_id) DO UPDATE SET
                    last_read_seq = excluded.last_read_seq,
                    updated_at = excluded.updated_at
                """,
                (meeting_id, seat_id, seq, utc_now_iso()),
            )

    # ---------- Turn Runs ----------

    def create_turn_run(
        self,
        meeting_id: str,
        seat: Seat,
        round_num: int,
        prompt_preview: str,
        status: TaskStatus = TaskStatus.RUNNING,
    ) -> TurnRun:
        now = utc_now_iso()
        run = TurnRun(
            task_id=_new_id("task"),
            meeting_id=meeting_id,
            seat_id=seat.seat_id,
            seat_name=seat.name,
            provider=seat.provider,
            round_num=round_num,
            prompt_preview=prompt_preview[:400],
            status=status,
            external_session_id=seat.external_session_id,
            thinking_text="",
            live_status="正在思考…" if status == TaskStatus.RUNNING else "",
            created_at=now,
            updated_at=now,
        )
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO turn_runs (
                    task_id, meeting_id, seat_id, seat_name, provider, round_num,
                    prompt_preview, status, external_session_id, external_turn_id,
                    thinking_text, live_status, response_text, error,
                    created_at, updated_at, completed_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run.task_id,
                    run.meeting_id,
                    run.seat_id,
                    run.seat_name,
                    run.provider.value,
                    run.round_num,
                    run.prompt_preview,
                    run.status.value,
                    run.external_session_id,
                    run.external_turn_id,
                    run.thinking_text,
                    run.live_status,
                    run.response_text,
                    run.error,
                    run.created_at,
                    run.updated_at,
                    run.completed_at,
                ),
            )
        return run

    def update_turn_progress(
        self,
        task_id: str,
        *,
        thinking_text: str | None = None,
        response_text: str | None = None,
        live_status: str | None = None,
    ) -> None:
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE turn_runs
                SET thinking_text = COALESCE(?, thinking_text),
                    response_text = COALESCE(?, response_text),
                    live_status = COALESCE(?, live_status),
                    updated_at = ?
                WHERE task_id = ? AND status = 'running'
                """,
                (thinking_text, response_text, live_status, now, task_id),
            )

    def fail_running_turns_for_seat(
        self,
        seat_id: str,
        *,
        meeting_id: str | None = None,
        error: str = "Session reset by user",
    ) -> int:
        now = utc_now_iso()
        with self._connect() as conn:
            if meeting_id:
                cur = conn.execute(
                    """
                    UPDATE turn_runs
                    SET status = 'failed', live_status = '', error = ?, updated_at = ?, completed_at = ?
                    WHERE seat_id = ? AND meeting_id = ? AND status = 'running'
                    """,
                    (error, now, now, seat_id, meeting_id),
                )
            else:
                cur = conn.execute(
                    """
                    UPDATE turn_runs
                    SET status = 'failed', live_status = '', error = ?, updated_at = ?, completed_at = ?
                    WHERE seat_id = ? AND status = 'running'
                    """,
                    (error, now, now, seat_id),
                )
            return cur.rowcount

    def finish_turn_run(
        self,
        task_id: str,
        *,
        status: TaskStatus,
        external_session_id: str | None = None,
        external_turn_id: str | None = None,
        thinking_text: str | None = None,
        response_text: str | None = None,
        error: str | None = None,
    ) -> TurnRun:
        now = utc_now_iso()
        completed_at = now if status in (TaskStatus.COMPLETED, TaskStatus.FAILED) else None
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE turn_runs
                SET status = ?,
                    external_session_id = COALESCE(?, external_session_id),
                    external_turn_id = COALESCE(?, external_turn_id),
                    thinking_text = COALESCE(?, thinking_text),
                    live_status = '',
                    response_text = COALESCE(?, response_text),
                    error = COALESCE(?, error),
                    updated_at = ?,
                    completed_at = COALESCE(?, completed_at)
                WHERE task_id = ?
                """,
                (
                    status.value,
                    external_session_id,
                    external_turn_id,
                    thinking_text,
                    response_text,
                    error,
                    now,
                    completed_at,
                    task_id,
                ),
            )
        run = self.get_turn_run(task_id)
        if run is None:
            raise ValueError(f"TurnRun not found: {task_id}")
        return run

    def _row_to_turn_run(self, r: sqlite3.Row) -> TurnRun:
        keys = r.keys()
        return TurnRun(
            task_id=r["task_id"],
            meeting_id=r["meeting_id"],
            seat_id=r["seat_id"],
            seat_name=r["seat_name"],
            provider=ProviderKind(r["provider"]),
            round_num=int(r["round_num"]),
            prompt_preview=r["prompt_preview"],
            status=TaskStatus(r["status"]),
            external_session_id=r["external_session_id"],
            external_turn_id=r["external_turn_id"],
            thinking_text=r["thinking_text"] if "thinking_text" in keys and r["thinking_text"] else "",
            live_status=r["live_status"] if "live_status" in keys and r["live_status"] else "",
            response_text=r["response_text"],
            error=r["error"],
            created_at=r["created_at"],
            updated_at=r["updated_at"] if "updated_at" in keys else None,
            completed_at=r["completed_at"],
        )

    def get_turn_run(self, task_id: str) -> TurnRun | None:
        with self._connect() as conn:
            r = conn.execute("SELECT * FROM turn_runs WHERE task_id = ?", (task_id,)).fetchone()
        return self._row_to_turn_run(r) if r else None

    def list_turn_runs(self, meeting_id: str) -> list[TurnRun]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM turn_runs WHERE meeting_id = ? ORDER BY created_at ASC",
                (meeting_id,),
            ).fetchall()
        return [self._row_to_turn_run(r) for r in rows]

    # ---------- Motions & Weighted Votes ----------

    def create_motion(
        self,
        meeting_id: str,
        title: str,
        description: str = "",
        proposer: str = "议长",
        options: list[str] | None = None,
        pass_option: str = "赞成",
        pass_threshold: float = 0.5,
    ) -> Motion:
        opts = options or ["赞成", "反对", "弃权"]
        motion = Motion(
            motion_id=_new_id("mot"),
            meeting_id=meeting_id,
            title=title,
            description=description,
            proposer=proposer,
            options=opts,
            pass_option=pass_option,
            pass_threshold=pass_threshold,
        )
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO motions (
                    motion_id, meeting_id, title, description, proposer,
                    options, pass_option, pass_threshold, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    motion.motion_id,
                    motion.meeting_id,
                    motion.title,
                    motion.description,
                    motion.proposer,
                    json.dumps(motion.options, ensure_ascii=False),
                    motion.pass_option,
                    motion.pass_threshold,
                    motion.status,
                    motion.created_at,
                ),
            )
        return motion

    def get_motion(self, motion_id: str) -> Motion | None:
        with self._connect() as conn:
            r = conn.execute("SELECT * FROM motions WHERE motion_id = ?", (motion_id,)).fetchone()
        if not r:
            return None
        return Motion(
            motion_id=r["motion_id"],
            meeting_id=r["meeting_id"],
            title=r["title"],
            description=r["description"],
            proposer=r["proposer"],
            options=json.loads(r["options"]),
            pass_option=r["pass_option"],
            pass_threshold=float(r["pass_threshold"]),
            status=r["status"],
            created_at=r["created_at"],
        )

    def update_motion_status(self, motion_id: str, status: str) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE motions SET status = ? WHERE motion_id = ?", (status, motion_id))

    def list_motions(self, meeting_id: str) -> list[Motion]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM motions WHERE meeting_id = ? ORDER BY created_at ASC",
                (meeting_id,),
            ).fetchall()
        return [
            Motion(
                motion_id=r["motion_id"],
                meeting_id=r["meeting_id"],
                title=r["title"],
                description=r["description"],
                proposer=r["proposer"],
                options=json.loads(r["options"]),
                pass_option=r["pass_option"],
                pass_threshold=float(r["pass_threshold"]),
                status=r["status"],
                created_at=r["created_at"],
            )
            for r in rows
        ]

    def record_vote(
        self,
        motion: Motion,
        seat: Seat,
        choice: str,
        reason: str = "",
    ) -> VoteRecord:
        if choice not in motion.options:
            raise ValueError(
                f"Invalid vote choice '{choice}'. Allowed options: {motion.options}"
            )
        vote = VoteRecord(
            vote_id=_new_id("vote"),
            motion_id=motion.motion_id,
            meeting_id=motion.meeting_id,
            seat_id=seat.seat_id,
            seat_name=seat.name,
            provider=seat.provider,
            choice=choice,
            weight=seat.vote_weight,
            reason=reason,
        )
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO votes (
                    vote_id, motion_id, meeting_id, seat_id, seat_name,
                    provider, choice, weight, reason, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(motion_id, seat_id) DO UPDATE SET
                    choice = excluded.choice,
                    weight = excluded.weight,
                    reason = excluded.reason,
                    created_at = excluded.created_at
                """,
                (
                    vote.vote_id,
                    vote.motion_id,
                    vote.meeting_id,
                    vote.seat_id,
                    vote.seat_name,
                    vote.provider.value,
                    vote.choice,
                    vote.weight,
                    vote.reason,
                    vote.created_at,
                ),
            )
        return vote

    def list_votes(self, motion_id: str) -> list[VoteRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM votes WHERE motion_id = ? ORDER BY created_at ASC",
                (motion_id,),
            ).fetchall()
        return [
            VoteRecord(
                vote_id=r["vote_id"],
                motion_id=r["motion_id"],
                meeting_id=r["meeting_id"],
                seat_id=r["seat_id"],
                seat_name=r["seat_name"],
                provider=ProviderKind(r["provider"]),
                choice=r["choice"],
                weight=float(r["weight"]),
                reason=r["reason"],
                created_at=r["created_at"],
            )
            for r in rows
        ]

    # ---------- Callbacks ----------

    def add_callback_subscription(
        self,
        url: str,
        *,
        job_id: str | None = None,
        meeting_id: str | None = None,
        events: list[str] | None = None,
        secret: str | None = None,
    ) -> CallbackSubscription:
        sub = CallbackSubscription(
            callback_id=_new_id("cb"),
            job_id=job_id,
            meeting_id=meeting_id,
            url=url,
            events=events or ["turn_completed", "motion_tallied"],
            secret=secret,
        )
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO callback_subscriptions (
                    callback_id, job_id, meeting_id, url, events, secret, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sub.callback_id,
                    sub.job_id,
                    sub.meeting_id,
                    sub.url,
                    json.dumps(sub.events, ensure_ascii=False),
                    sub.secret,
                    sub.created_at,
                ),
            )
        return sub

    def list_callback_subscriptions(
        self,
        *,
        job_id: str | None = None,
        meeting_id: str | None = None,
    ) -> list[CallbackSubscription]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM callback_subscriptions ORDER BY created_at ASC"
            ).fetchall()
        subs = [
            CallbackSubscription(
                callback_id=r["callback_id"],
                job_id=r["job_id"],
                meeting_id=r["meeting_id"],
                url=r["url"],
                events=json.loads(r["events"]),
                secret=r["secret"],
                created_at=r["created_at"],
            )
            for r in rows
        ]
        matched: list[CallbackSubscription] = []
        for s in subs:
            if s.meeting_id and meeting_id and s.meeting_id != meeting_id:
                continue
            if s.job_id and job_id and s.job_id != job_id:
                continue
            matched.append(s)
        return matched

    def record_callback_delivery(
        self,
        event_name: str,
        payload: dict[str, Any],
        *,
        meeting_id: str | None = None,
        task_id: str | None = None,
        status: str = "recorded",
        error: str | None = None,
    ) -> CallbackDelivery:
        delivery = CallbackDelivery(
            delivery_id=_new_id("cbd"),
            event_name=event_name,
            meeting_id=meeting_id,
            task_id=task_id,
            payload=payload,
            status=status,
            error=error,
        )
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO callback_deliveries (
                    delivery_id, event_name, meeting_id, task_id, payload, status, error, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    delivery.delivery_id,
                    delivery.event_name,
                    delivery.meeting_id,
                    delivery.task_id,
                    json.dumps(delivery.payload, ensure_ascii=False),
                    delivery.status,
                    delivery.error,
                    delivery.created_at,
                ),
            )
        return delivery

    def list_callback_deliveries(
        self, meeting_id: str | None = None, limit: int = 50
    ) -> list[CallbackDelivery]:
        with self._connect() as conn:
            if meeting_id:
                rows = conn.execute(
                    """
                    SELECT * FROM callback_deliveries
                    WHERE meeting_id = ?
                    ORDER BY created_at DESC LIMIT ?
                    """,
                    (meeting_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM callback_deliveries ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [
            CallbackDelivery(
                delivery_id=r["delivery_id"],
                event_name=r["event_name"],
                meeting_id=r["meeting_id"],
                task_id=r["task_id"],
                payload=json.loads(r["payload"]),
                status=r["status"],
                error=r["error"],
                created_at=r["created_at"],
            )
            for r in rows
        ]

    # ---------- Snapshots & GUI Helpers ----------

    def record_meeting_snapshot(
        self,
        *,
        meeting_id: str,
        job_id: str,
        label: str,
        markdown_path: str,
        json_path: str,
        event_count: int,
    ) -> MeetingSnapshot:
        snap = MeetingSnapshot(
            snapshot_id=_new_id("snap"),
            meeting_id=meeting_id,
            job_id=job_id,
            label=label,
            markdown_path=markdown_path,
            json_path=json_path,
            event_count=event_count,
        )
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO meeting_snapshots (
                    snapshot_id, meeting_id, job_id, label, markdown_path, json_path, event_count, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snap.snapshot_id,
                    snap.meeting_id,
                    snap.job_id,
                    snap.label,
                    snap.markdown_path,
                    snap.json_path,
                    snap.event_count,
                    snap.created_at,
                ),
            )
        return snap

    def list_meeting_snapshots(self, meeting_id: str) -> list[MeetingSnapshot]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM meeting_snapshots WHERE meeting_id = ? ORDER BY created_at DESC",
                (meeting_id,),
            ).fetchall()
        return [
            MeetingSnapshot(
                snapshot_id=r["snapshot_id"],
                meeting_id=r["meeting_id"],
                job_id=r["job_id"],
                label=r["label"],
                markdown_path=r["markdown_path"],
                json_path=r["json_path"],
                event_count=int(r["event_count"]),
                created_at=r["created_at"],
            )
            for r in rows
        ]

    def list_meetings_summary(self, job_id: str | None = None) -> list[dict[str, Any]]:
        """Fast sidebar summary for all meetings (with counts & latest activity)."""
        sql = """
            SELECT
                m.*,
                j.name AS job_name,
                j.cwd AS job_cwd,
                (SELECT COUNT(*) FROM meeting_events e WHERE e.meeting_id = m.meeting_id) AS event_count,
                (SELECT MAX(created_at) FROM meeting_events e WHERE e.meeting_id = m.meeting_id) AS last_activity,
                (SELECT COUNT(*) FROM turn_runs t WHERE t.meeting_id = m.meeting_id AND t.status = 'running') AS running_turns,
                (SELECT COUNT(*) FROM motions mo WHERE mo.meeting_id = m.meeting_id AND mo.status = 'open') AS open_motions,
                (SELECT COUNT(*) FROM meeting_snapshots s WHERE s.meeting_id = m.meeting_id) AS snapshot_count
            FROM meetings m
            JOIN jobs j ON j.job_id = m.job_id
        """
        params: list[Any] = []
        if job_id:
            sql += " WHERE m.job_id = ?"
            params.append(job_id)
        sql += " ORDER BY COALESCE(last_activity, m.created_at) DESC"

        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        items: list[dict[str, Any]] = []
        for r in rows:
            mtg = self._row_to_meeting(r)
            items.append(
                {
                    **mtg.model_dump(),
                    "job_name": r["job_name"],
                    "job_cwd": r["job_cwd"],
                    "event_count": int(r["event_count"]),
                    "last_activity": r["last_activity"] or mtg.created_at,
                    "running_turns": int(r["running_turns"]),
                    "open_motions": int(r["open_motions"]),
                    "snapshot_count": int(r["snapshot_count"]),
                }
            )
        return items

    def get_change_fingerprint(self, meeting_id: str | None = None) -> tuple[Any, ...]:
        """Cheap snapshot key for cross-process SSE change detection."""
        with self._connect() as conn:
            jobs_n = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
            mtgs_n = conn.execute("SELECT COUNT(*), COALESCE(MAX(status || current_round), '') FROM meetings").fetchone()
            seats_n = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(vote_weight), 0), COALESCE(GROUP_CONCAT(COALESCE(external_session_id, '')), '') FROM seats"
            ).fetchone()
            ev_row = conn.execute(
                "SELECT COUNT(*), COALESCE(MAX(created_at), '') FROM meeting_events"
                + (" WHERE meeting_id = ?" if meeting_id else ""),
                (meeting_id,) if meeting_id else (),
            ).fetchone()
            run_row = conn.execute(
                "SELECT COUNT(*), SUM(CASE WHEN status='running' THEN 1 ELSE 0 END), COALESCE(MAX(COALESCE(updated_at, completed_at, created_at)), '') FROM turn_runs"
                + (" WHERE meeting_id = ?" if meeting_id else ""),
                (meeting_id,) if meeting_id else (),
            ).fetchone()
            mot_row = conn.execute(
                "SELECT COUNT(*), COALESCE(MAX(status), '') FROM motions"
                + (" WHERE meeting_id = ?" if meeting_id else ""),
                (meeting_id,) if meeting_id else (),
            ).fetchone()
            vote_row = conn.execute(
                "SELECT COUNT(*), COALESCE(MAX(created_at), '') FROM votes"
                + (" WHERE meeting_id = ?" if meeting_id else ""),
                (meeting_id,) if meeting_id else (),
            ).fetchone()
            snap_row = conn.execute(
                "SELECT COUNT(*) FROM meeting_snapshots"
                + (" WHERE meeting_id = ?" if meeting_id else ""),
                (meeting_id,) if meeting_id else (),
            ).fetchone()
        return (
            jobs_n,
            tuple(mtgs_n),
            tuple(seats_n),
            tuple(ev_row),
            tuple(run_row),
            tuple(mot_row),
            tuple(vote_row),
            snap_row[0],
        )
