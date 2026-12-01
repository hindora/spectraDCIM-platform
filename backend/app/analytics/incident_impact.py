"""What an incident did to the air, room by room.

The incident page said which rooms a failure reached and how many alarms each
raised. It did not say the thing an operator standing in front of it asks
next: how hot did each room get, and is it still getting hotter. An alarm
count cannot answer that - a hall with four hundred "inlet high" alarms at
27.5 C is in far less trouble than a network room with six at 38 C.

So: per room the incident reached, the hottest intake reading in each bucket
across the incident's window, and four figures read off that line - what it
was before, the peak, what it is now, and which way it is going.

"Intake" is the air equipment breathes: a rack PDU's front probe
(`ambient_temperature`) or a server's own inlet sensor (`inlet_temperature`).
The hottest of either is taken, because the question is the worst place in the
room, not a representative one.

Scale: the rooms of one incident are a bounded set, the window is the
incident's own, and the table is chosen by a point budget (a minute's grain
for an afternoon, five minutes for a day), so the read is rooms x buckets
however many devices the rooms hold.
"""

from __future__ import annotations

import contextlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.telemetry import choose_source
from app.services.estate import ALLOWABLE_HIGH_C, BAND_HIGH_C

INTAKE_METRICS = ("inlet_temperature", "ambient_temperature")

#: Shown before the incident opened, so "before" is on the chart and not only
#: in a figure; and after it resolved, so the recovery is.
LEAD = timedelta(minutes=30)
TAIL = timedelta(minutes=15)

#: The most rooms drawn. An incident that reached more is listed hottest
#: first and says how many it left out.
MAX_ROOMS = 12

#: Direction is the change over this long, and a change smaller than
#: `STEADY_C` either way is no direction: sensors wander by a few tenths.
TREND_OVER = timedelta(minutes=10)
STEADY_C = 0.5

_BUCKET_S = {"1m": 60, "5m": 300, "1h": 3600, "1d": 86400}

#: A closed incident's impact, kept: versioned so a change to its shape is a
#: new key, not a stale answer.
#: v2: v1 answers were read from the membership array alone, which by the
#: time an incident resolves names only the alarms that were last open - a
#: hall whose alarms had all cleared was missing from them.
CACHE_PREFIX = "dcim:incident-impact:v2:"
CACHE_S = 30 * 86400
#: Kept only once the rollup has had time to settle past the window's end.
SETTLE = timedelta(minutes=10)


def direction(points: list[tuple[datetime, float]], *,
              over: timedelta = TREND_OVER, steady: float = STEADY_C) -> str | None:
    """Which way a room's hottest intake is going: the newest reading against
    the one `over` earlier. None when there is nothing that far back to
    compare with - one reading is not a trend."""
    if len(points) < 2:
        return None
    last_t, last_v = points[-1]
    earlier = [v for t, v in points if t <= last_t - over]
    if not earlier:
        return None
    change = last_v - earlier[-1]
    if change > steady:
        return "rising"
    if change < -steady:
        return "falling"
    return "steady"


def summarise(points: list[tuple[datetime, float]], opened: datetime, *,
              live: bool, limit: float = BAND_HIGH_C) -> dict[str, Any]:
    """The figures read off one room's line.

    `before` is the hottest it ran in the lead-in, which is the room's normal
    for that hour and what "recovered" means. `over_min` is how long the
    hottest intake sat above the recommended ceiling, counted in buckets -
    time at risk, the number an incident review asks for.
    """
    lead = [v for t, v in points if t < opened]
    during = [(t, v) for t, v in points if t >= opened]
    out: dict[str, Any] = {
        "before_c": round(max(lead), 1) if lead else None,
        "peak_c": None, "peak_at": None, "now_c": None, "now_at": None,
        "direction": None, "above_since": None, "back_at": None,
    }
    if not during:
        return out
    peak_t, peak_v = max(during, key=lambda p: p[1])
    out["peak_c"], out["peak_at"] = round(peak_v, 1), peak_t
    out["now_c"], out["now_at"] = round(during[-1][1], 1), during[-1][0]
    # A direction is a statement about now. A closed incident has an ending,
    # not a direction.
    out["direction"] = direction(points) if live else None
    above = [t for t, v in during if v > limit]
    if above:
        out["above_since"] = above[0]
        # Back under the ceiling: the first bucket after the last one above it.
        after = [t for t, v in during if t > above[-1]]
        out["back_at"] = after[0] if after else None
    return out


