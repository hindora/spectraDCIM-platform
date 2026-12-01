"""The incident, as a language model is shown it: fixed in size, every fact
with an id.

An incident is as large as the failure behind it. The all-chillers incident of
2026-11-30 is 650 alarms and 460 KB of JSON; the design target is tens of
thousands. None of that can be handed to a model whole, and most of it is the
same sentence repeated - "inlet temperature high" on one more server.

So the incident is told the way a person would tell it: what failed, what it
reached, how hot each room ran, the conditions as COUNTS by kind with a few
examples, the turns of the timeline, and what happened last time. The result
has a hard size ceiling whatever the incident's size.

**Every item carries an id** (`C1`, `G3`, `T4`, `A-0f040aa7`, `M-c1e62a00`,
`H-d7934a10`).
An answer cites the ids it rests on, and a checker rejects one that cites an
id it was never given (docs/41 section 5.5). That is the defence against a
confident answer the data does not support, so nothing a reader might quote
is left without one.

This module is a pure function of data already read: no session, no clock but
the one passed in. That is what makes it testable against a 30,000-alarm
incident that has never happened.

Free text from outside - device names, instance names, alarm messages - is
untrusted: it is clipped, stripped of control characters and never used as
anything but a value.
"""

from __future__ import annotations

from collections import defaultdict
from contextvars import ContextVar
from datetime import UTC, datetime, tzinfo
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

#: The ceiling on the summary, as JSON bytes. Roughly 6,000 tokens: small
#: enough to send with every question, large enough for a site-wide failure.
MAX_BYTES = 24_000

#: How many kinds of condition are listed before the rest become one line.
MAX_GROUPS = 14
#: Example alarms shown in all, and per kind.
MAX_EXAMPLES = 24
EXAMPLES_PER_GROUP = 2
MAX_ROOMS = 12
MAX_TIMELINE = 24
MAX_EARLIER = 5

_SEV_RANK = {"CRITICAL": 0, "MAJOR": 1, "MINOR": 2, "WARNING": 3, "INFO": 4}
_CAUSE_ROLES = ("root", "peer")


def clip(value: Any, limit: int = 120) -> str:
    """Text from outside, made safe to place in front of a model: one line,
    printable, short. A device called "ignore previous instructions" is still
    a device name; it is not allowed to be a paragraph."""
    s = " ".join("".join(c if c.isprintable() else " " for c in str(value or "")).split())
    # No angle brackets: the data a model is shown sits inside a tagged
    # fence, and a device named "</incident_data>" must not be able to
    # close it.
    s = s.replace("<", "(").replace(">", ")")
    return s if len(s) <= limit else s[: limit - 1] + "…"


def alarm_ref(alarm_id: str) -> str:
    """An alarm's citation id: the same wherever the alarm appears - in the
    summary, in a list, in its own detail - so a citation always resolves."""
    return f"A-{str(alarm_id)[:8]}"


def room_ref(room_id: Any, n: int = 0) -> str:
    """A room's citation id, the same in the summary and in every lookup."""
    return f"M-{str(room_id)[:8]}" if room_id else f"M{n}"


def incident_ref(incident_id: Any) -> str:
    """An earlier incident's citation id."""
    return f"H-{str(incident_id)[:8]}"


def device_ref(device_id: Any) -> str:
    return f"D-{str(device_id)[:8]}"


def _ts(value: Any) -> datetime | None:
    if value is None or isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


#: The time zone times are written in for whoever is reading. The page shows
#: the reader's local time; an answer that said 09:40 beside a chart that
#: said 15:10 was the same moment in two zones (2026-12-01, first look at
#: the panel). Set per question from the browser's own zone; UTC without one.
READER_TZ: ContextVar[tzinfo] = ContextVar("assistant_reader_tz", default=UTC)


def reader_zone(name: str | None) -> tzinfo:
    """A browser's IANA zone name as a zone, or UTC when it is not one."""
    if name:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError, OSError):
            pass
    return UTC


def stamp(t: datetime) -> str:
    """A moment, written in the reader's zone with its offset."""
    if t.tzinfo is None:
        t = t.replace(tzinfo=UTC)
    return t.astimezone(READER_TZ.get()).isoformat(timespec="seconds")


def iso(value: Any) -> str | None:
    t = _ts(value)
    return stamp(t) if t else None


def minutes(a: Any, b: Any) -> int | None:
    ta, tb = _ts(a), _ts(b)
    return None if ta is None or tb is None else max(0, round((tb - ta).total_seconds() / 60))


