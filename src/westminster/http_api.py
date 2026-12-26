"""Local HTTP server powering the Westminster Chamber Web GUI, SSE live stream, and callbacks."""

from __future__ import annotations

import asyncio
import json
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import (
    FileResponse,
    JSONResponse,
    PlainTextResponse,
    Response,
    StreamingResponse,
)
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from westminster.engine import ParliamentEngine

STATIC_DIR = Path(__file__).resolve().parent / "static"


def create_http_app(engine: ParliamentEngine | None = None) -> Starlette:
    owns_engine = engine is None
    eng = engine or ParliamentEngine()
    bg_tasks: set[asyncio.Task[Any]] = set()

    def _spawn(coro: Any) -> None:
        task = asyncio.create_task(coro)
        bg_tasks.add(task)
        task.add_done_callback(bg_tasks.discard)

    @asynccontextmanager
    async def lifespan(_app: Starlette):
        try:
            yield
        finally:
            for t in list(bg_tasks):
                if not t.done():
                    t.cancel()
            if owns_engine:
                await eng.close()

    # ---------- GUI Index ----------

    async def index(_request: Request) -> Response:
        html_path = STATIC_DIR / "index.html"
        if not html_path.exists():
            return PlainTextResponse("Westminster GUI assets not found.", status_code=404)
        return FileResponse(html_path, media_type="text/html; charset=utf-8")

    # ---------- Health & Legacy Routes ----------

    async def health(_request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "ok": True,
                "service": "westminster",
                "data_dir": str(eng.store.data_dir),
            }
        )

    async def list_jobs(_request: Request) -> JSONResponse:
        return JSONResponse({"jobs": [j.model_dump() for j in eng.list_jobs()]})

    async def get_meeting_state(request: Request) -> JSONResponse:
        meeting_id = request.path_params["meeting_id"]
        try:
            return JSONResponse(eng.get_meeting_state(meeting_id))
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)

    async def get_updates(request: Request) -> JSONResponse:
        meeting_id = request.path_params["meeting_id"]
        seat_name = request.query_params.get("seat")
        since_raw = request.query_params.get("since_seq")
        since_seq = int(since_raw) if since_raw is not None else None
        advance = request.query_params.get("advance", "true").lower() != "false"
        try:
            return JSONResponse(
                eng.get_updates(
                    meeting_id,
                    seat_name=seat_name,
                    since_seq=since_seq,
                    advance_cursor=advance,
                )
            )
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)

    async def human_speak(request: Request) -> JSONResponse:
        meeting_id = request.path_params["meeting_id"]
        body = await request.json()
        try:
            res = await eng.human_speak(
                meeting_id,
                content=body["content"],
                seat_name=body.get("seat_name"),
                target_seats=body.get("target_seats"),
            )
            return JSONResponse(res)
        except (KeyError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def cast_vote(request: Request) -> JSONResponse:
        motion_id = request.path_params["motion_id"]
        body = await request.json()
        try:
            vote = eng.cast_vote(
                motion_id,
                seat_name=body["seat_name"],
                choice=body["choice"],
                reason=body.get("reason", ""),
            )
            tally = await eng.tally_votes(motion_id, finalize=bool(body.get("finalize", False)))
            return JSONResponse({"vote": vote.model_dump(), "tally": tally.model_dump()})
        except (KeyError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def callback_turn_complete(request: Request) -> JSONResponse:
        """Inbound webhook for external workers/hooks (e.g. Antigravity Stop hook, Codex hook)."""
        body = await request.json()
        res = await eng.callbacks.ingest_external_completion(
            task_id=body.get("task_id"),
            meeting_id=body.get("meeting_id"),
            seat_name=body.get("seat_name"),
            status=body.get("status", "completed"),
            response_text=body.get("response_text"),
            external_session_id=body.get("external_session_id") or body.get("conversationId"),
            external_turn_id=body.get("external_turn_id"),
            error=body.get("error"),
            metadata=body.get("metadata") or body,
        )
        return JSONResponse(res)

    async def list_callbacks(request: Request) -> JSONResponse:
        meeting_id = request.query_params.get("meeting_id")
        deliveries = eng.store.list_callback_deliveries(meeting_id=meeting_id)
        return JSONResponse({"callbacks": [d.model_dump() for d in deliveries]})

    # ---------- Rich GUI API (/api/*) ----------

    async def api_overview(_request: Request) -> JSONResponse:
        jobs = []
        for j in eng.list_jobs():
            seats = [s.model_dump() for s in eng.list_seats(j.job_id)]
            jobs.append({**j.model_dump(), "seats": seats})
        meetings = eng.store.list_meetings_summary()
        return JSONResponse(
            {
                "data_dir": str(eng.store.data_dir),
                "jobs": jobs,
                "meetings": meetings,
            }
        )

    async def api_stream(request: Request) -> StreamingResponse:
        """Cross-process SSE stream watching SQLite WAL changes every 450ms."""
        meeting_id = request.query_params.get("meeting_id") or None

        async def event_gen():
            last_fp = eng.store.get_change_fingerprint(meeting_id)
            yield f"event: ready\ndata: {json.dumps({'ok': True, 'meeting_id': meeting_id})}\n\n"
            ticks = 0
            while True:
                if await request.is_disconnected():
                    break
                await asyncio.sleep(0.45)
                ticks += 1
                try:
                    fp = eng.store.get_change_fingerprint(meeting_id)
                except Exception:
                    continue
                if fp != last_fp:
                    last_fp = fp
                    payload = json.dumps({"changed": True, "meeting_id": meeting_id})
                    yield f"event: update\ndata: {payload}\n\n"
                elif ticks % 30 == 0:
                    yield ": keepalive\n\n"

        return StreamingResponse(
            event_gen(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    async def api_create_job(request: Request) -> JSONResponse:
        body = await request.json()
        try:
            job = eng.create_job(
                name=body["name"],
                cwd=body.get("cwd") or str(Path.cwd()),
                description=body.get("description", ""),
                speaker_name=body.get("speaker_name", "议长"),
            )
            seats_created = []
            for s in body.get("seats") or []:
                seat = eng.add_seat(
                    job.job_id,
                    name=s["name"],
                    provider=s["provider"],
                    responsibility=s.get("responsibility", ""),
                    vote_weight=s.get("vote_weight"),
                    model=s.get("model"),
                    sandbox=s.get("sandbox"),
                    approval_policy=s.get("approval_policy"),
                )
                seats_created.append(seat.model_dump())
            return JSONResponse({"job": job.model_dump(), "seats": seats_created}, status_code=201)
        except (KeyError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_add_seat(request: Request) -> JSONResponse:
        job_id = request.path_params["job_id"]
        body = await request.json()
        try:
            extra: dict[str, Any] = dict(body.get("extra_config") or {})
            if body.get("effort"):
                extra["effort"] = body["effort"]
            if body.get("thought_level"):
                extra["thought_level"] = body["thought_level"]
            seat = eng.add_seat(
                job_id,
                name=body["name"],
                provider=body["provider"],
                responsibility=body.get("responsibility", ""),
                vote_weight=body.get("vote_weight"),
                model=body.get("model"),
                cwd=body.get("cwd"),
                sandbox=body.get("sandbox"),
                approval_policy=body.get("approval_policy"),
                extra_config=extra,
            )
            return JSONResponse({"seat": seat.model_dump()}, status_code=201)
        except (KeyError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_update_seat_weight(request: Request) -> JSONResponse:
        job_id = request.path_params["job_id"]
        seat_name = request.path_params["seat_name"]
        body = await request.json()
        try:
            seat = eng.set_seat_weight(job_id, seat_name, float(body["vote_weight"]))
            return JSONResponse({"seat": seat.model_dump()})
        except (KeyError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_reset_seat_session(request: Request) -> JSONResponse:
        job_id = request.path_params["job_id"]
        seat_name = request.path_params["seat_name"]
        body = await request.json() if await request.body() else {}
        try:
            res = eng.reset_seat_session(
                job_id,
                seat_name,
                meeting_id=body.get("meeting_id"),
                reset_cursor=bool(body.get("reset_cursor", False)),
            )
            return JSONResponse(res)
        except (KeyError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_start_meeting(request: Request) -> JSONResponse:
        body = await request.json()
        try:
            mtg = eng.start_meeting(
                job_id=body["job_id"],
                title=body["title"],
                agenda=body["agenda"],
                speaker_order=body.get("speaker_order"),
                delivery_mode=body.get("delivery_mode", "packaged_push"),
                routing_rule=body.get("routing_rule"),
            )
            return JSONResponse({"meeting": mtg.model_dump()}, status_code=201)
        except (KeyError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_meeting_full(request: Request) -> JSONResponse:
        meeting_id = request.path_params["meeting_id"]
        try:
            return JSONResponse(eng.get_full_meeting_view(meeting_id))
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)

    async def api_speaker_note(request: Request) -> JSONResponse:
        meeting_id = request.path_params["meeting_id"]
        body = await request.json()
        try:
            ev = eng.post_speaker_note(
                meeting_id,
                content=body["content"],
                target_seats=body.get("target_seats"),
            )
            return JSONResponse({"event": ev.model_dump()})
        except (KeyError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_call_seat(request: Request) -> JSONResponse:
        meeting_id = request.path_params["meeting_id"]
        body = await request.json()
        try:
            run = await eng.call_seat(
                meeting_id,
                seat_name=body["seat_name"],
                instruction=body.get("instruction"),
                target_seats=body.get("target_seats"),
                wait=bool(body.get("wait", False)),
            )
            return JSONResponse({"turn": run.model_dump()})
        except (KeyError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_run_round(request: Request) -> JSONResponse:
        meeting_id = request.path_params["meeting_id"]
        body = await request.json() if await request.body() else {}
        try:
            eng.get_meeting(meeting_id)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)

        wait = bool(body.get("wait", False))
        if wait:
            res = await eng.run_round(
                meeting_id,
                instruction=body.get("instruction"),
                seats=body.get("seats"),
                include_human=bool(body.get("include_human", False)),
                parallel=bool(body.get("parallel", False)),
            )
            return JSONResponse(res)

        _spawn(
            eng.run_round(
                meeting_id,
                instruction=body.get("instruction"),
                seats=body.get("seats"),
                include_human=bool(body.get("include_human", False)),
                parallel=bool(body.get("parallel", False)),
            )
        )
        return JSONResponse({"ok": True, "started": True, "meeting_id": meeting_id}, status_code=202)

    async def api_set_routing(request: Request) -> JSONResponse:
        meeting_id = request.path_params["meeting_id"]
        body = await request.json()
        try:
            rule = None
            if "routing_mode" in body or "subscriptions" in body:
                cur = eng.get_meeting(meeting_id).routing_rule.model_dump()
                if "routing_mode" in body:
                    cur["mode"] = body["routing_mode"]
                if "subscriptions" in body:
                    cur["subscriptions"] = body["subscriptions"]
                rule = cur
            mtg = eng.set_routing_rule(
                meeting_id,
                delivery_mode=body.get("delivery_mode"),
                routing_rule=rule,
                speaker_order=body.get("speaker_order"),
            )
            return JSONResponse({"meeting": mtg.model_dump()})
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_save_meeting(request: Request) -> JSONResponse:
        meeting_id = request.path_params["meeting_id"]
        body = await request.json() if await request.body() else {}
        try:
            res = eng.save_meeting(
                meeting_id,
                label=body.get("label", ""),
                output_dir=body.get("output_dir"),
                archive=bool(body.get("archive", False)),
            )
            return JSONResponse(res)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)

    async def api_archive_meeting(request: Request) -> JSONResponse:
        meeting_id = request.path_params["meeting_id"]
        body = await request.json() if await request.body() else {}
        try:
            mtg = eng.archive_meeting(meeting_id, archived=bool(body.get("archived", True)))
            return JSONResponse({"meeting": mtg.model_dump()})
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)

    async def api_export_meeting(request: Request) -> Response:
        meeting_id = request.path_params["meeting_id"]
        fmt = request.query_params.get("format", "md").lower()
        try:
            mtg = eng.get_meeting(meeting_id)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)

        safe_title = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", mtg.title).strip(" ._")[:48] or "meeting"
        if fmt == "json":
            data = eng.export_meeting_json(meeting_id)
            fname = quote(f"{safe_title}_{meeting_id}.json")
            return Response(
                content=json.dumps(data, ensure_ascii=False, indent=2),
                media_type="application/json; charset=utf-8",
                headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}"},
            )
        md_text = eng.export_meeting_markdown(meeting_id)
        fname = quote(f"{safe_title}_{meeting_id}.md")
        return Response(
            content=md_text,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}"},
        )

    async def api_propose_motion(request: Request) -> JSONResponse:
        meeting_id = request.path_params["meeting_id"]
        body = await request.json()
        try:
            motion = eng.propose_motion(
                meeting_id,
                title=body["title"],
                description=body.get("description", ""),
                proposer=body.get("proposer", "人类主席"),
                options=body.get("options"),
                pass_option=body.get("pass_option", "赞成"),
                pass_threshold=float(body.get("pass_threshold", 0.5)),
            )
            return JSONResponse({"motion": motion.model_dump()}, status_code=201)
        except (KeyError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_call_ai_votes(request: Request) -> JSONResponse:
        motion_id = request.path_params["motion_id"]
        body = await request.json() if await request.body() else {}
        if not eng.store.get_motion(motion_id):
            return JSONResponse({"error": f"Motion not found: {motion_id}"}, status_code=404)
        wait = bool(body.get("wait", False))
        if wait:
            res = await eng.call_ai_votes(
                motion_id,
                seats=body.get("seats"),
                parallel=bool(body.get("parallel", True)),
            )
            return JSONResponse(res)
        _spawn(
            eng.call_ai_votes(
                motion_id,
                seats=body.get("seats"),
                parallel=bool(body.get("parallel", True)),
            )
        )
        return JSONResponse({"ok": True, "started": True, "motion_id": motion_id}, status_code=202)

    async def api_tally_motion(request: Request) -> JSONResponse:
        motion_id = request.path_params["motion_id"]
        body = await request.json() if await request.body() else {}
        try:
            tally = await eng.tally_votes(motion_id, finalize=bool(body.get("finalize", True)))
            return JSONResponse({"tally": tally.model_dump()})
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)

    routes: list[Any] = [
        Route("/", index, methods=["GET"]),
        Route("/health", health, methods=["GET"]),
        Route("/jobs", list_jobs, methods=["GET"]),
        Route("/meetings/{meeting_id}", get_meeting_state, methods=["GET"]),
        Route("/meetings/{meeting_id}/updates", get_updates, methods=["GET"]),
        Route("/meetings/{meeting_id}/human/speak", human_speak, methods=["POST"]),
        Route("/motions/{motion_id}/vote", cast_vote, methods=["POST"]),
        Route("/callbacks/turn-complete", callback_turn_complete, methods=["POST"]),
        Route("/callbacks", list_callbacks, methods=["GET"]),
        # Rich GUI API
        Route("/api/overview", api_overview, methods=["GET"]),
        Route("/api/stream", api_stream, methods=["GET"]),
        Route("/api/jobs", api_create_job, methods=["POST"]),
        Route("/api/jobs/{job_id}/seats", api_add_seat, methods=["POST"]),
        Route("/api/jobs/{job_id}/seats/{seat_name}/weight", api_update_seat_weight, methods=["PATCH"]),
        Route("/api/jobs/{job_id}/seats/{seat_name}/reset-session", api_reset_seat_session, methods=["POST"]),
        Route("/api/meetings", api_start_meeting, methods=["POST"]),
        Route("/api/meetings/{meeting_id}/full", api_meeting_full, methods=["GET"]),
        Route("/api/meetings/{meeting_id}/human/speak", human_speak, methods=["POST"]),
        Route("/api/meetings/{meeting_id}/speaker/note", api_speaker_note, methods=["POST"]),
        Route("/api/meetings/{meeting_id}/call-seat", api_call_seat, methods=["POST"]),
        Route("/api/meetings/{meeting_id}/run-round", api_run_round, methods=["POST"]),
        Route("/api/meetings/{meeting_id}/routing", api_set_routing, methods=["POST"]),
        Route("/api/meetings/{meeting_id}/save", api_save_meeting, methods=["POST"]),
        Route("/api/meetings/{meeting_id}/archive", api_archive_meeting, methods=["POST"]),
        Route("/api/meetings/{meeting_id}/export", api_export_meeting, methods=["GET"]),
        Route("/api/meetings/{meeting_id}/motions", api_propose_motion, methods=["POST"]),
        Route("/api/motions/{motion_id}/call-ai-votes", api_call_ai_votes, methods=["POST"]),
        Route("/api/motions/{motion_id}/vote", cast_vote, methods=["POST"]),
        Route("/api/motions/{motion_id}/tally", api_tally_motion, methods=["POST"]),
    ]

    if STATIC_DIR.exists():
        routes.append(Mount("/static", app=StaticFiles(directory=str(STATIC_DIR)), name="static"))

    return Starlette(routes=routes, lifespan=lifespan)
