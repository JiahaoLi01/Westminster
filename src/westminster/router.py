"""Routing & prompt packaging engine for Westminster."""

from __future__ import annotations

from westminster.models import (
    DeliveryMode,
    Job,
    Meeting,
    MeetingEvent,
    RoutingMode,
    RoutingRule,
    Seat,
)


def filter_events_for_seat(
    events: list[MeetingEvent],
    seat: Seat,
    rule: RoutingRule,
    *,
    speaker_name: str = "议长",
) -> list[MeetingEvent]:
    """Filter raw meeting events down to what Westminster allows this seat to see."""
    visible: list[MeetingEvent] = []
    allowed_senders = rule.subscriptions.get(seat.name)

    for ev in events:
        # Never echo a seat's own speech back as "unread input" from others.
        if ev.seat_id and ev.seat_id == seat.seat_id and ev.event_type == "speech":
            continue

        if ev.event_type in ("agenda", "system"):
            visible.append(ev)
            continue

        if ev.event_type in ("motion", "vote") and rule.include_governance_events:
            visible.append(ev)
            continue

        # Direct targeting check
        is_targeted_to_me = seat.name in ev.target_seats
        is_targeted_elsewhere = bool(ev.target_seats) and not is_targeted_to_me

        if is_targeted_elsewhere and ev.seat_name != speaker_name:
            continue

        if rule.mode == RoutingMode.SPEAKER_ONLY:
            if ev.seat_name == speaker_name or is_targeted_to_me:
                visible.append(ev)
            continue

        if rule.mode == RoutingMode.DIRECTED:
            if is_targeted_to_me or ev.seat_name == speaker_name:
                visible.append(ev)
            elif allowed_senders is not None and (
                "*" in allowed_senders or ev.seat_name in allowed_senders
            ):
                visible.append(ev)
            continue

        # Default: BROADCAST (still respects per-seat subscription filters if configured)
        if allowed_senders is not None:
            if (
                "*" in allowed_senders
                or ev.seat_name in allowed_senders
                or (rule.honor_direct_targets and is_targeted_to_me)
            ):
                visible.append(ev)
        else:
            visible.append(ev)

    if len(visible) > rule.max_events_per_pack:
        visible = visible[-rule.max_events_per_pack :]
    return visible


def build_role_system_instructions(job: Job, seat: Seat, all_seats: list[Seat]) -> str:
    """Build clean, dynamic role instructions without hardcoded domain templates."""
    roster = "\n".join(
        f"- {s.name} ({s.provider.value}, 投票权重={s.vote_weight:g}): {s.responsibility}"
        for s in all_seats
    )
    return (
        f"你是 Westminster 议会中「{job.name}」项目的【{seat.name}】席位。\n"
        f"项目说明：{job.description or '（无额外说明）'}\n"
        f"工作目录：{seat.cwd or job.cwd}\n"
        f"你的职能：{seat.responsibility}\n"
        f"你的投票权重：{seat.vote_weight:g}\n\n"
        f"当前议会席位一览：\n{roster}\n\n"
        "议事纪律：\n"
        "1. 严格围绕你的职能发表具体、可执行的意见，不越权替其他岗位拍板。\n"
        "2. 发言简洁清晰；如需要点名回应某岗位，可在正文中明确提及对方岗位名。\n"
        "3. 议长负责主持议程与收口，人类席位拥有更高投票权重并可随时发言。\n"
    )


def build_turn_prompt(
    *,
    job: Job,
    meeting: Meeting,
    seat: Seat,
    round_num: int,
    unread_events: list[MeetingEvent],
    last_read_seq: int,
    latest_seq: int,
    instruction: str | None = None,
    include_role_header: bool = False,
    all_seats: list[Seat] | None = None,
) -> str:
    """Build the turn prompt according to delivery_mode (packaged_push vs incremental_pull)."""
    sections: list[str] = []

    if include_role_header and all_seats is not None:
        sections.append(build_role_system_instructions(job, seat, all_seats))

    sections.append(
        f"=== Westminster 会议通知 ===\n"
        f"会议：{meeting.title} (`{meeting.meeting_id}`)\n"
        f"当前轮次：Round {round_num}\n"
        f"你的席位：{seat.name}（职能：{seat.responsibility}）\n"
        f"议题：{meeting.agenda}"
    )

    if meeting.delivery_mode == DeliveryMode.PACKAGED_PUSH:
        if unread_events:
            lines = []
            for ev in unread_events:
                tag = f"#{ev.seq} R{ev.round_num} [{ev.event_type}] {ev.seat_name}"
                if ev.target_seats:
                    tag += f" -> {','.join(ev.target_seats)}"
                lines.append(f"{tag}:\n{ev.content.strip()}")
            sections.append(
                f"=== 本轮转发的增量记录（seq {last_read_seq + 1}..{latest_seq}，共 {len(unread_events)} 条）===\n\n"
                + "\n\n---\n\n".join(lines)
            )
        else:
            sections.append("=== 本轮转发的增量记录 ===\n（暂无新的未读发言，请你按议题开场或继续推进。）")
    else:
        # INCREMENTAL_PULL: give compact metadata + transcript path + MCP retrieval hint.
        delta_count = len(unread_events)
        summary_lines = [
            f"- #{ev.seq} R{ev.round_num} [{ev.event_type}] {ev.seat_name}: "
            f"{ev.content.strip().splitlines()[0][:80]}"
            for ev in unread_events[-8:]
        ]
        preview = "\n".join(summary_lines) if summary_lines else "（暂无新记录）"
        sections.append(
            f"=== 增量检索提示（Incremental Pull 模式）===\n"
            f"上次读取游标：seq={last_read_seq}；最新游标：seq={latest_seq}；未读可见记录：{delta_count} 条。\n"
            f"请优先调用 Westminster MCP 工具 `get_updates(meeting_id=\"{meeting.meeting_id}\", "
            f"seat_name=\"{seat.name}\", since_seq={last_read_seq})` 增量检索完整内容；\n"
            f"若当前环境未挂载 MCP，可直接读取本机会议记录文件：`{meeting.transcript_path}`（仅阅读 seq>{last_read_seq} 的新增段落）。\n"
            f"新增条目索引：\n{preview}"
        )

    if instruction:
        sections.append(f"=== 议长本轮指示 ===\n{instruction}")
    else:
        sections.append(
            "=== 请发言 ===\n请站在你的岗位立场回应上述内容，给出明确观点、建议或下一步产出。"
        )

    return "\n\n".join(sections)
