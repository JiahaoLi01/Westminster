"""Unit tests for CodexAppServerAdapter unbounded line reading and resilience."""

from __future__ import annotations

import asyncio
import json

import pytest

from westminster.adapters.codex import CodexAppServerAdapter, _read_line_unbounded


@pytest.mark.asyncio
async def test_read_line_unbounded_exceeds_stream_limit_multi_line() -> None:
    """Lines longer than StreamReader.limit (both >1x and >5x) must be read intact without losing next lines."""
    stream = asyncio.StreamReader(limit=64)
    line1 = b'{"id":1,"result":{"blob":"' + (b"A" * 400) + b'"}}\n'
    line2 = b'{"id":2,"result":{"ok":true}}\n'
    line3 = b'{"id":3,"tail":"no-newline"}'

    stream.feed_data(line1 + line2 + line3)
    stream.feed_eof()

    assert await _read_line_unbounded(stream) == line1
    assert await _read_line_unbounded(stream) == line2
    assert await _read_line_unbounded(stream) == line3
    assert await _read_line_unbounded(stream) == b""


@pytest.mark.asyncio
async def test_read_line_unbounded_20mb_line() -> None:
    """A 20 MB JSON-RPC line exceeding the 16 MB limit must decode cleanly."""
    stream = asyncio.StreamReader(limit=1024 * 1024)
    big_blob = "X" * (20 * 1024 * 1024)
    payload = (json.dumps({"id": 7, "result": {"thread": {"id": "thr_1"}, "blob": big_blob}}) + "\n").encode("utf-8")

    async def feeder() -> None:
        step = 2 * 1024 * 1024
        for offset in range(0, len(payload), step):
            stream.feed_data(payload[offset : offset + step])
            await asyncio.sleep(0)
        stream.feed_eof()

    feed_task = asyncio.create_task(feeder())
    raw = await _read_line_unbounded(stream)
    await feed_task

    decoded = json.loads(raw.decode("utf-8"))
    assert decoded["id"] == 7
    assert decoded["result"]["thread"]["id"] == "thr_1"
    assert len(decoded["result"]["blob"]) == len(big_blob)


@pytest.mark.asyncio
async def test_request_fails_fast_when_reader_task_is_dead() -> None:
    """Calling _request when _reader_task is dead must raise immediately instead of deadlocking."""
    adapter = CodexAppServerAdapter()
    done_task: asyncio.Task[None] = asyncio.create_task(asyncio.sleep(0))
    await done_task
    adapter._reader_task = done_task
    with pytest.raises(RuntimeError, match="stdout reader is not running"):
        await adapter._request("thread/start", {})
