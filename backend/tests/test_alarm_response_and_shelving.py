"""ISA-18.2 alarm response guidance, and the operator's shelf (migration 0137)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from app.core import alert_taxonomy as tax
from app.core import response_guide as guide
from app.repositories import alarms as repo

BACKEND = Path(__file__).resolve().parents[1]


def test_every_named_condition_has_guidance_written_for_it():
    """A new alarm type without a consequence and an action is an alarm an
    operator is shown and not told what to do about."""
    missing = sorted(k for k in tax.BY_ALARM_TYPE if k not in guide.GUIDE)
    assert not missing, missing
    for key, (consequence, action, minutes) in guide.GUIDE.items():
        assert len(consequence) > 15 and len(action) > 10, key
        assert minutes is None or 0 <= minutes <= 24 * 60, key


def test_guidance_says_whether_anybody_reviewed_it():
    g = guide.guide_for("chiller_high_pressure", "cooling")
    assert g["specific"] and g["respond_within_min"] == 5
    # Nothing is signed off: the detail must label all of it a draft.
    assert frozenset() == guide.REVIEWED and g["reviewed"] is False
    # A condition with no entry falls back to its category, and says so.
    other = guide.guide_for("plant_unit_stopped", "cooling")
    assert other and other["specific"] is False
    assert "cooling" in other["consequence"].lower()
    assert guide.guide_for(None) is None


class _Rows:
    def all(self):
        return []


class _Session:
    def __init__(self, row=None):
        self.row, self.sql, self.params = row, "", {}

    async def execute(self, stmt, params=None):
        self.sql, self.params = str(stmt), params or {}
        return self

    def mappings(self):
        return self

    def scalars(self):
        return _Rows()

    def first(self):
        return self.row

    def all(self):
        return [self.row] if self.row else []


def test_a_shelf_is_time_limited_attributed_and_only_on_an_open_unshelved_alarm():
    s = _Session({"id": "a", "device_id": "d"})
    asyncio.run(repo.shelve_alarm(s, "a", "sam", 60, "waiting for the fan"))
    assert "state <> 'CLEARED'" in s.sql and "shelved_reason IS NULL" in s.sql
    assert "shelved_until = now() + make_interval(mins => :minutes)" in s.sql
    assert s.params["reason"] == repo.SHELVE_REASON_OPERATOR == "operator"
    assert s.params["actor"] == "sam" and s.params["note"] == "waiting for the fan"
    assert repo.MAX_SHELVE_MINUTES == 24 * 60
    # The whole row goes: what is folded under it is shelved with it, or the
    # row stays on the board held by the condition beneath (live, 2026-11-27).
    assert "root_cause_alarm_id = CAST(:id AS uuid) AND is_symptom" in s.sql
    src = (BACKEND / "app" / "repositories" / "alarms.py").read_text(encoding="utf-8")
    # And an incident's lead is not shelvable at all.
    assert "AND NOT COALESCE(incident_lead, false)" in src


def test_only_an_operators_shelf_is_lifted_or_expires():
    """A maintenance window's shelf and a commissioning shelf are not an
    operator's to lift, and must not time out on this clock."""
    s = _Session()
    assert asyncio.run(repo.unshelve_alarm(s, "a")) is None
    assert "shelved_reason = :reason" in s.sql and s.params["reason"] == "operator"
    asyncio.run(repo.expire_operator_shelves(s))
    assert "shelved_reason = :reason AND shelved_until <= now()" in s.sql
    asyncio.run(repo.operator_shelved(s))
    assert "a.shelved_reason = :reason AND a.state <> 'CLEARED'" in s.sql


def test_the_migration_and_the_code_agree_and_the_worker_returns_shelves():
    migration = (BACKEND / "alembic" / "versions"
                 / "0137_an_operator_can_shelve_an_alarm.py").read_text(encoding="utf-8")
    for reason in repo.SHELVE_REASONS:
        assert f'"{reason}"' in migration
    assert 'type_="check"' in migration
    worker = (BACKEND / "app" / "ingest" / "worker.py").read_text(encoding="utf-8")
    assert "expire_operator_shelves" in worker
    # A window that took over an operator's shelf hands it back when it ends.
    maint = (BACKEND / "app" / "repositories" / "maintenance.py").read_text(encoding="utf-8")
    assert "WHEN a.shelved_until > now() THEN 'operator'" in maint


