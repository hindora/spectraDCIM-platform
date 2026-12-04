"""Alarm or alert is decided per condition, whoever reports it.

The live half needs DCIM_TEST_DATABASE_URL; every transaction is rolled back.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.alarms import rule_edit
from app.alarms import service as svc
from app.core import alert_taxonomy as tax
from app.repositories import alarms as repo
from app.services import taxonomy

DB_URL = os.getenv("DCIM_TEST_DATABASE_URL")
live = pytest.mark.skipif(not DB_URL, reason="set DCIM_TEST_DATABASE_URL to run")
AT = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)


def test_severity_follows_a_decided_class():
    assert tax.severity_within("CRITICAL", "alert") == "MINOR"
    assert tax.severity_within("WARNING", "alert") == "WARNING"
    assert tax.severity_within("MINOR", "alarm") == "MAJOR"
    assert tax.severity_within("CRITICAL", "alarm") == "CRITICAL"
    assert tax.severity_within("MINOR", None) == "MINOR"


def test_a_severity_the_class_would_overrule_is_refused():
    rule_edit.check_severity("WARNING", "alert")
    rule_edit.check_severity("MAJOR", None)
    rule_edit.check_severity(None, "alarm")
    with pytest.raises(rule_edit.RuleEditError, match="at most minor"):
        rule_edit.check_severity("MAJOR", "alert")
    with pytest.raises(rule_edit.RuleEditError, match="at least major"):
        rule_edit.check_severity("WARNING", "alarm")


async def test_powered_on_ends_powered_off(monkeypatch):
    asked = {}

    async def clear(_session, **kw):
        asked.update(kw)
        return []

    monkeypatch.setattr(svc.repo, "clear_alarms", clear)
    got = await svc.AlarmService(None).handle_event(None, {
        "device_id": "d1", "event_type": "server_power_on", "severity": "INFO",
        "observed_at": AT})
    assert got is None and asked["alarm_types"] == ["server_power_off"]


# --------------------------------------------------------------------- live


@pytest_asyncio.fixture
async def session():
    engine = create_async_engine(DB_URL)
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        trans = await s.begin()
        try:
            yield s
        finally:
            await trans.rollback()
            await engine.dispose()


async def _raised(session, alarm_type, severity, device_type="sensor", *, instance="",
                  racked=False, source="snmp_trap"):
    rack = await session.scalar(text("SELECT id::text FROM rack LIMIT 1")) if racked else None
    if racked and rack is None:
        site = await session.scalar(text(
            "INSERT INTO datacenter (code, name) VALUES (:n, 'test') RETURNING id"),
            {"n": uuid.uuid4().hex[:8]})
        room = await session.scalar(text(
            "INSERT INTO room (datacenter_id, name) VALUES (:s, 'r') RETURNING id"), {"s": site})
        row = await session.scalar(text(
            "INSERT INTO rack_row (room_id, name) VALUES (:r, 'R1') RETURNING id"), {"r": room})
        rack = await session.scalar(text(
            "INSERT INTO rack (row_id, name) VALUES (:r, 'k') RETURNING id::text"), {"r": row})
    dev = await session.scalar(text("""
        INSERT INTO device (name, device_type, lifecycle, rack_id)
        VALUES (:n, :t, 'in_service', CAST(:r AS uuid)) RETURNING id::text"""),
        {"n": uuid.uuid4().hex, "t": device_type, "r": rack})
    row = await repo.raise_alarm(
        session, device_id=dev, alarm_type=alarm_type, instance=instance, severity=severity,
        message="m", source=source, observed_at=AT)
    cls = await session.scalar(text(
        "SELECT response_class FROM alarm WHERE id = CAST(:i AS uuid)"), {"i": row["id"]})
    return cls, row["severity"]


@live
async def test_a_poll_and_a_trap_agree(session):
    assert await _raised(session, "ambient_temp_high", "WARNING", source="threshold") == (
        "alert", "WARNING")
    assert await _raised(session, "ambient_temp_high", "MAJOR") == ("alert", "MINOR")
    assert await _raised(session, "smoke_alert", "MINOR") == ("alarm", "MAJOR")
    # Nobody decided this one: by severity.
    assert await _raised(session, "link_down", "MAJOR", "switch") == ("alarm", "MAJOR")


@live
async def test_a_point_and_a_kind_of_device_are_decided_on_their_own(session):
    assert await _raised(session, "equipment_alarm", "WARNING", "chiller",
                         instance="Alarm_HighCHWSupply") == ("alarm", "MAJOR")
    assert await _raised(session, "equipment_alarm", "WARNING", "crah",
                         instance="Alarm_HighReturnAir") == ("alert", "WARNING")
    for kind, racked, want in (("server", False, "alert"), ("pdu", False, "alert"),
                               ("crah", False, "alarm"), ("sensor", True, "alert"),
                               # A smoke detector or a fuel gauge is no rack probe.
                               ("sensor", False, "alarm")):
        assert (await _raised(session, "endpoint_unreachable", "MAJOR", kind,
                              racked=racked))[0] == want, (kind, racked)


@live
async def test_deciding_moves_the_rules_and_can_be_undone(session):
    async def rule():
        return await session.scalar(text(
            "SELECT severity::text FROM alarm_rule WHERE name = 'psu-failure'"))

    def item(items):
        return next(c for c in items if c["alarm_type"] == "psu_failure")

    assert await rule() == "MINOR"
    key = {"alarm_type": "psu_failure", "instance": "", "device_type": ""}
    await repo.set_class(session, **key, response_class="alarm", actor="a")
    assert await rule() == "MAJOR"
    got = item(await taxonomy.classes(session))
    assert (got["response_class"], got["effective"], got["edited_by"]) == ("alarm", "alarm", "a")
    await repo.set_class(session, **key, response_class=None, actor="a")
    got = item(await taxonomy.classes(session))
    assert (got["response_class"], got["effective"]) == (None, "alarm")


@live
async def test_a_platform_alarm_is_decided_too(session):
    row = await repo.raise_platform_alarm(
        session, alarm_type="collector_duplicate", instance=uuid.uuid4().hex,
        severity="MAJOR", message="m", observed_at=AT)
    assert row["severity"] == "MINOR"


@live
async def test_a_milder_second_report_leaves_severity_and_class_agreeing(session):
    dev = await session.scalar(text(
        "INSERT INTO device (name, device_type, lifecycle) VALUES (:n, 'pdu', 'in_service') "
        "RETURNING id::text"), {"n": uuid.uuid4().hex})

    async def report(alarm_type, severity, source):
        row = await repo.raise_alarm(
            session, device_id=dev, alarm_type=alarm_type, instance="", severity=severity,
            message="m", source=source, observed_at=AT)
        return row["severity"], await session.scalar(text(
            "SELECT response_class FROM alarm WHERE id = CAST(:i AS uuid)"), {"i": row["id"]})

    # Nobody decided this one: the trap's CRITICAL stands, and so does its class.
    assert await report("link_flap", "CRITICAL", "snmp_trap") == ("CRITICAL", "alarm")
    assert await report("link_flap", "WARNING", "threshold") == ("CRITICAL", "alarm")
    # Decided while it was open.
    assert await report("link_down", "MAJOR", "snmp_trap") == ("MAJOR", "alarm")
    await repo.set_class(session, alarm_type="link_down", instance="", device_type="",
                         response_class="alert", actor="a")
    assert await report("link_down", "WARNING", "threshold") == ("MINOR", "alert")
