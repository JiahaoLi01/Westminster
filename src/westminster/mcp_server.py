"""MCP stdio server exposing Westminster tools to Speaker and participant AIs."""

from __future__ import annotations

import json
import subprocess
import sys
import time
import webbrowser
from typing import Any

import httpx

try:
    from mcp.server.mcpserver import MCPServer
except ImportError:  # pragma: no cover - fallback for mcp v1
    from mcp.server.fastmcp import FastMCP as MCPServer  # type: ignore[no-redef]

from westminster.engine import ParliamentEngine

mcp = MCPServer(
    "westminster",
    instructions=(
        "Westminster AI 议会中转站。支持议长创建工作与岗位（codex/antigravity/human）、"
        "拉起会议、按打包转发或增量检索规则轮流发言、处理任务完成回调、保留人类发言权与高权重投票。"
    ),
)

_ENGINE: ParliamentEngine | None = None


def get_engine() -> ParliamentEngine:
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = ParliamentEngine()
    return _ENGINE


def _dump(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


@mcp.tool()
def create_job(
    name: str,
    cwd: str,
    description: str = "",
    speaker_name: str = "议长",
) -> str:
    """创建一个新的 Westminster 工作（议会项目），当前对话成为该工作的议长。"""
    job = get_engine().create_job(
        name=name,
        cwd=cwd,
        description=description,
        speaker_name=speaker_name,
    )
    return _dump(job.model_dump())


@mcp.tool()
def list_jobs() -> str:
    """列出所有已创建的 Westminster 工作。"""
    return _dump([j.model_dump() for j in get_engine().list_jobs()])


@mcp.tool()
def add_seat(
    job_id: str,
    name: str,
    provider: str,
    responsibility: str,
    vote_weight: float | None = None,
    model: str | None = None,
    cwd: str | None = None,
    sandbox: str | None = None,
    approval_policy: str | None = None,
    effort: str | None = None,
    thought_level: str | None = None,
) -> str:
    """在工作中创建一个议会岗位席位。

    provider 支持: 'codex' | 'antigravity' | 'human' | 'mock'。
    默认投票权重：AI 席位 = 1.0，人类席位 (human) = 3.0，可通过 vote_weight 自定义。
    默认执行权限与思考等级（未显式传入时自动应用）：
      - antigravity (Gemini): sandbox='turbo', approval_policy='always-proceed', thought_level='xhigh' (Extra High)
      - codex (GPT): sandbox='danger-full-access', approval_policy='never', effort='xhigh' (极高 / Extra High)
      - 如某岗位仅做审稿/纯讨论，可显式传 sandbox='read-only' 降权或调低 effort/thought_level。
    """
    extra: dict[str, Any] = {}
    if effort:
        extra["effort"] = effort
    if thought_level:
        extra["thought_level"] = thought_level
    seat = get_engine().add_seat(
        job_id=job_id,
        name=name,
        provider=provider,
        responsibility=responsibility,
        vote_weight=vote_weight,
        model=model,
        cwd=cwd,
        sandbox=sandbox,
        approval_policy=approval_policy,
        extra_config=extra,
    )
    return _dump(seat.model_dump())


@mcp.tool()
def list_seats(job_id: str) -> str:
    """列出某个工作中的所有议会席位与投票权重。"""
    return _dump([s.model_dump() for s in get_engine().list_seats(job_id)])


@mcp.tool()
def set_seat_weight(job_id: str, seat_name: str, vote_weight: float) -> str:
    """调整某个席位的投票权重（例如把人类席位权重调高到 3.0 或 5.0）。"""
    seat = get_engine().set_seat_weight(job_id, seat_name, vote_weight)
    return _dump(seat.model_dump())


@mcp.tool()
def reset_seat_session(
    job_id: str,
    seat_name: str,
    meeting_id: str | None = None,
    reset_cursor: bool = False,
) -> str:
    """重置某个 AI 席位的底层会话（清除过长上下文与卡住的运行态任务），下次点名将以全新清爽上下文启动。"""
    res = get_engine().reset_seat_session(
        job_id,
        seat_name,
        meeting_id=meeting_id,
        reset_cursor=reset_cursor,
    )
    return _dump(res)


@mcp.tool()
def start_meeting(
    job_id: str,
    title: str,
    agenda: str,
    speaker_order: list[str] | None = None,
    delivery_mode: str = "packaged_push",
    routing_mode: str = "broadcast",
    subscriptions: dict[str, list[str]] | None = None,
) -> str:
    """拉起一次会议。

    delivery_mode:
      - 'packaged_push': Westminster 按转发规则打包增量对话推送给下一个发言者
      - 'incremental_pull': 留下会议记录，仅发送紧凑游标提示要求 AI 增量检索
    routing_mode: 'broadcast' | 'directed' | 'speaker_only'
    """
    rule: dict[str, Any] = {"mode": routing_mode}
    if subscriptions:
        rule["subscriptions"] = subscriptions
    meeting = get_engine().start_meeting(
        job_id=job_id,
        title=title,
        agenda=agenda,
        speaker_order=speaker_order,
        delivery_mode=delivery_mode,
        routing_rule=rule,
    )
    return _dump(meeting.model_dump())


@mcp.tool()
def list_meetings(job_id: str | None = None) -> str:
    """列出会议列表（可按 job_id 过滤）。"""
    return _dump([m.model_dump() for m in get_engine().list_meetings(job_id=job_id)])


@mcp.tool()
def set_routing_rule(
    meeting_id: str,
    delivery_mode: str | None = None,
    routing_mode: str | None = None,
    subscriptions: dict[str, list[str]] | None = None,
    speaker_order: list[str] | None = None,
) -> str:
    """动态修改会议的转发模式（packaged_push / incremental_pull）、可见性过滤规则或发言顺序。"""
    rule = None
    if routing_mode is not None or subscriptions is not None:
        current = get_engine().get_meeting(meeting_id).routing_rule.model_dump()
        if routing_mode is not None:
            current["mode"] = routing_mode
        if subscriptions is not None:
            current["subscriptions"] = subscriptions
        rule = current
    updated = get_engine().set_routing_rule(
        meeting_id,
        delivery_mode=delivery_mode,
        routing_rule=rule,
        speaker_order=speaker_order,
    )
    return _dump(updated.model_dump())


@mcp.tool()
def post_speaker_note(
    meeting_id: str,
    content: str,
    target_seats: list[str] | None = None,
) -> str:
    """议长发布阶段总结、定向指示或约束（可指定 target_seats 仅向特定岗位可见）。"""
    ev = get_engine().post_speaker_note(meeting_id, content, target_seats=target_seats)
    return _dump(ev.model_dump())


@mcp.tool()
async def call_seat(
    meeting_id: str,
    seat_name: str,
    instruction: str | None = None,
    target_seats: list[str] | None = None,
    wait: bool = True,
) -> str:
    """点名某个岗位发言。wait=True 同步等待完成并返回发言；wait=False 后台异步执行并在完成时触发回调。"""
    run = await get_engine().call_seat(
        meeting_id,
        seat_name,
        instruction=instruction,
        target_seats=target_seats,
        wait=wait,
    )
    return _dump(run.model_dump())


@mcp.tool()
async def wait_task(task_id: str, timeout_seconds: float | None = None) -> str:
    """等待某个异步派发（wait=False）的发言任务完成并获取结果。可选 timeout_seconds 超时仅返回当前快照，不取消后台任务。"""
    run = await get_engine().wait_task(task_id, timeout=timeout_seconds)
    return _dump(run.model_dump())


@mcp.tool()
async def run_round(
    meeting_id: str,
    instruction: str | None = None,
    seats: list[str] | None = None,
    include_human: bool = False,
    parallel: bool = False,
) -> str:
    """按发言顺序执行一整轮议会讨论。默认跳过人类阻塞（人类可随时通过 human_speak 插话）。"""
    res = await get_engine().run_round(
        meeting_id,
        instruction=instruction,
        seats=seats,
        include_human=include_human,
        parallel=parallel,
    )
    return _dump(res)


@mcp.tool()
async def human_speak(
    meeting_id: str,
    content: str,
    seat_name: str | None = None,
    target_seats: list[str] | None = None,
) -> str:
    """提交人类角色的发言内容（保留人类随时插话权；若无人类席位将自动创建权重为 3.0 的人类席位）。"""
    res = await get_engine().human_speak(
        meeting_id,
        content,
        seat_name=seat_name,
        target_seats=target_seats,
    )
    return _dump(res)


@mcp.tool()
def get_updates(
    meeting_id: str,
    seat_name: str | None = None,
    since_seq: int | None = None,
    advance_cursor: bool = True,
) -> str:
    """增量检索会议记录。支持按 seat_name 应用路由过滤并自动推进该席位的增量游标。"""
    res = get_engine().get_updates(
        meeting_id,
        seat_name=seat_name,
        since_seq=since_seq,
        advance_cursor=advance_cursor,
    )
    return _dump(res)


@mcp.tool()
def get_meeting_state(meeting_id: str) -> str:
    """获取会议全景状态：席位与权重、读取游标、最近发言任务、动议与最近回调记录。"""
    return _dump(get_engine().get_meeting_state(meeting_id))


@mcp.tool()
def propose_motion(
    meeting_id: str,
    title: str,
    description: str = "",
    proposer: str = "议长",
    options: list[str] | None = None,
    pass_option: str = "赞成",
    pass_threshold: float = 0.5,
) -> str:
    """在会议中发起一项记名加权投票动议。"""
    motion = get_engine().propose_motion(
        meeting_id,
        title=title,
        description=description,
        proposer=proposer,
        options=options,
        pass_option=pass_option,
        pass_threshold=pass_threshold,
    )
    return _dump(motion.model_dump())


@mcp.tool()
def cast_vote(
    motion_id: str,
    seat_name: str,
    choice: str,
    reason: str = "",
) -> str:
    """为指定席位（尤其是人类席位）记名投票，自动应用该席位的投票权重。"""
    vote = get_engine().cast_vote(motion_id, seat_name, choice, reason)
    return _dump(vote.model_dump())


@mcp.tool()
async def call_ai_votes(
    motion_id: str,
    seats: list[str] | None = None,
    parallel: bool = True,
) -> str:
    """组织所有 AI 席位对动议进行结构化投票并自动计入权重（人类席位保留独立投票权）。"""
    res = await get_engine().call_ai_votes(motion_id, seats=seats, parallel=parallel)
    return _dump(res)


@mcp.tool()
async def tally_votes(motion_id: str, finalize: bool = False) -> str:
    """统计动议的加权投票结果（展示各选项原始票数、加权票数、有效支持率、人类是否已投票及缺席名单）。"""
    tally = await get_engine().tally_votes(motion_id, finalize=finalize)
    return _dump(tally.model_dump())


@mcp.tool()
def register_callback(
    url: str,
    job_id: str | None = None,
    meeting_id: str | None = None,
    events: list[str] | None = None,
    secret: str | None = None,
) -> str:
    """注册 HTTP 回调地址，在 turn_completed / round_completed / motion_tallied 等事件时推送通知。"""
    sub = get_engine().register_callback(
        url=url,
        job_id=job_id,
        meeting_id=meeting_id,
        events=events,
        secret=secret,
    )
    return _dump(sub.model_dump())


@mcp.tool()
def save_meeting(
    meeting_id: str,
    label: str = "",
    output_dir: str | None = None,
    archive: bool = False,
) -> str:
    """保存完整会议纪要（Markdown + JSON）到项目目录 `westminster_meetings/` 与中央存档库，可选同时归档会议。"""
    res = get_engine().save_meeting(
        meeting_id,
        label=label,
        output_dir=output_dir,
        archive=archive,
    )
    return _dump(res)


@mcp.tool()
def archive_meeting(meeting_id: str, archived: bool = True) -> str:
    """归档或重新打开一场会议（archived=True 归档，archived=False 重新打开）。"""
    mtg = get_engine().archive_meeting(meeting_id, archived=archived)
    return _dump(mtg.model_dump())


@mcp.tool()
def open_gui(
    meeting_id: str | None = None,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
) -> str:
    """确保本机 Westminster Web GUI 已在后台运行，返回访问地址并可选自动打开浏览器。"""
    base_url = f"http://{host}:{port}"
    target_url = f"{base_url}/?meeting={meeting_id}" if meeting_id else base_url

    def _is_healthy() -> bool:
        try:
            resp = httpx.get(f"{base_url}/health", timeout=0.8)
            return resp.status_code == 200 and resp.json().get("service") == "westminster"
        except Exception:
            return False

    started_new = False
    if not _is_healthy():
        flags = 0
        if sys.platform == "win32":
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        subprocess.Popen(
            [sys.executable, "-m", "westminster.cli", "serve", "--host", host, "--port", str(port)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
        )
        started_new = True
        for _ in range(30):
            if _is_healthy():
                break
            time.sleep(0.2)

    if open_browser:
        try:
            webbrowser.open(target_url)
        except Exception:
            pass

    return _dump(
        {
            "ok": _is_healthy(),
            "url": target_url,
            "started_new_server": started_new,
        }
    )


def run_mcp_stdio() -> None:
    mcp.run(transport="stdio")