async def _rooms(session: AsyncSession, incident_id: str) -> list[dict[str, Any]]:
    """The rooms the incident reached: every room holding a device with a
    condition the incident EVER held, kept or let go. The cause's own room is
    among them; a plant room has no racks, so no intake, and drops out below.

    Three sources, as the incident page reads its alarms (correlator.detail):
    the membership array, the `incident_id` an alarm keeps after it clears,
    and what the incident let go. The array alone is rewritten each pass to
    the alarms still open, so a resolved incident named its last few: one
    that reached two halls showed the air in one, because the other hall's
    alarms had all cleared first (2892e5fa, 2026-11-30: 3 members of 520).
    """
    # Indexed lookups joined, not one join on "this OR that": an OR across
    # the member array and the two columns cannot use any of their indexes,
    # and reads the alarm table once per incident (the 69 s incident page of
    # 2026-11-30 was this shape).
    rows = (await session.execute(text("""
        WITH ids AS (
            SELECT unnest(member_alarm_ids) AS id FROM anomaly_incident
             WHERE id = CAST(:id AS uuid)
            UNION
            SELECT id FROM alarm WHERE incident_id = CAST(:id AS uuid)
            UNION
            SELECT id FROM alarm WHERE released_from_incident = CAST(:id AS uuid)
        )
        SELECT r.id::text AS room_id, r.name AS room_name,
               count(DISTINCT a.device_id) AS devices, count(*) AS alarms,
               -- Devices of the incident that stand in a rack: whether this
               -- is a room whose intake air the incident could have touched.
               count(DISTINCT a.device_id) FILTER (WHERE d.rack_id IS NOT NULL) AS racked
          FROM ids
          JOIN alarm a ON a.id = ids.id
          JOIN device d ON d.id = a.device_id
          JOIN room r ON r.id = d.room_id
         GROUP BY r.id, r.name
    """), {"id": incident_id})).mappings().all()
    return [dict(r) for r in rows]


