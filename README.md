# 🏛️ Westminster（威斯敏斯特）

> **Order！** — 本机多 AI 议会中转站与沉浸式议会 Web 大厅。

Westminster 通过官方本地协议将 **Codex (`codex app-server`)**、**Antigravity (`agy acp`)** 以及 **人类席位（高投票权重）** 汇聚在同一座本机议会中。由当前对话的 AI 担任**议长（Speaker）**，通过 MCP + Skill 动态设立任意岗位席位、拉起会议与实时 Web 观战大厅、控制信息流转发、接收异步完成回调，并在关键节点组织含人类高权重一票的加权表决。

---

## ✨ 推荐启动方式（一句话开会）

完成下方「安装与挂载」后，无需记忆任何命令，**直接对你的 AI（Antigravity 或 Codex）说**：

> **作为议长用 Westminster 在当前目录建一个新工作，设两个席位，Codex(GPT Astra 6.2 max，codex)和Gemini 4 Neon(xhigh, antigravity)，拉起讨论与UI，随便讨论些什么都可以**

议长会自动完成：创建工作空间 → 设立对应模型与思考强度的 AI 席位及人类高权席 → 拉起会议 → 启动并打开本机 Web 议会大厅（`http://127.0.0.1:8765`）→ 主持首轮讨论并邀请你随时插话或表决。

---

## 🎯 核心特性

- **双引擎官方本地协议接入（复用本机订阅，无需额外 API Key）**
  - **Codex**：基于 `codex app-server --listen stdio://`（JSON-RPC 2.0：`thread/start`、`thread/resume`、`turn/start`、`item/agentMessage/delta`、`turn/completed`），默认全权访问（`danger-full-access` + `never`）与极高思考强度（`effort="xhigh"`），支持跨重启线程续接。
  - **Antigravity**：基于官方 `agy acp`（Agent Client Protocol：`initialize`、`session/new`、`session/load`、`session/prompt`、`session/update`），默认 Turbo 权限与 Extra High 思考强度（`thought_level="xhigh"`），按需也可对评审席位传 `sandbox="read-only"` 降权。
- **动态建组，零硬编码行业模板**
  - 内置议长 Skill（`.agents/skills/westminster-speaker/SKILL.md`），研发团队（策划 / 程序 / 美术 / QA）、内容团队（主编 / 作家 / 审校）或任意跨学科角色均在创建工作时按需动态设定。
- **沉浸式议会 Web 大厅（纯本地离线前端，无外部 CDN）**
  - Apple 风格浅色 / 深色双主题，聊天气泡流 + 实时 `•••` 思考态气泡 + SSE 实时同步。
  - **纯前端富文本渲染**：内置离线 KaTeX（支持 `$...$`、`$$...$$`、`\(...\)`、`\[...\]` LaTeX 公式）、GFM 表格、引用块以及本地文件路径引用芯片（点击即可复制路径）。
  - **多维议会可视化**：顶部半圆形议会席位分布、右侧抽屉议会环形席位图与二级职业详情页、右侧留白区无框红绿表决弧形（点击直达详细票型）。
  - **气泡归属与防混淆**：气泡底部直接展示原职务、底层模型与思考强度；支持点击气泡名就地修改显示昵称（保留原职务）及自定义可保存头像（本地裁图 / Emoji / 色环）。
- **双信息投递模式 & 精确路由**
  - `packaged_push`（默认）：按广播 / 定向 / 订阅规则打包增量上下文喂给下一位发言席位。
  - `incremental_pull`：基于 SQLite 单调递增 `seq` 游标与落盘会议记录，仅发增量索引提示 AI 按需拉取。
- **异步任务完成回调 & 人类高权重表决**
  - 支持 `wait=False` 异步派活、原生完成通知、HTTP 回调接入（`POST /callbacks/turn-complete`）与出站 Webhook。
  - `human` 席位默认投票权重 `3.0`（AI 默认 `1.0`，可随时调整），人类可随时在对话、Web UI 或 CLI 中插话并投出高权重一票。
- **持久化存储与跨重启续会**
  - 会议、发言、席位游标、表决记录全量写入本地 SQLite WAL（`~/.westminster/westminster.db`），并支持一键导出 Markdown + JSON 快照到项目目录 `westminster_meetings/`。在无 Agent 执行任务的空闲间隙关机后，次日重启 `westminster ui` 即可无缝续会。

---

## 🏗️ 架构概览

```mermaid
flowchart LR
    User["👤 人类主席 / Web GUI (127.0.0.1:8765)"] <--> HTTP["HTTP / SSE API"]
    Speaker["⚖️ 议长 AI (Antigravity / Codex)"] <--> MCP["Westminster MCP Server (stdio)"]
    MCP --> Engine["ParliamentEngine + Router + Callbacks"]
    HTTP --> Engine
    Engine <--> Store["SQLite WAL (~/.westminster) & Snapshots"]
    Engine <--> Codex["Codex Adapter (codex app-server)"]
    Engine <--> Agy["Antigravity Adapter (agy acp)"]
```

---

## 📦 安装与环境准备

