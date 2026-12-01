"""What the assistant may look up: eight read-only tools, and nothing else.

A model is given this list and can call only what is on it (docs/41 section
5.4). Each tool:

- **reads**, through the same queries the pages use, so it can show nothing
  a page would not;
- is **bounded to one incident** - the one the operator has open. A device
  that is not part of it is not found, however it is asked for;
- returns **ids with its data**, in the same form the summary uses, so a
  citation resolves wherever the fact came from;
- returns a sentence under `error` when it cannot answer, and never raises
  into the conversation;
- has a **size ceiling**, because a tool that can return thirty thousand rows
  will, the first time an incident is that large.

No tool returns a credential, an address or a management IP: nothing here
selects them.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.analytics import correlator, incident_impact
from app.assistant import summary as summ
from app.core import response_guide
from app.core.metrics_gen import METRICS
from app.repositories import alarms as alarm_repo
from app.repositories import telemetry
from app.services import sites as sites_service

#: The most rows one lookup returns, and the most bytes.
MAX_ROWS = 25
MAX_RESULT_BYTES = 12_000
#: Points given for a reading over time: enough for the shape, not a chart.
MAX_POINTS = 12


class NotInScopeError(Exception):
    """The incident does not exist, or is not this conversation's to read."""


@dataclass
class Scope:
    """One conversation's view: a session, an incident, and who is asking.
    The incident is read once and kept for the turn."""
    session: AsyncSession
    incident_id: str
    username: str
    role: str
    now: datetime = field(default_factory=lambda: datetime.now(UTC))
    #: The conversation this question belongs to. Proposing an action needs
    #: one - a proposal is a card in a conversation - and a bare lookup has none.
    conversation_id: str | None = None
    #: Whether an administrator has allowed actions on equipment to be
    #: proposed. Off, the model is not offered that tool at all.
    device_actions: bool = False
    #: Proposals made while answering this question, by id.
    proposed: list[str] = field(default_factory=list)
    #: The reader's time zone, as the browser names it. Every time a lookup
    #: returns is written in it.
    tz: str | None = None
    #: Where a closed incident's impact is kept once read. Optional: without
    #: it every read goes to the rollups, which is correct and can be slow.
    redis: Any = None
    _incident: dict[str, Any] | None = None
    _impact: dict[str, Any] | None = None
    _health: dict[str, Any] | None = None

    async def incident(self) -> dict[str, Any]:
        if self._incident is None:
            inc = await correlator.get_incident(self.session, self.incident_id)
            if inc is None:
                raise NotInScopeError("no such incident")
            self._incident = inc
        return self._incident

    async def impact(self) -> dict[str, Any] | None:
        if self._impact is None:
            self._impact = await incident_impact.cached(
                self.session, self.redis, self.incident_id, now=self.now)
        return self._impact

    async def health(self) -> dict[str, Any]:
        if self._health is None:
            self._health = await sites_service.platform_health(self.session)
        return self._health

    async def window(self) -> tuple[datetime, datetime]:
        """The span a reading may be asked over: the incident's own, with the
        half hour before it and the quarter hour after."""
        inc = await self.incident()
        start = inc["opened_at"] - timedelta(minutes=30)
        end = (inc["resolved_at"] + timedelta(minutes=15)) if inc.get("resolved_at") else self.now
        return start, min(end, self.now)