async def impact(session: AsyncSession, incident_id: str,
                 *, now: datetime | None = None) -> dict[str, Any] | None:
    inc = (await session.execute(text("""
        SELECT opened_at, resolved_at FROM anomaly_incident
         WHERE id = CAST(:id AS uuid)
    """), {"id": incident_id})).mappings().first()
    if inc is None:
        return None
    now = now or datetime.now(UTC)
    opened: datetime = inc["opened_at"]
    live = inc["resolved_at"] is None
    start = opened - LEAD
    end = now if live else min(now, inc["resolved_at"] + TAIL)
    table, stamp, label = choose_source(start, end)
    out: dict[str, Any] = {
        "since": start, "until": end, "interval": label,
        "bucket_s": _BUCKET_S.get(label, 60),
        "limit_c": BAND_HIGH_C, "allowable_c": ALLOWABLE_HIGH_C,
        "rooms": [], "rooms_total": 0, "live": live,
        # Rooms where the incident reached equipment in racks and there is no
        # intake reading in the window: said, so a hall is never silently
        # absent. A plant room, where what the incident touched is the plant
        # itself, has no intake air in question and is in neither list - a
        # controller in a rack beside the chillers does not make it a hall.
        "unmeasured": [],
    }
    rooms = await _rooms(session, incident_id)
    if not rooms:
        return out

    # The devices first, then their readings by the rollup's own key
    # (device, metric, bucket). Asked the other way round - every intake
    # reading in the window, then which of them are in these rooms - the
    # planner reads the whole estate's minute for every minute of the
    # incident, which is nothing at 700 devices and the whole query at 100,000.
    devices = (await session.execute(text("""
        SELECT id::text AS id, room_id::text AS room_id FROM device
         WHERE room_id = ANY(CAST(:rooms AS uuid[]))
           -- Intake is air at a rack. A plant room's wall probe is not held
           -- to the equipment band, and at 27.6 C it read as a room "above
           -- 27 C, never back" beside two halls that had been at 45.
           AND rack_id IS NOT NULL
           AND lifecycle <> 'decommissioned'
    """), {"rooms": [r["room_id"] for r in rooms]})).mappings().all()
    if not devices:
        return out
    room_of = {d["id"]: d["room_id"] for d in devices}
    metric_ids = (await session.execute(text(
        "SELECT id FROM metric WHERE key = ANY(:keys)"),
        {"keys": list(INTAKE_METRICS)})).scalars().all()
    rows = (await session.execute(text(f"""
        SELECT t.device_id::text AS device_id, t.{stamp} AS b,
               max(t.max_value) AS max_c, count(DISTINCT t.instance) AS sensors
          FROM {table} t
         WHERE t.device_id = ANY(CAST(:devices AS uuid[]))
           AND t.metric_id = ANY(:metrics)
           AND t.{stamp} >= :t0 AND t.{stamp} < :t1
           -- A sensor that reports nothing reads 0.0; it is not a cold room.
           AND t.max_value > 0
         GROUP BY t.device_id, t.{stamp}
    """), {"devices": list(room_of), "metrics": list(metric_ids),
           "t0": start, "t1": end})).mappings().all()

    # Rolled up to the room here: a few thousand (device, bucket) rows at most.
    peak: dict[tuple[str, datetime], float] = {}
    count: dict[tuple[str, datetime], int] = {}
    for r in rows:
        key = (room_of[r["device_id"]], r["b"])
        peak[key] = max(peak.get(key, 0.0), float(r["max_c"]))
        count[key] = count.get(key, 0) + int(r["sensors"])
    rows = [{"room_id": room, "b": b, "max_c": v, "sensors": count[(room, b)]}
            for (room, b), v in sorted(peak.items(), key=lambda kv: (kv[0][0], kv[0][1]))]

    by_room: dict[str, list[tuple[datetime, float]]] = {}
    sensors: dict[str, int] = {}
    for r in rows:
        by_room.setdefault(r["room_id"], []).append((r["b"], float(r["max_c"])))
        sensors[r["room_id"]] = max(sensors.get(r["room_id"], 0), int(r["sensors"]))

    read = []
    for room in rooms:
        points = by_room.get(room["room_id"])
        if not points:
            if room.get("racked"):
                out["unmeasured"].append({"room_id": room["room_id"],
                                          "room_name": room["room_name"]})
            continue
        read.append({
            **{k: v for k, v in room.items() if k != "racked"}, "sensors": sensors[room["room_id"]],
            **summarise(points, opened, live=live),
            "points": [[t, round(v, 2)] for t, v in points],
        })
    # Hottest first: the room in most trouble is the one to read first, and
    # the one drawn when there are more than a chart can hold.
    read.sort(key=lambda r: (-(r["peak_c"] or r["before_c"] or 0.0), r["room_name"] or ""))
    out["rooms_total"] = len(read)
    out["rooms"] = read[:MAX_ROOMS]
    return out


async def cached(session: AsyncSession, redis: Any, incident_id: str,
                 *, now: datetime | None = None) -> dict[str, Any] | None:
    """`impact`, read once for a closed incident and kept.

    A closed incident's window is in the past and its answer never changes.
    The read is cheap when the pages are warm and was 15-30 s when they were
    not (a week-old incident on a busy disk, 2026-11-30), and both the
    incident page and the assistant ask for it - so there is one cache,
    here, whoever asks. The value comes back as JSON would carry it: times
    are ISO strings on a hit and on a miss alike.

    `redis` may be None, and a cache that is down costs a slower answer,
    never an error.
    """
    key = f"{CACHE_PREFIX}{incident_id}"
    if redis is not None:
        try:
            kept = await redis.get(key)
            if kept:
                return json.loads(kept)
        except Exception:  # the cache is a convenience, never the answer
            pass
    row = await impact(session, incident_id, now=now)
    if row is None:
        return None
    body = jsonable_encoder(row)
    if (redis is not None and not row["live"]
            and row["until"] < (now or datetime.now(UTC)) - SETTLE):
        with contextlib.suppress(Exception):
            await redis.set(key, json.dumps(body), ex=CACHE_S)
    return body
