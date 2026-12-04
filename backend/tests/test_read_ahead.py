"""What the Power and Thermal pages open with is read ahead by the API's loop."""

from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path

import pytest

from app.services import estate_ahead
from app.services import read_ahead as ahead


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


class Reads:
    """Three items, each answering for the estate and one room."""

    def __init__(self):
        self.calls, self.fail = [], set()
        self.items = {n: ahead.Item(self._reader(n), every, serve, turns)
                      for n, every, serve, turns in (("a", 45, 120, None),
                                                     ("b", 300, 900, 3600),
                                                     ("c", 900, 3600, 86400))}

    def _reader(self, name):
        async def compute(session):
            self.calls.append(name)
            await asyncio.sleep(0.02)
            if name in self.fail:
                raise RuntimeError("no database")
            return {s: {"item": name, "n": len(self.calls)} for s in ("", "room:r1")}
        return compute


@pytest.fixture
def store(monkeypatch):
    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    redis, reads = FakeRedis(), Reads()
    monkeypatch.setattr("app.db.session.get_sessionmaker", lambda: (lambda: _Session()))
    for name, value in (("_redis", redis), ("_items", reads.items), ("_memo", {}),
                        ("_inflight", {}), ("_tried", {}), ("_loop", None)):
        monkeypatch.setattr(ahead, name, value)
    return redis, reads


def kept(at, took=1.0):
    return {"at": at, "took": took, "value": {"": '{"n":99}'}}


def test_the_loop_reads_one_item_at_a_time_and_readers_read_none(store):
    _, reads = store

    async def go():
        for n in range(1, 4):
            assert await ahead.tick()
            assert len(reads.calls) == n
        assert not await ahead.tick()  # nothing is due
        return [json.loads(await ahead.read(n, "room:r1"))["item"] for n in reads.items]

    assert asyncio.run(go()) == reads.calls == ["a", "b", "c"]


def test_what_is_not_kept_is_left_to_the_caller(store, monkeypatch):
    _, reads = store
    assert asyncio.run(ahead.read("other", "")) is None and not reads.calls
    # A room added since the last read.
    assert asyncio.run(ahead.read("a", "room:new")) is None
    # A test or a script, which never started the loop.
    monkeypatch.setattr(ahead, "_redis", None)
    assert asyncio.run(ahead.read("a", "")) is None


def test_an_answer_too_old_is_not_served_and_waiters_share_a_read(store):
    redis, reads = store
    redis.data[ahead.KEY + "a"] = json.dumps(kept(time.time() - 121))

    async def go():
        return await asyncio.gather(*(ahead.read("a", s) for s in ("", "", "room:r1")))

    assert [json.loads(g)["n"] for g in asyncio.run(go())] == [1, 1, 1]
    assert reads.calls == ["a"]


def test_when_an_item_is_due():
    now = 1_000_000 * 3600.0 + 1800  # half past an hour
    hourly = ahead.Item(None, 300, 900, 3600)

    def due(item, k):
        return ahead.overdue(item, k, now) >= 1

    assert due(hourly, None)
    assert not due(hourly, kept(now - 200)) and due(hourly, kept(now - 300))
    # A slow read rests twenty times its length, but never past half of `serve`.
    assert not due(hourly, kept(now - 310, took=20)) and due(hourly, kept(now - 451, took=60))
    # The hour turned: the kept window has no point for the new one.
    turned = kept(now - 1801, took=1)
    assert due(hourly, turned)
    assert ahead.overdue(hourly, kept(now - 1801, took=1), now - 1801 + 10) < 1


def test_the_most_overdue_goes_first(store):
    redis, reads = store
    now = time.time()
    # b is three times past due, a only just.
    redis.data[ahead.KEY + "a"] = json.dumps(kept(now - 50))
    redis.data[ahead.KEY + "b"] = json.dumps(kept(now - 1000))
    redis.data[ahead.KEY + "c"] = json.dumps(kept(now))
    asyncio.run(ahead.tick())
    assert reads.calls == ["b"]


def test_an_item_that_fails_does_not_hold_up_the_others(store):
    redis, reads = store
    reads.fail = {"a"}

    async def go():
        with pytest.raises(RuntimeError):
            await ahead.tick()
        await ahead.tick()

    asyncio.run(go())
    assert reads.calls == ["a", "b"]
    assert not [k for k in redis.data if k.endswith(":reading")]


def test_stop_lets_go_of_everything(store):
    redis, reads = store

    async def go():
        ahead.start(redis, reads.items)
        await asyncio.sleep(0.005)
        await ahead.stop()

    asyncio.run(go())
    assert ahead._redis is None and not ahead._memo and not ahead._inflight
    assert not [k for k in redis.data if k.endswith(":reading")]


# ------------------------------------------------------- what the pages ask for


def test_every_button_on_the_pages_is_read_ahead():
    """The buttons live in the front end; one added there is not kept here."""
    feature = Path(__file__).parents[2] / "frontend/src/features/estate"
    trend = (feature / "ThermalTrend.tsx").read_text(encoding="utf-8")
    block = trend[trend.index("const RANGES = ["):]
    ranges = {(int(d), b) for d, b in
              re.findall(r"days: (\d+), bucket: '(\w+)'", block[:block.index("] as const")])}
    assert ranges == set(estate_ahead.RANGES)
    assert all(f"{page}-trend:{d}:{b}" in estate_ahead.ITEMS
               for page in ("thermal", "power") for d, b in ranges)

    table = (feature / "Thermal.tsx").read_text(encoding="utf-8")
    modes = re.search(r"useState<([^>]+)>\('now'\)", table).group(1)
    assert all(f"thermal:{m}" in estate_ahead.ITEMS for m in re.findall(r"'(\w+)'", modes))
    pins = re.search(r"useState<([^>]+)>\('auto'\)", table).group(1)
    assert set(re.findall(r"'(\w+)'", pins)) == set(estate_ahead.estate.PINS)


def test_a_window_carries_the_alarms_and_cooling_of_now(monkeypatch):
    def page(avg, alarms):
        row = {"id": "x", "avg_c": avg, "alarms_open": alarms}
        return {"racks": [dict(row)], "rooms": [{**row, "cooling": {"units_stopped": alarms}}],
                "sites": [dict(row)], "totals": {"avg_c": avg, "alarms_open": alarms}}

    pages = {"thermal:daily": page(20.0, 0), "thermal:now": page(30.0, 4)}

    async def read(name, answer):
        assert answer == "probes"
        return ahead.encode(pages[name])

    monkeypatch.setattr(ahead, "read", read)
    got = json.loads(asyncio.run(estate_ahead.thermal("daily", "probes")))
    for tier in ("racks", "rooms", "sites"):
        assert (got[tier][0]["avg_c"], got[tier][0]["alarms_open"]) == (20.0, 4)
    assert got["rooms"][0]["cooling"] == {"units_stopped": 4}
    assert got["totals"] == {"avg_c": 20.0, "alarms_open": 4}
