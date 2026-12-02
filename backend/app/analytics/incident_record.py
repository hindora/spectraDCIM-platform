"""The incident page's record, kept once the incident is over.

`correlator.get_incident` builds the page's record from about ten reads:
the incident, every condition it ever held, the machines that failed, the
acknowledgement, the log, the incidents before it, the findings. For an open
incident that is the price of the truth. A resolved one has stopped moving,
and was still being rebuilt for every reader, every visit (110-150 ms of
database on the run host, 2026-12-02).

So a resolved, settled incident's record is kept in Redis - but "stopped
moving" is not quite true, and a kept record must never be a wrong one:

* a closing note is written after the fact, by design;
* a condition the incident let go of can still be open, and clears later;
* an alarm can be acknowledged after it has cleared;
* a finding's state changes when somebody answers it.

Rather than find and hook every writer of those, each read asks ONE small
question first - `stamp` - whose answer changes whenever any of them does,
and the kept record is used only while its stamp still matches. The stamp
also carries a hash of the code that shapes the record, so a deploy that
changes the shape never serves the old one.

What the stamp does not see: a device or a room renamed after the incident.
The kept record carries the old name until it expires (`CACHE_S`).
"""

from __future__ import annotations

import contextlib
import hashlib
import inspect
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.alarms import cooling_correlation
from app.analytics import correlator
from app.core import response_guide

CACHE_PREFIX = "dcim:incident-record:v1:"
#: A week: long enough to cover the days an incident is reviewed in, short
#: enough that a renamed device does not keep its old name for long.
CACHE_S = 7 * 86400
#: How long after it resolved an incident is left alone. The minutes after
#: are when its released conditions clear and its alarms get acknowledged;
#: keeping it then would only be to throw the copy away.
SETTLE = timedelta(minutes=10)


def _shape() -> str:
    """A hash of the code that decides what the record says and how.

    A kept record outlives a deploy. If the deploy changed a field, the page
    would be handed the old shape for a week; with this in the stamp, every
    kept record is rebuilt the first time it is read after such a change.
    """
    h = hashlib.sha256()
    for module in (correlator, cooling_correlation, response_guide):
        h.update(inspect.getsource(module).encode())
    return h.hexdigest()[:16]


SHAPE = _shape()


async def stamp(session: AsyncSession, incident_id: str) -> dict[str, Any] | None:
    """What a kept record is checked against: the incident's state, and one
    figure for each thing that can change under a resolved incident.

    One statement. It counts over the incident's conditions by the indexes
    the record itself reads them through; it does not read their rows out.
    """
    row = (await session.execute(text("""
        SELECT i.state, i.resolved_at,
               concat_ws('|',
                   i.last_activity_at, i.closing_note_at, md5(i.title),
                   md5(COALESCE(i.evidence::text, '')),
                   -- The conditions: how many, how many still open, the last
                   -- to clear, and who has been acknowledged.
                   (SELECT concat_ws(',', count(*),
                                     count(*) FILTER (WHERE a.state <> 'CLEARED'),
                                     max(a.cleared_at), count(a.acknowledged_at),
                                     max(a.acknowledged_at))
                      FROM alarm a
                     WHERE a.incident_id = i.id OR a.released_from_incident = i.id
                        OR a.id = ANY(i.member_alarm_ids)),
                   -- The alarm that stands for the incident on the console.
                   (SELECT concat_ws(',', count(*), max(a.state::text),
                                     max(a.acknowledged_at), max(a.cleared_at))
                      FROM alarm a
                     WHERE a.alarm_type = 'cascade_incident'
                       AND a.attributes->>'incident_id' = i.id::text),
                   (SELECT concat_ws(',', count(*),
                                     md5(COALESCE(string_agg(f.state, ',' ORDER BY f.id), '')))
                      FROM anomaly_finding f WHERE f.incident_id = i.id)
               ) AS mark
          FROM anomaly_incident i
         WHERE i.id = CAST(:id AS uuid)
    """), {"id": incident_id})).mappings().first()
    if row is None:
        return None
    return {"state": row["state"], "resolved_at": row["resolved_at"],
            "mark": f"{SHAPE}|{row['mark']}"}


def keepable(mark: dict[str, Any], now: datetime) -> bool:
    """Whether an incident with this stamp is one to keep: over, and over
    for long enough that it has stopped being tidied up."""
    return (mark["state"] == "resolved" and mark["resolved_at"] is not None
            and mark["resolved_at"] < now - SETTLE)


async def cached(session: AsyncSession, redis: Any, incident_id: str,
                 *, now: datetime | None = None) -> dict[str, Any] | None:
    """`correlator.get_incident` as JSON would carry it, from the kept copy
    when the incident is resolved, settled and unchanged since it was kept.

    `redis` may be None, and a cache that is down costs a slower answer,
    never an error. An open incident is always built.
    """
    now = now or datetime.now(UTC)
    mark = await stamp(session, incident_id)
    if mark is None:
        return None
    keep = redis is not None and keepable(mark, now)
    key = f"{CACHE_PREFIX}{incident_id}"
    if keep:
        try:
            kept = await redis.get(key)
            if kept:
                was = json.loads(kept)
                if was.get("mark") == mark["mark"]:
                    return was["body"]
        except Exception:  # the cache is a convenience, never the answer
            pass
    row = await correlator.get_incident(session, incident_id)
    if row is None:
        return None
    body = jsonable_encoder(row)
    if keep:
        with contextlib.suppress(Exception):
            await redis.set(key, json.dumps({"mark": mark["mark"], "body": body}), ex=CACHE_S)
    return body
