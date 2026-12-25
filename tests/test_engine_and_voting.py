"""Unit & integration tests for Westminster engine, routing, callbacks, HTTP API, and weighted voting."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from westminster.adapters.human import HumanAdapter
from westminster.adapters.mock import MockAdapter
from westminster.engine import ParliamentEngine
from westminster.http_api import create_http_app
from westminster.models import DeliveryMode, ProviderKind, RoutingMode, RoutingRule, Seat, TaskStatus


def _make_engine(tmp_path: Path, responder=None) -> tuple[ParliamentEngine, MockAdapter]:
    mock = MockAdapter(responder=responder)
    eng = ParliamentEngine(
        data_dir=tmp_path / "wm_data",
        adapters={
            ProviderKind.CODEX: mock,
            ProviderKind.ANTIGRAVITY: mock,
            ProviderKind.MOCK: mock,
            ProviderKind.HUMAN: HumanAdapter(),
        },
    )
    return eng, mock


@pytest.mark.asyncio
async def test_packaged_push_and_directed_routing(tmp_path: Path) -> None:
    eng, mock = _make_engine(tmp_path)
    try:
        job = eng.create_job("游戏研发项目", cwd=str(tmp_path), description="制作一个像素 Roguelike")
        s_design = eng.add_seat(job.job_id, "策划", "antigravity", "负责核心玩法与数值")
        s_code = eng.add_seat(job.job_id, "程序", "codex", "负责客户端架构与实现")
        s_art = eng.add_seat(job.job_id, "美术", "antigravity", "负责像素风格与动画")
        s_human = eng.add_seat(job.job_id, "人类主席", "human", "方向拍板与最终审核")

        # Default weights: AI=1.0, Human=3.0
        assert s_design.vote_weight == 1.0
        assert s_code.vote_weight == 1.0
        assert s_art.vote_weight == 1.0
        assert s_human.vote_weight == 3.0

        # Provider-specific default permissions & thinking levels:
        # Antigravity -> turbo / always-proceed / xhigh; Codex -> danger-full-access / never / xhigh
        assert s_design.sandbox == "turbo"
        assert s_design.approval_policy == "always-proceed"
        assert s_design.extra_config["thought_level"] == "xhigh"
        assert s_code.sandbox == "danger-full-access"
        assert s_code.approval_policy == "never"
        assert s_code.extra_config["effort"] == "xhigh"

        # Per-seat override still works (e.g., read-only reviewer)
        s_reviewer = eng.add_seat(
            job.job_id,
            "独立审计",
            "codex",
            "只读审查，不修改文件",
            sandbox="read-only",
        )
        assert s_reviewer.sandbox == "read-only"

        # Directed subscriptions: 美术 only subscribes to 策划 (not 程序)
        mtg = eng.start_meeting(
            job.job_id,
            title="立项讨论",
            agenda="确定战斗节奏和美术风格",
            speaker_order=["策划", "程序", "美术", "人类主席"],
            delivery_mode=DeliveryMode.PACKAGED_PUSH,
            routing_rule=RoutingRule(
                mode=RoutingMode.BROADCAST,
                subscriptions={"美术": ["策划"]},
            ),
        )

        round_res = await eng.run_round(mtg.meeting_id, include_human=False)
        assert round_res["round_num"] == 1
        assert round_res["skipped_humans"] == ["人类主席"]
        assert len(round_res["turns"]) == 3

        # Inspect what prompts were actually forwarded to each seat
        calls_by_seat = {c["seat_name"]: c["prompt"] for c in mock.calls}
        assert "[策划]" in calls_by_seat["程序"]
        assert "[策划]" in calls_by_seat["美术"]
        # 美术 should NOT receive 程序's speech because of subscription filter
        assert "[程序]" not in calls_by_seat["美术"]

        # Transcript markdown and jsonl files should exist
        assert mtg.transcript_path is not None
        assert Path(mtg.transcript_path).exists()
        assert Path(mtg.transcript_path).with_suffix(".jsonl").exists()
    finally:
        await eng.close()


@pytest.mark.asyncio
async def test_incremental_pull_mode_and_cursors(tmp_path: Path) -> None:
    eng, mock = _make_engine(tmp_path)
    try:
        job = eng.create_job("文学出版", cwd=str(tmp_path))
        eng.add_seat(job.job_id, "作家", "antigravity", "起草章节内容")
        eng.add_seat(job.job_id, "编辑", "codex", "审稿并提出修改意见")

        mtg = eng.start_meeting(
            job.job_id,
            title="第一章审稿",
            agenda="讨论第一章开篇张力",
            delivery_mode=DeliveryMode.INCREMENTAL_PULL,
        )

        await eng.call_seat(mtg.meeting_id, "作家", instruction="给出第一章大纲")

        # Before Editor speaks, incremental retrieval returns agenda + Writer's speech
        delta1 = eng.get_updates(mtg.meeting_id, seat_name="编辑", advance_cursor=True)
        assert delta1["count"] == 2
        assert any(e["seat_name"] == "作家" for e in delta1["events"])
        # Calling again with no new events returns 0
        delta2 = eng.get_updates(mtg.meeting_id, seat_name="编辑", advance_cursor=True)
        assert delta2["count"] == 0

        # Writer speaks again -> Editor receives an incremental pull prompt referencing the new seq
        await eng.call_seat(mtg.meeting_id, "作家", instruction="补充人物冲突")
        await eng.call_seat(mtg.meeting_id, "编辑", instruction="先检索增量记录再审稿")

        editor_prompt = mock.calls[-1]["prompt"]
        assert "Incremental Pull" in editor_prompt
        assert "get_updates" in editor_prompt
        assert "since_seq=2" in editor_prompt
    finally:
        await eng.close()


@pytest.mark.asyncio
async def test_human_turn_and_higher_weight_voting(tmp_path: Path) -> None:
    def vote_responder(seat: Seat, _prompt: str, output_schema: dict[str, Any] | None) -> str:
        if output_schema is not None:
            # 策划 & 程序 both vote 反对, 美术 votes 赞成
            if seat.name in ("策划", "程序"):
                return json.dumps({"choice": "反对", "reason": f"{seat.name} 认为风险偏高"}, ensure_ascii=False)
            return json.dumps({"choice": "赞成", "reason": "美术方案已就绪"}, ensure_ascii=False)
        return f"{seat.name} 发言完毕。"

    eng, _ = _make_engine(tmp_path, responder=vote_responder)
    try:
        job = eng.create_job("投票测试", cwd=str(tmp_path))
        eng.add_seat(job.job_id, "策划", "antigravity", "策划")
        eng.add_seat(job.job_id, "程序", "codex", "程序")
        eng.add_seat(job.job_id, "美术", "antigravity", "美术")
        eng.add_seat(job.job_id, "人类主席", "human", "高权重人类裁决", vote_weight=3.0)

        mtg = eng.start_meeting(job.job_id, title="版本路线表决", agenda="是否采用方案 X")

        # Parked human turn flow
        parked = await eng.call_seat(mtg.meeting_id, "人类主席")
        assert parked.status == TaskStatus.WAITING_HUMAN
        assert eng.get_meeting(mtg.meeting_id).status == "waiting_human"

        spoke = await eng.human_speak(mtg.meeting_id, "我支持方案 X，但要求两周内出原型。")
        assert spoke["completed_task_id"] == parked.task_id
        assert eng.get_meeting(mtg.meeting_id).status == "active"

        # Motion & AI votes first: 赞成=1.0, 反对=2.0 -> not passed yet
        motion = eng.propose_motion(mtg.meeting_id, "采用方案 X", "核心玩法切换为方案 X")
        ai_res = await eng.call_ai_votes(motion.motion_id)
        pre_tally = ai_res["tally"]
        assert pre_tally["human_voted"] is False
        assert pre_tally["weighted_totals"]["赞成"] == 1.0
        assert pre_tally["weighted_totals"]["反对"] == 2.0
        assert pre_tally["passed"] is False

        # Human casts higher-weight vote (3.0) for 赞成 -> 赞成=4.0 vs 反对=2.0 -> PASSED!
        eng.cast_vote(motion.motion_id, "人类主席", "赞成", "战略方向优先")
        final_tally = await eng.tally_votes(motion.motion_id, finalize=True)
        assert final_tally.human_voted is True
        assert final_tally.raw_counts == {"赞成": 2, "反对": 2, "弃权": 0}
        assert final_tally.weighted_totals == {"赞成": 4.0, "反对": 2.0, "弃权": 0.0}
        assert final_tally.passed is True
        assert final_tally.status == "passed"
    finally:
        await eng.close()


@pytest.mark.asyncio
async def test_async_task_and_callbacks_and_http_api(tmp_path: Path) -> None:
    eng, _ = _make_engine(tmp_path)
    received_events: list[tuple[str, dict[str, Any]]] = []
    eng.callbacks.add_listener(lambda name, payload: received_events.append((name, payload)))

    try:
        job = eng.create_job("回调测试", cwd=str(tmp_path))
        eng.add_seat(job.job_id, "QA", "codex", "执行测试回归")
        eng.add_seat(job.job_id, "人类", "human", "审批")
        mtg = eng.start_meeting(job.job_id, title="回归验证", agenda="异步任务与回调")

        # Async background dispatch (wait=False)
        queued = await eng.call_seat(mtg.meeting_id, "QA", instruction="跑完测试回报", wait=False)
        finished = await eng.wait_task(queued.task_id)
        assert finished.status == TaskStatus.COMPLETED
        assert any(name == "turn_completed" and p.get("task_id") == queued.task_id for name, p in received_events)

        # HTTP inbound completion callback + human speak API
        app = create_http_app(eng)
        client = TestClient(app)

        r_health = client.get("/health")
        assert r_health.status_code == 200
        assert r_health.json()["ok"] is True

        r_cb = client.post(
            "/callbacks/turn-complete",
            json={
                "meeting_id": mtg.meeting_id,
                "seat_name": "external-hook",
                "status": "completed",
                "response_text": "外部 Hook 回调：CI 全部通过",
            },
        )
        assert r_cb.status_code == 200
        assert r_cb.json()["ok"] is True
        assert any(name == "external_turn_completed" for name, _ in received_events)

        r_human = client.post(
            f"/meetings/{mtg.meeting_id}/human/speak",
            json={"content": "人类通过 HTTP 确认发布"},
        )
        assert r_human.status_code == 200
        assert r_human.json()["event"]["event_type"] == "human_speech"
    finally:
        await eng.close()


@pytest.mark.asyncio
async def test_gui_routes_save_export_and_archive(tmp_path: Path) -> None:
    eng, _ = _make_engine(tmp_path)
    try:
        job = eng.create_job("GUI 存档测试", cwd=str(tmp_path))
        eng.add_seat(job.job_id, "策划", "antigravity", "玩法设计")
        eng.add_seat(job.job_id, "程序", "codex", "技术实现")
        eng.add_seat(job.job_id, "人类主席", "human", "最终决策")

        mtg = eng.start_meeting(job.job_id, title="界面与存档测试会", agenda="测试 GUI 与会议保存")
        await eng.run_round(mtg.meeting_id, include_human=False)
        await eng.human_speak(mtg.meeting_id, "人类确认进入保存流程")
        motion = eng.propose_motion(mtg.meeting_id, "通过测试方案", "确认保存与导出")
        eng.cast_vote(motion.motion_id, "人类主席", "赞成", "通过")

        app = create_http_app(eng)
        client = TestClient(app)

        # Static GUI assets
        r_index = client.get("/")
        assert r_index.status_code == 200
        assert "Westminster" in r_index.text
        assert client.get("/static/styles.css").status_code == 200
        assert client.get("/static/app.js").status_code == 200

        # Overview + Full Meeting View
        r_ov = client.get("/api/overview")
        assert r_ov.status_code == 200
        assert len(r_ov.json()["meetings"]) == 1

        r_full = client.get(f"/api/meetings/{mtg.meeting_id}/full")
        assert r_full.status_code == 200
        full_data = r_full.json()
        assert len(full_data["events"]) >= 4
        assert len(full_data["motions"]) == 1
        assert full_data["motions"][0]["tally"]["human_voted"] is True

        # Inline weight update
        r_w = client.patch(
            f"/api/jobs/{job.job_id}/seats/人类主席/weight",
            json={"vote_weight": 5.0},
        )
        assert r_w.status_code == 200
        assert r_w.json()["seat"]["vote_weight"] == 5.0

        # Save meeting snapshot (writes MD + JSON into job cwd/westminster_meetings)
        r_save = client.post(
            f"/api/meetings/{mtg.meeting_id}/save",
            json={"label": "结会存档", "archive": True},
        )
        assert r_save.status_code == 200
        saved = r_save.json()
        assert saved["meeting_status"] == "archived"
        assert Path(saved["markdown_path"]).exists()
        assert Path(saved["json_path"]).exists()
        assert "界面与存档测试会" in Path(saved["markdown_path"]).read_text(encoding="utf-8")

        # Download exports
        r_md = client.get(f"/api/meetings/{mtg.meeting_id}/export?format=md")
        assert r_md.status_code == 200
        assert "通过测试方案" in r_md.text
        r_json = client.get(f"/api/meetings/{mtg.meeting_id}/export?format=json")
        assert r_json.status_code == 200
        assert r_json.json()["meeting"]["status"] == "archived"

        # Reopen meeting
        r_reopen = client.post(
            f"/api/meetings/{mtg.meeting_id}/archive",
            json={"archived": False},
        )
        assert r_reopen.status_code == 200
        assert r_reopen.json()["meeting"]["status"] == "active"
    finally:
        await eng.close()


@pytest.mark.asyncio
async def test_wait_task_shield_and_cancellation_cleanup(tmp_path: Path) -> None:
    gate = asyncio.Event()

    class SlowMockAdapter(MockAdapter):
        async def send_turn(self, **kwargs):
            await gate.wait()
            return await super().send_turn(**kwargs)

    slow = SlowMockAdapter()
    eng = ParliamentEngine(
        data_dir=tmp_path,
        adapters={
            ProviderKind.ANTIGRAVITY: slow,
            ProviderKind.CODEX: slow,
            ProviderKind.HUMAN: HumanAdapter(),
            ProviderKind.MOCK: slow,
        },
    )
    try:
        job = eng.create_job("取消隔离测试", cwd=str(tmp_path))
        eng.add_seat(job.job_id, "主美", "antigravity", "美术研究")
        mtg = eng.start_meeting(job.job_id, title="屏蔽测试", agenda="验证 wait_task 超时/取消不杀死后台任务")

        queued = await eng.call_seat(mtg.meeting_id, "主美", instruction="慢任务", wait=False)

        # 1. wait_task timeout returns running snapshot without killing background task
        snap = await eng.wait_task(queued.task_id, timeout=0.02)
        assert snap.status == TaskStatus.RUNNING

        # 2. External cancellation of a wait_task caller also shields background task
        waiter = asyncio.create_task(eng.wait_task(queued.task_id))
        await asyncio.sleep(0.02)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter

        # Release gate: background task still completes and persists speech
        gate.set()
        done = await eng.wait_task(queued.task_id, timeout=2.0)
        assert done.status == TaskStatus.COMPLETED
        assert done.response_text

        # 3. Genuine shutdown cancellation cleans up turn_runs status instead of leaving 'running'
        gate.clear()
        queued2 = await eng.call_seat(mtg.meeting_id, "主美", instruction="关闭中断测试", wait=False)
        await asyncio.sleep(0.02)
        await eng.close()
        aborted = eng.store.get_turn_run(queued2.task_id)
        assert aborted is not None
        assert aborted.status == TaskStatus.FAILED
        assert "cancelled" in (aborted.error or "").lower()
    finally:
        gate.set()
        await eng.close()
