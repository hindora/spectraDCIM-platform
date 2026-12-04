"""The Power page's charts are read ahead by the API's loop."""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from app.services import power_trend_kept as kept

WEEK = (7, "hour")
ROOM = "room:r1"


class FakeRedis:
    def __init__(self):
        self.data = {}

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value, ex=None, nx=False):
        if nx and key in self.data:
            return None
        self.data[key] = value
        return True

    async def delete(self, key):
        self.data.pop(key, None)


class Compute:
    def __init__(self):
        self.calls, self.fail = [], False

    async def __call__(self, session, *, days, bucket):
        self.calls.append((days, bucket))
        await asyncio.sleep(0.02)
        if self.fail:
            raise RuntimeError("no database")
        return {s: {"days": days, "n": len(self.calls), "scope": s} for s in ("", ROOM)}


@pytest.fixture
def store(monkeypatch):
    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    redis, compute = FakeRedis(), Compute()
    monkeypatch.setattr("app.db.session.get_sessionmaker", lambda: (lambda: _Session()))
    for name, value in (("_redis", redis), ("_compute", compute), ("_memo", {}),
                        ("_inflight", {}), ("_tried", {}), ("_loop", None)):
        monkeypatch.setattr(kept, name, value)
    return redis, compute


def answer(at, took=1.0):
    return {"at": at, "took": took, "value": {"": {"n": 99}}}


def test_the_loop_reads_one_range_a_tick_and_readers_read_none(store):
    _, compute = store

    async def go():
        for n in range(1, 5):
            await kept.tick()
            assert len(compute.calls) == n
        await kept.tick()  # nothing is due
        for d, b in kept.RANGES:
            assert (await kept.read(ROOM, days=d, bucket=b))["scope"] == ROOM
        return [await kept.read("", days=d, bucket=b) for d, b in kept.RANGES]

    got = asyncio.run(go())
    assert compute.calls == list(kept.RANGES)
    assert [g["days"] for g in got] == [d for d, _ in kept.RANGES]


def test_the_page_presets_are_the_ranges_kept():
    """The buttons live in ThermalTrend.tsx; one added there is not kept here."""
    import re
    from pathlib import Path

    src = (Path(__file__).parents[2] / "frontend/src/features/estate/ThermalTrend.tsx").read_text(
        encoding="utf-8")
    block = src[src.index("const RANGES = ["):]
    block = block[:block.index("] as const")]
    assert {(int(d), b) for d, b in re.findall(r"days: (\d+), bucket: '(\w+)'", block)} \
        == set(kept.RANGES)


def test_what_is_not_kept_is_left_to_the_caller(store, monkeypatch):
    _, compute = store

    async def ask(scope, days, bucket):
        return await kept.read(scope, days=days, bucket=bucket)

    assert asyncio.run(ask("", 14, "day")) is None and not compute.calls
    # A room added since the last read.
    assert asyncio.run(ask("room:new", 7, "hour")) is None
    # A test or a script, which never started the loop.
    monkeypatch.setattr(kept, "_redis", None)
    assert asyncio.run(ask("", 7, "hour")) is None


def test_an_answer_too_old_is_not_served_and_waiters_share_a_read(store):
    redis, compute = store
    redis.data[kept._name(WEEK)] = json.dumps(
        answer(time.time() - kept.RANGES[WEEK].serve_s - 1))

    async def go():
        return await asyncio.gather(
            *(kept.read(s, days=7, bucket="hour") for s in ("", "", ROOM, ROOM)))

    assert [g["n"] for g in asyncio.run(go())] == [1] * 4 and len(compute.calls) == 1


def test_when_a_range_is_due():
    now = 1_000_000 * 3600.0 + 1800  # half past an hour
    assert kept.due(WEEK, None, now)
    assert not kept.due(WEEK, answer(now - 200), now)
    assert kept.due(WEEK, answer(now - 301), now)
    # A slow read rests twenty times its length, but never past half of `serve`.
    assert not kept.due(WEEK, answer(now - 310, took=20), now)
    assert kept.due(WEEK, answer(now - 451, took=60), now)
    # The hour turned: the kept window has no point for the new one.
    turned = now + 1801
    assert kept.due(WEEK, answer(turned - 30), turned)
    assert not kept.due((30, "day"), answer(turned - 30), turned)


def test_a_range_that_fails_does_not_hold_up_the_others(store):
    redis, compute = store
    compute.fail = True

    async def go():
        with pytest.raises(RuntimeError):
            await kept.tick()
        compute.fail = False
        await kept.tick()

    asyncio.run(go())
    assert compute.calls == list(kept.RANGES)[:2]
    assert not [k for k in redis.data if k.endswith(":reading")]


def test_stop_lets_go_of_everything(store):
    redis, compute = store

    async def go():
        kept.start(redis, compute)
        await asyncio.sleep(0.005)
        await kept.stop()

    asyncio.run(go())
    assert kept._redis is None and not kept._memo and not kept._inflight
    assert not [k for k in redis.data if k.endswith(":reading")]
