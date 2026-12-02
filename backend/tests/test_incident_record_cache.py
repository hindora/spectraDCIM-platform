"""A resolved incident's record is kept - and never a wrong one.

The page's record is about ten reads to build. Once the incident is over it
is kept in Redis, and each read first asks one small question (`stamp`) whose
answer moves whenever anything under a resolved incident does. These pin the
rule: open is always built, a changed stamp is always rebuilt, and a cache
that is down costs a slower answer and nothing else.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from datetime import UTC, datetime, timedelta

import pytest

from app.analytics import incident_record as rec

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
ID = "e0ba3a45-ab22-4899-87ac-10ff80d03a97"


class FakeRedis:
    def __init__(self, broken: bool = False):
        self.kept: dict[str, str] = {}
        self.broken = broken

    async def get(self, key):
        if self.broken:
            raise ConnectionError("down")
        return self.kept.get(key)

    async def set(self, key, value, ex=None):
        if self.broken:
            raise ConnectionError("down")
        assert ex == rec.CACHE_S
        self.kept[key] = value


@pytest.fixture
def world(monkeypatch):
    """An incident whose stamp and record the test moves by hand."""
    w = {"mark": {"state": "resolved", "resolved_at": NOW - timedelta(hours=2), "mark": "m1"},
         "builds": 0, "note": None}

    async def stamp(session, incident_id):
        return None if w["mark"] is None else dict(w["mark"])

    async def get_incident(session, incident_id):
        w["builds"] += 1
        return {"id": incident_id, "closing_note": w["note"], "opened_at": NOW}

    monkeypatch.setattr(rec, "stamp", stamp)
    monkeypatch.setattr(rec.correlator, "get_incident", get_incident)
    return w


def read(redis):
    return asyncio.run(rec.cached(None, redis, ID, now=NOW))


def test_a_settled_incident_is_built_once_and_then_kept(world):
    redis = FakeRedis()
    first, second = read(redis), read(redis)
    assert world["builds"] == 1
    # As JSON would carry it, on a miss and on a hit alike.
    assert first == second and first["opened_at"] == NOW.isoformat()


def test_a_change_under_it_is_never_served_from_the_copy(world):
    redis = FakeRedis()
    assert read(redis)["closing_note"] is None
    # Somebody writes the closing note: the stamp moves with it.
    world["note"] = "Condenser fan contactor replaced."
    world["mark"]["mark"] = "m2"
    assert read(redis)["closing_note"] == "Condenser fan contactor replaced."
    assert world["builds"] == 2
    # And the new one is what is kept.
    assert read(redis)["closing_note"] and world["builds"] == 2


def test_an_open_incident_is_always_built(world):
    world["mark"].update(state="open", resolved_at=None)
    redis = FakeRedis()
    read(redis), read(redis)
    assert world["builds"] == 2 and not redis.kept


def test_one_that_has_only_just_resolved_is_left_alone(world):
    # Its released conditions are still clearing and its alarms still being
    # acknowledged: a copy made now would only be thrown away.
    world["mark"]["resolved_at"] = NOW - rec.SETTLE + timedelta(seconds=1)
    redis = FakeRedis()
    read(redis), read(redis)
    assert world["builds"] == 2 and not redis.kept


@pytest.mark.parametrize("redis", [None, FakeRedis(broken=True)])
def test_no_cache_is_a_slower_answer_never_an_error(world, redis):
    assert read(redis)["id"] == ID and read(redis)["id"] == ID
    assert world["builds"] == 2


def test_an_incident_that_does_not_exist_is_none(world):
    world["mark"] = None
    assert read(FakeRedis()) is None and world["builds"] == 0


def test_a_copy_that_cannot_be_read_is_rebuilt(world):
    redis = FakeRedis()
    redis.kept[f"{rec.CACHE_PREFIX}{ID}"] = "not json"
    assert read(redis)["id"] == ID and world["builds"] == 1
    assert json.loads(redis.kept[f"{rec.CACHE_PREFIX}{ID}"])["mark"] == "m1"


def test_the_stamp_sees_what_can_change_under_a_resolved_incident():
    src = inspect.getsource(rec.stamp)
    # The note, the conditions (still open, cleared, acknowledged), the alarm
    # that stands for the incident, and the findings' answers.
    for part in ("closing_note_at", "a.state <> 'CLEARED'", "max(a.cleared_at)",
                 "max(a.acknowledged_at)", "released_from_incident",
                 "cascade_incident", "anomaly_finding", "f.state"):
        assert part in src, part
    # And the code that shapes the record: a deploy never serves the old shape.
    assert "SHAPE" in src and len(rec.SHAPE) == 16


def test_the_page_reads_through_it():
    from app.api.v1 import anomalies as api

    assert "incident_record.cached(" in inspect.getsource(api.get_incident)
