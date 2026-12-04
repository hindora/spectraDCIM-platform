"""Pages and charts read ahead of the people who open them.

A read per click is slow on a busy host, and the next click starts another: on
the demo host (one CPU, 2026-12-04) a site's 24-hour chart took 18 s and
Thermal's BY DAY 17 s, and nothing was kept for whoever clicked next.

So one loop reads what the pages open with and what their buttons ask for
(`estate_ahead.ITEMS`), ONE AT A TIME, and readers are handed the last answer.
An item is one read that answers many requests - every site and room, every
intake source - so the loop does far less than the clicks it replaces.

* An item is read again `every_s` after it was last read, and as soon as its
  grid moves on (`turns_s`): an answer from before the hour has no point for
  the hour somebody is watching.
* The most overdue goes first, so a slow item cannot starve the rest.
* On a slow host an item is not read again until twenty times as long as its
  read took.
* An answer older than `serve_s` is never handed out: the reader waits, and
  everyone waiting shares one read.

Answers are kept as JSON text, ready to send: a hundred rooms' charts as
Python objects are several times the size, and encoding one costs a request
more than finding it.

Without `start` - a test, a script - nothing is kept and every caller reads
for itself.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, NamedTuple

from fastapi.encoders import jsonable_encoder
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger

log = get_logger(__name__)


class Item(NamedTuple):
    #: Every answer this read gives, by the name a reader asks for it under.
    compute: Callable[[AsyncSession], Awaitable[dict[str, Any]]]
    every_s: int
    serve_s: int
    #: The length of its grid's step, where it has one.
    turns_s: int | None = None


#: The version goes up when any answer's shape does.
KEY = "dcim:ahead:v1:"
TICK_S = 10
#: Between one read and the next while there are more to do.
BREATH_S = 1
#: After a read that failed, how long before the loop tries that item again.
RETRY_S = 60
#: A read that has not finished in this long died with its process.
LOCK_S = 120
SLOW_S = 5

_redis: Any = None
_items: Mapping[str, Item] = {}
_memo: dict[str, dict[str, Any]] = {}
_inflight: dict[str, asyncio.Task[dict[str, str]]] = {}
_tried: dict[str, float] = {}
_loop: asyncio.Task[None] | None = None


def start(redis: Any, items: Mapping[str, Item]) -> None:
    global _redis, _items, _loop
    _redis, _items = redis, items
    _loop = asyncio.create_task(_run())


async def stop() -> None:
    global _redis, _items, _loop
    tasks = [t for t in (_loop, *_inflight.values()) if t is not None]
    _redis = _loop = None
    _items = {}
    _memo.clear()
    _inflight.clear()
    _tried.clear()
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def encode(value: Any) -> str:
    return json.dumps(value, default=jsonable_encoder, ensure_ascii=False,
                      separators=(",", ":"))


async def _kept(name: str, item: Item) -> dict[str, Any] | None:
    """The newest answer: this process's own, or another API process's."""
    mine = _memo.get(name)
    if mine is not None and time.time() - mine["at"] < item.every_s:
        return mine
    with contextlib.suppress(Exception):  # the store is a convenience
        raw = await _redis.get(KEY + name)
        if raw:
            theirs = json.loads(raw)
            if mine is None or theirs["at"] > mine["at"]:
                _memo[name] = theirs
    return _memo.get(name)


async def _read(name: str, item: Item) -> dict[str, str]:
    """In a session of its own: it outlives the request that started it."""
    from app.db.session import get_sessionmaker

    began = time.time()
    async with get_sessionmaker()() as session:
        answers = await item.compute(session)
    took = time.time() - began
    if took > SLOW_S:
        log.info("read ahead slow", item=name, seconds=round(took, 1))
    value = {}
    for key, answer in answers.items():
        value[key] = encode(answer)
        await asyncio.sleep(0)  # requests get a turn
    # Aged from when the read BEGAN: that is the moment it describes.
    kept = _memo[name] = {"at": began, "took": took, "value": value}
    with contextlib.suppress(Exception):
        await _redis.set(KEY + name, json.dumps(kept), ex=item.serve_s)
    return value


def _shared(name: str, item: Item) -> asyncio.Task[dict[str, str]]:
    task = _inflight.get(name)
    if task is None or task.done():
        task = _inflight[name] = asyncio.create_task(_read(name, item))
        task.add_done_callback(lambda t: t.cancelled() or t.exception())
    return task


def overdue(item: Item, kept: dict[str, Any] | None, now: float) -> float:
    """How overdue a read is, as a multiple of when it was due. Under 1, not."""
    if kept is None:
        return float("inf")
    # Never so far apart that readers would find it too old and wait.
    rest = min(20 * kept["took"], item.serve_s / 2)
    wait = max(item.every_s, rest)
    if item.turns_s and now // item.turns_s != kept["at"] // item.turns_s:
        wait = rest
    return (now - kept["at"]) / max(wait, 1.0)


async def tick() -> bool:
    """Read the most overdue item no other process is reading. True if one
    was read, and so there may be more."""
    now = time.time()
    waiting = [(overdue(item, await _kept(name, item), now), name, item)
               for name, item in list(_items.items())
               if now - _tried.get(name, 0) >= RETRY_S]
    # Sorted on the figure alone: among items never read, the order given.
    for late, name, item in sorted(waiting, key=lambda w: -w[0]):
        # Held here: `stop` clears the module's while this may still be reading.
        redis = _redis
        if late < 1 or redis is None:
            return False
        if not await redis.set(f"{KEY}{name}:reading", "1", nx=True, ex=LOCK_S):
            continue
        try:
            await asyncio.shield(_shared(name, item))
        except Exception:
            _tried[name] = time.time()
            raise
        finally:
            with contextlib.suppress(Exception):
                await redis.delete(f"{KEY}{name}:reading")
        return True
    return False


async def _run() -> None:
    while True:
        more = False
        try:
            more = await tick()
        except Exception as exc:  # the loop outlives any one failed read
            log.warning("read ahead failed", error=repr(exc)[:200])
        await asyncio.sleep(BREATH_S if more else TICK_S)


async def read(name: str, answer: str) -> str | None:
    """One answer as JSON text, or None when it is not kept here - no such
    item, or a room newer than the last read - and the caller has to read it."""
    item = _items.get(name)
    if _redis is None or item is None:
        return None
    kept = await _kept(name, item)
    if kept is not None and time.time() - kept["at"] <= item.serve_s:
        return kept["value"].get(answer)
    # Shielded: a reader who leaves does not cancel it for the rest.
    return (await asyncio.shield(_shared(name, item))).get(answer)