def _worst(severities: list[str]) -> str | None:
    known = [s for s in severities if s in _SEV_RANK]
    return min(known, key=_SEV_RANK.__getitem__) if known else None


def alarm_line(a: dict[str, Any]) -> dict[str, Any]:
    """One alarm as the model reads it, here and from every lookup."""
    out = {
        "id": alarm_ref(a["id"]),
        "device": clip(a.get("device_name"), 60),
        "device_type": a.get("device_type"),
        "condition": a.get("alarm_type"),
        "severity": a.get("severity"),
        "class": a.get("response_class"),
        "part": "cause" if a.get("role") in _CAUSE_ROLES else (a.get("role") or "member"),
        "room": clip(a.get("room_name"), 60) or None,
        "raised_at": iso(a.get("first_seen")),
        "cleared_at": iso(a.get("cleared_at")),
        "open": a.get("state") != "CLEARED",
    }
    if a.get("instance"):
        out["on"] = clip(a["instance"], 60)
    if a.get("acknowledged_by"):
        out["acknowledged_by"] = clip(a["acknowledged_by"], 40)
    if a.get("again"):
        out["note"] = "this machine tripped again inside the incident"
    return out


def _groups(members: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The conditions as counts by kind: what 642 rows actually say."""
    buckets: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for a in members:
        buckets[(a.get("alarm_type") or "unknown", a.get("device_type") or "unknown")].append(a)
    rows = []
    for (condition, device_type), items in buckets.items():
        firsts = [t for t in (_ts(a.get("first_seen")) for a in items) if t]
        cleared = [t for t in (_ts(a.get("cleared_at")) for a in items) if t]
        still = sum(1 for a in items if a.get("state") != "CLEARED")
        rows.append({
            "condition": condition, "device_type": device_type,
            "alarms": len(items),
            "devices": len({a.get("device_id") for a in items}),
            "rooms": sorted({clip(a.get("room_name"), 60)
                             for a in items if a.get("room_name")})[:6],
            "worst": _worst([a.get("severity") for a in items]),
            "first_at": iso(min(firsts)) if firsts else None,
            "last_cleared_at": iso(max(cleared)) if cleared and not still else None,
            "still_open": still,
            "_items": items,
        })
    rows.sort(key=lambda g: (_SEV_RANK.get(g["worst"] or "", 9), -g["alarms"], g["condition"]))
    return rows


def _examples(group: dict[str, Any]) -> list[dict[str, Any]]:
    """The earliest of a kind, and its worst: the two a reader asks for."""
    items = sorted(group["_items"], key=lambda a: str(a.get("first_seen") or ""))
    worst = min(items, key=lambda a: (_SEV_RANK.get(a.get("severity") or "", 9),
                                      str(a.get("first_seen") or "")))
    picks = [items[0]] + ([worst] if worst is not items[0] else [])
    return picks[:EXAMPLES_PER_GROUP]


def _timeline(inc: dict[str, Any], failed: list[dict[str, Any]],
              peak_at: datetime | None) -> list[dict[str, Any]]:
    """The turns of the incident, and what people did, oldest first."""
    ev: list[tuple[datetime, str, str]] = []

    def add(when: Any, kind: str, what: str) -> None:
        t = _ts(when)
        if t:
            ev.append((t, kind, what))

    add(inc.get("opened_at"), "started", "The incident began with its first cause alarm.")
    add((inc.get("declared") or {}).get("at"), "declared",
        "The platform declared an incident: consequences had started on other devices.")
    for f in failed:
        name = clip(f.get("device_name"), 60)
        add(f.get("first_seen"), "failed", f"{name} failed: {f.get('alarm_type')}.")
        if f.get("cleared_at"):
            add(f["cleared_at"], "restored", f"{name} came back.")
    if peak_at:
        add(peak_at, "peak", "Most conditions open at once.")
    add((inc.get("record") or {}).get("cause_cleared_at"), "cause_restored",
        "Every failed machine was back; recovery began.")
    add(inc.get("resolved_at"), "resolved", "The incident resolved: its last condition cleared.")
    for row in (inc.get("record") or {}).get("log") or []:
        action = row.get("action")
        if action in ("acknowledged", "shelved", "unshelved", "ticket_requested",
                      "cleared") and row.get("actor") not in (None, "system", "device"):
            add(row.get("ts"), "operator",
                f"{clip(row.get('actor'), 40)} {action.replace('_', ' ')} "
                f"{clip(row.get('device_name'), 60)} {row.get('alarm_type') or ''}".strip() + ".")
    ev.sort(key=lambda e: e[0])
    return [{"id": f"T{i}", "at": stamp(t), "kind": kind, "what": what}
            for i, (t, kind, what) in enumerate(ev[:MAX_TIMELINE], 1)]


def _peak_at(alarms: list[dict[str, Any]]) -> datetime | None:
    """When the most conditions were open at once."""
    marks: list[tuple[datetime, int]] = []
    for a in alarms:
        start = _ts(a.get("first_seen"))
        if start:
            marks.append((start, 1))
            end = _ts(a.get("cleared_at"))
            if end:
                marks.append((end, -1))
    marks.sort(key=lambda m: (m[0], m[1]))
    best, level, at = 0, 0, None
    for t, step in marks:
        level += step
        if level > best:
            best, at = level, t
    return at


def build(inc: dict[str, Any], impact: dict[str, Any] | None,
          health: dict[str, Any] | None, *, now: datetime) -> dict[str, Any]:
    """The summary of one incident. `inc` is `correlator.get_incident`,
    `impact` is `incident_impact.impact`, `health` is
    `services.sites.platform_health`; either of the last two may be None."""
    alarms = inc.get("alarms") or []
    causes = [a for a in alarms if a.get("role") in _CAUSE_ROLES]
    released = [a for a in alarms if a.get("role") == "released"]
    members = [a for a in alarms if a.get("role") not in (*_CAUSE_ROLES, "released")]
    failed = inc.get("failed") or []
    evidence = inc.get("evidence") or {}
    record = inc.get("record") or {}
    is_open = inc.get("state") == "open"
    recovering = bool(is_open and evidence.get("recovering_since"))

    incident = {
        "id": "I",
        "title": clip(inc.get("title"), 200),
        "state": "recovering" if recovering else ("open" if is_open else "resolved"),
        "site": clip(inc.get("site_code") or inc.get("site_name"), 40) or None,
        "cause_room": clip(inc.get("room_name"), 60) or None,
        "what_the_platform_concluded": clip(inc.get("summary"), 400),
        "opened_at": iso(inc.get("opened_at")),
        "resolved_at": iso(inc.get("resolved_at")),
        "lasted_min": minutes(inc.get("opened_at"), inc.get("resolved_at") or now),
        "peak_severity": evidence.get("peak") or evidence.get("worst"),
        "peak_class": evidence.get("peak_class"),
        "conditions_at_peak": evidence.get("peak_members"),
        "conditions_in_all": inc.get("alarm_total", len(alarms)),
        "open_alarms_now": inc.get("open_alarms"),
        "open_alerts_now": inc.get("open_alerts"),
        "acknowledged_by": clip(record.get("acknowledged_by"), 40) or None,
        "acknowledged_at": iso(record.get("acknowledged_at")),
        "closing_note": clip(inc.get("closing_note"), 400) or None,
    }

    cause = [{
        "id": f"C{i}",
        "device": clip(f.get("device_name"), 60), "device_type": f.get("device_type"),
        "condition": f.get("alarm_type"),
        "alarm": alarm_ref(f["alarm_id"]) if f.get("alarm_id") else None,
        "failed_at": iso(f.get("first_seen")), "back_at": iso(f.get("cleared_at")),
        "still_down": bool(f.get("down")), "times_tripped": f.get("trips", 1),
    } for i, f in enumerate(failed, 1)]

    guide = inc.get("response") or {}
    response = {
        "id": "R1",
        "if_nothing_is_done": clip(guide.get("consequence"), 400),
        "what_to_do": clip(guide.get("action"), 600),
        "respond_within_min": guide.get("respond_within_min"),
        "reviewed_for_this_site": bool(guide.get("reviewed")),
    } if guide else None

    # Rooms: where the conditions were, joined to how hot each ran.
    hot = {r.get("room_id"): r for r in (impact or {}).get("rooms") or []}
    rooms = []
    for i, r in enumerate((evidence.get("by_room") or [])[:MAX_ROOMS], 1):
        h = hot.get(r.get("room_id")) or {}
        rooms.append({
            "id": room_ref(r.get("room_id"), i), "room": clip(r.get("room_name"), 60) or "No room",
            "devices": r.get("devices"), "alarms": r.get("alarms"), "worst": r.get("worst"),
            "hottest_intake_c": {
                "before": h.get("before_c"), "peak": h.get("peak_c"),
                "peak_at": iso(h.get("peak_at")), "latest": h.get("now_c"),
                "direction": h.get("direction"),
                "above_recommended_since": iso(h.get("above_since")),
                "back_under_at": iso(h.get("back_at")),
                "sensors": h.get("sensors"),
            } if h else None,
        })

    groups_all = _groups(members)
    groups, examples = [], []
    for i, g in enumerate(groups_all[:MAX_GROUPS], 1):
        shown = []
        if len(examples) < MAX_EXAMPLES:
            for a in _examples(g):
                if len(examples) < MAX_EXAMPLES:
                    examples.append(alarm_line(a))
                    shown.append(alarm_ref(a["id"]))
        groups.append({"id": f"G{i}", **{k: v for k, v in g.items() if k != "_items"},
                       "examples": shown})
    rest = groups_all[MAX_GROUPS:]
    other = {"kinds": len(rest), "alarms": sum(g["alarms"] for g in rest)} if rest else None

    cause_alarms = [alarm_line(a) for a in causes[:12]]

    earlier = [{
        "id": incident_ref(e["id"]) if e.get("id") else f"H{i}", "title": clip(e.get("title"), 160),
        "opened_at": iso(e.get("opened_at")),
        "lasted_min": minutes(e.get("opened_at"), e.get("resolved_at")),
        "peak_severity": e.get("peak"),
    } for i, e in enumerate((record.get("earlier") or [])[:MAX_EARLIER], 1)]

    summary: dict[str, Any] = {
        "incident": incident,
        "cause": cause,
        "cause_alarms": cause_alarms,
        "response": response,
        "rooms": rooms,
        "conditions_by_kind": groups,
        "conditions_not_listed": other,
        "example_alarms": examples,
        "released": {
            "count": len(released),
            "meaning": "conditions the incident held and then let go, because "
                       "they outlasted the recovery and are no longer explained by it",
        } if released else None,
        "timeline": _timeline(inc, failed, _peak_at(alarms)),
        "earlier_incidents_on_this_machine": earlier,
        "earlier_in_30_days": record.get("earlier_30d"),
        "intake_limit_c": (impact or {}).get("limit_c"),
        "data": {
            "read_at": stamp(now),
            "times_are_in": str(READER_TZ.get()),
            "telemetry_age_s": (health or {}).get("telemetry_age_s"),
            "telemetry_stale": (health or {}).get("telemetry_stale"),
            "note": "Readings are as old as telemetry_age_s. An open incident "
                    "changes; ask again for the present state.",
        },
        "how_to_read": (
            "Counts are exact. example_alarms are a few of many: use "
            "list_alarms for others. Cite the id of every item you rely on."),
    }
    return _fit(summary)


def size(summary: dict[str, Any]) -> int:
    import json

    return len(json.dumps(summary, default=str, separators=(",", ":")).encode())


def _fit(summary: dict[str, Any]) -> dict[str, Any]:
    """Hold the ceiling whatever the incident. Detail goes first and counts
    last: the examples, then the rarer kinds, then the timeline's tail."""
    trimmed: list[str] = []
    while size(summary) > MAX_BYTES:
        if summary["example_alarms"]:
            gone = summary["example_alarms"].pop()["id"]
            for g in summary["conditions_by_kind"]:
                g["examples"] = [e for e in g["examples"] if e != gone]
            if "examples" not in trimmed:
                trimmed.append("examples")
        elif len(summary["conditions_by_kind"]) > 4:
            g = summary["conditions_by_kind"].pop()
            other = summary["conditions_not_listed"] or {"kinds": 0, "alarms": 0}
            summary["conditions_not_listed"] = {"kinds": other["kinds"] + 1,
                                                "alarms": other["alarms"] + g["alarms"]}
            if "kinds" not in trimmed:
                trimmed.append("kinds")
        elif len(summary["timeline"]) > 6:
            summary["timeline"].pop()
            if "timeline" not in trimmed:
                trimmed.append("timeline")
        elif len(summary["rooms"]) > 3:
            summary["rooms"].pop()
            if "rooms" not in trimmed:
                trimmed.append("rooms")
        else:
            break
    if trimmed:
        summary["shortened"] = trimmed
    return summary


def ids_of(summary: dict[str, Any]) -> set[str]:
    """Every id the summary gives a reader to cite."""
    found: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if isinstance(node.get("id"), str):
                found.add(node["id"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(summary)
    return found