Handler = Callable[[Scope, dict[str, Any]], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    properties: dict[str, dict[str, Any]]
    handler: Handler
    required: tuple[str, ...] = ()
    #: False for a result that holds a ceiling of its own. The summary's is
    #: larger than a lookup's and chosen for it: capped again here, it lost
    #: fourteen rows of its own timeline and kinds on the first real incident.
    capped: bool = True

    @property
    def input_schema(self) -> dict[str, Any]:
        return {"type": "object", "properties": self.properties,
                "required": list(self.required), "additionalProperties": False}

    def spec(self) -> dict[str, Any]:
        """As a model is told of it. Every tool here is read-only."""
        return {"name": self.name, "description": self.description,
                "input_schema": self.input_schema, "risk": "read"}


def _bad(message: str) -> dict[str, Any]:
    return {"error": message}


def _check(tool: Tool, args: Any) -> str | None:
    """Validate arguments against the tool's schema. Small on purpose: flat
    objects of strings, integers and booleans are all a tool here takes."""
    if not isinstance(args, dict):
        return "arguments must be an object"
    unknown = sorted(set(args) - set(tool.properties))
    if unknown:
        return f"unknown argument: {', '.join(unknown)}"
    missing = [k for k in tool.required if args.get(k) in (None, "")]
    if missing:
        return f"missing argument: {', '.join(missing)}"
    for key, value in args.items():
        rule = tool.properties[key]
        kind = rule.get("type")
        if value is None:
            continue
        if kind == "string" and not isinstance(value, str):
            return f"{key} must be text"
        if kind == "integer" and (not isinstance(value, int) or isinstance(value, bool)):
            return f"{key} must be a whole number"
        if kind == "boolean" and not isinstance(value, bool):
            return f"{key} must be true or false"
        if "enum" in rule and value not in rule["enum"]:
            return f"{key} must be one of: {', '.join(map(str, rule['enum']))}"
        if kind == "string" and len(value) > rule.get("maxLength", 200):
            return f"{key} is too long"
        if kind == "integer" and not rule.get("minimum", value) <= value <= rule.get(
                "maximum", value):
            return f"{key} must be between {rule.get('minimum')} and {rule.get('maximum')}"
    return None


async def call(scope: Scope, name: str, args: Any) -> dict[str, Any]:
    """Run one lookup. Never raises: whatever goes wrong comes back as a
    sentence the model can read and the operator can be shown."""
    summ.READER_TZ.set(summ.reader_zone(scope.tz))
    tool = TOOLS.get(name)
    if tool is None:
        return _bad(f"there is no tool called {summ.clip(name, 40)}. "
                    f"The tools are: {', '.join(TOOLS)}")
    problem = _check(tool, args)
    if problem:
        return _bad(problem)
    try:
        result = await tool.handler(scope, args)
    except NotInScopeError as exc:
        return _bad(str(exc))
    return _capped(result) if tool.capped else result


def _capped(result: dict[str, Any]) -> dict[str, Any]:
    """Hold the ceiling by dropping rows from the longest list, and say so."""
    def size() -> int:
        return len(json.dumps(result, default=str, separators=(",", ":")).encode())

    dropped = 0
    while size() > MAX_RESULT_BYTES:
        lists = [v for v in result.values() if isinstance(v, list) and v]
        if not lists:
            break
        max(lists, key=len).pop()
        dropped += 1
    if dropped:
        result["shortened"] = f"{dropped} rows left out to fit; narrow the question"
    return result


# ------------------------------------------------------------------ lookups

async def _summary(scope: Scope, _: dict[str, Any]) -> dict[str, Any]:
    return summ.build(await scope.incident(), await scope.impact(), await scope.health(),
                      now=scope.now)


def _matches(a: dict[str, Any], args: dict[str, Any]) -> bool:
    def same(key: str, value: Any) -> bool:
        want = args.get(key)
        return want is None or str(value or "").lower() == str(want).lower()

    part = "cause" if a.get("role") in ("root", "peer") else (a.get("role") or "member")
    if not (same("condition", a.get("alarm_type")) and same("device_type", a.get("device_type"))
            and same("severity", a.get("severity")) and same("part", part)):
        return False
    if args.get("room") and str(args["room"]).lower() not in str(a.get("room_name") or "").lower():
        return False
    if args.get("device") and str(args["device"]).lower() not in str(
            a.get("device_name") or "").lower():
        return False
    return not (args.get("open") is not None
                and (a.get("state") != "CLEARED") != args["open"])


async def _list_alarms(scope: Scope, args: dict[str, Any]) -> dict[str, Any]:
    inc = await scope.incident()
    rows = [a for a in inc.get("alarms") or [] if _matches(a, args)]
    order = args.get("order", "earliest")
    rows.sort(key=lambda a: str(a.get("first_seen") or ""), reverse=order == "latest")
    offset, limit = args.get("offset", 0), min(args.get("limit", 15), MAX_ROWS)
    page = rows[offset: offset + limit]
    return {"matching": len(rows), "shown": len(page), "offset": offset,
            "more": offset + len(page) < len(rows),
            "alarms": [summ.alarm_line(a) for a in page]}


def _find_alarm(inc: dict[str, Any], ref: str) -> dict[str, Any] | None:
    want = ref.strip().removeprefix("A-").lower()
    if len(want) < 8:
        return None
    return next((a for a in inc.get("alarms") or [] if str(a["id"]).lower().startswith(want)),
                None)


async def _get_alarm(scope: Scope, args: dict[str, Any]) -> dict[str, Any]:
    inc = await scope.incident()
    a = _find_alarm(inc, args["alarm"])
    if a is None:
        return _bad("that alarm is not part of this incident")
    full = await alarm_repo.get_alarm(scope.session, a["id"]) or {}
    out = summ.alarm_line(a)
    out.update({
        "message": summ.clip(full.get("message"), 200) or None,
        "reading": full.get("trigger_value"), "threshold": full.get("threshold"),
        "metric": full.get("metric_key"),
        "last_reported_at": summ.iso(full.get("last_seen")),
        "times_reported": full.get("occurrence_count"),
        "found_by": full.get("detection"), "rule": summ.clip(full.get("rule_name"), 80) or None,
        "acknowledge_note": summ.clip(full.get("ack_note"), 200) or None,
        "shelved_until": summ.iso(full.get("shelved_until")),
        "shelved_by": summ.clip(full.get("shelved_by"), 40) or None,
        "shelve_reason": summ.clip(full.get("shelve_note"), 200) or None,
    })
    guide = response_guide.guide_for(a.get("alarm_type"), a.get("category"))
    if guide:
        out["guidance"] = {
            "if_nothing_is_done": guide.get("consequence"), "what_to_do": guide.get("action"),
            "respond_within_min": guide.get("respond_within_min"),
            "reviewed_for_this_site": bool(guide.get("reviewed"))}
    return out


def _devices_of(inc: dict[str, Any]) -> dict[str, str]:
    """Every device this incident involves: id -> name."""
    found = {str(a["device_id"]): a.get("device_name") or "" for a in inc.get("alarms") or []
             if a.get("device_id")}
    for f in inc.get("failed") or []:
        found[str(f["device_id"])] = f.get("device_name") or ""
    return found


def _find_device(inc: dict[str, Any], ref: str) -> str | None:
    devices = _devices_of(inc)
    want = ref.strip()
    if want.upper().startswith("D-") and len(want) >= 10:
        return next((d for d in devices if d.lower().startswith(want[2:].lower())), None)
    exact = [d for d, name in devices.items() if name.lower() == want.lower()]
    return exact[0] if exact else None


async def _get_device(scope: Scope, args: dict[str, Any]) -> dict[str, Any]:
    inc = await scope.incident()
    device_id = _find_device(inc, args["device"])
    if device_id is None:
        return _bad("that device is not part of this incident. Use the exact "
                    "name from an alarm, or its D- id")
    row = (await scope.session.execute(text("""
        SELECT d.name, d.device_type, v.name AS vendor, m.name AS model,
               rm.name AS room, r.name AS rack, d.u_start,
               ds.status::text AS status, ds.health::text AS health,
               ds.active_alarms, ds.last_seen
          FROM device d
          LEFT JOIN vendor v ON v.id = d.vendor_id
          LEFT JOIN model m ON m.id = d.model_id
          LEFT JOIN room rm ON rm.id = d.room_id
          LEFT JOIN rack r ON r.id = d.rack_id
          LEFT JOIN device_state ds ON ds.device_id = d.id
         WHERE d.id = CAST(:id AS uuid)
    """), {"id": device_id})).mappings().first()
    if row is None:
        return _bad("that device no longer exists")
    mine = [a for a in inc.get("alarms") or [] if str(a.get("device_id")) == device_id]
    latest = await telemetry.latest_values(scope.session, device_id)
    return {
        "id": summ.device_ref(device_id), "name": summ.clip(row["name"], 60),
        "device_type": row["device_type"],
        "vendor": summ.clip(row["vendor"], 60) or None,
        "model": summ.clip(row["model"], 80) or None,
        "room": summ.clip(row["room"], 60) or None,
        "rack": summ.clip(row["rack"], 60) or None, "rack_unit": row["u_start"],
        "reachable": row["status"], "health": row["health"],
        "open_alarms_now": row["active_alarms"],
        "last_heard_at": summ.iso(row["last_seen"]),
        "alarms_in_this_incident": len(mine),
        "alarms": [summ.alarm_line(a) for a in sorted(
            mine, key=lambda a: str(a.get("first_seen") or ""))[:8]],
        "latest_readings": [{
            "metric": v.get("metric"), "on": summ.clip(v.get("instance"), 40) or None,
            "value": v.get("value"), "unit": v.get("unit"),
            "at": summ.iso(v.get("ts")),
        } for v in latest[:20]],
    }


async def _get_readings(scope: Scope, args: dict[str, Any]) -> dict[str, Any]:
    inc = await scope.incident()
    device_id = _find_device(inc, args["device"])
    if device_id is None:
        return _bad("that device is not part of this incident")
    metric = args["metric"]
    if metric not in METRICS:
        have = sorted({v.get("metric") for v in await telemetry.latest_values(
            scope.session, device_id) if v.get("metric")})
        return _bad(f"there is no metric called {summ.clip(metric, 40)}. "
                    f"This device reports: {', '.join(have[:25]) or 'nothing recently'}")
    start, end = await scope.window()
    series, _, interval, _ = await telemetry.history(
        scope.session, device_id=device_id, metrics=[metric], start=start, end=end)
    out = []
    for s in series:
        points = s.get("points") or []
        if not points:
            continue
        values = [p[1] for p in points]
        peak = max(points, key=lambda p: p[1])
        low = min(points, key=lambda p: p[1])
        step = max(1, len(points) // MAX_POINTS)

        def at(ms: float) -> str:
            return summ.stamp(datetime.fromtimestamp(ms / 1000, UTC))

        out.append({
            # A token with no spaces, so it can be cited inside brackets.
            "id": f"S-{device_id[:8]}-{metric}" + (
                "-" + re.sub(r"[^A-Za-z0-9_.:-]", "_", s["instance"])[:24]
                if s.get("instance") else ""),
            "on": summ.clip(s.get("instance"), 40) or None, "unit": s.get("unit"),
            "first": round(values[0], 2), "last": round(values[-1], 2),
            "lowest": round(low[1], 2), "lowest_at": at(low[0]),
            "highest": round(peak[1], 2), "highest_at": at(peak[0]),
            "readings": len(points),
            "over_time": [[at(p[0]), round(p[1], 2)] for p in points[::step]][:MAX_POINTS + 1],
        })
    if not out:
        return _bad(f"no {metric} was recorded for that device across this incident")
    return {"device": summ.device_ref(device_id), "metric": metric,
            "from": summ.stamp(start), "to": summ.stamp(end),
            "each_point_is": interval, "series": out[:6]}


async def _room_impact(scope: Scope, args: dict[str, Any]) -> dict[str, Any]:
    impact = await scope.impact() or {}
    rooms = impact.get("rooms") or []
    if args.get("room"):
        rooms = [r for r in rooms
                 if str(args["room"]).lower() in str(r.get("room_name") or "").lower()]
    if not rooms:
        return _bad("no intake temperature was recorded in the rooms this incident reached")
    out = []
    for r in rooms[:6]:
        points = r.get("points") or []
        step = max(1, len(points) // MAX_POINTS)
        out.append({
            "id": summ.room_ref(r.get("room_id")),
            "room": summ.clip(r.get("room_name"), 60), "sensors": r.get("sensors"),
            "before_c": r.get("before_c"), "peak_c": r.get("peak_c"),
            "peak_at": summ.iso(r.get("peak_at")), "latest_c": r.get("now_c"),
            "direction": r.get("direction"),
            "above_recommended_since": summ.iso(r.get("above_since")),
            "back_under_at": summ.iso(r.get("back_at")),
            "hottest_intake_over_time": [[summ.iso(t), v] for t, v in points[::step]],
        })
    return {"recommended_max_c": impact.get("limit_c"),
            "allowable_max_c": impact.get("allowable_c"),
            "what_this_is": "the hottest reading among each room's rack probes and "
                            "server inlets, per " + str(impact.get("interval")),
            "rooms": out}


async def _similar(scope: Scope, _: dict[str, Any]) -> dict[str, Any]:
    inc = await scope.incident()
    if not inc.get("root_device_id"):
        return _bad("this incident has no single machine as its cause to compare by")
    rows = (await scope.session.execute(text("""
        SELECT i.id::text AS id, i.title, i.opened_at, i.resolved_at,
               i.evidence->>'peak' AS peak, i.evidence->>'peak_members' AS peak_members,
               i.closing_note, i.closing_note_by
          FROM anomaly_incident i
         WHERE i.root_device_id = CAST(:dev AS uuid) AND i.id <> CAST(:id AS uuid)
           AND i.opened_at < CAST(:opened AS timestamptz)
         ORDER BY i.opened_at DESC LIMIT 10
    """), {"dev": inc["root_device_id"], "id": scope.incident_id,
           "opened": inc["opened_at"]})).mappings().all()
    return {
        "machine": summ.clip(inc.get("root_device_name"), 60),
        "earlier_incidents": [{
            "id": summ.incident_ref(r["id"]), "title": summ.clip(r["title"], 160),
            "opened_at": summ.iso(r["opened_at"]),
            "lasted_min": summ.minutes(r["opened_at"], r["resolved_at"]),
            "peak_severity": r["peak"],
            "conditions_at_peak": int(r["peak_members"]) if r["peak_members"] else None,
            # What a person concluded - the only part of an incident's record
            # that is not the correlator's.
            "closing_note": summ.clip(r["closing_note"], 400) or None,
            "closing_note_by": summ.clip(r["closing_note_by"], 40) or None,
        } for r in rows],
        "note": "A closing note is what an operator wrote when it ended. "
                "Without one, nobody recorded what the cause turned out to be.",
    }


async def _data_age(scope: Scope, _: dict[str, Any]) -> dict[str, Any]:
    h = await scope.health()
    return {
        "id": "DATA", "read_at": summ.stamp(scope.now),
        "newest_reading_age_s": h.get("telemetry_age_s"),
        "readings_are_stale": h.get("telemetry_stale"),
        "trusted_up_to_s": h.get("telemetry_trusted_s"),
        "monitoring_state": h.get("state"),
        "monitoring_problems": [summ.clip(c.get("title") or c.get("alarm_type"), 120)
                                for c in (h.get("conditions") or [])[:8]],
    }


_TEXT = {"type": "string", "maxLength": 120}

TOOLS: dict[str, Tool] = {t.name: t for t in (
    Tool("get_incident_summary",
         "The incident in one read: what failed, what it reached, how hot each room "
         "ran, the conditions counted by kind with a few examples, the timeline, and "
         "earlier incidents on the same machine. Start here. Counts are exact; the "
         "example alarms are a few of many.",
         {}, _summary, capped=False),
    Tool("list_alarms",
         "Alarms of this incident, filtered and paged (at most 25 a call). Use it to "
         "see alarms the summary only counted. Every filter is optional and they "
         "combine.",
         {"room": {**_TEXT, "description": "Part of a room name."},
          "device": {**_TEXT, "description": "Part of a device name."},
          "device_type": {**_TEXT, "description": "For example server, pdu, crah, chiller."},
          "condition": {**_TEXT, "description": "An alarm type, e.g. inlet_temp_critical."},
          "severity": {"type": "string",
                       "enum": ["CRITICAL", "MAJOR", "MINOR", "WARNING", "INFO"]},
          "part": {"type": "string", "enum": ["cause", "member", "released"],
                   "description": "Its part in the incident."},
          "open": {"type": "boolean", "description": "true: still open. false: cleared."},
          "order": {"type": "string", "enum": ["earliest", "latest"]},
          "limit": {"type": "integer", "minimum": 1, "maximum": MAX_ROWS},
          "offset": {"type": "integer", "minimum": 0, "maximum": 100_000}},
         _list_alarms),
    Tool("get_alarm",
         "One alarm of this incident in full: its message, the reading against its "
         "threshold, who acknowledged or shelved it, and the response guidance for "
         "its kind.",
         {"alarm": {**_TEXT, "description": "The alarm's id, e.g. A-0f040aa7."}},
         _get_alarm, required=("alarm",)),
    Tool("get_device",
         "One device involved in this incident: what and where it is, whether it is "
         "reachable, its alarms here, and its latest readings.",
         {"device": {**_TEXT, "description": "The exact device name, or its D- id."}},
         _get_device, required=("device",)),
    Tool("get_readings",
         "One metric of one device across the incident (from 30 minutes before it "
         "to 15 after): first, last, lowest and highest with their times, and about "
         "a dozen points for the shape.",
         {"device": {**_TEXT, "description": "The exact device name, or its D- id."},
          "metric": {**_TEXT, "description": "A metric key, e.g. inlet_temperature, "
                                             "water_supply_temp, supply_air_temp."}},
         _get_readings, required=("device", "metric")),
    Tool("get_room_impact",
         "How hot each room the incident reached ran: the hottest intake air per "
         "room over time, what it was before, its peak, the latest value, the "
         "direction, and how long it sat above the recommended maximum.",
         {"room": {**_TEXT, "description": "Part of a room name; omit for every room."}},
         _room_impact),
    Tool("get_similar_incidents",
         "Earlier incidents caused by the same machine, newest first, each with what "
         "an operator wrote when it ended.",
         {}, _similar),
    Tool("get_data_age",
         "How current the platform's data is right now: the age of the newest "
         "reading, and whether monitoring itself has a problem. Say this whenever "
         "you state a present value.",
         {}, _data_age),
)}


def specs() -> list[dict[str, Any]]:
    return [t.spec() for t in TOOLS.values()]
