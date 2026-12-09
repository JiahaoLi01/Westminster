"""Westminster CLI entrypoint (`mcp`, `serve`, `doctor`, `status`, `say`, `vote`)."""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import threading
import time
import webbrowser
from typing import Any

import httpx
import uvicorn

from westminster.adapters.antigravity import resolve_agy_binary
from westminster.adapters.codex import resolve_codex_binary
from westminster.engine import ParliamentEngine
from westminster.http_api import create_http_app
from westminster.mcp_server import run_mcp_stdio


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _check_binary_version(cmd: list[str]) -> dict[str, Any]:
    try:
        proc = subprocess.run(
            [*cmd, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
        return {
            "ok": proc.returncode == 0,
            "path": cmd[0],
            "version": (proc.stdout or proc.stderr).strip(),
        }
    except Exception as exc:
        return {"ok": False, "path": cmd[0] if cmd else None, "error": str(exc)}


def cmd_doctor() -> int:
    report: dict[str, Any] = {}
    try:
        codex_cmd = resolve_codex_binary()
        report["codex"] = _check_binary_version(codex_cmd)
    except Exception as exc:
        report["codex"] = {"ok": False, "error": str(exc)}

    try:
        agy_cmd = resolve_agy_binary()
        report["antigravity_acp"] = _check_binary_version(agy_cmd)
    except Exception as exc:
        report["antigravity_acp"] = {"ok": False, "error": str(exc)}

    eng = ParliamentEngine()
    report["data_dir"] = str(eng.store.data_dir)
    report["jobs_count"] = len(eng.list_jobs())
    _print_json(report)
    return 0 if (report["codex"].get("ok") and report["antigravity_acp"].get("ok")) else 1


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="westminster",
        description="Westminster: Local AI Parliament & multi-agent relay hub.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("mcp", help="Run Westminster MCP server over stdio")

    p_serve = sub.add_parser("serve", help="Run local Web GUI, SSE stream & HTTP callback server")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8765)
    p_serve.add_argument("--open", action="store_true", help="Open Web GUI in default browser")

    p_ui = sub.add_parser("ui", help="Start Westminster Web GUI and open it in the browser")
    p_ui.add_argument("--host", default="127.0.0.1")
    p_ui.add_argument("--port", type=int, default=8765)
    p_ui.add_argument("--meeting", dest="meeting_id", default=None)

    p_save = sub.add_parser("save", help="Save a permanent Markdown + JSON snapshot of a meeting")
    p_save.add_argument("meeting_id")
    p_save.add_argument("--label", default="")
    p_save.add_argument("--out", dest="output_dir", default=None)
    p_save.add_argument("--archive", action="store_true")

    sub.add_parser("doctor", help="Check local Codex & Antigravity ACP binaries and DB status")

    p_status = sub.add_parser("status", help="Inspect jobs or a specific meeting state")
    p_status.add_argument("--meeting", dest="meeting_id", default=None)

    p_say = sub.add_parser("say", help="Submit a human speech to an active meeting")
    p_say.add_argument("meeting_id")
    p_say.add_argument("content")
    p_say.add_argument("--seat", default=None, help="Human seat name (auto-detected if omitted)")
    p_say.add_argument("--target", action="append", default=None, help="Target seat(s)")

    p_vote = sub.add_parser("vote", help="Cast a weighted vote on a motion")
    p_vote.add_argument("motion_id")
    p_vote.add_argument("seat_name")
    p_vote.add_argument("choice")
    p_vote.add_argument("--reason", default="")
    p_vote.add_argument("--finalize", action="store_true")

    args = parser.parse_args(argv)

    if args.command == "mcp":
        run_mcp_stdio()
        return

    if args.command in ("serve", "ui"):
        base_url = f"http://{args.host}:{args.port}"
        meeting_q = f"/?meeting={args.meeting_id}" if getattr(args, "meeting_id", None) else ""
        target_url = f"{base_url}{meeting_q}"

        if args.command == "ui":
            # If already running, just open the browser to the existing instance.
            try:
                r = httpx.get(f"{base_url}/health", timeout=0.6)
                if r.status_code == 200 and r.json().get("service") == "westminster":
                    print(f"Westminster GUI already running at {target_url}")
                    webbrowser.open(target_url)
                    return
            except Exception:
                pass

        should_open = args.command == "ui" or getattr(args, "open", False)
        if should_open:
            def _open_when_ready() -> None:
                for _ in range(30):
                    try:
                        r = httpx.get(f"{base_url}/health", timeout=0.4)
                        if r.status_code == 200:
                            webbrowser.open(target_url)
                            return
                    except Exception:
                        time.sleep(0.15)
            threading.Thread(target=_open_when_ready, daemon=True).start()

        print(f"Westminster Chamber GUI listening on {target_url}")
        app = create_http_app()
        uvicorn.run(app, host=args.host, port=args.port)
        return

    if args.command == "save":
        eng = ParliamentEngine()
        res = eng.save_meeting(
            args.meeting_id,
            label=args.label,
            output_dir=args.output_dir,
            archive=args.archive,
        )
        _print_json(res)
        return

    if args.command == "doctor":
        sys.exit(cmd_doctor())

    eng = ParliamentEngine()
    if args.command == "status":
        if args.meeting_id:
            _print_json(eng.get_meeting_state(args.meeting_id))
        else:
            _print_json(
                {
                    "jobs": [j.model_dump() for j in eng.list_jobs()],
                    "meetings": [m.model_dump() for m in eng.list_meetings()],
                }
            )
        return

    if args.command == "say":
        res = asyncio.run(
            eng.human_speak(
                args.meeting_id,
                args.content,
                seat_name=args.seat,
                target_seats=args.target,
            )
        )
        _print_json(res)
        return

    if args.command == "vote":
        vote = eng.cast_vote(args.motion_id, args.seat_name, args.choice, args.reason)
        tally = asyncio.run(eng.tally_votes(args.motion_id, finalize=args.finalize))
        _print_json({"vote": vote.model_dump(), "tally": tally.model_dump()})
        return


if __name__ == "__main__":
    main()
