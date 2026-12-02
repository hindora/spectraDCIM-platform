"""A GET nobody waits for any more is stopped; a write is finished."""

from __future__ import annotations

import asyncio

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.middleware.gzip import GZipMiddleware

from app.core.disconnect import CancelOnDisconnect


def build():
    seen: list[str] = []
    app = FastAPI()
    # The same stack as main: the cancel has to get through both of these.
    app.add_middleware(GZipMiddleware)

    @app.middleware("http")
    async def outer(request: Request, call_next):
        response = await call_next(request)
        await asyncio.sleep(0)
        return response

    async def close():
        await asyncio.sleep(0.02)
        seen.append("session closed")

    async def session():
        try:
            yield
        finally:
            # As AsyncSession.__aexit__ does it: a task of its own, shielded.
            await asyncio.shield(asyncio.ensure_future(close()))

    @app.api_route("/slow", methods=["GET", "POST"])
    async def slow(_=Depends(session)):
        seen.append("started")
        try:
            await asyncio.sleep(0.2)
        except asyncio.CancelledError:
            seen.append("cancelled")
            raise
        seen.append("finished")
        return {"ok": True}

    @app.get("/api/v1/collector/claim")
    async def claim():
        await asyncio.sleep(0.2)
        seen.append("claimed")
        return {}

    @app.get("/broken")
    async def broken():
        raise RuntimeError("its own fault")

    app.add_middleware(CancelOnDisconnect)
    return app, seen


async def call(app, method, path, leave_after=None):
    """As uvicorn does: "disconnect" when the client leaves AND when the
    response is complete."""
    sent, inbox = [], asyncio.Queue()
    inbox.put_nowait({"type": "http.request", "body": b"", "more_body": False})

    async def send(m):
        sent.append(m)
        if m["type"] == "http.response.body" and not m.get("more_body"):
            inbox.put_nowait({"type": "http.disconnect"})

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
             "method": method, "path": path, "raw_path": path.encode(), "root_path": "",
             "scheme": "http", "query_string": b"", "headers": [],
             "client": ("t", 1), "server": ("t", 80)}
    if leave_after is not None:
        asyncio.get_running_loop().call_later(
            leave_after, inbox.put_nowait, {"type": "http.disconnect"})
    await asyncio.wait_for(app(scope, inbox.get, send), 3)
    return sent


def test_leaving_stops_a_get_and_gives_back_its_session():
    app, seen = build()

    async def go():
        await call(app, "GET", "/slow", leave_after=0.05)
        await asyncio.sleep(0.05)

    asyncio.run(go())
    assert seen == ["started", "cancelled", "session closed"]


def test_staying_gets_the_answer():
    app, seen = build()
    sent = asyncio.run(call(app, "GET", "/slow"))
    assert sent[0]["status"] == 200
    # What runs after the answer is not cut short by the answer being complete.
    assert seen == ["started", "finished", "session closed"]


def test_a_write_is_finished_whoever_left():
    app, seen = build()
    asyncio.run(call(app, "POST", "/slow", leave_after=0.05))
    assert "finished" in seen and "cancelled" not in seen


def test_a_collectors_request_is_left_alone():
    app, seen = build()
    asyncio.run(call(app, "GET", "/api/v1/collector/claim", leave_after=0.05))
    assert seen == ["claimed"]


def test_a_handlers_own_failure_still_reaches_the_server():
    app, _ = build()
    with pytest.raises(RuntimeError, match="its own fault"):
        asyncio.run(call(app, "GET", "/broken"))


def test_the_api_has_it_outermost():
    from app.main import create_app

    assert create_app().user_middleware[0].cls is CancelOnDisconnect
