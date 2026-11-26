"""Two ingest workers, one staleness sweep.

Both workers reach the sweep on the same timer. After a night with the host
asleep every endpoint was silent at once, both raised `telemetry_stale` for
the same endpoints in the same second, and Postgres ended one transaction as
a deadlock ("staleness sweep failed", 2026-11-26). One sweeps; the other
finds the lock taken and moves on.
"""

from __future__ import annotations

import asyncio

import pytest

from app.alarms import service


class _Result:
    def __init__(self, value):
        self._value = value

    def scalar(self):
        return self._value


class _Session:
    """Answers the lock question and records everything it was asked."""

    def __init__(self, got: bool):
        self.got = got
        self.statements: list[tuple[str, dict]] = []

    async def execute(self, stmt, params=None):
        self.statements.append((str(stmt), params or {}))
        return _Result(self.got)


def test_the_worker_without_the_lock_does_nothing():
    svc = service.AlarmService.__new__(service.AlarmService)

    async def must_not_run(session):
        raise AssertionError("the sweep went on without the lock")

    svc.ensure_rules = must_not_run
    session = _Session(got=False)

    assert asyncio.run(svc.sweep_staleness(session)) == []
    assert len(session.statements) == 1
    sql, params = session.statements[0]
    assert "pg_try_advisory_xact_lock" in sql
    assert params == {"k": service.STALENESS_LOCK_KEY}


def test_the_lock_is_asked_for_before_anything_else():
    svc = service.AlarmService.__new__(service.AlarmService)
    order: list[str] = []

    class StopError(Exception):
        pass

    async def ensure_rules(session):
        order.append("rules")
        raise StopError

    svc.ensure_rules = ensure_rules
    session = _Session(got=True)

    with pytest.raises(StopError):
        asyncio.run(svc.sweep_staleness(session))
    assert "pg_try_advisory_xact_lock" in session.statements[0][0]
    assert order == ["rules"]


def test_the_two_sweeps_do_not_share_a_key():
    """They run in one transaction; a shared key would let the first one's
    lock answer for the second."""
    assert service.STALENESS_LOCK_KEY != service.RECONCILE_LOCK_KEY
    assert int.from_bytes(b"stle", "big") == service.STALENESS_LOCK_KEY
