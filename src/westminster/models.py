"""Core domain models for Westminster."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class ProviderKind(StrEnum):
    CODEX = "codex"
    ANTIGRAVITY = "antigravity"
    HUMAN = "human"
    MOCK = "mock"


class DeliveryMode(StrEnum):
    PACKAGED_PUSH = "packaged_push"
    INCREMENTAL_PULL = "incremental_pull"


class RoutingMode(StrEnum):
    BROADCAST = "broadcast"
    DIRECTED = "directed"
    SPEAKER_ONLY = "speaker_only"


class TaskStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_HUMAN = "waiting_human"
    COMPLETED = "completed"
    FAILED = "failed"


class RoutingRule(BaseModel):
    """Controls what Westminster forwards to each seat."""

    mode: RoutingMode = RoutingMode.BROADCAST
    # Optional map: recipient_seat_name -> list of allowed sender seat names (or "*" for all).
    subscriptions: dict[str, list[str]] = Field(default_factory=dict)
    # Include speeches explicitly targeted at a seat even when filtered by subscriptions.
    honor_direct_targets: bool = True
    # Maximum number of incremental events packaged into a single push prompt.
    max_events_per_pack: int = 30
    # Whether to include non-speech events (motions, votes, callbacks) in pushed context.
    include_governance_events: bool = True


class Job(BaseModel):
    job_id: str
    name: str
    description: str = ""
    cwd: str
    speaker_name: str = "议长"
    speaker_metadata: dict[str, Any] = Field(default_factory=dict)
    status: str = "active"
    created_at: str = Field(default_factory=utc_now_iso)


class Seat(BaseModel):
    seat_id: str
    job_id: str
    name: str
    provider: ProviderKind
    responsibility: str
    vote_weight: float = 1.0
    model: str | None = None
    cwd: str | None = None
    sandbox: str = "turbo"
    approval_policy: str = "never"
    external_session_id: str | None = None
    extra_config: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=utc_now_iso)


class Meeting(BaseModel):
    meeting_id: str
    job_id: str
    title: str
    agenda: str
    delivery_mode: DeliveryMode = DeliveryMode.PACKAGED_PUSH
    routing_rule: RoutingRule = Field(default_factory=RoutingRule)
    speaker_order: list[str] = Field(default_factory=list)
    current_round: int = 0
    status: str = "active"
    transcript_path: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)


class MeetingEvent(BaseModel):
    event_id: str
    meeting_id: str
    seq: int
    round_num: int
    event_type: str  # agenda | speech | human_speech | motion | vote | callback | system
    seat_id: str | None = None
    seat_name: str
    provider: str | None = None
    content: str
    target_seats: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=utc_now_iso)


class TurnRun(BaseModel):
    task_id: str
    meeting_id: str
    seat_id: str
    seat_name: str
    provider: ProviderKind
    round_num: int
    prompt_preview: str = ""
    status: TaskStatus = TaskStatus.QUEUED
    external_session_id: str | None = None
    external_turn_id: str | None = None
    thinking_text: str = ""
    live_status: str = ""
    response_text: str | None = None
    error: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str | None = None
    completed_at: str | None = None


class CallbackSubscription(BaseModel):
    callback_id: str
    job_id: str | None = None
    meeting_id: str | None = None
    url: str
    events: list[str] = Field(default_factory=lambda: ["turn_completed", "motion_tallied"])
    secret: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)


class CallbackDelivery(BaseModel):
    delivery_id: str
    event_name: str
    meeting_id: str | None = None
    task_id: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    status: str = "recorded"
    error: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)


class Motion(BaseModel):
    motion_id: str
    meeting_id: str
    title: str
    description: str = ""
    proposer: str = "议长"
    options: list[str] = Field(default_factory=lambda: ["赞成", "反对", "弃权"])
    pass_option: str = "赞成"
    pass_threshold: float = 0.5  # Weighted share > threshold among non-abstain votes
    status: str = "open"  # open | passed | rejected | closed
    created_at: str = Field(default_factory=utc_now_iso)


class VoteRecord(BaseModel):
    vote_id: str
    motion_id: str
    meeting_id: str
    seat_id: str
    seat_name: str
    provider: ProviderKind
    choice: str
    weight: float
    reason: str = ""
    created_at: str = Field(default_factory=utc_now_iso)


class VoteTally(BaseModel):
    motion_id: str
    title: str
    status: str
    pass_option: str
    pass_threshold: float
    weighted_totals: dict[str, float]
    raw_counts: dict[str, int]
    total_weight_cast: float
    effective_weight: float  # Excludes abstentions when computing support ratio
    support_ratio: float
    passed: bool
    human_voted: bool
    missing_seats: list[str]
    votes: list[VoteRecord]


class MeetingSnapshot(BaseModel):
    snapshot_id: str
    meeting_id: str
    job_id: str
    label: str = ""
    markdown_path: str
    json_path: str
    event_count: int = 0
    created_at: str = Field(default_factory=utc_now_iso)
