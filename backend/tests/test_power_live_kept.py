"""The Power page's NOW answer is kept under a minute old by the API's loop."""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from app.services import power_live_kept as kept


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


class Counter:
    calls = 0

    async def __call__(self, session):
        self.calls += 1
        await asyncio.sleep(0.02)
        return {"n": self.calls}


@pytest.fixture
def store(monkeypatch):
    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    redis, compute = FakeRedis(), Counter()
    monkeypatch.setattr("app.db.session.get_sessionmaker", lambda: (lambda: _Session()))
    for name, value in (("_redis", redis), ("_compute", compute), ("_memo", None),
                        ("_inflight", None), ("_loop", None)):
        monkeypatch.setattr(kept, name, value)
    return redis, compute


def answer(age_s, took=1.0, n=0):
    return {"at": time.time() - age_s, "took": took, "value": {"n": n}}


def test_without_a_start_every_read_computes(monkeypatch):
    monkeypatch.setattr(kept, "_redis", None)
    compute = Counter()
    assert asyncio.run(kept.read(None, compute)) == {"n": 1}
    assert asyncio.run(kept.read(None, compute)) == {"n": 2}


def test_readers_get_the_loops_answer_without_a_read(store):
    _, compute = store

    async def go():
        await kept.tick()
        await kept.tick()  # not due again yet
        return [await kept.read(None, compute) for _ in range(5)]

    assert asyncio.run(go()) == [{"n": 1}] * 5 and compute.calls == 1


def test_an_old_answer_is_never_served_as_now(store):
    redis, compute = store
    redis.data[kept.KEY] = json.dumps(answer(kept.SERVE_S + 1))

    async def go():
        return await asyncio.gather(*(kept.read(None, compute) for _ in range(4)))

    # Everyone waits, for one read between them.
    assert asyncio.run(go()) == [{"n": 1}] * 4 and compute.calls == 1


def test_another_process_answer_is_used_and_its_read_is_not_repeated(store):
    redis, compute = store
    redis.data[kept.KEY] = json.dumps(answer(5, n=9))

    async def go():
        await kept.tick()
        return await kept.read(None, compute)

    assert asyncio.run(go()) == {"n": 9} and compute.calls == 0
    kept._memo = None
    redis.data = {f"{kept.KEY}:reading": "1"}
    asyncio.run(kept.tick())
    assert compute.calls == 0


def test_the_loop_spaces_itself_out_on_a_slow_host():
    now = time.time()
    assert kept.due(None, now)
    assert kept.due(answer(kept.EVERY_S + 1), now)
    assert not kept.due(answer(kept.EVERY_S + 1, took=20), now)
    assert kept.due(answer(201, took=20), now)


def test_a_reader_who_leaves_does_not_stop_the_read_for_the_rest(store):
    _, compute = store

    async def go():
        leaver = asyncio.create_task(kept.read(None, compute))
        stayer = asyncio.create_task(kept.read(None, compute))
        await asyncio.sleep(0.005)
        leaver.cancel()
        return await stayer

    assert asyncio.run(go()) == {"n": 1} and compute.calls == 1


def test_start_reads_and_stop_lets_go(store):
    redis, compute = store

    async def go():
        kept.start(redis, compute)
        await asyncio.sleep(0.06)
        await kept.stop()

    asyncio.run(go())
    assert compute.calls == 1 and kept._redis is None and kept._memo is None