def test_only_a_device_reported_alarm_on_a_silent_device_needs_a_hand():
    """Clear by hand sits beside Acknowledge for the one alarm nothing else
    can end, and under More for the rest."""
    from app.alarms import reconcile

    class _Heard:
        def __init__(self, heard):
            self.heard, self.asked = heard, 0

        async def execute(self, stmt, params=None):
            self.asked += 1
            assert params["fresh_s"] == reconcile.SEEING_IT_S
            return self

        def scalar(self):
            return self.heard

    run = asyncio.run
    # A rule's or a detector's alarm is ended by its own evidence: not asked.
    s = _Heard(False)
    assert run(reconcile.ends_on_its_own(s, {"source": "threshold", "device_id": "d"}))
    assert run(reconcile.ends_on_its_own(s, {"source": "analytics", "device_id": "d"}))
    assert s.asked == 0
    # A trap on a device still talking ages out; on a silent one it stands.
    trap = {"source": "snmp_trap", "device_id": "d"}
    assert run(reconcile.ends_on_its_own(_Heard(True), trap)) is True
    assert run(reconcile.ends_on_its_own(_Heard(False), trap)) is False
    assert run(reconcile.ends_on_its_own(s, {"source": "snmp_trap", "device_id": None})) is False


def test_an_incidents_closing_note_is_a_column_a_sweep_cannot_overwrite():
    """The correlator rewrites `evidence` every pass; what a person concluded
    lives beside it (migration 0138), attributed and timed, and empty removes it."""
    from app.analytics import correlator

    class _S:
        rowcount = 1

        async def execute(self, stmt, params=None):
            self.sql, self.params = str(stmt), params
            return self

    s = _S()
    assert asyncio.run(correlator.set_closing_note(s, "i", "condenser strainer blocked", "sam"))
    assert "closing_note = CAST(:note AS text)" in s.sql and "evidence" not in s.sql
    assert s.params == {"id": "i", "note": "condenser strainer blocked", "actor": "sam"}
    migration = (BACKEND / "alembic" / "versions"
                 / "0138_an_incident_has_a_closing_note.py").read_text(encoding="utf-8")
    for col in ("closing_note", "closing_note_by", "closing_note_at"):
        assert f'"{col}"' in migration and f"i.{col}" in correlator._INCIDENT_COLS


def test_a_released_condition_stays_in_its_incidents_history():
    """let_go cleared incident_id and the condition vanished from the
    incident's page after three hours inside it (2026-11-27). Where it was is
    kept in a column the page reads (migration 0139)."""
    cc_src = (BACKEND / "app" / "alarms" / "cooling_correlation.py").read_text(encoding="utf-8")
    # Both ways of letting go record where the condition was, when, and to what.
    assert cc_src.count("released_from_incident = incident_id") == 2
    assert cc_src.count("jsonb_build_object('l5_was'") == 2
    corr = (BACKEND / "app" / "analytics" / "correlator.py").read_text(encoding="utf-8")
    # The page's list and its total both include what was released...
    assert corr.count("OR a.released_from_incident = CAST(:inc AS uuid))") == 2
    # ...as its own part, and not among what is still open.
    assert '"released" if a.pop("released", None)' in corr
    assert 'a["role"] != "released"' in corr
    migration = (BACKEND / "alembic" / "versions"
                 / "0139_a_released_condition_stays_in_its_incidents_history.py"
                 ).read_text(encoding="utf-8")
    assert "WHERE released_from_incident IS NOT NULL" in migration


def test_a_lost_boolean_change_cannot_clear_a_live_alarm():
    """2026-11-30: a tripped chiller's alarm cleared and came back every
    minute for as long as the fault lasted. The row for the change to "true"
    was lost with a failed ingest batch while the change log said it had been
    written, so the table still read "false" from before the fault - and
    reconciliation cleared the alarm on it."""
    from app.alarms import reconcile
    from app.ingest import changelog

    # 1. A reading older than the alarm's own evidence does not end it.
    assert "l.value IS DISTINCT FROM p.holds AND l.ts > a.last_seen" in str(reconcile._STATE)

    # 2. A failed batch takes back what the change log was promised.
    class _Redis:
        def __init__(self):
            self.deleted = []

        async def delete(self, *keys):
            self.deleted += list(keys)

    class _Row:
        def __init__(self, inst):
            self.device_id, self.metric_id, self.instance = "d1", 124, inst

    r = _Redis()
    asyncio.run(changelog.forget(r, [_Row("Alarm_HighPressure"), _Row("Alarm_HighPressure"),
                                     _Row("Chiller_Running")]))
    assert sorted(r.deleted) == ["dcim:bool:d1|124|Alarm_HighPressure",
                                 "dcim:bool:d1|124|Chiller_Running"]
    asyncio.run(changelog.forget(r, []))                       # nothing to do, no call
    worker = (BACKEND / "app" / "ingest" / "worker.py").read_text(encoding="utf-8")
    assert "await changelog.forget(self.redis, admitted)" in worker
    assert "self._admitted.extend(bool_written)" in worker


