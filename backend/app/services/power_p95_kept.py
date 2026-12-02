"""The estate's seven-day p95 of power, read once an hour instead of per page.

`estate.power_p95` is a week of the hourly rollup - every load's draw and
every outlet's - summed per bucket at four tiers and ranked. It took 33 s on
the run host (2026-12-02), and the Power page asked for it on every open and
every thirty-second refresh of NOW: 33 of the page's 38 seconds, with the
next request already due when it returned. A page left open kept the
database busy without a pause, and the pages beside it waited (Thermal: 27 s
for a read that takes half a second alone).

The figure is built from HOURLY buckets. It cannot change until the next
hour's bucket exists, so asking for it more than once an hour is asking for
the same answer.

So the answer is kept, and served stale while it is refreshed:

* kept and under an hour old - returned at once;
* kept and older - returned at once, and ONE refresh is started in the
  background, in its own session, so the reader who triggered it does not
  wait for it and neither does anyone else;
* nothing kept (first read after an install, or a week idle) - computed
  while the reader waits, once, however many readers arrive meanwhile.

A headroom figure up to an hour and a bit old is right for what it is: "the
margin a planner has, not the margin this minute has".

The process also remembers the last answer it saw. The store can fail to
answer for a moment on a busy host, and "I could not read it" must never be
taken for "there is nothing kept": that started the 33-second read exactly
when the machine was struggling (2026-12-02, twice in ten minutes).

The store is handed over by the API at startup (`use`). Without one - a
test, a script, a worker - every read computes, exactly as before.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger

log = get_logger(__name__)

KEY = "dcim:power-p95:v1:"
#: The rollup the figure is read from moves once an hour.
FRESH_S = 3600
#: How long an answer is worth serving at all. Past this the estate has
#: been unread for so long that a wait is better than a week-old margin.
KEEP_S = 7 * 86400
#: A refresh that has not finished in this long has died with its process;
#: another may start.
LOCK_S = 600

Compute = Callable[[AsyncSession], Awaitable[dict[str, Any]]]

_redis: Any = None
#: The last answer this process saw, by days: {"at": epoch, "value": {...}}.
_memo: dict[int, dict[str, Any]] = {}
#: The read in flight in THIS process, shared by everyone who needs it.
_inflight: asyncio.Task[dict[str, Any]] | None = None


def use(redis: Any) -> None:
    """Hand the module its store (the API does, at startup). None turns the
    keeping off (the API does, at shutdown) and forgets what was remembered:
    a process that has stopped keeping must read like one that never kept."""
    global _redis, _inflight
    _redis = redis
    _memo.clear()
    if redis is None and _inflight is not None:
        _inflight.cancel()
        _inflight = None


async def _kept(days: int) -> dict[str, Any] | None:
    """The kept answer: from the store, or - when the store does not answer
    or holds nothing - the last one this process saw."""
    try:
        raw = await _redis.get(f"{KEY}{days}")
        if raw:
            _memo[days] = json.loads(raw)
    except Exception as exc:  # the store is a convenience, never the answer
        log.warning("power p95 store unreadable", error=repr(exc)[:200],
                    remembered=days in _memo)
    return _memo.get(days)


async def _keep(days: int, value: dict[str, Any]) -> None:
    _memo[days] = {"at": time.time(), "value": value}
    try:
        await _redis.set(f"{KEY}{days}", json.dumps(_memo[days]), ex=KEEP_S)
    except Exception as exc:
        log.warning("power p95 not stored", error=repr(exc)[:200])


async def _refresh(days: int, compute: Compute) -> dict[str, Any]:
    """Compute in a session of its own and keep the answer. Its own session
    because it outlives the request that started it."""
    from app.db.session import get_sessionmaker

    started = time.perf_counter()
    async with get_sessionmaker()() as session:
        value = await compute(session)
    await _keep(days, value)
    log.info("power p95 refreshed", days=days, seconds=round(time.perf_counter() - started, 1))
    return value


def _start(days: int, compute: Compute, why: str) -> asyncio.Task[dict[str, Any]]:
    global _inflight
    if _inflight is None or _inflight.done():
        log.info("power p95 refresh started", days=days, why=why)
        _inflight = asyncio.create_task(_refresh(days, compute))
        # A background refresh nobody awaits must not die as an unretrieved
        # exception; the next stale read simply tries again.
        _inflight.add_done_callback(lambda t: t.cancelled() or t.exception())
    return _inflight


async def read(session: AsyncSession, compute: Compute, *, days: int = 7) -> dict[str, Any]:
    """The estate p95 `compute` returns, kept as described above."""
    if _redis is None:
        return await compute(session)
    kept = await _kept(days)
    if kept is not None:
        if time.time() - kept["at"] > FRESH_S:
            # One refresh across every API process, not one each.
            with contextlib.suppress(Exception):
                if await _redis.set(f"{KEY}{days}:refreshing", "1", nx=True, ex=LOCK_S):
                    task = _start(days, compute, "stale")
                    task.add_done_callback(lambda _t: asyncio.ensure_future(_unlock(days)))
        return kept["value"]
    # Nothing to serve: wait, with everyone else who is waiting. Shielded,
    # so a reader who gives up does not cancel it for the rest.
    try:
        return await asyncio.shield(_start(days, compute, "nothing kept"))
    except Exception:
        log.warning("power p95 refresh failed; computing in the request", days=days)
        return await compute(session)


async def warm(compute: Compute, *, days: int = 7) -> None:
    """At startup: if nothing is kept, or what is kept has gone stale, start
    the refresh now - so it is the server that waits for it, not the first
    person to open the Power page."""
    if _redis is None:
        return
    kept = await _kept(days)
    if kept is None or time.time() - kept["at"] > FRESH_S:
        with contextlib.suppress(Exception):
            if await _redis.set(f"{KEY}{days}:refreshing", "1", nx=True, ex=LOCK_S):
                task = _start(days, compute, "startup")
                task.add_done_callback(lambda _t: asyncio.ensure_future(_unlock(days)))


async def _unlock(days: int) -> None:
    with contextlib.suppress(Exception):
        await _redis.delete(f"{KEY}{days}:refreshing")