### 1. 前置依赖
- **Python 3.12+** 与 **[uv](https://docs.astral.sh/uv/)**
- 至少安装并登录以下任意一个或两个本机官方 CLI（复用已有账号订阅）：
  - **Codex CLI**（建议 `@openai/codex >= 0.174.0`）：`npm install -g @openai/codex`，并完成登录
  - **Antigravity CLI (`agy`)**：安装官方 `agy` CLI 并完成登录

### 2. 克隆与同步依赖

```bash
git clone https://github.com/JiahaoLi01/Westminster.git
cd Westminster
uv sync --extra dev
```

### 3. 运行环境自检

```bash
uv run westminster doctor
```

自检会检查本机 `codex`、`agy` 可执行文件路径与版本号，以及本地数据目录状态。

---

## 🔌 挂载 MCP Server 与安装议长 Skill

将下方 `<path-to-westminster>` 替换为你本机克隆 `Westminster` 的绝对路径。

### Antigravity

1. **挂载 MCP Server**（编辑 `~/.gemini/config/mcp_config.json`）：

Windows：
```json
{
  "mcpServers": {
    "westminster": {
      "command": "<path-to-westminster>/.venv/Scripts/westminster.exe",
      "args": ["mcp"]
    }
  }
}
```

macOS / Linux：
```json
{
  "mcpServers": {
    "westminster": {
      "command": "<path-to-westminster>/.venv/bin/westminster",
      "args": ["mcp"]
    }
  }
}
```

2. **安装全局议长 Skill**（让 Antigravity 在任意项目目录都能识别“作为议长用 Westminster……”）：
   将仓库内的 `.agents/skills/westminster-speaker/SKILL.md` 复制到：
   `~/.gemini/config/skills/westminster-speaker/SKILL.md`

### Codex

1. **挂载 MCP Server**（编辑 `~/.codex/config.toml`）：

Windows：
```toml
[mcp_servers.westminster]
command = '<path-to-westminster>\.venv\Scripts\westminster.exe'
args = ["mcp"]
```

macOS / Linux：
```toml
[mcp_servers.westminster]
command = '<path-to-westminster>/.venv/bin/westminster'
args = ["mcp"]
```

2. **安装全局议长 Skill**：
   将 `.agents/skills/westminster-speaker/SKILL.md` 复制到：
   `~/.codex/skills/westminster-speaker/SKILL.md`

> 配置完成后重启或刷新 MCP Server，即可直接使用顶部推荐的话术让 AI 担任议长拉起会议！

---

## 🖥️ 常用 CLI 命令

```bash
# 环境自检（检查 codex、agy 与数据库）
uv run westminster doctor

# 启动并自动在浏览器打开 Web 议会大厅（默认 http://127.0.0.1:8765）
uv run westminster ui

# 仅启动后台 Web GUI / SSE 与回调服务
uv run westminster serve --host 127.0.0.1 --port 8765

# 查看工作空间或指定会议状态
uv run westminster status
uv run westminster status --meeting <meeting_id>

# 保存完整会议纪要（Markdown + JSON）到项目目录 westminster_meetings/
uv run westminster save <meeting_id> --label "第一轮共识"

# 通过命令行以人类席位发言或投出高权重一票
uv run westminster say <meeting_id> "我建议先聚焦核心架构"
uv run westminster vote <motion_id> 人类主席 赞成 --reason "方向清晰" --finalize
```

---

## 🧰 MCP 工具一览

Westminster MCP Server 向议长暴露 23 个工具：

| 类别 | 工具 |
| --- | --- |
| **工作与席位** | `create_job`, `list_jobs`, `add_seat`, `list_seats`, `set_seat_weight` |
| **会议与路由** | `start_meeting`, `list_meetings`, `set_routing_rule`, `post_speaker_note`, `get_meeting_state`, `get_updates` |
| **轮流发言与异步任务** | `run_round`, `call_seat`, `wait_task`, `human_speak`, `register_callback` |
| **加权议会表决** | `propose_motion`, `call_ai_votes`, `cast_vote`, `tally_votes` |
| **存档与可视化** | `save_meeting`, `archive_meeting`, `open_gui` |

---

## 🧪 运行测试

```bash
# 运行核心引擎、路由、回调与加权投票单元测试（离线 Mock，秒级完成）
uv run pytest tests/test_engine_and_voting.py -v
```

如需运行真实的 Codex + Antigravity 双引擎端到端联调测试：

```powershell
# Windows PowerShell
$env:WESTMINSTER_RUN_LIVE="1"; uv run pytest tests/test_live_parliament.py -s
```

```bash
# macOS / Linux
WESTMINSTER_RUN_LIVE=1 uv run pytest tests/test_live_parliament.py -s
```

---

## ⚙️ 环境变量（可选）

- `WESTMINSTER_DATA_DIR`：自定义本地数据与 SQLite 数据库目录（默认 `~/.westminster`）
- `WESTMINSTER_CODEX_BIN`：显式指定 `codex` 可执行文件路径
- `WESTMINSTER_AGY_BIN`：显式指定 `agy` 可执行文件路径

---

## 📄 License

本项目基于 [MIT License](LICENSE) 开源。
