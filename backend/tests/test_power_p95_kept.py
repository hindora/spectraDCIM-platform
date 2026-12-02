"""The estate's seven-day p95 is read once an hour, not once per page.

It is a week of the hourly rollup (33 s on the run host) and cannot change
until the next hour's bucket exists. These pin the rule the Power page now
depends on: a kept answer is returned without waiting, a stale one is
returned AND refreshed once behind the reader, and with no store at all the
read is exactly what it was.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import time

import pytest

from app.services import power_p95_kept as kept

VALUE = {"racks": {"r1": 3.2}, "rooms": {}, "sites": {}, "total": 3.2, "days": 7}


class FakeRedis:
    def __init__(self):
        self.data: dict[str, str] = {}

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
    def __init__(self, value=VALUE, delay=0.0):
        self.calls = 0
        self.value = value
        self.delay = delay

    async def __call__(self, session):
        self.calls += 1
        await asyncio.sleep(self.delay)
        return dict(self.value)


@pytest.fixture
def store(monkeypatch):
    redis = FakeRedis()
    monkeypatch.setattr(kept, "_redis", redis)
    monkeypatch.setattr(kept, "_inflight", None)
    monkeypatch.setattr(kept, "_memo", {})

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr("app.db.session.get_sessionmaker", lambda: (lambda: _Session()))
    return redis


def put(redis, value, age_s):
    redis.data[f"{kept.KEY}7"] = json.dumps({"at": time.time() - age_s, "value": value})


def test_without_a_store_every_read_computes(monkeypatch):
    monkeypatch.setattr(kept, "_redis", None)
    compute = Counter()

    async def go():
        return [await kept.read(None, compute), await kept.read(None, compute)]

    assert asyncio.run(go()) == [VALUE, VALUE] and compute.calls == 2


def test_a_fresh_answer_is_returned_without_computing(store):
    put(store, VALUE, age_s=60)
    compute = Counter()
    assert asyncio.run(kept.read(None, compute)) == VALUE
    assert compute.calls == 0


def test_a_stale_answer_is_returned_at_once_and_refreshed_once_behind_it(store):
    put(store, VALUE, age_s=kept.FRESH_S + 5)
    newer = {**VALUE, "total": 4.0}
    compute = Counter(newer, delay=0.05)

    async def go():
        started = time.perf_counter()
        # Three readers arrive while it is stale.
        got = [await kept.read(None, compute) for _ in range(3)]
        waited = time.perf_counter() - started
        await asyncio.sleep(0.15)  # the refresh finishes behind them
        return got, waited, await kept.read(None, compute)

    got, waited, after = asyncio.run(go())
    assert got == [VALUE] * 3          # nobody was given nothing
    assert waited < 0.04               # and nobody waited for the refresh
    assert compute.calls == 1          # one refresh, not three
    assert after == newer              # the next reader has the new figure
    assert f"{kept.KEY}7:refreshing" not in store.data


def test_with_nothing_kept_everyone_waits_for_the_same_read(store):
    compute = Counter(delay=0.05)

    async def go():
        return await asyncio.gather(*(kept.read(None, compute) for _ in range(4)))

    assert asyncio.run(go()) == [VALUE] * 4 and compute.calls == 1
    assert json.loads(store.data[f"{kept.KEY}7"])["value"] == VALUE


def test_startup_reads_it_only_when_it_is_missing_or_stale(store):
    compute = Counter()

    async def go():
        await kept.warm(compute)
        await asyncio.sleep(0.05)
        await kept.warm(compute)      # now fresh: nothing to do
        await asyncio.sleep(0.05)

    asyncio.run(go())
    assert compute.calls == 1


def test_a_store_that_is_down_costs_a_slower_answer_never_an_error(monkeypatch, store):
    async def broken(*a, **k):
        raise ConnectionError("down")

    monkeypatch.setattr(store, "get", broken)
    monkeypatch.setattr(store, "set", broken)
    compute = Counter()
    assert asyncio.run(kept.read(None, compute)) == VALUE


def test_a_store_that_stops_answering_is_not_taken_for_nothing_kept(monkeypatch, store):
    # Read once while the store works; then it stops answering. The answer
    # this process saw is served - the week of rollup is NOT read again.
    put(store, VALUE, age_s=60)
    compute = Counter()

    async def broken(*a, **k):
        raise TimeoutError("busy")

    async def go():
        first = await kept.read(None, compute)
        monkeypatch.setattr(store, "get", broken)
        return first, [await kept.read(None, compute) for _ in range(3)]

    first, later = asyncio.run(go())
    assert first == VALUE and later == [VALUE] * 3
    assert compute.calls == 0


def test_the_power_page_reads_it_through_the_keeper():
    from app import main
    from app.services import estate

    headroom = inspect.getsource(estate._attach_headroom)
    assert "power_p95_kept.read(session, repo.power_p95)" in headroom
    src = inspect.getsource(main.lifespan)
    assert "power_p95_kept.use(redis)" in src and "power_p95_kept.warm(" in src
    # And lets go of it at shutdown, before the store closes: left on, the
    # keeper served one test's remembered answer to the next (CI, 2026-12-02).
    assert src.index("power_p95_kept.use(None)") < src.index("await redis.aclose()")


def test_turning_it_off_forgets_what_was_remembered(store):
    put(store, VALUE, age_s=60)
    asyncio.run(kept.read(None, Counter()))
    assert kept._memo
    kept.use(None)
    assert not kept._memo and kept._redis is None
