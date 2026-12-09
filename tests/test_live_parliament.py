"""Live end-to-end parliament test using real Codex app-server + Antigravity ACP + Human vote.

Run explicitly with:
  $env:WESTMINSTER_RUN_LIVE="1"; uv run pytest tests/test_live_parliament.py -s
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from westminster.adapters.antigravity import AntigravityAcpAdapter
from westminster.adapters.codex import CodexAppServerAdapter
from westminster.adapters.human import HumanAdapter
from westminster.engine import ParliamentEngine
from westminster.models import DeliveryMode, ProviderKind, TaskStatus

pytestmark = pytest.mark.skipif(
    os.environ.get("WESTMINSTER_RUN_LIVE") != "1",
    reason="Set WESTMINSTER_RUN_LIVE=1 to run live Codex + Antigravity ACP integration test",
)


@pytest.mark.asyncio
async def test_live_codex_and_antigravity_parliament(tmp_path: Path) -> None:
    callbacks_seen: list[str] = []

    engine = ParliamentEngine(
        data_dir=tmp_path / "live_wm",
        adapters={
            ProviderKind.CODEX: CodexAppServerAdapter(ephemeral=True, default_effort="low"),
            ProviderKind.ANTIGRAVITY: AntigravityAcpAdapter(default_thought_level="low"),
            ProviderKind.HUMAN: HumanAdapter(),
        },
    )
    engine.callbacks.add_listener(lambda name, _payload: callbacks_seen.append(name))

    try:
        job = engine.create_job(
            name="Westminster双引擎联调",
            cwd=str(Path(__file__).resolve().parent.parent),
            description="做一个极简终端贪吃蛇小游戏",
        )
        engine.add_seat(
            job.job_id,
            "策划",
            ProviderKind.ANTIGRAVITY,
            "负责玩法规则设计，每次发言不超过40字。",
            vote_weight=1.0,
            extra_config={"thought_level": "low"},
        )
        engine.add_seat(
            job.job_id,
            "程序",
            ProviderKind.CODEX,
            "负责技术实现评估，每次发言不超过40字。",
            vote_weight=1.0,
            sandbox="read-only",
            approval_policy="never",
            extra_config={"effort": "low", "ephemeral": True},
        )
        engine.add_seat(
            job.job_id,
            "人类主席",
            ProviderKind.HUMAN,
            "最终拍板与高权重投票。",
            vote_weight=3.0,
        )

        mtg = engine.start_meeting(
            job.job_id,
            title="贪吃蛇方案评审",
            agenda="讨论是否加入【穿墙传送】机制（代号 PORTAL-9），请简短发言。",
            speaker_order=["策划", "程序", "人类主席"],
            delivery_mode=DeliveryMode.PACKAGED_PUSH,
        )

        # Round 1: Antigravity (策划) speaks -> Westminster forwards -> Codex (程序) responds
        r1 = await engine.run_round(
            mtg.meeting_id,
            instruction="请用不超过40字发表你的初步意见，并在回复中提到代号 PORTAL-9。",
            include_human=False,
        )
        assert len(r1["turns"]) == 2
        for turn in r1["turns"]:
            assert turn["status"] == TaskStatus.COMPLETED.value
            assert turn["response_text"]
            print(f"\n[R1 {turn['seat_name']} ({turn['provider']})]: {turn['response_text']}")

        # Human speaks between rounds
        await engine.human_speak(
            mtg.meeting_id,
            "人类补充约束：必须支持无边界穿墙，且首版用 Python 标准库 curses/终端实现。",
        )

        # Round 2: Verify multi-turn memory + forwarding of human speech
        r2 = await engine.run_round(
            mtg.meeting_id,
            instruction="结合人类主席刚才的约束和上一轮讨论，用不超过40字给出你的修订结论。",
            include_human=False,
        )
        assert len(r2["turns"]) == 2
        for turn in r2["turns"]:
            assert turn["status"] == TaskStatus.COMPLETED.value
            assert turn["response_text"]
            print(f"\n[R2 {turn['seat_name']} ({turn['provider']})]: {turn['response_text']}")

        # Weighted voting: AI votes + Human higher-weight vote
        motion = engine.propose_motion(
            mtg.meeting_id,
            title="立项：带 PORTAL-9 穿墙机制的 Python 终端贪吃蛇",
            description="按人类主席约束进入开发。",
        )
        ai_vote_res = await engine.call_ai_votes(motion.motion_id, parallel=False)
        print("\n[AI VOTES]:", ai_vote_res["recorded_votes"])
        assert len(ai_vote_res["recorded_votes"]) == 2

        engine.cast_vote(motion.motion_id, "人类主席", "赞成", "拍板通过")
        tally = await engine.tally_votes(motion.motion_id, finalize=True)
        print("\n[FINAL TALLY]:", tally.model_dump())

        assert tally.human_voted is True
        assert tally.total_weight_cast == 5.0
        assert tally.passed is True
        assert "turn_completed" in callbacks_seen
        assert "round_completed" in callbacks_seen
        assert "human_spoke" in callbacks_seen
        assert "motion_tallied" in callbacks_seen
    finally:
        await engine.close()
