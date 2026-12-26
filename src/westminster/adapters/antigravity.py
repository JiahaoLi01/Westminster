"""Antigravity ACP (`agy acp` JSON-RPC 2.0 over stdio) runtime adapter."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from pathlib import Path
from typing import Any

from westminster.adapters.base import DeltaCallback, ProgressCallback, SeatAdapter, TurnResult
from westminster.models import Job, Seat

TURBO_SANDBOX_VALUES = {"turbo", "always-proceed", "danger-full-access", "full-access", "full"}


def resolve_agy_binary(explicit_path: str | None = None) -> list[str]:
    """Locate the `agy` CLI executable on Windows/POSIX."""
    if explicit_path:
        return [explicit_path]
    env_bin = os.environ.get("WESTMINSTER_AGY_BIN")
    if env_bin:
        return [env_bin]
    for candidate in ("agy.exe", "agy"):
        found = shutil.which(candidate)
        if found:
            return [found]
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        default_win = Path(local_app_data) / "agy" / "bin" / "agy.exe"
        if default_win.exists():
            return [str(default_win)]
    home_bin = Path.home() / ".local" / "bin" / "agy"
    if home_bin.exists():
        return [str(home_bin)]
    raise FileNotFoundError(
        "Could not locate `agy` CLI binary. Install it via "
        "`irm https://antigravity.google/cli/install.ps1 | iex` or set WESTMINSTER_AGY_BIN."
    )


def _normalize_thought_level(level: str | None, default: str | None = "xhigh") -> str | None:
    raw = level if level is not None else default
    if not raw:
        return None
    val = str(raw).strip().lower()
    if val in ("xhigh", "extra high", "extra-high", "extra_high", "extra", "极高"):
        return "xhigh"
    return val


def _is_turbo_seat(seat: Seat, default_turbo: bool) -> bool:
    sb = (seat.sandbox or "").strip().lower()
    if not sb:
        return default_turbo
    return sb in TURBO_SANDBOX_VALUES


def _resolve_acp_mode(seat: Seat, is_turbo: bool, default_mode: str) -> str:
    explicit = seat.extra_config.get("mode")
    if explicit:
        return str(explicit)
    sb = (seat.sandbox or "").strip().lower()
    if sb in ("read-only", "readonly", "plan"):
        return "plan"
    if sb in ("workspace-write", "accept-edits"):
        return "accept-edits"
    if is_turbo:
        return default_mode
    return "default"


class _AcpProcess:
    """Single managed `agy acp` subprocess (either turbo or restricted)."""

    def __init__(
        self,
        *,
        explicit_binary: str | None,
        turbo: bool,
        default_thought_level: str | None,
        default_mode: str,
        mcp_servers: list[dict[str, Any]],
    ) -> None:
        self._explicit_binary = explicit_binary
        self._turbo = turbo
        self._default_thought_level = default_thought_level
        self._default_mode = default_mode
        self._mcp_servers = mcp_servers
        self._proc: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._start_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._req_id = 0
        self._pending_responses: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._loaded_sessions: set[str] = set()
        self._session_bootstrapped: set[str] = set()
        self._session_queues: dict[str, asyncio.Queue[dict[str, Any]]] = {}
        self._stderr_tail: list[str] = []

    async def _ensure_started(self) -> None:
        async with self._start_lock:
            if self._proc is not None and self._proc.returncode is None:
                return
            cmd = [*resolve_agy_binary(self._explicit_binary), "acp"]
            if self._turbo:
                # Antigravity Turbo preset: skip interactive permission prompts & sandbox gates.
                cmd.append("--dangerously-skip-permissions")
            else:
                cmd.append("--sandbox")
            self._proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=16 * 1024 * 1024,
            )
            self._loaded_sessions.clear()
            self._reader_task = asyncio.create_task(self._read_stdout_loop())
            self._stderr_task = asyncio.create_task(self._read_stderr_loop())

            await self._request(
                "initialize",
                {
                    "protocolVersion": 1,
                    "clientCapabilities": {},
                    "clientInfo": {"name": "westminster", "version": "0.1.0"},
                },
            )

    async def _read_stderr_loop(self) -> None:
        assert self._proc and self._proc.stderr
        while True:
            line = await self._proc.stderr.readline()
            if not line:
                break
            text = line.decode("utf-8", errors="replace").rstrip()
            if text:
                self._stderr_tail.append(text)
                if len(self._stderr_tail) > 50:
                    self._stderr_tail.pop(0)

    async def _read_stdout_loop(self) -> None:
        assert self._proc and self._proc.stdout
        try:
            while True:
                raw = await self._proc.stdout.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue

                if "id" in msg and ("result" in msg or "error" in msg) and "method" not in msg:
                    fut = self._pending_responses.pop(msg["id"], None)
                    if fut and not fut.done():
                        if "error" in msg:
                            fut.set_exception(RuntimeError(f"Antigravity ACP error: {msg['error']}"))
                        else:
                            fut.set_result(msg["result"])
                    continue

                if "id" in msg and "method" in msg:
                    asyncio.create_task(self._handle_agent_request(msg))
                    continue

                if msg.get("method") == "session/update":
                    params = msg.get("params") or {}
                    sid = params.get("sessionId")
                    if sid and sid in self._session_queues:
                        await self._session_queues[sid].put(msg)
        finally:
            err = RuntimeError(
                "Antigravity ACP server exited unexpectedly. stderr="
                + " | ".join(self._stderr_tail[-5:])
            )
            for fut in list(self._pending_responses.values()):
                if not fut.done():
                    fut.set_exception(err)
            self._pending_responses.clear()
            for q in list(self._session_queues.values()):
                await q.put({"method": "__eof__", "error": str(err)})

    async def _handle_agent_request(self, msg: dict[str, Any]) -> None:
        """Handle `session/request_permission` according to turbo vs restricted mode."""
        req_id = msg["id"]
        method = msg.get("method", "")
        params = msg.get("params") or {}
        if method == "session/request_permission":
            options = params.get("options") or []
            chosen_id = None
            preferred_kinds = (
                ("allow_always", "allow_once")
                if self._turbo
                else ("reject_once", "reject_always")
            )
            for kind in preferred_kinds:
                for opt in options:
                    if opt.get("kind") == kind:
                        chosen_id = opt.get("optionId")
                        break
                if chosen_id:
                    break
            if chosen_id:
                result: dict[str, Any] = {
                    "outcome": {"outcome": "selected", "optionId": chosen_id}
                }
            else:
                result = {"outcome": {"outcome": "cancelled"}}
            await self._send_raw({"jsonrpc": "2.0", "id": req_id, "result": result})
        else:
            await self._send_raw(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Unsupported client method: {method}"},
                }
            )

    async def _send_raw(self, payload: dict[str, Any]) -> None:
        assert self._proc and self._proc.stdin
        data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        async with self._write_lock:
            self._proc.stdin.write(data)
            await self._proc.stdin.drain()

    async def _request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._req_id += 1
        rid = self._req_id
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending_responses[rid] = fut
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        await self._send_raw(msg)
        return await fut

    async def _configure_session(self, session_id: str, seat: Seat) -> None:
        if seat.model:
            try:
                await self._request(
                    "session/set_config_option",
                    {"sessionId": session_id, "configId": "model", "value": seat.model},
                )
            except Exception:
                try:
                    await self._request(
                        "session/set_model",
                        {"sessionId": session_id, "modelId": seat.model},
                    )
                except Exception:
                    pass

        thought = _normalize_thought_level(
            seat.extra_config.get("thought_level"), self._default_thought_level
        )
        if thought:
            try:
                await self._request(
                    "session/set_config_option",
                    {"sessionId": session_id, "configId": "thought_level", "value": thought},
                )
            except Exception:
                pass

        mode = _resolve_acp_mode(seat, self._turbo, self._default_mode)
        if mode:
            try:
                await self._request(
                    "session/set_config_option",
                    {"sessionId": session_id, "configId": "mode", "value": mode},
                )
            except Exception:
                pass

    async def _ensure_session(
        self,
        *,
        job: Job,
        seat: Seat,
        system_instructions: str,
    ) -> tuple[str, bool]:
        cwd = seat.cwd or job.cwd
        mcp_servers = seat.extra_config.get("mcp_servers", self._mcp_servers)

        if seat.external_session_id:
            if seat.external_session_id in self._loaded_sessions:
                return seat.external_session_id, False
            for method in ("session/load", "session/resume"):
                try:
                    await self._request(
                        method,
                        {
                            "sessionId": seat.external_session_id,
                            "cwd": cwd,
                            "mcpServers": mcp_servers,
                        },
                    )
                    self._loaded_sessions.add(seat.external_session_id)
                    self._session_bootstrapped.add(seat.external_session_id)
                    await self._configure_session(seat.external_session_id, seat)
                    return seat.external_session_id, False
                except Exception:
                    continue

        new_params: dict[str, Any] = {
            "cwd": cwd,
            "mcpServers": mcp_servers,
            "_meta": {
                "antigravity": {
                    "systemPrompt": {"append": system_instructions},
                }
            },
        }
        try:
            res = await self._request("session/new", new_params)
        except Exception:
            res = await self._request("session/new", {"cwd": cwd, "mcpServers": mcp_servers})
        sid = res["sessionId"]
        self._loaded_sessions.add(sid)
        await self._configure_session(sid, seat)
        return sid, True

    def drop_session(self, session_id: str) -> None:
        self._loaded_sessions.discard(session_id)
        self._session_bootstrapped.discard(session_id)

    async def send_turn(
        self,
        *,
        job: Job,
        seat: Seat,
        all_seats: list[Seat],
        prompt: str,
        system_instructions: str,
        output_schema: dict[str, Any] | None = None,
        on_delta: DeltaCallback | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> TurnResult:
        await self._ensure_started()
        session_id, is_new = await self._ensure_session(
            job=job,
            seat=seat,
            system_instructions=system_instructions,
        )

        full_prompt = prompt
        if is_new and session_id not in self._session_bootstrapped:
            full_prompt = f"{system_instructions}\n\n---\n\n{prompt}"
            self._session_bootstrapped.add(session_id)

        if output_schema is not None:
            full_prompt += (
                "\n\n请严格仅输出符合以下 JSON Schema 的纯 JSON（不要加 Markdown 代码块）：\n"
                + json.dumps(output_schema, ensure_ascii=False)
            )

        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._session_queues[session_id] = queue
        chunks: list[str] = []

        async def _emit_progress(kind: str, text: str) -> None:
            if on_progress and text:
                res = on_progress(kind, text)
                if asyncio.iscoroutine(res):
                    await res

        def _extract_text(content: Any) -> str:
            if isinstance(content, str):
                return content
            if isinstance(content, dict):
                if isinstance(content.get("text"), str):
                    return content["text"]
                inner = content.get("content")
                if isinstance(inner, dict) and isinstance(inner.get("text"), str):
                    return inner["text"]
            return ""

        def _describe_tool(upd: dict[str, Any]) -> str:
            title = str(upd.get("title") or upd.get("name") or upd.get("toolName") or "").strip()
            kind = str(upd.get("kind") or "").strip()
            status = str(upd.get("status") or "").strip()
            raw_in = upd.get("rawInput") or upd.get("input") or {}
            detail = ""
            if isinstance(raw_in, dict):
                for key in ("Path", "path", "file_path", "CommandLine", "command", "query", "pattern"):
                    val = raw_in.get(key)
                    if isinstance(val, str) and val.strip():
                        v = val.strip()
                        if "\\" in v or "/" in v:
                            v = Path(v).name or v
                        detail = v[:60]
                        break
            label = title or kind or "tool"
            if detail and detail not in label:
                label = f"{label}: {detail}"
            if status in ("completed", "failed"):
                return ""
            return label

        seen_tools: set[str] = set()

        async def drain_updates() -> None:
            while True:
                msg = await queue.get()
                if msg.get("method") == "__done__":
                    break
                if msg.get("method") == "__eof__":
                    raise RuntimeError(msg.get("error", "Antigravity ACP terminated"))
                update = (msg.get("params") or {}).get("update") or {}
                kind = update.get("sessionUpdate")
                if kind == "agent_message_chunk":
                    txt = _extract_text(update.get("content"))
                    if txt:
                        chunks.append(txt)
                        if on_delta:
                            res = on_delta(txt)
                            if asyncio.iscoroutine(res):
                                await res
                        await _emit_progress("text", txt)
                elif kind == "agent_thought_chunk":
                    txt = _extract_text(update.get("content"))
                    if txt:
                        await _emit_progress("thought", txt)
                elif kind in ("tool_call", "tool_call_update"):
                    call_id = str(update.get("toolCallId") or update.get("id") or "")
                    label = _describe_tool(update)
                    if label:
                        dedup_key = f"{call_id}:{label}"
                        if dedup_key not in seen_tools:
                            seen_tools.add(dedup_key)
                            await _emit_progress("tool", label)
                elif kind == "plan":
                    entries = update.get("entries") or []
                    for ent in entries:
                        if isinstance(ent, dict) and ent.get("status") == "in_progress":
                            c = str(ent.get("content") or "").strip()
                            if c:
                                await _emit_progress("status", c[:80])
                                break

        drain_task = asyncio.create_task(drain_updates())
        try:
            prompt_res = await self._request(
                "session/prompt",
                {
                    "sessionId": session_id,
                    "prompt": [{"type": "text", "text": full_prompt}],
                },
            )
            await asyncio.sleep(0)
            await queue.put({"method": "__done__"})
            await drain_task

            stop_reason = prompt_res.get("stopReason", "end_turn")
            usage = prompt_res.get("usage") or {}
            return TurnResult(
                text="".join(chunks).strip(),
                external_session_id=session_id,
                status="completed" if stop_reason == "end_turn" else str(stop_reason),
                usage=usage,
                raw=prompt_res,
            )
        except Exception:
            drain_task.cancel()
            raise
        finally:
            self._session_queues.pop(session_id, None)

    async def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None:
            if proc.stdin is not None:
                try:
                    proc.stdin.close()
                except Exception:
                    pass
            if proc.returncode is None:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=3.0)
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()
            transport = getattr(proc, "_transport", None)
            if transport is not None:
                transport.close()
        tasks = [t for t in (self._reader_task, self._stderr_task) if t is not None]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._reader_task = None
        self._stderr_task = None
        self._loaded_sessions.clear()
        self._session_bootstrapped.clear()


class AntigravityAcpAdapter(SeatAdapter):
    """Manages `agy acp` subprocesses with Turbo enabled by default and per-seat overrides.

    - Turbo seats (default for Antigravity): run on `agy acp --dangerously-skip-permissions`
      with ACP mode `auto` and automatic permission approval.
    - Restricted seats (e.g. `sandbox="read-only"` or `"plan"`): run on a separate
      sandboxed `agy acp --sandbox` worker that declines interactive escalation requests.
    """

    def __init__(
        self,
        binary: str | None = None,
        *,
        default_thought_level: str | None = "xhigh",
        default_mode: str = "auto",
        mcp_servers: list[dict[str, Any]] | None = None,
        dangerously_skip_permissions: bool = True,
    ) -> None:
        self._explicit_binary = binary
        self._default_thought_level = default_thought_level
        self._default_mode = default_mode
        self._mcp_servers = mcp_servers or []
        self._default_turbo = dangerously_skip_permissions
        self._processes: dict[bool, _AcpProcess] = {}

    def _get_process(self, turbo: bool) -> _AcpProcess:
        proc = self._processes.get(turbo)
        if proc is None:
            proc = _AcpProcess(
                explicit_binary=self._explicit_binary,
                turbo=turbo,
                default_thought_level=self._default_thought_level,
                default_mode=self._default_mode,
                mcp_servers=self._mcp_servers,
            )
            self._processes[turbo] = proc
        return proc

    def drop_session(self, session_id: str) -> None:
        for proc in self._processes.values():
            proc.drop_session(session_id)

    async def send_turn(
        self,
        *,
        job: Job,
        seat: Seat,
        all_seats: list[Seat],
        prompt: str,
        system_instructions: str,
        output_schema: dict[str, Any] | None = None,
        on_delta: DeltaCallback | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> TurnResult:
        turbo = _is_turbo_seat(seat, self._default_turbo)
        proc = self._get_process(turbo)
        return await proc.send_turn(
            job=job,
            seat=seat,
            all_seats=all_seats,
            prompt=prompt,
            system_instructions=system_instructions,
            output_schema=output_schema,
            on_delta=on_delta,
            on_progress=on_progress,
        )

    async def close(self) -> None:
        for proc in list(self._processes.values()):
            await proc.close()
        self._processes.clear()
