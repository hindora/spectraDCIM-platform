"""The Power page's NOW answer, kept under a minute old by the API itself.

The live read takes about a second when it has run lately and 8-17 s when it
has not (2026-12-02). So the first person to open the page after a quiet
spell waited for everyone, and every open tab then asked again on its own.

Instead one loop reads it every `EVERY_S` and readers are handed the last
answer. The loop, not the readers, is what bounds its age: an answer kept
only when somebody asks would be last night's, labelled "now".

* under `SERVE_S` old - returned at once;
* older, or none - the reader waits, sharing one read with everyone else;
* on a host where the read is slow the loop spaces itself out, so it never
  takes more than about a fifth of the time. (A tenth left gaps past
  `SERVE_S` after any read over nine seconds, and readers waited in them.)

`totals.as_of` in the answer is when its newest reading was written.

Without `start` - a test, a script - every read computes.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger

log = get_logger(__name__)

#: The version goes up when the answer's shape does.
KEY = "dcim:power-live:v1"
EVERY_S = 45
SERVE_S = 90
#: How often the loop looks at whether a read is due.
TICK_S = 10
#: A read that has not finished in this long died with its process.
LOCK_S = 120
SLOW_S = 5

Compute = Callable[[AsyncSession], Awaitable[dict[str, Any]]]

_redis: Any = None
_compute: Compute | None = None
_memo: dict[str, Any] | None = None
_inflight: asyncio.Task[dict[str, Any]] | None = None
_loop: asyncio.Task[None] | None = None


def start(redis: Any, compute: Compute) -> None:
    global _redis, _compute, _loop
    _redis, _compute = redis, compute
    _loop = asyncio.create_task(_run())


async def stop() -> None:
    global _redis, _compute, _memo, _inflight, _loop
    tasks = [t for t in (_loop, _inflight) if t is not None]
    _redis = _compute = _memo = _inflight = _loop = None
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def _kept() -> dict[str, Any] | None:
    """The newest answer: this process's own, or another API process's."""
    global _memo
    if _memo is not None and time.time() - _memo["at"] < EVERY_S:
        return _memo
    with contextlib.suppress(Exception):  # the store is a convenience
        raw = await _redis.get(KEY)
        if raw:
            theirs = json.loads(raw)
            if _memo is None or theirs["at"] > _memo["at"]:
                _memo = theirs
    return _memo


async def _read(compute: Compute) -> dict[str, Any]:
    """In a session of its own: it outlives the request that started it."""
    global _memo
    from app.db.session import get_sessionmaker

    began = time.time()
    async with get_sessionmaker()() as session:
        value = jsonable_encoder(await compute(session))
    took = time.time() - began
    if took > SLOW_S:
        log.info("power live read slow", seconds=round(took, 1))
    # Aged from when the read BEGAN: that is the moment it describes.
    _memo = {"at": began, "took": took, "value": value}
    with contextlib.suppress(Exception):
        await _redis.set(KEY, json.dumps(_memo), ex=SERVE_S * 2)
    return value


def _shared(compute: Compute) -> asyncio.Task[dict[str, Any]]:
    global _inflight
    if _inflight is None or _inflight.done():
        _inflight = asyncio.create_task(_read(compute))
        _inflight.add_done_callback(lambda t: t.cancelled() or t.exception())
    return _inflight


def due(kept: dict[str, Any] | None, now: float) -> bool:
    return kept is None or now - kept["at"] >= max(EVERY_S, 4 * kept["took"])


async def tick() -> None:
    """Read it if it is due and no other API process is reading it."""
    if _compute is None or not due(await _kept(), time.time()):
        return
    # Held here: `stop` clears the module's while this may still be reading,
    # and a lock left behind would keep the next process from reading.
    redis = _redis
    if not await redis.set(f"{KEY}:reading", "1", nx=True, ex=LOCK_S):
        return
    try:
        await asyncio.shield(_shared(_compute))
    finally:
        with contextlib.suppress(Exception):
            await redis.delete(f"{KEY}:reading")


async def _run() -> None:
    while True:
        try:
            await tick()
        except Exception as exc:  # the loop outlives any one failed read
            log.warning("power live refresh failed", error=repr(exc)[:200])
        await asyncio.sleep(TICK_S)


async def read(session: AsyncSession, compute: Compute) -> dict[str, Any]:
    if _redis is None:
        return await compute(session)
    kept = await _kept()
    if kept is not None and time.time() - kept["at"] <= SERVE_S:
        return kept["value"]
    # Shielded: a reader who leaves does not cancel it for the rest.
    return await asyncio.shield(_shared(compute))