def test_a_batch_that_loses_a_deadlock_is_run_again_at_once():
    """Nine deadlocks on 2026-11-30: two workers updating the same alarms in
    opposite orders. The batch Postgres ended was fine; left to fail, it came
    back a minute later through the reclaim."""
    import inspect

    from app.ingest import worker

    class _PgError(Exception):
        sqlstate = "40P01"

    class _WrappedError(Exception):
        def __init__(self, orig):
            super().__init__("(sqlalchemy.dialects.postgresql.asyncpg.Error) wrapped")
            self.orig = orig

    assert worker.is_deadlock(_PgError("deadlock detected"))
    # By SQLSTATE, through .orig.
    assert worker.is_deadlock(_WrappedError(_PgError("x")))
    assert worker.is_deadlock(RuntimeError("... deadlock detected\nDETAIL: ..."))
    try:
        try:
            raise _PgError("x")
        except _PgError as inner:
            raise ValueError("outer") from inner
    except ValueError as chained:
        assert worker.is_deadlock(chained)                         # through __cause__
    assert not worker.is_deadlock(TimeoutError("Timeout reading from 127.0.0.1:6379"))
    assert not worker.is_deadlock(ValueError("bad payload"))

    src = inspect.getsource(worker.IngestWorker._dispatch)
    assert "is_deadlock(exc)" in src and "DEADLOCK_ATTEMPTS" in src
    # Acked only after the handler has succeeded, on whichever attempt.
    assert src.index("await self._handle(name, payloads)") < src.index("xack")
    assert worker.DEADLOCK_ATTEMPTS == 3


def test_what_an_operator_does_reaches_every_console():
    """Acknowledge, shelve, unshelve and clear-by-hand each ring the `alarms`
    topic after their commit, and so does a shelf that runs out. None of them
    did: the browser that pressed the button refreshed itself, and every other
    console - the wall display among them - showed it up to 30 s late."""
    import inspect

    from app.api.v1 import alarms as api
    from app.ingest import fanout, worker

    for handler, change in ((api.acknowledge, '"acknowledged"'), (api.shelve, '"shelved"'),
                            (api.unshelve, '"unshelved"'), (api.clear, '"cleared"')):
        src = inspect.getsource(handler)
        assert f"await _ring(row, {change}" in src, handler.__name__
        # A frame for a row that rolls back is the dashboard lying.
        assert src.index("await session.commit()") < src.index("await _ring("), handler.__name__

    # And the frame has to be one a browser can read: a JSON frame sent as
    # bytes arrives as a Blob, which is how every data frame was lost.
    from app.api.v1 import ws
    assert "send_text(payload.decode())" in inspect.getsource(ws.websocket_endpoint)
    client = (BACKEND.parent / "frontend/src/ws/client.ts").read_text(encoding="utf-8")
    assert "ws.binaryType = 'arraybuffer'" in client and "TextDecoder" in client

    tick = inspect.getsource(worker.IngestWorker._maybe_advance_maintenance)
    assert '"change": "unshelved"' in tick
    assert tick.index("expire_operator_shelves") < tick.index("self.fanout.alarm(")

    class Redis:
        def __init__(self):
            self.sent = []

        async def publish(self, channel, body):
            self.sent.append((channel, body))

    # A cleared alarm rings as one, the rest as updates; a publish that fails
    # is swallowed by the fanout, never raised into the request.
    r = Redis()
    asyncio.run(fanout.Fanout(r).alarm("alarm_updated", {
        "id": "a1", "device_id": "d1", "severity": "CRITICAL", "change": "shelved"}))
    assert [c for c, _ in r.sent] == [
        "dcim:ws:alarms", "dcim:ws:alarms:critical", "dcim:ws:device:d1"]
    assert '"event": "alarm_updated"' in r.sent[0][1] or '"event":"alarm_updated"' in r.sent[0][1]
