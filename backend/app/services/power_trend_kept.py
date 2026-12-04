"""The Power page's charts, read ahead of the people who open them.

The three charts share one read, and each range button is another. Read per
click on the demo host (one CPU, 2026-12-04) they took 1.5 to 10 s, and
nothing was kept, so the next click on the same button paid again. The slow
part is the first read: a week of one metric lies scattered over the rollup.

So one loop reads the four preset ranges, one at a time, and readers are
handed the last answer. A range is read once for the estate, every site and
every room together (`estate.power_trends`): it is the estate's one scan,
added up per room, so the rooms cost no reads of their own. A rack or a picked
window is still read when asked.

* Hourly ranges are read every five minutes, which is how often the page asks
  again and how often the five-minute rollup moves; daily ones every fifteen.
  Also as soon as the grid moves on: an answer from before the hour has no
  point for the hour somebody is watching.
* On a slow host a range is not read again until twenty times as long as the
  read took, so the four together cost a fifth of one connection at worst.
* An answer past its `serve` age is never handed out: the reader waits, and
  everyone waiting shares one read.

Without `start` - a test, a script - every read computes.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, NamedTuple

from app.core.logging import get_logger

log = get_logger(__name__)

#: The version goes up when the answer's shape does.
KEY = "dcim:power-trend:v2:"
Range = tuple[int, str]


class Pace(NamedTuple):
    every_s: int
    serve_s: int


#: The page's presets, the one it opens on first.
RANGES: dict[Range, Pace] = {
    (7, "hour"): Pace(300, 900),
    (1, "hour"): Pace(300, 900),
    (30, "day"): Pace(900, 7200),
    (90, "day"): Pace(900, 7200),
}
TICK_S = 10
#: After a read that failed, how long before the loop tries that range again.
RETRY_S = 60
#: A read that has not finished in this long died with its process.
LOCK_S = 120
SLOW_S = 5

Compute = Callable[..., Awaitable[dict[str, Any]]]

_redis: Any = None
_compute: Compute | None = None
_memo: dict[Range, dict[str, Any]] = {}
_inflight: dict[Range, asyncio.Task[dict[str, Any]]] = {}
_tried: dict[Range, float] = {}
_loop: asyncio.Task[None] | None = None


def start(redis: Any, compute: Compute) -> None:
    global _redis, _compute, _loop
    _redis, _compute = redis, compute
    _loop = asyncio.create_task(_run())


async def stop() -> None:
    global _redis, _compute, _loop
    tasks = [t for t in (_loop, *_inflight.values()) if t is not None]
    _redis = _compute = _loop = None
    _memo.clear()
    _inflight.clear()
    _tried.clear()
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def _name(r: Range) -> str:
    return f"{KEY}{r[0]}:{r[1]}"


def grid(bucket: str, now: float) -> int:
    """Which hour (or UTC day) `now` is in. It changes when the window moves."""
    return int(now // (3600 if bucket == "hour" else 86400))


async def _kept(r: Range) -> dict[str, Any] | None:
    """The newest answer: this process's own, or another API process's."""
    mine = _memo.get(r)
    if mine is not None and time.time() - mine["at"] < RANGES[r].every_s:
        return mine
    with contextlib.suppress(Exception):  # the store is a convenience
        raw = await _redis.get(_name(r))
        if raw:
            theirs = json.loads(raw)
            if mine is None or theirs["at"] > mine["at"]:
                _memo[r] = theirs
    return _memo.get(r)


async def _read(r: Range, compute: Compute) -> dict[str, Any]:
    """In a session of its own: it outlives the request that started it."""
    from app.db.session import get_sessionmaker

    began = time.time()
    async with get_sessionmaker()() as session:
        answers = await compute(session, days=r[0], bucket=r[1])
    took = time.time() - began
    # Through JSON once, so this process serves what another would read back.
    value = json.loads(json.dumps(answers, default=datetime.isoformat))
    if took > SLOW_S:
        log.info("power trend read slow", days=r[0], seconds=round(took, 1))
    _memo[r] = {"at": began, "took": took, "value": value}
    with contextlib.suppress(Exception):
        await _redis.set(_name(r), json.dumps(_memo[r]), ex=RANGES[r].serve_s)
    return value


def _shared(r: Range, compute: Compute) -> asyncio.Task[dict[str, Any]]:
    task = _inflight.get(r)
    if task is None or task.done():
        task = _inflight[r] = asyncio.create_task(_read(r, compute))
        task.add_done_callback(lambda t: t.cancelled() or t.exception())
    return task


def due(r: Range, kept: dict[str, Any] | None, now: float) -> bool:
    if kept is None:
        return True
    pace, age = RANGES[r], now - kept["at"]
    # Never so far apart that readers would find it too old and wait.
    rest = min(20 * kept["took"], pace.serve_s / 2)
    if grid(r[1], now) != grid(r[1], kept["at"]):
        return age >= rest
    return age >= max(pace.every_s, rest)


async def tick() -> None:
    """Read the first range that is due and that no other process is reading.
    One per tick: four at once is what a page opening used to do to the host."""
    for r in RANGES:
        now = time.time()
        if _compute is None:
            return
        if now - _tried.get(r, 0) < RETRY_S or not due(r, await _kept(r), now):
            continue
        # Held here: `stop` clears the module's while this may still be reading.
        redis, compute = _redis, _compute
        if redis is None or compute is None:
            return
        if not await redis.set(f"{_name(r)}:reading", "1", nx=True, ex=LOCK_S):
            continue
        try:
            await asyncio.shield(_shared(r, compute))
        except Exception:
            _tried[r] = time.time()
            raise
        finally:
            with contextlib.suppress(Exception):
                await redis.delete(f"{_name(r)}:reading")
        return


async def _run() -> None:
    while True:
        try:
            await tick()
        except Exception as exc:  # the loop outlives any one failed read
            log.warning("power trend refresh failed", error=repr(exc)[:200])
        await asyncio.sleep(TICK_S)


async def read(scope: str, *, days: int, bucket: str) -> dict[str, Any] | None:
    """One scope's trend ("", "site:<id>" or "room:<id>"), or None when it is
    not kept here - not a preset, or a room newer than the answer - and the
    caller has to read it."""
    r, compute = (days, bucket), _compute
    if _redis is None or compute is None or r not in RANGES:
        return None
    kept = await _kept(r)
    if kept is not None and time.time() - kept["at"] <= RANGES[r].serve_s:
        return kept["value"].get(scope)
    # Shielded: a reader who leaves does not cancel it for the rest.
    return (await asyncio.shield(_shared(r, compute))).get(scope)
