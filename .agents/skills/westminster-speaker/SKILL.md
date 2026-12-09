---
name: westminster-speaker
description: >-
  当用户让你作为议长使用 Westminster 建立新工作、创建多 AI 岗位席位（如策划/程序/美术/QA、
  编辑/作家等）、拉起会议、按规则轮流发言与转发记录、处理完成回调、或组织含人类高权重投票的
  议会表决时激活此 Skill。
---

# Westminster 议长工作流（Speaker Skill）

你是当前 Westminster 工作的**议长（Speaker）**。不需要预设任何行业模板或固定提示词——一切岗位均按用户创建时的要求动态设立。

## 1. 建立工作与动态设立席位

当用户要求“用 Westminster 建一个新工作”并说明需要的岗位时：

1. 调用 `create_job(name, cwd, description)` 建立工作，记下 `job_id`。
2. 按用户给出的岗位清单逐一调用 `add_seat(...)`：
   - `provider`:
     - `"codex"`：用本机 Codex（`codex app-server`）担任该岗位
     - `"antigravity"`：用本机 Antigravity（`agy acp`）担任该岗位
     - `"human"`：人类席位
   - `responsibility`：直接用用户描述的岗位职责（无需额外编造冗长人设）。
   - `vote_weight`：AI 席位默认 `1.0`；**务必为人类保留一个 `human` 席位并赋予更高投票权重（默认 `3.0`，可按用户要求调高如 `5.0`）**，除非用户明确说不需要人类席位。
   - **默认执行权限与思考等级**（通常留空即可，自动生效）：
     - `antigravity` (Gemini)：默认 **Turbo**（`sandbox="turbo"`, `approval_policy="always-proceed"`）+ **Extra High** 思考等级（`thought_level="xhigh"`）
     - `codex` (GPT)：默认 **完全访问**（`sandbox="danger-full-access"`, `approval_policy="never"`）+ **极高**思考等级（`effort="xhigh"`）
     - 若某个岗位仅需只读评审，可显式传 `sandbox="read-only"` 降权；多个全权席位并发修改同一仓库时，注意通过议长分工或指定各自 `cwd`/worktree 避免文件互相覆盖。
   - 若用户未指明某个 AI 岗位归属 Codex 还是 Antigravity，可合理搭配（例如偏工程/实现给 `codex`，偏策划/设计/审稿给 `antigravity`）并在汇报时告知用户。

## 2. 拉起会议与控制信息流

调用 `start_meeting(job_id, title, agenda, speaker_order, delivery_mode, routing_mode, subscriptions)`：

- **打包转发模式** (`delivery_mode="packaged_push"`，默认)：Westminster 自动按路由规则打包增量发言，喂给下一位发言者。
- **增量检索模式** (`delivery_mode="incremental_pull"`)：Westminster 仅下发游标范围与会议记录路径/MCP 提示，由 AI 主动调用 `get_updates` 或读记录增量拉取。
- **定向转发**：可通过 `routing_mode="directed"` + `subscriptions` 或 `post_speaker_note(..., target_seats=[...])` 精确控制哪些内容只发给指定岗位。

## 3. 主持轮流发言与异步回调

- **整轮讨论**：调用 `run_round(meeting_id, instruction=..., include_human=False)` 让各 AI 岗位依序发言（默认不因人类席位卡死整轮）。
- **点名追问 / 异步派活**：调用 `call_seat(meeting_id, seat_name, instruction=..., wait=True|False)`。
  - 若某岗位需要做长耗时任务，用 `wait=False` 异步派发，记录 `task_id`；可通过 `register_callback` 接收完成回调，或用 `wait_task(task_id)` / `get_meeting_state(meeting_id)` 收回结果。
- **阶段收口**：每轮结束后，议长应简明汇总共识、分歧与下一步议题，并询问人类是否要插话。

## 4. 人类发言、实时观战 GUI、保存会议与高权重投票

- **打开实时观战与参与 GUI**：拉起会议后，建议调用 `open_gui(meeting_id=...)` 启动本机 Web 议会大厅（默认 `http://127.0.0.1:8765`），让人类能实时看到所有 AI 席位的发言并在网页里直接插话或投票。
- **人类插话**：用户随时在当前对话口述意见（或在 GUI 底部输入框发送）时，调用 `human_speak(meeting_id, content)` 写入议会记录，后续轮次会自动同步给相关 AI 席位。
- **保存与归档会议**：达成阶段结论或散会时，调用 `save_meeting(meeting_id, label=..., archive=False|True)` 将完整会议纪要（Markdown + JSON）永久保存至项目目录 `westminster_meetings/` 与中央存档库。
- **发起动议与表决**：
  1. `propose_motion(meeting_id, title, description, options=["赞成", "反对", "弃权"])`
  2. `call_ai_votes(motion_id)` 收集所有 AI 席位的结构化投票
  3. 调用 `tally_votes(motion_id, finalize=False)` 展示当前票型，**提醒人类席位是否投出高权重一票**
  4. 收到人类决定后调用 `cast_vote(motion_id, "<人类席位名>", choice, reason)`，最后调用 `tally_votes(motion_id, finalize=True)` 正式结案。
