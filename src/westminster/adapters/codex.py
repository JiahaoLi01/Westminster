"""Codex app-server (JSON-RPC 2.0 over stdio) runtime adapter."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from westminster.adapters.base import DeltaCallback, ProgressCallback, SeatAdapter, TurnResult
from westminster.models import Job, Seat


def resolve_codex_binary(explicit_path: str | None = None) -> list[str]:
    """Locate the codex CLI executable cleanly on Windows/POSIX."""
    if explicit_path:
        return [explicit_path]
    env_bin = os.environ.get("WESTMINSTER_CODEX_BIN")
    if env_bin:
        return [env_bin]
    for candidate in ("codex.cmd", "codex.exe", "codex"):
        found = shutil.which(candidate)
        if found:
            return [found]
    # Fallback to WindowsApps bundled OpenAI.Codex runtime if present.
    winapps = Path(r"C:\Program Files\WindowsApps")
    if winapps.exists():
        matches = sorted(winapps.glob("OpenAI.Codex_*"), reverse=True)
        for m in matches:
            exe = m / "app" / "resources" / "codex.exe"
            if exe.exists():
                return [str(exe)]
    raise FileNotFoundError(
        "Could not locate `codex` CLI binary. Install `@openai/codex` (>=0.174.0) "
        "or set WESTMINSTER_CODEX_BIN."
    )


def _normalize_codex_sandbox(sandbox: str | None) -> str:
    val = (sandbox or "danger-full-access").strip().lower()
    if val in ("full", "full-access", "danger-full-access", "turbo", "always-proceed"):
        return "danger-full-access"
    if val in ("workspace-write", "write"):
        return "workspace-write"
    if val in ("read-only", "readonly"):
        return "read-only"
    return sandbox or "danger-full-access"


def _normalize_codex_approval(policy: str | None) -> str:
    val = (policy or "never").strip().lower()
    if val in ("never", "always-proceed", "turbo", "auto-approve"):
        return "never"
    if val in ("on-request", "untrusted"):
        return val
    return "never"


def _normalize_codex_effort(effort: str | None, default: str = "xhigh") -> str:
    val = (effort or default).strip().lower()
    if val in ("xhigh", "extra high", "extra-high", "extra_high", "extra", "极高"):
        return "xhigh"
    return val or default


async def _read_line_unbounded(stream: asyncio.StreamReader) -> bytes:
    """Read a newline-delimited line of arbitrary size without raising LimitOverrunError."""
    buf = bytearray()
    while True:
        try:
            chunk = await stream.readuntil(b"\n")
            if not buf:
                return chunk
            buf.extend(chunk)
            return bytes(buf)
        except asyncio.IncompleteReadError as exc:
            if exc.partial:
                buf.extend(exc.partial)
            return bytes(buf)
        except asyncio.LimitOverrunError as exc:
            if exc.consumed > 0:
                buf.extend(await stream.readexactly(exc.consumed))
            else:
                part = await stream.read(1024 * 1024)
                if not part:
                    return bytes(buf)
                buf.extend(part)


class CodexAppServerAdapter(SeatAdapter):
    """Manages a persistent `codex app-server --listen stdio://` subprocess.

    Supports:
    - Multi-thread concurrent sessions (`thread/start`, `thread/resume`)
    - Role persona injection via `developerInstructions`
    - Full-access default (`danger-full-access` + `never` approval) & `xhigh` reasoning effort
    - Multi-turn context continuity (`turn/start`)
    - Native streaming deltas (`item/agentMessage/delta`) and `turn/completed` callbacks
    - Structured output schemas (`outputSchema`) for ballot/vote rounds
    """

    def __init__(
        self,
        binary: str | None = None,
        *,
        ephemeral: bool = False,
        default_effort: str = "xhigh",
    ) -> None:
        self._explicit_binary = binary
        self._ephemeral = ephemeral
        self._default_effort = default_effort
        self._proc: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._start_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._req_id = 0
        self._pending_responses: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._loaded_threads: set[str] = set()
        self._thread_policies: dict[str, tuple[str, str]] = {}
        # Active turn collectors keyed by turn_id (and pending per thread while turn/start races).
        self._turn_queues: dict[str, asyncio.Queue[dict[str, Any]]] = {}
        self._thread_event_queues: dict[str, asyncio.Queue[dict[str, Any]]] = {}
        self._stderr_tail: list[str] = []

    async def _ensure_started(self) -> None:
        async with self._start_lock:
            if (
                self._proc is not None
                and self._proc.returncode is None
                and self._reader_task is not None
                and not self._reader_task.done()
            ):
                return
            if self._proc is not None or self._reader_task is not None or self._stderr_task is not None:
                await self._close_unlocked()
            cmd = [*resolve_codex_binary(self._explicit_binary), "app-server", "--listen", "stdio://"]
            self._proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=16 * 1024 * 1024,
            )
            self._loaded_threads.clear()
            self._reader_task = asyncio.create_task(self._read_stdout_loop())
            self._stderr_task = asyncio.create_task(self._read_stderr_loop())

            await self._request(
                "initialize",
                {"clientInfo": {"name": "westminster", "version": "0.1.0"}},
            )
            await self._notify("initialized")

    async def _read_stderr_loop(self) -> None:
        proc = self._proc
        assert proc and proc.stderr
        while True:
            line = await _read_line_unbounded(proc.stderr)
            if not line:
                break
            text = line.decode("utf-8", errors="replace").rstrip()
            if text:
                self._stderr_tail.append(text)
                if len(self._stderr_tail) > 50:
                    self._stderr_tail.pop(0)

    async def _read_stdout_loop(self) -> None:
        proc = self._proc
        assert proc and proc.stdout
        loop_exc: BaseException | None = None
        try:
            while True:
                raw = await _read_line_unbounded(proc.stdout)
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue

                # 1. Response to one of our JSON-RPC requests
                if "id" in msg and ("result" in msg or "error" in msg) and "method" not in msg:
                    fut = self._pending_responses.pop(msg["id"], None)
                    if fut and not fut.done():
                        if "error" in msg:
                            fut.set_exception(RuntimeError(f"Codex RPC error: {msg['error']}"))
                        else:
                            fut.set_result(msg["result"])
                    continue

                # 2. Server-initiated request (e.g., approval prompts)
                if "id" in msg and "method" in msg:
                    asyncio.create_task(self._handle_server_request(msg))
                    continue

                # 3. Server notification
                if "method" in msg:
                    params = msg.get("params") or {}
                    thread_id = params.get("threadId")
                    if thread_id and thread_id in self._thread_event_queues:
                        await self._thread_event_queues[thread_id].put(msg)
                    turn_id = params.get("turnId") or (params.get("turn") or {}).get("id")
                    if turn_id and turn_id in self._turn_queues:
                        await self._turn_queues[turn_id].put(msg)
        except asyncio.CancelledError:
            raise
        except BaseException as exc:
            loop_exc = exc
        finally:
            detail = f" ({type(loop_exc).__name__}: {loop_exc})" if loop_exc is not None else ""
            err = RuntimeError(
                f"Codex app-server exited unexpectedly{detail}. stderr="
                + " | ".join(self._stderr_tail[-5:])
            )
            if proc.returncode is None:
                try:
                    proc.terminate()
                except Exception:
                    pass
            if self._proc is proc:
                self._loaded_threads.clear()
            for fut in list(self._pending_responses.values()):
                if not fut.done():
                    fut.set_exception(err)
            self._pending_responses.clear()
            for q in list(self._thread_event_queues.values()):
                await q.put({"method": "__eof__", "error": str(err)})

    async def _handle_server_request(self, msg: dict[str, Any]) -> None:
        """Respond to Codex approval/input requests according to the seat's permission policy."""
        req_id = msg["id"]
        method = msg.get("method", "")
        params = msg.get("params") or {}
        thread_id = params.get("threadId")
        sandbox, approval = self._thread_policies.get(thread_id or "", ("danger-full-access", "never"))
        allow = sandbox != "read-only" and approval == "never"

        if method in (
            "item/commandExecution/requestApproval",
            "item/fileChange/requestApproval",
        ):
            result: dict[str, Any] = {"decision": "acceptForSession" if allow else "decline"}
        elif method in ("applyPatchApproval", "execCommandApproval"):
            result = {"decision": "accept" if allow else "decline"}
        elif method == "item/tool/requestUserInput":
            result = {"answers": {}}
        else:
            result = {}
        await self._send_raw({"jsonrpc": "2.0", "id": req_id, "result": result})

    async def _send_raw(self, payload: dict[str, Any]) -> None:
        assert self._proc and self._proc.stdin
        data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        async with self._write_lock:
            self._proc.stdin.write(data)
            await self._proc.stdin.drain()

    async def _request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if (
            self._proc is None
            or self._proc.returncode is not None
            or self._reader_task is None
            or self._reader_task.done()
        ):
            raise RuntimeError("Codex app-server stdout reader is not running")
        self._req_id += 1
        rid = self._req_id
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending_responses[rid] = fut
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        try:
            await self._send_raw(msg)
        except Exception:
            self._pending_responses.pop(rid, None)
            raise
        return await fut

    async def _notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        await self._send_raw(msg)

    async def _ensure_thread(
        self,
        *,
        job: Job,
        seat: Seat,
        system_instructions: str,
    ) -> str:
        cwd = seat.cwd or job.cwd
        sandbox = _normalize_codex_sandbox(seat.sandbox)
        approval = _normalize_codex_approval(seat.approval_policy)

        if seat.external_session_id:
            if seat.external_session_id in self._loaded_threads:
                self._thread_policies[seat.external_session_id] = (sandbox, approval)
                return seat.external_session_id
            # Try resuming an existing persisted Codex thread across restarts.
            try:
                resume_params: dict[str, Any] = {
                    "threadId": seat.external_session_id,
                    "cwd": cwd,
                    "approvalPolicy": approval,
                    "sandbox": sandbox,
                    "developerInstructions": system_instructions,
                }
                if seat.model:
                    resume_params["model"] = seat.model
                res = await asyncio.wait_for(
                    self._request("thread/resume", resume_params),
                    timeout=120.0,
                )
                tid = res["thread"]["id"]
                self._loaded_threads.add(tid)
                self._thread_policies[tid] = (sandbox, approval)
                return tid
            except Exception as exc:
                self._stderr_tail.append(f"thread/resume failed ({type(exc).__name__}: {exc})")
                # Fall through to create a fresh thread; ensure the subprocess & reader are alive.
                await self._ensure_started()

        start_params: dict[str, Any] = {
            "cwd": cwd,
            "approvalPolicy": approval,
            "sandbox": sandbox,
            "ephemeral": bool(seat.extra_config.get("ephemeral", self._ephemeral)),
            "developerInstructions": system_instructions,
        }
        if seat.model:
            start_params["model"] = seat.model
        res = await self._request("thread/start", start_params)
        tid = res["thread"]["id"]
        self._loaded_threads.add(tid)
        self._thread_policies[tid] = (sandbox, approval)
        # Name the thread nicely so it is recognizable if opened in Codex desktop/CLI.
        try:
            await self._request(
                "thread/name/set",
                {"threadId": tid, "name": f"[Westminster] {job.name} - {seat.name}"},
            )
        except Exception:
            pass
        return tid

    def drop_session(self, session_id: str) -> None:
        self._loaded_threads.discard(session_id)
        self._thread_policies.pop(session_id, None)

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
        thread_id = await self._ensure_thread(
            job=job,
            seat=seat,
            system_instructions=system_instructions,
        )

        # Subscribe before turn/start so no early delta/completed event is missed.
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._thread_event_queues[thread_id] = queue

        try:
            turn_params: dict[str, Any] = {
                "threadId": thread_id,
                "input": [{"type": "text", "text": prompt}],
                "effort": _normalize_codex_effort(
                    seat.extra_config.get("effort"), self._default_effort
                ),
            }
            if seat.model:
                turn_params["model"] = seat.model
            if output_schema is not None:
                turn_params["outputSchema"] = output_schema

            start_res = await self._request("turn/start", turn_params)
            turn_id = start_res["turn"]["id"]

            deltas: list[str] = []
            completed_item_texts: list[str] = []
            final_status = "completed"
            turn_payload: dict[str, Any] = {}

            while True:
                msg = await queue.get()
                method = msg.get("method")
                if method == "__eof__":
                    raise RuntimeError(msg.get("error", "Codex app-server terminated"))
                params = msg.get("params") or {}

                if method == "item/agentMessage/delta" and params.get("turnId") == turn_id:
                    chunk = params.get("delta", "")
                    if chunk:
                        deltas.append(chunk)
                        if on_delta:
                            res = on_delta(chunk)
                            if asyncio.iscoroutine(res):
                                await res
                        if on_progress:
                            res = on_progress("text", chunk)
                            if asyncio.iscoroutine(res):
                                await res
                elif method in ("item/reasoning/summaryTextDelta", "item/reasoning/textDelta") and params.get("turnId") == turn_id:
                    delta = params.get("delta", "")
                    if delta and on_progress:
                        res = on_progress("thought", delta)
                        if asyncio.iscoroutine(res):
                            await res
                elif method == "item/started" and params.get("turnId") == turn_id:
                    item = params.get("item") or {}
                    itype = item.get("type")
                    if on_progress and itype and itype not in ("agentMessage", "userMessage", "reasoning"):
                        cmd = item.get("command") or item.get("tool") or item.get("name") or ""
                        label = f"{itype}: {str(cmd)[:60]}" if cmd else str(itype)
                        res = on_progress("tool", label)
                        if asyncio.iscoroutine(res):
                            await res
                elif method == "item/completed" and params.get("turnId") == turn_id:
                    item = params.get("item") or {}
                    if item.get("type") == "agentMessage":
                        txt = item.get("text")
                        if isinstance(txt, str) and txt:
                            completed_item_texts.append(txt)
                elif method == "turn/completed":
                    turn_obj = params.get("turn") or {}
                    if turn_obj.get("id") == turn_id:
                        final_status = turn_obj.get("status", "completed")
                        turn_payload = turn_obj
                        break
                elif method == "error" and params.get("turnId") == turn_id:
                    if not params.get("willRetry"):
                        raise RuntimeError(f"Codex turn error: {params}")

            final_text = "".join(deltas).strip()
            if not final_text and completed_item_texts:
                final_text = "\n".join(completed_item_texts).strip()

            return TurnResult(
                text=final_text,
                external_session_id=thread_id,
                external_turn_id=turn_id,
                status=final_status,
                raw=turn_payload,
            )
        finally:
            self._thread_event_queues.pop(thread_id, None)

    async def close(self) -> None:
        async with self._start_lock:
            await self._close_unlocked()

    async def _close_unlocked(self) -> None:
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
        current = asyncio.current_task()
        tasks = [t for t in (self._reader_task, self._stderr_task) if t is not None and t is not current]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._reader_task = None
        self._stderr_task = None
        self._loaded_threads.clear()
