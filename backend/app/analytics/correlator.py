"""Incidents: the cooling chain's groups, kept as rows (docs/29 section 4.6).

`app.alarms.cooling_correlation` decides which alarm explains which and marks
the alarm rows. This turns those marks into `anomaly_incident` rows a person
can open: one per root device, with its members, the findings on the same
chain, and a summary written from the facts rather than generated.

Two kinds:
- **device**: a cooling machine (or its feeder) with heat downstream of it.
  The root alarm is the machine's own; the members are what it explains.
- **room**: heat on three or more devices in one room with no cooling alarm
  behind any of it. Nothing is folded - there is no root alarm to fold under -
  but the console shows one "Hall A is warm" instead of a scatter of probes,
  and it is exactly the case equipment alarms miss: a containment door, a
  floor tile, a CRAH running but under-delivering.

Rebuilt from the alarm table each pass, so it never drifts from what the
console shows. Idempotent: the open-root unique index makes a second worker's
pass an update of the same row.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.alarms import cooling_correlation as cc
from app.core.alert_taxonomy import ALARM, ALERT, lower_band_sql, restatement_sql
from app.core.logging import get_logger
from app.integrations.config import SEVERITY_RANK

log = get_logger("analytics.correlator")

#: A room incident needs this many hot devices.
ROOM_MIN_DEVICES = 3
#: ...whose alarms started within this long of each other.
ROOM_WINDOW_S = 1800

_TIER_WORDS = {"power": "feeder", "plant": "plant", "unit": "cooling unit",
               "zone": "rack and room sensors", "server": "IT equipment"}


def _label(alarm_type: str) -> str:
    return alarm_type.replace("_", " ")


def _worst(sevs: list[str]) -> str:
    return min(sevs, key=lambda s: SEVERITY_RANK.get(s, 9)) if sevs else "INFO"


def device_summary(root_name: str, root_type: str, members: list[dict[str, Any]],
                   findings: int, air_by_room: bool) -> tuple[str, str]:
    """Title and summary of a device-rooted incident, from the facts alone."""
    by_tier: dict[str, int] = defaultdict(int)
    for m in members:
        by_tier[m["tier_of_member"]] += 1
    folded = sum(1 for m in members if m["is_symptom"])
    shown = len(members) - folded
    parts = [f"{n} {_TIER_WORDS.get(t, t)}" for t, n in
             sorted(by_tier.items(), key=lambda kv: -cc.TIER_RANK.get(kv[0], 0))]
    title = f"{root_name}: {_label(root_type)}"
    if not members:
        return title, (f"{root_name}'s {_label(root_type)} is still open. Everything it "
                       "caused has cleared; the incident stays open until the cause does.")
    summary = (f"{len(members)} downstream alarm{'s' if len(members) != 1 else ''} "
               f"({', '.join(parts)}) follow{'s' if len(members) == 1 else ''} "
               f"{root_name}'s {_label(root_type)}.")
    if folded:
        summary += f" {folded} folded under it."
    if shown:
        summary += (f" {shown} more severe than the cause kept visible, one of each kind; "
                    "the rest of the same kind are folded with it.")
    if findings:
        summary += f" {findings} anomaly finding{'s' if findings != 1 else ''} on the same chain."
    if air_by_room:
        summary += (" Racks are tied to the unit by room, not by a measured zone: "
                    "every unit in the hall is taken to serve every rack in it.")
    return title, summary


#: What `device_summary` says of an incident held open by its cause alone.
#: True while it is open, and left on the row when it resolves.
_HELD_OPEN = re.compile(r"\s*\S+'s [^.]+ is still open\. Everything it caused has "
                        r"cleared; the incident stays open until the cause does\.")


def settled_summary(summary: str | None) -> str | None:
    """A resolved incident's summary, without the sentence that it is open.

    The summary is written on each pass while the incident is open, and the
    last one written before it resolved says the cause "is still open" and
    the incident "stays open until the cause does". Read after the end, that
    is a resolved incident describing itself as open - on its own page, and
    to anything summarising it (found 2026-12-01, reading one aloud).
    """
    if not summary:
        return summary
    rest = _HELD_OPEN.sub("", summary).strip()
    return rest or "It ended when its cause cleared."


def _at(v: Any) -> float:
    return v.timestamp() if isinstance(v, datetime) else float(v)


def same_event_alarms(graph: cc.CoolingGraph, *, rdev: str, tier: str,
                      root_devices: set[str], taken: set[str],
                      cause_alarms: list[dict[str, Any]],
                      opened_at: float) -> list[dict[str, Any]]:
    """Open cooling conditions that belong to an incident without having a
    consequence of their own to put them there (docs/40 C1, C2).

    Every consequence picks ONE root: the highest tier, then the earliest.
    So when three chillers fault within seconds, every hot rack names the
    first, the other two carry nothing, and they stood outside the incident
    they were half of (all-chillers, 2026-11-26: four of six chiller alarms
    read as unrelated to either site's incident). Two ways in:

    - a plant incident takes the site's other plant machines: one
      chilled-water plant is one event, which is what `_merge_by_scope`
      already says of the roots that do have consequences;
    - any incident takes a later cooling condition on a machine that already
      carries one of its roots: one machine, one story.

    `cause_alarms` are open, visible, root-eligible alarms on units and plant
    (so a dirty filter or a hunting valve never comes in this way). `taken`
    are alarm ids already in the incident. Nothing that began more than
    `LEAD_S` before the incident did: a chiller in alarm since yesterday is
    not part of this morning's event.
    """
    anchor = graph.nodes.get(rdev)
    floor = opened_at - cc.LEAD_S
    out = []
    for a in cause_alarms:
        if a["id"] in taken or _at(a["first_seen"]) < floor:
            continue
        node = graph.nodes.get(a["device_id"])
        if node is None:
            continue
        on_root_machine = a["device_id"] in root_devices
        same_plant = (tier == "plant" and node.tier == "plant" and anchor is not None
                      and anchor.datacenter_id is not None
                      and node.datacenter_id == anchor.datacenter_id)
        if on_root_machine or same_plant:
            out.append(a)
    return out


def pick_lead(common_alarm_id: str | None, root: dict[str, Any] | None,
              members: list[dict[str, Any]]) -> str | None:
    """The one open alarm an incident is answered through (docs/40 section 3).

    The common alarm when the cascade raised one; else the root while it is
    open; else the earliest member still open. A room incident has neither a
    common alarm nor a root, and without the last rule it would add nothing
    to the count of what stands on its own - an open incident nobody could
    find from the counters.
    """
    if common_alarm_id:
        return common_alarm_id
    if root is not None and root.get("state") != "CLEARED":
        return root["id"]
    if not members:
        return None
    return min(members, key=lambda m: (_at(m["first_seen"]), m["id"]))["id"]


async def refresh_incidents(session: AsyncSession, graph: cc.CoolingGraph | None = None,
                            now: datetime | None = None) -> dict[str, int]:
    now = now or datetime.now(UTC)
    given = graph is not None
    graph = graph or await cc.load_graph(session)

    members = [dict(r) for r in (await session.execute(text(f"""
        SELECT s.id::text AS id, s.device_id::text AS device_id, s.alarm_type,
               s.severity::text AS severity, s.response_class, s.first_seen, s.is_symptom,
               s.attributes->'l5'->>'root' AS root,
               {lower_band_sql('s', open_only=True)} AS milder
          FROM alarm s
         WHERE s.state <> 'CLEARED' AND s.attributes ? 'l5'
    """))).mappings().all()]
    root_ids = sorted({m["root"] for m in members})
    roots = {r["id"]: dict(r) for r in (await session.execute(text("""
        SELECT id::text AS id, device_id::text AS device_id, alarm_type,
               severity::text AS severity, response_class, state::text AS state, first_seen
          FROM alarm WHERE id = ANY(CAST(:ids AS uuid[]))
    """), {"ids": root_ids})).mappings().all()}
    # A device imported since the graph was cached would title its incident
    # with its id and place its members nowhere.
    if not given:
        graph = await cc.graph_knowing(
            session, [m["device_id"] for m in members] + [r["device_id"] for r in roots.values()])

    # One incident per root DEVICE: a CRAH that raised both "stopped" and
    # "high temp" is one machine with one story.
    groups: dict[str, dict[str, Any]] = {}
    for m in members:
        root = roots.get(m["root"])
        if root is None:
            continue
        rdev = root["device_id"]
        g = groups.setdefault(rdev, {"roots": {}, "members": []})
        g["roots"][root["id"]] = root
        node = graph.nodes.get(m["device_id"])
        m["tier_of_member"] = (node.tier if node else None) or "server"
        g["members"].append(m)

    open_rows = (await session.execute(text("""
        SELECT root_key, tier, datacenter_id::text AS datacenter_id, room_id::text AS room_id,
               title, opened_at,
               ARRAY(SELECT jsonb_array_elements_text(
                         COALESCE(evidence->'machines', '[]'::jsonb))) AS machines,
               evidence->>'peak' AS peak, evidence->>'peak_class' AS peak_class,
               (evidence->>'peak_members')::int AS peak_members,
               evidence->>'recovering_since' AS recovering_since,
               evidence->'duty' AS duty
          FROM anomaly_incident WHERE state = 'open' AND root_key LIKE 'device:%'
    """))).mappings().all()
    open_titles = {r["root_key"]: r["title"] for r in open_rows}
    # The machines each open incident has already named. An incident keeps
    # them until it closes: all-chillers, 2026-11-27 - as the chillers came
    # back one by one the title counted down from "and 2 more chillers
    # failed" to nothing and the Device column from three names to one,
    # while the rooms they had heated were still recovering. What failed in
    # an event does not un-fail as it recovers.
    open_machines = {r["root_key"]: set(r["machines"] or ()) for r in open_rows}
    # And how bad it has been. ISA-18.2 fixes an alarm's priority to the
    # event, not to how much of it is left: the incident keeps its PEAK
    # severity and its largest size until it closes, and says it is
    # recovering instead of reading as a smaller problem (2026-11-27: a plant
    # failure read WARNING / ALERT while its last servers cooled).
    open_peak = {r["root_key"]: r for r in open_rows}
    open_since = {r["root_key"]: r["opened_at"] for r in open_rows}
    # An incident is open while its CAUSE is, whether or not anything it
    # caused is still open. Groups come from open consequences, so once the
    # last of them cleared the incident resolved with the machine that
    # started it still down: a tripped chiller's incident read "Resolved"
    # above "1 of 2 still down" (2026-11-30, one DC1 chiller). The cause
    # alarms of an open incident - on the machines it names, standing on
    # their own, not shelved - keep it open with nothing beneath it.
    lost = [r["root_key"] for r in open_rows if r["root_key"].split(":", 1)[1] not in groups]
    if lost:
        for a in (await session.execute(text("""
            SELECT a.id::text AS id, a.device_id::text AS device_id, a.alarm_type,
                   a.severity::text AS severity, a.response_class, a.state::text AS state,
                   a.first_seen, i.root_key
              FROM alarm a JOIN anomaly_incident i ON i.id = a.incident_id
             WHERE i.state = 'open' AND i.root_key = ANY(:keys)
               AND a.state <> 'CLEARED' AND NOT a.is_symptom
               AND NOT (coalesce(a.attributes, '{}'::jsonb) ? 'l5')
               AND a.alarm_type <> 'cascade_incident' AND a.shelved_reason IS NULL
        """), {"keys": lost})).mappings().all():
            rdev = a["root_key"].split(":", 1)[1]
            if a["device_id"] in (open_machines.get(a["root_key"], set()) | {rdev}):
                g = groups.setdefault(rdev, {"roots": {}, "members": []})
                g["roots"][a["id"]] = {k: a[k] for k in (
                    "id", "device_id", "alarm_type", "severity", "response_class", "state",
                    "first_seen")}
    # Open, visible cooling alarms on units and plant: candidate peers.
    cause_alarms = [dict(r) for r in (await session.execute(text(cc._OPEN_VISIBLE)))
                    .mappings().all()
                    if (graph.nodes.get(r["device_id"]) is not None
                        and graph.nodes[r["device_id"]].tier in ("unit", "plant")
                        and cc.root_eligible(r["alarm_type"], r["category"],
                                             graph.nodes[r["device_id"]].tier,
                                             r.get("instance") or ""))]
    # Which plant machines were working before they alarmed. Several chillers
    # alarming together are otherwise ordered by which the poller reached
    # first, and the incident was named for a standby that was not running.
    onsets: dict[str, Any] = {}
    for a in [r for g in groups.values() for r in g["roots"].values()] + cause_alarms:
        n = graph.nodes.get(a["device_id"])
        if n is not None and n.tier == "plant" and (
                a["device_id"] not in onsets or a["first_seen"] < onsets[a["device_id"]]):
            onsets[a["device_id"]] = a["first_seen"]
    duty: dict[str, bool] = await cc.duty_before(session, onsets) if onsets else {}
    # What an open incident already knows is kept. A chiller that trips again
    # mid-incident has a new alarm whose "before" is after its first trip: it
    # reads idle, and the machine that was carrying the site must not become
    # a standby half way through the event.
    for r in open_rows:
        known = r["duty"] if isinstance(r["duty"], dict) else json.loads(r["duty"] or "{}")
        for d, on in known.items():
            if on is True or d not in duty:
                duty[d] = bool(on)
    idle = frozenset(d for d, on in duty.items() if on is False)
    groups = _merge_by_scope(graph, groups, [dict(r) for r in open_rows], idle)
    unit_alarms = [a for a in cause_alarms if graph.nodes[a["device_id"]].tier == "unit"]
    # (incident id, its open alarm ids, its lead) - written to the alarms below.
    stamps: list[tuple[str, list[str], str | None]] = []

    findings = [dict(r) for r in (await session.execute(text("""
        SELECT id::text AS id, device_id::text AS device_id, first_seen
          FROM anomaly_finding
         WHERE state IN ('open', 'acknowledged', 'confirmed')
    """))).mappings().all()]

    seen_keys: set[str] = set()
    opened = updated = 0
    actions: list[tuple[str, dict[str, Any]]] = []
    common_on: set[str] = set()
    room_names = {r["id"]: r["name"] for r in (await session.execute(text(
        "SELECT id::text AS id, name FROM room"))).mappings().all()}
    for rdev, g in groups.items():
        # The incident's identity is the anchor device (its key stays while
        # the event lasts); its ROOT is the earliest alarm still open among
        # the machines merged into it - the one a reader should see first.
        open_roots = [r for r in g["roots"].values() if r["state"] != "CLEARED"]
        own = ([r for r in open_roots if r["device_id"] == rdev]
               or open_roots or list(g["roots"].values()))
        root = min(own, key=lambda r: (r["first_seen"], r["id"]))
        rnode = graph.nodes.get(rdev)
        # The TITLE names the anchor - the machine the common alarm stands on
        # and the incident's identity - with the anchor's own condition. It
        # used to name the root, which is re-picked every pass as the
        # earliest alarm still open: all-chillers run 5 (2026-11-06) opened
        # as CHL1 and, as the chillers recovered one by one, was titled for
        # whichever was last to clear, with the common alarm still on CHL1.
        # One event, one name. The root in the evidence stays the earliest
        # open alarm, which is what a reader should look at first.
        own_any = [r for r in g["roots"].values() if r["device_id"] == rdev]
        named = min(own_any, key=lambda r: (r["first_seen"], r["id"])) if own_any else None
        name_node = rnode or graph.nodes.get(root["device_id"])
        anc_tier = None
        for m in g["members"]:
            anc_tier = graph.ancestors(m["device_id"]).get(rdev) or anc_tier
        tier = anc_tier or (rnode.tier if rnode else None) or "unit"
        member_devs = {m["device_id"] for m in g["members"]}
        t0 = root["first_seen"].timestamp() - cc.LEAD_S
        linked = [f for f in findings
                  if f["first_seen"].timestamp() >= t0
                  and (f["device_id"] == rdev or f["device_id"] in member_devs
                       or rdev in graph.ancestors(f["device_id"]))]
        # What is said and counted: a reading past two limits is one condition,
        # at the worse of them.
        told = [m for m in g["members"] if not m["milder"]] or g["members"]
        air = any(m["tier_of_member"] in ("zone", "server") for m in g["members"]) \
            and tier in ("unit", "plant", "power")
        title, summary = device_summary(name_node.name if name_node else rdev,
                                        (named or root)["alarm_type"], told,
                                        len(linked), air)
        if named is None and f"device:{rdev}" in open_titles:
            # The anchor no longer carries a root of its own (every condition
            # that pointed at it has cleared or moved): keep the name the
            # incident already has rather than borrowing another machine's.
            title = open_titles[f"device:{rdev}"].split(" and ", 1)[0]
        # The other air units of the same room that went down with it. Each
        # is its own equipment condition and stays visible, but seven CRAHs
        # stopping together are one event, and usually one cause (their
        # feeder, their controls) that the incident should put side by side.
        peers = [p for p in unit_alarms
                 if p["device_id"] != rdev and rnode is not None
                 and graph.nodes.get(p["device_id"]) is not None
                 and graph.nodes[p["device_id"]].room_id == rnode.room_id
                 and graph.nodes[p["device_id"]].tier == "unit"
                 and abs(p["first_seen"].timestamp() - root["first_seen"].timestamp())
                 <= cc.LEAD_S]
        merged = [r for r in g["roots"].values() if r["device_id"] != rdev]
        key = f"device:{rdev}"
        began = open_since.get(key) or root["first_seen"]
        taken = set(g["roots"]) | {m["id"] for m in g["members"]} | {p["id"] for p in peers}
        also = same_event_alarms(
            graph, rdev=rdev, tier=tier, taken=taken, cause_alarms=cause_alarms,
            root_devices={r["device_id"] for r in g["roots"].values()},
            opened_at=began.timestamp())
        held = {d for d in open_machines.get(key, ()) if d in graph.nodes} - {rdev}
        # A machine "failed with" the cause if it is the same kind of machine,
        # or was already in trouble before the cause began. A different kind
        # of plant machine whose condition began AFTER it is following it: a
        # condenser pump that stops proving flow three minutes after its
        # chiller trips has not failed, it has lost its job. Counting it made
        # one tripped chiller "and 1 more plant machine failed" (2026-11-30).
        # It stays in the incident, as a consequence.
        kind0 = rnode.device_type if rnode else None
        t_cause = _at(root["first_seen"])

        def _with_it(a: dict[str, Any], kind0: str | None = kind0,
                     t_cause: float = t_cause) -> bool:
            n = graph.nodes.get(a["device_id"])
            return n is not None and (n.device_type == kind0 or _at(a["first_seen"]) < t_cause)

        followers = [a for a in (*merged, *also)
                     if a["device_id"] != rdev and a["device_id"] in graph.nodes
                     and graph.nodes[a["device_id"]].tier == "plant" and not _with_it(a)]
        following = {a["device_id"] for a in followers}
        other_plant = ({r["device_id"] for r in merged if _with_it(r)}
                       | {a["device_id"] for a in also
                          if graph.nodes[a["device_id"]].tier == "plant" and _with_it(a)}
                       | ((held - following) if tier in ("plant", "power") else set())) - {rdev}
        if other_plant and tier in ("plant", "power"):
            n = len(other_plant) + 1
            # Name the machines when they are all of one kind: "2 more
            # chillers failed" says the site has lost its chillers, where
            # "2 more plant machines" could be a pump and a tower.
            kinds = {graph.nodes[d].device_type for d in (other_plant | {rdev})
                     if d in graph.nodes}
            one = kinds.pop().replace("_", " ") if len(kinds) == 1 else "plant machine"
            standby = {d for d in other_plant if duty.get(d) is False}
            if duty.get(rdev) is True and standby == other_plant:
                # The one that was working failed; the rest were stopped and
                # in alarm too. They did not fail with it - they could not
                # take over - and "3 chillers failed" says three were running.
                k = len(standby)
                title += f" and {k} standby {one}{'s' if k > 1 else ''} also in alarm"
                summary = (f"{name_node.name if name_node else rdev} was carrying the load "
                           f"when it faulted. {k} standby {one}{'s' if k > 1 else ''} "
                           f"{'were' if k > 1 else 'was'} in alarm too, so nothing could "
                           "take over. Look at what they share (condenser water, power, "
                           "controls) first. " + summary)
            else:
                title += f" and {n - 1} more {one}{'s' if n > 2 else ''} failed"
                summary = (f"{n} {one}s at the site stopped or faulted in sequence: the "
                           "standby units were called and did not hold. Look at what they "
                           "share (chilled-water flow, condenser water, power, controls) "
                           "first. " + summary)
        peers += [{"id": r["id"], "device_id": r["device_id"]} for r in merged
                  if r["id"] not in {p["id"] for p in peers}]
        peers += [{"id": a["id"], "device_id": a["device_id"]} for a in also]
        # Other machines only: a second condition on the anchor itself (docs/40
        # C2) is in the incident and is not another unit.
        other_units = ({p["device_id"] for p in peers}
                       | (held if tier == "unit" else set())) - {rdev}
        if other_units and tier == "unit":
            n_units = len(other_units) + 1
            title += f" and {n_units - 1} more cooling unit{'s' if n_units > 2 else ''}"
            summary = (f"{n_units} cooling units in the room stopped or faulted within "
                       f"{cc.LEAD_S // 60} min of each other; look for what they share "
                       "(feeder, controls, chilled water) first. " + summary)
        # Every open alarm of the incident, the units that went down beside the
        # cause among them: it is as bad as the worst, whichever that is.
        beside = {p["id"] for p in peers}
        inside = [*g["members"], *g["roots"].values(), *also,
                  *(a for a in unit_alarms if a["id"] in beside)]
        evidence = {
            "v_l5": 1, "kind": "device",
            "root": {"alarm_id": root["id"], "alarm_type": root["alarm_type"],
                     "severity": root["severity"], "state": root["state"],
                     "first_seen": root["first_seen"].isoformat()},
            "other_root_alarms": [r["id"] for r in g["roots"].values() if r["id"] != root["id"]],
            "members_by_tier": {t: sum(1 for m in told if m["tier_of_member"] == t)
                                for t in {m["tier_of_member"] for m in told}},
            "folded": sum(1 for m in told if m["is_symptom"]),
            "worst": _worst([a["severity"] for a in inside]),
            "air_side": "room" if air else None,
            "finding_ids": [f["id"] for f in linked],
            "peer_alarm_ids": [p["id"] for p in peers],
            # Plant machines that followed the cause rather than failing with
            # it: in the incident, read as consequences.
            "follower_alarm_ids": [a["id"] for a in followers],
            # The machines the title counts, the anchor first: what the alarm
            # panel lists in the incident row's Device column.
            "machines": [rdev, *sorted(
                (other_plant if tier in ("plant", "power") else
                 other_units if tier == "unit" else set()),
                key=lambda d: graph.nodes[d].name if d in graph.nodes else d)],
            "by_room": _by_room(graph, told, room_names),
            # Which of those machines was working before it alarmed, where
            # that is known: the cause, and the standbys that could not help.
            "duty": {d: duty[d] for d in (rdev, *other_plant) if d in duty},
        }
        before = open_peak.get(key)
        evidence["peak"] = _worst([evidence["worst"], *([before["peak"]] if before
                                                        and before["peak"] else [])])
        # An alarm once it has held one; otherwise everything in it can wait,
        # and so can it. Read from what is in it and not from the severity: a
        # rule may say its condition is an alarm whatever that is.
        evidence["peak_class"] = ALARM if (
            (before and before["peak_class"] == ALARM)
            or any(a["response_class"] == ALARM
                   for a in inside)) else ALERT
        size = len(told) + len(linked)
        evidence["peak_members"] = max(size, (before["peak_members"] or 0) if before else 0)
        # Recovering: every cause alarm has cleared and consequences remain.
        # Stamped the first pass that sees it, kept after; unset if a cause
        # returns.
        evidence["recovering_since"] = None if open_roots else (
            (before["recovering_since"] if before else None) or now.isoformat())
        seen_keys.add(key)
        alarm_ids = list(dict.fromkeys(
            list(g["roots"]) + [p["id"] for p in peers] + [m["id"] for m in g["members"]]))
        inc_id, created = await _upsert(
            session, key=key, tier=tier, root_device=rdev, root_alarm=root["id"],
            dc=rnode.datacenter_id if rnode else None, room=rnode.room_id if rnode else None,
            title=title, summary=summary, alarm_ids=alarm_ids,
            count=len(told) + len(linked), evidence=evidence,
            opened_at=root["first_seen"], now=now)
        opened += created
        updated += not created
        # ISA-18.2 flood suppression: the consequences are folded, and in their
        # place ONE common alarm carries the cascade - the alarm an email rule
        # and a ticket follow. At the incident's PEAK severity, like every
        # other reading of it: at the worst still open it stepped down as the
        # estate recovered, and an event that was critical sent "lowered to
        # warning" while people were still working it. Only for a
        # cascade (three devices or more): one hot rack under a CRAH alarm is
        # already said by the CRAH alarm.
        member_devs_all = {m["device_id"] for m in g["members"]}
        if len(member_devs_all) >= CASCADE_MIN_DEVICES:
            act = await _raise_common(session, rdev=rdev, tier=tier, title=title,
                                      severity=evidence["peak"], incident_id=inc_id,
                                      response_class=evidence["peak_class"],
                                      members=len(told), now=now)
            if act:
                actions.append(act)
            common_on.add(rdev)
        common_id = None
        if rdev in common_on:
            common_id = await session.scalar(text("""
                SELECT id::text FROM alarm
                 WHERE device_id = CAST(:dev AS uuid) AND alarm_type = 'cascade_incident'
                   AND state <> 'CLEARED'
                 ORDER BY first_seen LIMIT 1"""), {"dev": rdev})
        stamps.append((inc_id, alarm_ids + ([common_id] if common_id else []),
                       pick_lead(common_id, root, g["members"])))
        if linked:
            await session.execute(text("""
                UPDATE anomaly_finding SET incident_id = CAST(:inc AS uuid)
                 WHERE id = ANY(CAST(:ids AS uuid[]))
                   AND incident_id IS DISTINCT FROM CAST(:inc AS uuid)
            """), {"inc": inc_id, "ids": [f["id"] for f in linked]})

    # --- room: heat with nothing behind it ------------------------------------
    hot = [dict(r) for r in (await session.execute(text("""
        SELECT a.id::text AS id, a.device_id::text AS device_id, a.alarm_type,
               a.severity::text AS severity, a.first_seen
          FROM alarm a
         WHERE a.state <> 'CLEARED' AND NOT a.is_symptom
           AND a.shelved_by_window IS NULL
           AND NOT (coalesce(a.attributes, '{}'::jsonb) ? 'l5')
           AND a.alarm_type = ANY(:types)
    """), {"types": sorted(cc.THERMAL_SYMPTOMS)})).mappings().all()]
    # A recovering tail is not "no cooling alarm". Heat that appears within
    # an hour of a cooling root above it clearing is that outage's: a 2U box
    # whose CPU crosses its limit twenty minutes after the chillers restart
    # is still hot from the outage (all-chillers, 2026-11-05: three such
    # alarms in the network room opened "3 devices hot, no cooling alarm",
    # pointing the operator at airflow). Those alarms do not count toward a
    # room incident.
    tail_roots = await cc.recent_roots(session, hold=cc.LAG_S)

    def _in_tail(a: dict[str, Any]) -> bool:
        anc = graph.ancestors(a["device_id"])
        return any(r["device_id"] in anc
                   and cc.root_eligible(r["alarm_type"], r.get("category"),
                                        anc[r["device_id"]], r.get("instance") or "")
                   for r in tail_roots)

    by_room: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for a in hot:
        node = graph.nodes.get(a["device_id"])
        if node and node.room_id and node.tier in ("zone", "server") and not _in_tail(a):
            by_room[node.room_id].append(a)
    for room_id, alarms in by_room.items():
        alarms.sort(key=lambda a: a["first_seen"])
        latest = alarms[-1]["first_seen"].timestamp()
        recent = [a for a in alarms if latest - a["first_seen"].timestamp() <= ROOM_WINDOW_S]
        devs = {a["device_id"] for a in recent}
        if len(devs) < ROOM_MIN_DEVICES:
            continue
        # Not before a cooling root has had its chance. A rack probe trips
        # before the CRAH's own alarm finishes its dwell; calling that minute
        # "no cooling alarm" pointed the second hall-crahs run at airflow
        # while seven CRAHs were stopped.
        if now.timestamp() - recent[0]["first_seen"].timestamp() < cc.LEAD_S:
            continue
        room_name = await session.scalar(text(
            "SELECT name FROM room WHERE id = CAST(:r AS uuid)"), {"r": room_id}) or "room"
        any_node = graph.nodes[recent[0]["device_id"]]
        key = f"room:{room_id}"
        seen_keys.add(key)
        title = f"{room_name}: {len(devs)} devices hot, no cooling alarm"
        summary = (f"{len(recent)} heat alarms on {len(devs)} devices in {room_name} within "
                   f"{ROOM_WINDOW_S // 60} min, and no cooling unit or plant alarm to explain "
                   "them. Look for airflow rather than a failed machine: containment, "
                   "blanking, floor tiles, a unit running but under-delivering.")
        evidence = {"v_l5": 1, "kind": "room", "worst": _worst([a["severity"] for a in recent]),
                    "devices": sorted(devs)}
        room_inc, created = await _upsert(
            session, key=key, tier="room", root_device=None, root_alarm=None,
            dc=any_node.datacenter_id, room=room_id, title=title, summary=summary,
            alarm_ids=[a["id"] for a in recent], count=len(recent), evidence=evidence,
            opened_at=recent[0]["first_seen"], now=now)
        opened += created
        updated += not created
        stamps.append((room_inc, [a["id"] for a in recent], pick_lead(None, None, recent)))

    await _stamp(session, stamps)

    resolved = (await session.execute(text("""
        UPDATE anomaly_incident
           SET state = 'resolved', resolved_at = CAST(:now AS timestamptz),
               last_activity_at = CAST(:now AS timestamptz)
         WHERE state = 'open' AND NOT (root_key = ANY(:keys))
        RETURNING id
    """), {"now": now, "keys": sorted(seen_keys)})).all()
    stale = (await session.execute(text("""
        SELECT device_id::text FROM alarm
         WHERE alarm_type = 'cascade_incident' AND state <> 'CLEARED'
    """))).scalars().all()
    from app.repositories import alarms as alarm_repo
    for dev in stale:
        if dev in common_on:
            continue
        for row in await alarm_repo.clear_alarms(session, device_id=dev,
                                                 alarm_types=["cascade_incident"],
                                                 instance="", at=now, by="correlation"):
            await alarm_repo.record_history(session, alarm_id=row["id"], device_id=dev,
                                            action="cleared", severity=row["severity"],
                                            actor="correlation")
            actions.append(("alarm_cleared", row))
    if opened or resolved:
        log.info("incidents refreshed", opened=opened, updated=updated, resolved=len(resolved))
    return {"opened": opened, "updated": updated, "resolved": len(resolved),
            "actions": actions}


async def _stamp(session: AsyncSession,
                 stamps: list[tuple[str, list[str], str | None]]) -> None:
    """Write each open incident onto the alarms in it (docs/40 section 3).

    `alarm.incident_id` and `incident_lead` are what every counter and filter
    reads to split "under a cause" from "stands on its own", so they are kept
    on the row rather than looked up in `member_alarm_ids`: an incident can
    hold tens of thousands of alarms and the home page asks every thirty
    seconds.

    Only rows that change are written. Then every OPEN alarm still pointing
    at an incident it is no longer in is released - a consequence that left
    the membership, a root whose incident resolved around it, a row that
    re-raised carrying yesterday's id. A cleared alarm keeps its id: it is in
    no live count, and it records which event the condition was part of.
    """
    current: set[str] = set()
    for inc_id, ids, lead in stamps:
        ids = [i for i in dict.fromkeys(ids) if i]
        current.update(ids)
        if not ids:
            continue
        await session.execute(text("""
            UPDATE alarm
               SET incident_id = CAST(:inc AS uuid),
                   incident_lead = COALESCE(id = CAST(:lead AS uuid), false)
             WHERE id = ANY(CAST(:ids AS uuid[])) AND state <> 'CLEARED'
               AND (incident_id IS DISTINCT FROM CAST(:inc AS uuid)
                    OR incident_lead IS DISTINCT FROM
                       COALESCE(id = CAST(:lead AS uuid), false))
        """), {"inc": inc_id, "lead": lead, "ids": ids})
    # A condition folded beneath an alarm that is in an incident is in that
    # incident too. all-chillers, 2026-11-26: each chiller's trap duplicate,
    # folded under its own polled alarm, stood as three separate causes
    # beside the plant incident that alarm belonged to.
    await session.execute(text("""
        UPDATE alarm SET incident_id = NULL, incident_lead = false
         WHERE state <> 'CLEARED' AND incident_id IS NOT NULL
           AND NOT (id = ANY(CAST(:ids AS uuid[])))
           AND NOT EXISTS (
               SELECT 1 FROM alarm r
                WHERE r.id = alarm.root_cause_alarm_id AND alarm.is_symptom
                  AND r.state <> 'CLEARED' AND r.id = ANY(CAST(:ids AS uuid[])))
    """), {"ids": sorted(current)})
    await session.execute(text("""
        UPDATE alarm s SET incident_id = r.incident_id, incident_lead = false
          FROM alarm r
         WHERE s.is_symptom AND s.root_cause_alarm_id = r.id
           AND s.state <> 'CLEARED' AND r.state <> 'CLEARED'
           AND r.id = ANY(CAST(:ids AS uuid[])) AND r.incident_id IS NOT NULL
           AND (s.incident_id IS DISTINCT FROM r.incident_id OR s.incident_lead)
    """), {"ids": sorted(current)})


#: A cascade, for the common alarm: consequences on this many devices.
CASCADE_MIN_DEVICES = 3

#: The category of the common alarm, by the tier of its cause.
_COMMON_CATEGORY = {"power": "power", "plant": "cooling", "loop": "cooling", "unit": "cooling"}


def _by_room(graph: cc.CoolingGraph, members: list[dict[str, Any]],
             names: dict[str, str]) -> list[dict[str, Any]]:
    """The cascade by room: who is affected where, and how badly. Each room
    has its own response (its own load to shed, its own doors to open)."""
    rooms: dict[str, dict[str, Any]] = {}
    for m in members:
        node = graph.nodes.get(m["device_id"])
        rid = (node.room_id if node else None) or ""
        r = rooms.setdefault(rid, {"room_id": rid or None, "room_name": names.get(rid),
                                   "alarms": 0, "devices": set(), "severities": []})
        r["alarms"] += 1
        r["devices"].add(m["device_id"])
        r["severities"].append(m["severity"])
    out = [{"room_id": r["room_id"], "room_name": r["room_name"], "alarms": r["alarms"],
            "devices": len(r["devices"]), "worst": _worst(r["severities"])}
           for r in rooms.values()]
    return sorted(out, key=lambda r: (SEVERITY_RANK.get(r["worst"], 9), -r["alarms"]))


async def _raise_common(session: AsyncSession, *, rdev: str, tier: str, title: str,
                        severity: str, response_class: str, incident_id: str, members: int,
                        now: datetime) -> tuple[str, dict[str, Any]] | None:
    from app.repositories import alarms as alarm_repo
    alarm = await alarm_repo.raise_alarm(
        session, device_id=rdev, alarm_type="cascade_incident", instance="",
        severity=severity, source="correlation", observed_at=now,
        message=f"Cooling incident: {title} ({members} alarms downstream)",
        category=_COMMON_CATEGORY.get(tier, "cooling"), response_class=response_class,
        attributes={"incident_id": incident_id})
    if alarm is None or alarm["change"] == "touched":
        return None
    await alarm_repo.record_history(session, alarm_id=alarm["id"], device_id=rdev,
                                    action="raised" if alarm["change"] == "created"
                                    else alarm["change"],
                                    severity=alarm["severity"], actor="correlation",
                                    detail={"incident_id": incident_id})
    return ("alarm_created" if alarm["change"] == "created" else "alarm_updated", alarm)


def _scope(graph: cc.CoolingGraph, rdev: str, g: dict[str, Any]) -> tuple[str, str] | None:
    """What a root's incident is ABOUT, beyond the one machine: the site's
    plant for a chiller, tower, pump or feeder; the room for a CRAH or CDU."""
    node = graph.nodes.get(rdev)
    tier = None
    for m in g["members"]:
        tier = graph.ancestors(m["device_id"]).get(rdev) or tier
    if node is None or tier is None:
        return None
    if tier in ("plant", "power") and node.datacenter_id:
        return ("site", node.datacenter_id)
    if tier == "unit" and node.room_id:
        return ("room", node.room_id)
    return None


def _merge_by_scope(graph: cc.CoolingGraph, groups: dict[str, dict[str, Any]],
                    open_incidents: list[dict[str, Any]],
                    idle: frozenset[str] = frozenset()) -> dict[str, dict[str, Any]]:
    """One incident per plant, not per chiller - and one identity for as long
    as the event lasts.

    all-chillers (2026-11-04): the lead chiller stopped, the sequencer called
    the next, which was held off, then the next - each "unit stopped" alarm
    raised, then cleared as the unit fell back to standby. Rooted per device,
    one plant failure read as three incidents. Roots of the same tier and
    scope are one event.

    all-chillers (2026-11-05): with the roots merged, the lead's alarm still
    cleared first, its incident resolved for want of a root, and the next
    chiller's opened as a new one - one event, two identities, two common
    alarms. The incident already open in the same scope keeps its key, even
    when the device it was keyed on no longer carries a root: the key is the
    event's name, not the machine's.
    """
    open_by_scope: dict[tuple[str, str], str] = {}
    for inc in open_incidents:
        dev = inc["root_key"].split(":", 1)[1]
        if inc["tier"] in ("plant", "power", "loop") and inc.get("datacenter_id"):
            open_by_scope.setdefault(("site", inc["datacenter_id"]), dev)
        elif inc["tier"] == "unit" and inc.get("room_id"):
            open_by_scope.setdefault(("room", inc["room_id"]), dev)
    buckets: dict[Any, list[str]] = {}
    for rdev, g in groups.items():
        buckets.setdefault(_scope(graph, rdev, g) or ("device", rdev), []).append(rdev)
    out: dict[str, dict[str, Any]] = {}
    for scope, devs in buckets.items():
        anchor = (open_by_scope.get(scope) if scope[0] != "device" else None)
        if anchor is None:
            # A machine that was working before one known to have been idle,
            # then the earliest: the anchor is what the incident is named for.
            anchor = min(devs, key=lambda d: (d in idle,
                                              min(r["first_seen"]
                                                  for r in groups[d]["roots"].values())))
        merged = {"roots": {}, "members": []}
        for d in devs:
            merged["roots"].update(groups[d]["roots"])
            merged["members"] += groups[d]["members"]
        out[anchor] = merged
    return out


async def _upsert(session: AsyncSession, *, key: str, tier: str, root_device: str | None,
                  root_alarm: str | None, dc: str | None, room: str | None, title: str,
                  summary: str, alarm_ids: list[str], count: int, evidence: dict[str, Any],
                  opened_at: datetime, now: datetime) -> tuple[str, bool]:
    row = (await session.execute(text("""
        INSERT INTO anomaly_incident (root_key, tier, root_device_id, root_alarm_id,
                                      datacenter_id, room_id, title, summary,
                                      member_alarm_ids, member_count, evidence,
                                      opened_at, last_activity_at)
        VALUES (:key, :tier, CAST(:rdev AS uuid), CAST(:ralarm AS uuid), CAST(:dc AS uuid),
                CAST(:room AS uuid), :title, :summary, CAST(:ids AS uuid[]), :count,
                CAST(:ev AS jsonb), :opened, :now)
        ON CONFLICT (root_key) WHERE state = 'open' DO UPDATE
           SET tier = EXCLUDED.tier, root_alarm_id = EXCLUDED.root_alarm_id,
               title = EXCLUDED.title, summary = EXCLUDED.summary,
               member_alarm_ids = EXCLUDED.member_alarm_ids,
               member_count = EXCLUDED.member_count, evidence = EXCLUDED.evidence,
               last_activity_at = CASE
                   WHEN anomaly_incident.member_alarm_ids = EXCLUDED.member_alarm_ids
                   THEN anomaly_incident.last_activity_at ELSE EXCLUDED.last_activity_at END
        RETURNING id::text, (xmax = 0) AS created
    """), {"key": key, "tier": tier, "rdev": root_device, "ralarm": root_alarm, "dc": dc,
           "room": room, "title": title, "summary": summary, "ids": alarm_ids,
           "count": count, "ev": json.dumps(evidence), "opened": opened_at,
           "now": now})).first()
    return row[0], bool(row[1])


# --- reads ----------------------------------------------------------------------

_INCIDENT_COLS = """
    i.id::text AS id, i.state, i.root_key, i.tier, i.root_device_id::text AS root_device_id,
    d.name AS root_device_name, i.root_alarm_id::text AS root_alarm_id,
    i.datacenter_id::text AS datacenter_id, dc.code AS site_code, dc.name AS site_name,
    i.room_id::text AS room_id, r.name AS room_name,
    i.title, i.summary, i.member_count, i.evidence, i.opened_at, i.last_activity_at,
    i.resolved_at, cardinality(i.member_alarm_ids) AS alarm_count,
    i.closing_note, i.closing_note_by, i.closing_note_at
"""


#: How the list can be ordered. Open incidents lead in every order: a
#: reader paging the archive still sees what is wrong now first.
INCIDENT_ORDERS = ("recent", "longest", "biggest")
_ORDER_SQL = {
    "recent": "i.last_activity_at DESC",
    "longest": "(COALESCE(i.resolved_at, now()) - i.opened_at) DESC",
    "biggest": "cardinality(i.member_alarm_ids) DESC",
}


async def list_incidents(session: AsyncSession, *, states: list[str], device_id: str | None,
                         limit: int, offset: int = 0, datacenter: str | None = None,
                         tier: str | None = None, q: str | None = None,
                         resolved_since: datetime | None = None,
                         order: str = "recent",
                         with_total: bool = False) -> list[dict[str, Any]]:
    """Incidents, open first, then by `order`; a page of `limit` from
    `offset`. The order is total (the id breaks every tie), so walking the
    list in pages sees every row once. `with_total` rides the window count
    on each row as `total`, for a pager; the caller lifts it off."""
    where = ["i.state = ANY(:states)"]
    p: dict[str, Any] = {"states": states, "limit": limit, "offset": offset}
    if device_id:
        # Root or member: the 3D panel asks "is this machine part of one?"
        where.append("""(i.root_device_id = CAST(:dev AS uuid) OR EXISTS (
            SELECT 1 FROM alarm a WHERE a.id = ANY(i.member_alarm_ids)
               AND a.device_id = CAST(:dev AS uuid)))""")
        p["dev"] = device_id
    if datacenter:
        # A code (DC1) or an id, as the alarm list takes it.
        where.append("(dc.code = :dc OR i.datacenter_id::text = :dc)")
        p["dc"] = datacenter
    if tier:
        where.append("i.tier = :tier")
        p["tier"] = tier
    if q:
        # Words over what the row shows: the title, the root device, the room.
        where.append("(i.title ILIKE :q OR d.name ILIKE :q OR r.name ILIKE :q)")
        p["q"] = f"%{q}%"
    if resolved_since is not None:
        where.append("i.resolved_at >= :since")
        p["since"] = resolved_since
    total = ", count(*) OVER () AS total" if with_total else ""
    rows = (await session.execute(text(f"""
        SELECT {_INCIDENT_COLS}{total}
          FROM anomaly_incident i
          LEFT JOIN device d ON d.id = i.root_device_id
          LEFT JOIN room r ON r.id = i.room_id
          LEFT JOIN datacenter dc ON dc.id = i.datacenter_id
         WHERE {' AND '.join(where)}
         ORDER BY (i.state = 'open') DESC, {_ORDER_SQL.get(order, _ORDER_SQL["recent"])}, i.id
         LIMIT :limit OFFSET :offset
    """), p)).mappings().all()
    return [dict(r) for r in rows]


#: Most alarms one incident page lists; `alarm_total` says how many there are.
INCIDENT_ALARM_CAP = 5000


async def _operator_view(session: AsyncSession, incident_id: str,
                         inc: dict[str, Any]) -> dict[str, Any]:
    """What the incident page needs to be read by the person answering it
    (ISA-18.2): what failed and whether each is still down, how much of it
    needs a response, what to do, and whether anybody has taken it.

    * `failed` - the machines the title counts (evidence.machines), as
      equals, each with the alarm it failed on and that alarm's state. The
      page used to name one of three chillers the cause and list the others
      as "peers".
    * `open_alarms` / `open_alerts` - what is still open, in the two classes
      the alarm panel counts, so the page and the row that opened it agree.
    * `response` - the cause's guidance (core/response_guide.py; draft text),
      saying first when every machine of the kind is down.
    * `ack` - the alarm that stands for the incident on the console: its
      common alarm once it is a cascade, else its cause alarm. Acknowledging
      THAT is acknowledging the incident; there is no second record to keep
      in step.
    """
    from app.core import response_guide

    ev = inc.get("evidence") or {}
    alarms = inc["alarms"]
    cause = next((a for a in alarms if a["role"] == "root"), None)
    # One line per machine, over every time it tripped: the first alarm is
    # what it failed on, it is down while any of them is open, and it is back
    # when the last one cleared.
    trips: dict[str, list[dict[str, Any]]] = {}
    for a in alarms:
        if a["role"] in ("root", "peer"):
            mine = trips.setdefault(a["device_id"], [])
            if not mine or a["alarm_type"] == mine[0]["alarm_type"]:
                mine.append(a)
    order = [d for d in (ev.get("machines") or []) if d in trips]
    order += [d for d in trips if d not in order]
    failed = []
    for d in order:
        mine = trips[d]
        live = [a for a in mine if a["state"] != "CLEARED"]
        shown = live[0] if live else mine[-1]
        failed.append({
            "device_id": d, "device_name": mine[0]["device_name"],
            "device_type": mine[0]["device_type"], "alarm_id": shown["id"],
            "alarm_type": mine[0]["alarm_type"], "instance": mine[0]["instance"],
            "severity": mine[0]["severity"], "first_seen": mine[0]["first_seen"],
            "cleared_at": None if live else max(a["cleared_at"] for a in mine),
            "down": bool(live), "trips": len(mine)})
    # Whether each had been working before it alarmed. Kept in the evidence
    # by the sweep; worked out here for an incident from before it was.
    known = dict(ev.get("duty") or {})
    ask = {f["device_id"]: f["first_seen"] for f in failed
           if f["device_id"] not in known and cc.device_tier(f["device_type"]) == "plant"}
    if ask:
        known.update(await cc.duty_before(session, ask))
    for f in failed:
        f["was_running"] = known.get(f["device_id"])

    # What it has let go of is open, and no longer its to count.
    live = [a for a in alarms if a["state"] != "CLEARED" and a["role"] != "released"]
    counts = {"open_alarms": sum(1 for a in live if a.get("response_class") != "alert"),
              "open_alerts": sum(1 for a in live if a.get("response_class") == "alert")}

    guide = response_guide.guide_for(cause["alarm_type"], cause.get("category")) if cause else None
    kinds = {f["device_type"] for f in failed}
    if guide and len(failed) > 1 and len(kinds) == 1:
        kind = kinds.pop().replace("_", " ")
        guide = {**guide, "consequence": (
            f"{len(failed)} {kind}s failed together, so there may be no standby left to "
            f"carry the load. " + guide["consequence"])}

    ack = (await session.execute(text("""
        SELECT a.id::text AS alarm_id, a.state::text AS state, a.acknowledged_by,
               a.acknowledged_at, a.ack_note
          FROM alarm a
         WHERE (a.alarm_type = 'cascade_incident'
                AND a.attributes->>'incident_id' = :inc)
            OR a.id = CAST(:cause AS uuid)
         ORDER BY (a.alarm_type = 'cascade_incident') DESC,
                  (a.state <> 'CLEARED') DESC, a.first_seen DESC
         LIMIT 1
    """), {"inc": incident_id, "cause": cause["id"] if cause else None})).mappings().first()
    return {"failed": failed, **counts, "response": guide, "ack": dict(ack) if ack else None}


async def _record(session: AsyncSession, incident_id: str,
                  inc: dict[str, Any]) -> dict[str, Any]:
    """The incident as a record to learn from (ISA-18.2): the moments its
    response is measured between, everything done to the alarms that stand
    for it, and whether this machine has done it before.

    * `acknowledged_at` / `cause_cleared_at` - with opened / resolved, the
      three intervals a site reviews: time to acknowledge, time to restore the
      cause, time to full recovery. The cause is restored when the last of
      the failed machines' alarms cleared.
    * `log` - alarm_history of the cause alarms and the common alarm: raised,
      acknowledged, shelved, cleared, by whom.
    * `earlier` - incidents with the same lead machine, newest first, and how
      many in 30 days: a chiller that trips weekly is a different problem
      from one that tripped once.
    """
    failed = inc.get("failed") or []
    ack = inc.get("ack") or {}
    lead_ids = sorted({f["alarm_id"] for f in failed} | ({ack["alarm_id"]} if ack else set()))
    cleared = [f["cleared_at"] for f in failed]
    cause_cleared_at = max(cleared) if failed and all(cleared) else None
    log = (await session.execute(text("""
        SELECT h.ts, h.action, h.severity::text AS severity, h.actor, h.detail,
               d.name AS device_name, a.alarm_type
          FROM alarm_history h JOIN alarm a ON a.id = h.alarm_id
          LEFT JOIN device d ON d.id = a.device_id
         WHERE h.alarm_id = ANY(CAST(:ids AS uuid[]))
         ORDER BY h.ts LIMIT 400
    """), {"ids": lead_ids})).mappings().all() if lead_ids else []
    earlier = (await session.execute(text("""
        SELECT i.id::text AS id, i.title, i.opened_at, i.resolved_at, i.evidence->>'peak' AS peak
          FROM anomaly_incident i
         WHERE i.root_device_id = CAST(:dev AS uuid) AND i.id <> CAST(:id AS uuid)
           AND i.opened_at < CAST(:opened AS timestamptz)
         ORDER BY i.opened_at DESC LIMIT 5
    """), {"dev": inc.get("root_device_id"), "id": incident_id,
           "opened": inc["opened_at"]})).mappings().all() if inc.get("root_device_id") else []
    in_30d = await session.scalar(text("""
        SELECT count(*) FROM anomaly_incident i
         WHERE i.root_device_id = CAST(:dev AS uuid) AND i.id <> CAST(:id AS uuid)
           AND i.opened_at < CAST(:opened AS timestamptz)
           AND i.opened_at > CAST(:opened AS timestamptz) - interval '30 days'
    """), {"dev": inc.get("root_device_id"), "id": incident_id,
           "opened": inc["opened_at"]}) if inc.get("root_device_id") else 0
    return {"acknowledged_at": ack.get("acknowledged_at"),
            "acknowledged_by": ack.get("acknowledged_by"),
            "cause_cleared_at": cause_cleared_at,
            "log": [dict(r) for r in log], "earlier": [dict(r) for r in earlier],
            "earlier_30d": int(in_30d or 0)}


async def set_closing_note(session: AsyncSession, incident_id: str, note: str | None,
                           actor: str) -> bool:
    """Write (or, with None, remove) the incident's closing note."""
    done = await session.execute(text("""
        UPDATE anomaly_incident
           SET closing_note = CAST(:note AS text),
               closing_note_by = CASE WHEN CAST(:note AS text) IS NULL THEN NULL
                                      ELSE CAST(:actor AS text) END,
               closing_note_at = CASE WHEN CAST(:note AS text) IS NULL THEN NULL
                                      ELSE now() END
         WHERE id = CAST(:id AS uuid)
    """), {"id": incident_id, "note": note, "actor": actor})
    return bool(done.rowcount)


async def get_incident(session: AsyncSession, incident_id: str) -> dict[str, Any] | None:
    row = (await session.execute(text(f"""
        SELECT {_INCIDENT_COLS}, i.member_alarm_ids
          FROM anomaly_incident i
          LEFT JOIN device d ON d.id = i.root_device_id
          LEFT JOIN room r ON r.id = i.room_id
          LEFT JOIN datacenter dc ON dc.id = i.datacenter_id
         WHERE i.id = CAST(:id AS uuid)
    """), {"id": incident_id})).mappings().first()
    if row is None:
        return None
    out = dict(row)
    if out.get("state") == "resolved":
        out["summary"] = settled_summary(out.get("summary"))
    ids = out.pop("member_alarm_ids") or []
    # The incident's own summary alarm, by the id it was raised with (its
    # incident_id stamp lets go when the incident ends). It is the platform
    # saying "this is an incident": a moment on the timeline, not one of the
    # conditions. Listed among them it read as a consequence of the cause,
    # on a chiller, in a list a reader was counting chillers in.
    declared = (await session.execute(text("""
        SELECT id::text AS alarm_id, first_seen AS at FROM alarm
         WHERE alarm_type = 'cascade_incident' AND attributes->>'incident_id' = :inc
         ORDER BY first_seen LIMIT 1
    """), {"inc": incident_id})).mappings().first()
    out["declared"] = dict(declared) if declared else None
    # Everything the incident ever held, not only what is open now. The
    # membership array is rewritten each pass to the open alarms, so by the
    # time an incident resolved it named the last four and the page showed
    # four of 610 (all-chillers, 2026-11-26). An alarm keeps its incident_id
    # after it clears (migration 0134), and that is the record read here;
    # the array still covers incidents from before the column existed.
    # Restatements (a trap beside its polled point) are one condition.
    alarms = (await session.execute(text(f"""
        SELECT a.id::text AS id, a.device_id::text AS device_id, d.name AS device_name,
               d.device_type::text AS device_type, a.alarm_type, a.instance,
               a.severity::text AS severity, a.state::text AS state, a.message,
               a.first_seen, a.cleared_at, a.is_symptom, a.response_class, a.category,
               a.acknowledged_at, a.acknowledged_by,
               -- Let go by this incident (cooling_correlation.let_go): still
               -- part of its history, with when it left and what took it.
               (a.released_from_incident = CAST(:inc AS uuid)) AS released,
               a.attributes->'l5_was'->>'at' AS released_at,
               (SELECT d2.name || ': ' || replace(r2.alarm_type, '_', ' ')
                  FROM alarm r2 JOIN device d2 ON d2.id = r2.device_id
                 -- By primary key: compared as text this scanned the alarm
                 -- table once for every row of the incident (69 s for 857).
                 WHERE r2.id = CAST(a.attributes->'l5_was'->>'to' AS uuid)) AS released_to,
               a.root_cause_alarm_id::text AS root_cause_alarm_id,
               COALESCE(rr.room_id, d.room_id)::text AS room_id, rm.name AS room_name
          FROM alarm a JOIN device d ON d.id = a.device_id
          LEFT JOIN rack rk ON rk.id = d.rack_id
          LEFT JOIN rack_row rr ON rr.id = rk.row_id
          LEFT JOIN room rm ON rm.id = COALESCE(rr.room_id, d.room_id)
         WHERE (a.id = ANY(CAST(:ids AS uuid[])) OR a.incident_id = CAST(:inc AS uuid)
                OR a.released_from_incident = CAST(:inc AS uuid))
           AND NOT {restatement_sql('a')}
           -- One reading past two limits is one condition, as the panel
           -- counts it - but never the cause itself.
           AND (a.id = CAST(:root AS uuid) OR NOT {lower_band_sql('a')})
           AND a.alarm_type <> 'cascade_incident'
         ORDER BY a.first_seen
         LIMIT :cap
    """), {"ids": [str(i) for i in ids], "inc": incident_id,
           "root": out["root_alarm_id"], "cap": INCIDENT_ALARM_CAP})).mappings().all()
    out["alarm_total"] = await session.scalar(text(f"""
        SELECT count(*) FROM alarm a
         WHERE (a.id = ANY(CAST(:ids AS uuid[])) OR a.incident_id = CAST(:inc AS uuid)
                OR a.released_from_incident = CAST(:inc AS uuid))
           AND NOT {restatement_sql('a')}
           -- One reading past two limits is one condition, as the panel
           -- counts it - but never the cause itself.
           AND (a.id = CAST(:root AS uuid) OR NOT {lower_band_sql('a')})
           AND a.alarm_type <> 'cascade_incident'
    """), {"ids": [str(i) for i in ids], "inc": incident_id, "root": out["root_alarm_id"]})
    out["alarms"] = []
    # The machines that failed with the cause, for the life of the incident.
    # `peer_alarm_ids` is the last pass's, and by the time an incident has
    # resolved the last pass saw none: a resolved three-chiller incident
    # showed one chiller as what failed (2026-11-30). `machines` is kept
    # until it closes, so an alarm of the cause's kind on one of them is a
    # machine failing with it, whenever it cleared.
    ev0 = out.get("evidence") or {}
    lead_type = next((a["alarm_type"] for a in alarms if a["id"] == out["root_alarm_id"]), None)
    with_it = set(ev0.get("machines") or []) - {out.get("root_device_id")}
    lead_on_device = any(a["device_id"] == out.get("root_device_id")
                         and a["alarm_type"] == lead_type for a in alarms)
    tripped: set[tuple[str, str]] = set()
    for a in alarms:
        a = dict(a)
        peers = set(ev0.get("peer_alarm_ids") or []) - set(ev0.get("follower_alarm_ids") or [])
        if a["device_id"] in with_it and a["alarm_type"] == lead_type:
            peers.add(a["id"])
        # The lead machine's own alarm of that kind is the cause each time it
        # was raised. `root_alarm_id` names only the latest: when a chiller's
        # alarm cleared and came back, the first one - the start of the whole
        # incident - was listed as a consequence, and everything after it as
        # happening "before the cause".
        lead_again = (a["device_id"] == out.get("root_device_id")
                      and a["alarm_type"] == lead_type)
        # ONE machine is the cause: the one the incident is named for. The
        # `root_alarm_id` pointer follows the latest open cause alarm, so when
        # another machine tripped again during recovery ITS alarm was labelled
        # the cause too - two CAUSE rows, on two chillers (2026-11-30).
        is_lead = lead_again if lead_on_device else a["id"] == out["root_alarm_id"]
        if a["id"] == out["root_alarm_id"] and not is_lead:
            peers.add(a["id"])
        a["role"] = ("released" if a.pop("released", None)
                     else "root" if is_lead
                     else "peer" if a["id"] in peers
                     else "folded" if a["is_symptom"] else "member")
        a["tier"] = cc.device_tier(a["device_type"])
        # A machine that failed, came back and failed again inside one
        # incident: each trip is a row, and every one after the first says so.
        # Unmarked, three trips of one chiller read as duplicates.
        a["again"] = False
        if a["role"] in ("root", "peer"):
            trip = (a["device_id"], a["alarm_type"])
            a["again"] = trip in tripped
            tripped.add(trip)
        out["alarms"].append(a)
    # Reach over the incident's whole life, from the same rows: the stored
    # one is the last pass's, and a resolved incident's last pass is one room.
    names = {r["id"]: r["name"] for r in (await session.execute(text(
        "SELECT id::text AS id, name FROM room"))).mappings().all()}
    reach: dict[str, dict[str, Any]] = {}
    for a in out["alarms"]:
        if a["role"] in ("root", "peer"):
            continue
        rid = a.get("room_id") or ""
        r = reach.setdefault(rid, {"room_id": rid or None, "room_name": names.get(rid),
                                   "alarms": 0, "devices": set(), "severities": []})
        r["alarms"] += 1
        r["devices"].add(a["device_id"])
        r["severities"].append(a["severity"])
    if reach:
        out["evidence"] = {**(out.get("evidence") or {}), "by_room": sorted(
            ({"room_id": r["room_id"], "room_name": r["room_name"], "alarms": r["alarms"],
              "devices": len(r["devices"]), "worst": _worst(r["severities"])}
             for r in reach.values()),
            key=lambda r: (SEVERITY_RANK.get(r["worst"], 9), -r["alarms"]))}
    out.update(await _operator_view(session, incident_id, out))
    out["record"] = await _record(session, incident_id, out)
    out["findings"] = [dict(f) for f in (await session.execute(text("""
        SELECT f.id::text AS id, f.detector_id, det.name AS detector_name,
               f.device_id::text AS device_id, d.name AS device_name, f.state, f.summary,
               f.first_seen, f.last_seen, f.expected::float8 AS expected,
               f.observed::float8 AS observed, f.alarm_id::text AS alarm_id
          FROM anomaly_finding f JOIN device d ON d.id = f.device_id
          LEFT JOIN anomaly_detector det ON det.id = f.detector_id
         WHERE f.incident_id = CAST(:id AS uuid)
         ORDER BY f.first_seen
    """), {"id": incident_id})).mappings().all()]
    return out
