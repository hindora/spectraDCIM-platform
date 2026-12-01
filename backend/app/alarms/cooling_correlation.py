"""Cooling-chain correlation: one lost unit, one incident (docs/28 L5, docs/33 Phase 2).

`correlation.py` folds "cannot see it" alarms under a dead switch or feeder.
It deliberately never touches a temperature: a hot rack behind a dead switch
is still hot. This module handles the other cascade, where the rack is hot
BECAUSE something upstream stopped cooling it.

    chiller / tower / CHW pump        plant
      -> CRAH or CDU                  unit
        -> rack probe, room sensor    zone
          -> server, switch           IT

with the electrical feeder of a cooling machine above the machine (an MCC trip
stops a chiller; an MPP trip stops a CRAH). The physics of the chain runs that
way with lags of minutes: plant first, then CRAH supply, then rack inlet, then
server fans and CPUs (docs/28 "one chiller trip").

HOW THE GRAPH IS KNOWN, AND HOW WELL
- Plant to unit: not drawn. One chilled-water header per site serves every
  CRAH and CDU in it, which is how the modelled sites are built and how most
  single-plant enterprise sites are built. A multi-plant campus would need the
  CHW loop drawn; the `cooling` layer has no loop entity yet.
- Unit to rack, air side: by room. Every CRAH in a hall is taken to serve every
  rack in it. That is the room-level fallback docs/28 plans until the fitted
  rack-to-CRAH influence matrix exists (Phase 4). It says "Hall A cooling",
  not "CRAH-03's zone", and the evidence says so.
- CDU to server: drawn (cooling layer, cold-plate loops).
- Feeder to machine: drawn (power layer).

WHAT IS FOLDED
A symptom is folded (`is_symptom`) under a root only when the root is no less
severe. A consequence MORE severe than its cause - a CPU at its critical limit
under a MAJOR CRAH alarm - asks for a different action (shed load, not fix the
CRAH) and stays visible. It is still tied to the incident as a member, so the
console reads one story; it just keeps its own notification.

WHAT IS NOT A ROOT
- A maintenance-shelved alarm: planned work explains itself.
- A cooling machine in a room with an open fire alarm: the fire panel's
  interlock stops CRAHs on purpose (pre-discharge), and calling that a cooling
  fault would point the operator at the wrong system during a fire.
- Conditions that do not take cooling away: a dirty filter, a hunting valve,
  low delta-T, condensation risk. They are efficiency and maintenance faults,
  and an hours-old one would otherwise swallow every unrelated hot rack.

TIME
A root may start up to `LEAD_S` after its symptom (a rack probe can trip
before the CRAH's own alarm finishes its dwell) and up to `LAG_S` before it.
Past an hour the link is too weak to assert: a CRAH that has been down all
morning with the room holding fine is not why one rack went hot at lunch.

RELEASE
A symptom stays attributed to its root until the SYMPTOM clears. Fixing the
cause does not change what caused the alarm: a CPU still at its limit twenty
minutes after the chillers restarted is still hot because of the outage,
and the incident is over when its last consequence is, not when its root
is. (all-chillers, 2026-11-05: releasing what was still open ten minutes
after the root cleared left three network-room CPU alarms standing "on
their own", and the room correlator then opened "3 devices hot, no cooling
alarm" for the outage's tail.) The mark is removed when the symptom clears.

`RESTORE_HOLD_S` is the other direction: a root that cleared less than the
hold ago still ADOPTS new heat, because the water and air take minutes to
recover after a cause clears, and a rack probe that trips in that window
is that cause's, not a fresh root.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.integrations.config import SEVERITY_RANK

log = get_logger("alarms.cooling_correlation")

# --- tiers ------------------------------------------------------------------

TIER_RANK = {"server": 0, "zone": 1, "unit": 2, "plant": 3, "power": 4}

_PLANT = frozenset({"chiller", "cooling_tower", "pump", "valve"})
_UNIT = frozenset({"crah", "crac", "cdu", "in_row_cooler", "rdhx"})
#: Units that cool the room's air. A CDU is a unit too, but it cools the
#: cold plates on its own loop and nothing else, so it reaches a server only
#: through a drawn cooling edge, never by sharing a room.
_AIR_UNITS = frozenset({"crah", "crac", "in_row_cooler", "rdhx"})
_ZONE = frozenset({"sensor", "pdu"})
_IT = frozenset({"server", "switch", "oob_switch", "firewall", "router",
                 "load_balancer", "storage"})


def device_tier(device_type: str) -> str | None:
    if device_type in _PLANT:
        return "plant"
    if device_type in _UNIT:
        return "unit"
    if device_type in _ZONE:
        return "zone"
    if device_type in _IT:
        return "server"
    return None


# --- which alarms take part ---------------------------------------------------

#: Cooling conditions that do not remove cooling. See the module docstring.
NOT_A_CAPACITY_LOSS = frozenset({
    "cascade_incident",       # the correlator's own common alarm (analytics/correlator.py)
    "crah_filter_dirty", "cooling_filter_dirty", "crah_low_delta_t",
    "chiller_low_delta_t", "crah_valve_hunting", "valve_hunting",
    "chiller_short_cycling", "cdu_condensation_risk", "tower_basin_imbalance",
    "makeup_water_low", "humidity_high", "humidity_low", "humidity_critical",
})

#: Generic unit alarms that arrive without the cooling category: a CRAH's
#: summary alarm point, and "unit reports stopped".
_UNIT_GENERIC = frozenset({"equipment_alarm", "plant_unit_stopped", "supply_temp_high"})

#: A whole-machine electrical trip on the feeder of a cooling machine.
POWER_ROOT_TYPES = frozenset({"breaker_tripped", "switchgear_breaker_trip"})

#: What heat looks like downstream: a rack probe, a room sensor, a CPU.
THERMAL_SYMPTOMS = frozenset({
    "ambient_temp_high", "ambient_temp_critical",
    "sensor_ambient_temp_high", "sensor_ambient_temp_critical",
    "sensor_mid_temp_high", "sensor_outlet_temp_high", "pdu_temp_high",
    "inlet_rate_of_change", "cpu_temp_high", "cpu_temp_critical",
    # a server's own inlet sensor (Redfish/IPMI), the densest signal there is
    "inlet_temp_high", "inlet_temp_critical",
})

#: The same, by what was measured: an operator's own rule on these metrics
#: is a heat alarm whatever it was named.
THERMAL_METRICS = frozenset({"inlet_temperature", "ambient_temperature",
                             "cpu_temperature", "exhaust_temperature"})


def is_thermal(alarm_type: str, metric_key: str | None = None) -> bool:
    return alarm_type in THERMAL_SYMPTOMS or (metric_key or "") in THERMAL_METRICS


#: What the air's moisture reads when a room heats: relative humidity falls
#: as the same air warms, and the dew point drifts once the coils stop
#: condensing. Never a cause (NOT_A_CAPACITY_LOSS) and never a consequence on
#: its own - only where the same room is already hot because of a root, see
#: `humidity_root`. Low humidity in a room that is not hot is a humidifier
#: fault and belongs to nothing upstream.
HUMIDITY_SYMPTOMS = frozenset({
    "humidity_low", "humidity_high", "humidity_critical", "humidity_alert",
    "dew_point_high", "dew_point_critical", "dew_point_low", "dew_point_alert",
    "sensor_low_humidity", "sensor_high_humidity", "sensor_critical_humidity",
    "pdu_humidity_high",
})
HUMIDITY_METRICS = frozenset({"relative_humidity", "dew_point"})


def is_humidity(alarm_type: str, metric_key: str | None = None) -> bool:
    return alarm_type in HUMIDITY_SYMPTOMS or (metric_key or "") in HUMIDITY_METRICS


_COOLING_PREFIXES = ("crah_", "crac_", "chiller_", "cdu_", "cooling_", "tower_",
                     "pump_", "valve_", "plant_")


def _is_cooling_condition(alarm_type: str, category: str | None) -> bool:
    if alarm_type in NOT_A_CAPACITY_LOSS:
        return False
    return (category == "cooling" or alarm_type in _UNIT_GENERIC
            or alarm_type.startswith(_COOLING_PREFIXES))


def root_eligible(alarm_type: str, category: str | None, tier: str,
                  instance: str = "") -> bool:
    """Can this alarm, on a device acting at `tier`, explain heat below it?"""
    if tier == "power":
        return alarm_type in POWER_ROOT_TYPES and not instance
    if tier in ("plant", "unit"):
        return _is_cooling_condition(alarm_type, category)
    return False


def symptom_eligible(alarm_type: str, category: str | None, tier: str | None,
                     metric_key: str | None = None) -> bool:
    """Can this alarm be the consequence of something upstream?"""
    if tier in ("server", "zone"):
        return is_thermal(alarm_type, metric_key)
    if tier in ("unit", "plant"):
        # A CRAH discharging warm because the chiller tripped; a chiller
        # stopped because its MCC tripped.
        return _is_cooling_condition(alarm_type, category)
    return False


def might_take_part(alarm_type: str, category: str | None,
                    metric_key: str | None = None) -> bool:
    """A check on the name alone, so the raise path pays nothing for the rest.

    A trap-raised alarm arrives without its category (the device's role
    decides it later), hence the name prefixes.
    """
    return is_thermal(alarm_type, metric_key) or _is_cooling_condition(alarm_type, category)


LEAD_S = 600          # a root may start this long after its symptom
LAG_S = 3600          # ...and no more than this long before it
RESTORE_HOLD_S = 600  # a cleared root still adopts new heat for this long
#: How long after its cause cleared, with the room's air back to normal, a
#: condition still open stops being that cause's consequence (operator's
#: figure, 2026-11-27). See `let_go`.
STANDS_ALONE_S = 1800

#: The air itself: what says a room is still hot. `cpu_temp_high` is a heat
#: symptom too, but it is the thing being judged here, not the evidence.
AIR_TYPES = frozenset({
    "ambient_temp_high", "ambient_temp_critical", "sensor_ambient_temp_high",
    "sensor_ambient_temp_critical", "sensor_mid_temp_high", "sensor_outlet_temp_high",
    "pdu_temp_high", "inlet_rate_of_change", "inlet_temp_high", "inlet_temp_critical"})
AIR_METRICS = frozenset({"inlet_temperature", "ambient_temperature"})


# --- the graph ----------------------------------------------------------------

@dataclass
class Node:
    id: str
    name: str
    device_type: str
    room_id: str | None
    datacenter_id: str | None

    @property
    def tier(self) -> str | None:
        return device_tier(self.device_type)


@dataclass
class CoolingGraph:
    nodes: dict[str, Node]
    #: cooling-layer neighbours in either direction (the layer's loops are
    #: drawn both ways, so direction is taken from the tier, not the edge)
    cooling_nbrs: dict[str, set[str]] = field(default_factory=dict)
    #: cooling-layer upstream (a side) - used only between plant machines
    cooling_up: dict[str, set[str]] = field(default_factory=dict)
    #: power-layer feeders of each load
    feeders: dict[str, set[str]] = field(default_factory=dict)
    room_units: dict[str, list[str]] = field(default_factory=dict)
    dc_plant: dict[str, list[str]] = field(default_factory=dict)
    _memo: dict[str, dict[str, str]] = field(default_factory=dict)

    @classmethod
    def build(cls, devices: list[dict[str, Any]], cooling: list[tuple[str, str]],
              power: list[tuple[str, str]]) -> CoolingGraph:
        nodes = {d["id"]: Node(d["id"], d["name"], d["device_type"], d.get("room_id"),
                               d.get("datacenter_id")) for d in devices}
        g = cls(nodes)
        for a, b in cooling:
            if a in nodes and b in nodes:
                g.cooling_nbrs.setdefault(a, set()).add(b)
                g.cooling_nbrs.setdefault(b, set()).add(a)
                g.cooling_up.setdefault(b, set()).add(a)
        for a, b in power:
            if a in nodes and b in nodes:
                g.feeders.setdefault(b, set()).add(a)
        for n in nodes.values():
            if n.device_type in _AIR_UNITS and n.room_id:
                g.room_units.setdefault(n.room_id, []).append(n.id)
            if n.tier == "plant" and n.datacenter_id:
                g.dc_plant.setdefault(n.datacenter_id, []).append(n.id)
        return g

    def ancestors(self, device_id: str) -> dict[str, str]:
        """Every device upstream on the cooling chain -> the tier it acts at."""
        hit = self._memo.get(device_id)
        if hit is not None:
            return hit
        out: dict[str, str] = {}
        n = self.nodes.get(device_id)
        tier = n.tier if n else None
        if n is None or tier is None:
            self._memo[device_id] = out
            return out

        def add(dev: str, at: str) -> None:
            if dev != device_id and TIER_RANK[at] > TIER_RANK.get(out.get(dev, "server"), -1):
                out[dev] = at

        def unit_up(unit: str) -> None:
            u = self.nodes[unit]
            for p in self.dc_plant.get(u.datacenter_id or "", ()):
                add(p, "plant")
            for f in self.feeders.get(unit, ()):
                add(f, "power")

        def plant_up(plant: str) -> None:
            for f in self.feeders.get(plant, ()):
                add(f, "power")

        if tier in ("server", "zone"):
            explicit = [m for m in self.cooling_nbrs.get(device_id, ())
                        if self.nodes[m].tier in ("unit", "plant")]
            units = list(explicit)
            # Air: every unit in the room, unless this is a unit's own
            # instrument (a CRAH's supply probe, a chiller's CHW sensor).
            if tier == "server" or not explicit:
                units += self.room_units.get(n.room_id or "", [])
            for u in units:
                at = self.nodes[u].tier or "unit"
                add(u, at)
                if at == "unit":
                    unit_up(u)
                else:
                    plant_up(u)
            if not units:
                # A room with no modelled cooling of its own is cooled by the
                # site's plant through something not drawn.
                for p in self.dc_plant.get(n.datacenter_id or "", ()):
                    add(p, "plant")
        elif tier == "unit":
            unit_up(device_id)
        elif tier == "plant":
            plant_up(device_id)
            # Within the plant, only what feeds this machine directly: a
            # tower ahead of its chiller. The loop is drawn round in a circle,
            # so walking further would make every machine its own ancestor.
            for m in self.cooling_up.get(device_id, ()):
                if self.nodes[m].tier == "plant":
                    add(m, "plant")
                    plant_up(m)
        self._memo[device_id] = out
        return out


# --- choosing a root ------------------------------------------------------------

def _ts(v: Any) -> float:
    return v.timestamp() if isinstance(v, datetime) else float(v)


#: Readings that say a plant machine was doing work, and the least of each
#: that counts as working. A chiller compressing; water moving through it.
DUTY_METRICS: dict[str, float] = {"compressor_load_pct": 1.0, "water_flow": 0.5}
#: How far before its alarm a machine is asked "were you running?". Before,
#: because a tripped machine reads zero from the moment it trips.
DUTY_LOOKBACK_S = 900

#: (device id, alarm onset) -> was it working. What was true before an alarm
#: does not change afterwards, and the raise path asks once per hot server.
_DUTY: dict[tuple[str, str], bool | None] = {}
_DUTY_MAX = 4000


async def duty_before(session: AsyncSession,
                      onsets: dict[str, Any]) -> dict[str, bool]:
    """For each device, whether it was working in the quarter hour before the
    given moment (its alarm's onset). A device with no such reading in that
    window is absent from the answer: unknown, which is not "idle".

    Three chillers alarming inside ten seconds are ordered by which the poller
    reached first. Two of them were on standby, stopped, with still water at
    their sensors; the third was carrying the site. The cause is the one that
    was working (CHL3-DC2-CP, 2026-11-30: named the cause of an incident it
    took no part in, in 10 of 14 chiller incidents that fortnight).
    """
    out: dict[str, bool] = {}
    ask: dict[str, Any] = {}
    for dev, at in onsets.items():
        key = (dev, at.isoformat() if hasattr(at, "isoformat") else str(at))
        if key in _DUTY:
            if _DUTY[key] is not None:
                out[dev] = bool(_DUTY[key])
        else:
            ask[dev] = at
    if not ask:
        return out
    rows = (await session.execute(text("""
        WITH c AS (
            SELECT unnest(CAST(:devs AS uuid[])) AS device_id,
                   unnest(CAST(:ats AS timestamptz[])) AS at
        )
        SELECT c.device_id::text AS device_id, m.key, max(t.value) AS peak
          FROM c
          JOIN telemetry_sample t ON t.device_id = c.device_id
               AND t.ts >= c.at - make_interval(secs => :back) AND t.ts < c.at
          JOIN metric m ON m.id = t.metric_id AND m.key = ANY(:keys)
         GROUP BY 1, 2
    """), {"devs": list(ask), "ats": list(ask.values()), "back": DUTY_LOOKBACK_S,
           "keys": list(DUTY_METRICS)})).mappings().all()
    seen: dict[str, bool] = {}
    for r in rows:
        working = r["peak"] is not None and float(r["peak"]) >= DUTY_METRICS[r["key"]]
        seen[r["device_id"]] = seen.get(r["device_id"], False) or working
    if len(_DUTY) > _DUTY_MAX:
        _DUTY.clear()
    for dev, at in ask.items():
        key = (dev, at.isoformat() if hasattr(at, "isoformat") else str(at))
        _DUTY[key] = seen.get(dev)
        if dev in seen:
            out[dev] = seen[dev]
    return out


async def idle_plant(session: AsyncSession, graph: CoolingGraph,
                     alarms: list[dict[str, Any]]) -> frozenset[str]:
    """Plant machines among `alarms` KNOWN not to have been working before
    their alarm. Empty when there is nothing to choose between: one plant
    machine, or none known to have been working - an idle machine is only
    passed over for one that was not."""
    onsets: dict[str, Any] = {}
    for a in alarms:
        node = graph.nodes.get(a["device_id"])
        if node is None or node.tier != "plant":
            continue
        at = a["first_seen"]
        if a["device_id"] not in onsets or _ts(at) < _ts(onsets[a["device_id"]]):
            onsets[a["device_id"]] = at
    if len(onsets) < 2:
        return frozenset()
    duty = await duty_before(session, onsets)
    if not any(duty.values()):
        return frozenset()
    return frozenset(d for d, on in duty.items() if on is False)


def pick_root(graph: CoolingGraph, symptom: dict[str, Any],
              open_alarms: list[dict[str, Any]],
              fire_rooms: frozenset[str] = frozenset(),
              representatives: dict[tuple[str, str, str], str] | None = None,
              idle: frozenset[str] = frozenset(),
              ) -> dict[str, Any] | None:
    """The alarm upstream of `symptom` that best explains it, or None.

    `open_alarms` are visible open alarms (not symptoms, not shelved). The
    highest tier wins - a chiller trip explains a CRAH's warm discharge, which
    explains the rack - then a machine that was working over one in `idle`
    (known to have been stopped before its alarm: a standby that also alarmed
    took no cooling away), then the earliest onset, then the id for a stable
    tie.
    `representatives` maps (root id, alarm type) to the one visible alarm
    already speaking for that kind of consequence. The returned dict gains
    `tier`, `suppress` and `representative`.
    """
    sym_dev = symptom["device_id"]
    node = graph.nodes.get(sym_dev)
    if node is None or not symptom_eligible(symptom["alarm_type"], symptom.get("category"),
                                            node.tier, symptom.get("metric_key")):
        return None
    anc = graph.ancestors(sym_dev)
    if not anc:
        return None
    t_sym = _ts(symptom["first_seen"])
    own_rank = TIER_RANK[node.tier or "server"]
    best: tuple | None = None
    for a in open_alarms:
        at = anc.get(a["device_id"])
        if at is None or a["id"] == symptom["id"]:
            continue
        # Same tier is allowed only inside the plant, along a drawn edge (a
        # tower ahead of its chiller). Anywhere else peers are not causes.
        if TIER_RANK[at] < own_rank or (TIER_RANK[at] == own_rank and at != "plant"):
            continue
        if not root_eligible(a["alarm_type"], a.get("category"), at, a.get("instance") or ""):
            continue
        root_node = graph.nodes.get(a["device_id"])
        if root_node and at in ("unit", "plant") and root_node.room_id in fire_rooms:
            continue
        t_root = _ts(a["first_seen"])
        # The hour runs from the root's latest consequence, not its start. A
        # cause that is still producing heat is not "down all morning with
        # the room holding fine": all-chillers, 2026-11-26, an hour in, every
        # new hot CPU fell outside the window and read as unrelated, and the
        # room rule was minutes from calling it "no cooling alarm".
        t_live = max(t_root, _ts(a["last_tied"])) if a.get("last_tied") else t_root
        if not (t_sym - LAG_S <= t_live and t_root <= t_sym + LEAD_S):
            continue
        # An open root before a recently cleared one of the same tier.
        key = (-TIER_RANK[at], 1 if a.get("cleared") else 0,
               1 if a["device_id"] in idle else 0, t_root, a["id"])
        if best is None or key < best[0]:
            best = (key, a, at)
    if best is None:
        return None
    _, root, at = best
    # A consequence worse than its cause stays visible - ONE of each kind PER
    # ROOM. Ninety servers at critical inlet in one hall are one condition
    # asking one action of the people in that hall (restore its cooling, shed
    # its load): the first says it and the rest fold under the cause. Per
    # room, not per site: ISA-18.2 keeps a suppression group inside one area,
    # and a site-wide plant failure that showed Hall B's critical servers only
    # as "the same as Hall A's" told Hall B nothing (all-chillers, 2026-11-04).
    #
    # A cause that has CLEARED speaks for nothing: its consequences say it
    # themselves, or a plant that is still down reads as no lines at all.
    worse = (SEVERITY_RANK.get(symptom["severity"], 9)
             < SEVERITY_RANK.get(root["severity"], 9)) or bool(root.get("cleared"))
    rep = (representatives or {}).get(rep_key(root["id"], node.room_id, symptom["alarm_type"]))
    suppress = not worse or (rep is not None and rep != symptom["id"])
    return {**root, "tier": at, "suppress": suppress,
            "representative": worse and not suppress,
            "device_name": graph.nodes[root["device_id"]].name}


def humidity_root(graph: CoolingGraph, alarm: dict[str, Any],
                  room_heat: dict[str, dict[str, int]],
                  roots: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    """The root a humidity alarm follows, or None.

    `room_heat` is room -> {root alarm id: heat alarms in that room tied to
    it}; `roots` are the candidate roots by id (open, or cleared inside the
    hold). A rack or room sensor's humidity alarm follows a root only when
    its own room is already hot because of that root - the heat is what moved
    the reading - and only when it did not start before the root could have
    caused it. The root with the most heat in the room wins.

    all-chillers, 2026-11-26: 24 `humidity_low` and 24 `dew_point_high` stood
    on their own beside 804 folded heat alarms, so "what here is NOT the
    incident" read 48 where the answer was none.

    Folded only when it is an ALERT. ISA-18.2 suppresses a condition by
    design when it asks for the same response as its cause, and an
    informational humidity drift in a hall that is heating up asks for
    nothing but the cooling back. A humidity ALARM can ask for something
    else - condensation when chilled water returns onto warm, wet air; static
    at the dry end - so it is tied to the incident (under a cause, counted
    there) and stays on the console and in the notifications. docs/40 s8.
    """
    node = graph.nodes.get(alarm["device_id"])
    if node is None or node.tier != "zone" or not node.room_id:
        return None
    if not is_humidity(alarm["alarm_type"], alarm.get("metric_key")):
        return None
    tied = room_heat.get(node.room_id)
    if not tied:
        return None
    anc = graph.ancestors(alarm["device_id"])
    t_alarm = _ts(alarm["first_seen"])
    for root_id in sorted(tied, key=lambda r: (-tied[r], r)):
        root = roots.get(root_id)
        if root is None:
            continue
        at = anc.get(root["device_id"])
        if at is None:
            continue
        if t_alarm < _ts(root["first_seen"]) - LEAD_S:
            continue
        fold = alarm.get("response_class") != "alarm" and not root.get("cleared")
        return {**root, "tier": at, "suppress": fold, "representative": False,
                "device_name": graph.nodes[root["device_id"]].name}
    return None


# --- database -----------------------------------------------------------------

_GRAPH: tuple[float, CoolingGraph] | None = None
GRAPH_TTL_S = 300.0


def reset_graph() -> None:
    global _GRAPH
    _GRAPH = None


async def graph_knowing(session: AsyncSession, device_ids) -> CoolingGraph:
    """The graph, rebuilt now if it does not know one of these devices.

    The cache is five minutes old at worst, and an import adds devices: until
    the next rebuild a new CRAH's alarms correlated with nothing and its
    incident was titled with its id (network-room CRAHs, 2026-11-26). An
    unknown id is the signal that the cache is behind; one rebuild answers it,
    and an id still unknown after that is a device the graph excludes.
    """
    graph = await load_graph(session)
    if any(d and d not in graph.nodes for d in device_ids):
        reset_graph()
        graph = await load_graph(session)
    return graph


async def load_graph(session: AsyncSession) -> CoolingGraph:
    """The cooling graph, rebuilt at most every five minutes per process.

    A topology upload changes it; five minutes late is fine for a grouping
    decision, and rebuilding per alarm would cost three queries on the
    ingest path.
    """
    global _GRAPH
    now = time.monotonic()
    if _GRAPH is not None and now - _GRAPH[0] < GRAPH_TTL_S:
        return _GRAPH[1]
    devices = (await session.execute(text("""
        SELECT d.id::text AS id, d.name, d.device_type::text AS device_type,
               d.room_id::text AS room_id, r.datacenter_id::text AS datacenter_id
          FROM device d LEFT JOIN room r ON r.id = d.room_id
         WHERE d.decommissioned_at IS NULL
    """))).mappings().all()
    edges = (await session.execute(text("""
        SELECT layer::text AS layer, a_device_id::text AS a, b_device_id::text AS b
          FROM connection
         WHERE layer IN ('cooling', 'power')
    """))).mappings().all()
    g = CoolingGraph.build([dict(d) for d in devices],
                           [(e["a"], e["b"]) for e in edges if e["layer"] == "cooling"],
                           [(e["a"], e["b"]) for e in edges if e["layer"] == "power"])
    _GRAPH = (now, g)
    return g


_OPEN_VISIBLE = """
    SELECT a.id::text AS id, a.device_id::text AS device_id, a.alarm_type,
           a.instance, a.category, a.metric_key, a.severity::text AS severity, a.first_seen,
           a.response_class,
           (coalesce(a.attributes, '{}'::jsonb) ? 'l5') AS tied
      FROM alarm a
     WHERE a.state <> 'CLEARED' AND NOT a.is_symptom
       AND a.shelved_by_window IS NULL
"""

#: Roots that cleared inside the hold: still the cause of new heat.
#:
#: all-chillers, 2026-11-04: each chiller's "stopped" alarm cleared about two
#: minutes after it was raised, as the sequencer called the next machine, and
#: its chilled-water-high alarm moved with the lead. A rack probe that tripped
#: in one of those gaps found no open plant root and opened a "no cooling
#: alarm" room incident while the chilled water stood at 19 C. The water and
#: air take minutes to recover after a cause clears - the same physics as the
#: release hold - so a cause cleared less than the hold ago still explains
#: what is heating now. It ranks below an open root of the same tier.
_RECENT_ROOTS = """
    SELECT a.id::text AS id, a.device_id::text AS device_id, a.alarm_type,
           a.instance, a.category, a.metric_key, a.severity::text AS severity, a.first_seen,
           true AS cleared
      FROM alarm a
     WHERE a.state = 'CLEARED' AND NOT a.is_symptom AND a.shelved_by_window IS NULL
       AND a.cleared_at > now() - make_interval(secs => :hold)
"""


_LAST_TIED = """
    SELECT a.attributes->'l5'->>'root' AS root, max(a.first_seen) AS last_tied
      FROM alarm a
     WHERE a.state <> 'CLEARED' AND a.attributes ? 'l5'
     GROUP BY 1
"""


async def with_last_tied(session: AsyncSession,
                         candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each candidate root, with when the latest consequence still open under
    it began (`last_tied`), for the window in `pick_root`."""
    last = {r["root"]: r["last_tied"]
            for r in (await session.execute(text(_LAST_TIED))).mappings().all()}
    for c in candidates:
        c["last_tied"] = last.get(c["id"])
    return candidates


async def recent_roots(session: AsyncSession, devices: list[str] | None = None,
                       hold: int = RESTORE_HOLD_S) -> list[dict[str, Any]]:
    q = _RECENT_ROOTS + (" AND a.device_id = ANY(CAST(:devs AS uuid[]))" if devices else "")
    p: dict[str, Any] = {"hold": hold}
    if devices:
        p["devs"] = devices
    return [dict(r) for r in (await session.execute(text(q), p)).mappings().all()]


#: The visible alarm already speaking for each kind of consequence of a root,
#: in each room.
_REPRESENTATIVES = """
    SELECT a.attributes->'l5'->>'root' AS root, a.alarm_type, a.id::text AS id,
           d.room_id::text AS room_id, a.first_seen
      FROM alarm a JOIN device d ON d.id = a.device_id
     WHERE a.state <> 'CLEARED' AND NOT a.is_symptom AND a.attributes ? 'l5'
     ORDER BY a.first_seen
"""


def rep_key(root_id: str, room_id: str | None, alarm_type: str) -> tuple[str, str, str]:
    return (root_id, room_id or "", alarm_type)


async def representatives(session: AsyncSession) -> dict[tuple[str, str, str], str]:
    rows = (await session.execute(text(_REPRESENTATIVES))).mappings().all()
    out: dict[tuple[str, str, str], str] = {}
    for r in rows:
        out.setdefault(rep_key(r["root"], r["room_id"], r["alarm_type"]), r["id"])
    return out


async def fire_rooms(session: AsyncSession) -> frozenset[str]:
    rows = (await session.execute(text("""
        SELECT DISTINCT d.room_id::text
          FROM alarm a JOIN device d ON d.id = a.device_id
         WHERE a.state <> 'CLEARED' AND a.category = 'fire' AND d.room_id IS NOT NULL
    """))).scalars().all()
    return frozenset(rows)


async def mark(session: AsyncSession, *, alarm_id: str, root: dict[str, Any],
               now: datetime | None = None) -> None:
    """Tie an alarm to its cooling root; fold it only when `suppress`.

    The root's incident comes with it. The correlator stamps membership once
    a minute (analytics/correlator.py); without this a consequence that stays
    visible reads as standing on its own until the next pass.

    Whether the ROOT is open or not: a cause cleared inside the hold still
    explains new heat, and its incident is still open. Asking for an open
    root left every alarm raised in the minute after the chillers cleared
    folded beneath the cleared chiller alarm and in no incident, and the
    panel listed them as a cause of their own (all-chillers, 2026-11-26).
    """
    await session.execute(text("""
        UPDATE alarm
           SET is_symptom = is_symptom OR CAST(:sup AS boolean),
               incident_id = COALESCE(
                   (SELECT r.incident_id FROM alarm r
                      JOIN anomaly_incident i ON i.id = r.incident_id AND i.state = 'open'
                     WHERE r.id = CAST(:root AS uuid)),
                   incident_id),
               root_cause_alarm_id = CASE WHEN CAST(:sup AS boolean)
                                          THEN CAST(:root AS uuid)
                                          ELSE root_cause_alarm_id END,
               attributes = coalesce(attributes, '{}'::jsonb) || jsonb_build_object(
                   'l5', jsonb_build_object('root', CAST(:root AS text),
                                            'tier', CAST(:tier AS text),
                                            'suppressed', CAST(:sup AS boolean),
                                            'at', CAST(:at AS text)))
         WHERE id = CAST(:id AS uuid)
    """), {"id": alarm_id, "root": root["id"], "tier": root["tier"],
          "sup": bool(root["suppress"]),
          "at": (now or datetime.now(UTC)).isoformat()})


async def correlate(session: AsyncSession, *, alarm: dict[str, Any], device_id: str,
                    alarm_type: str) -> dict[str, Any] | None:
    """On the raise path: everything the once-a-minute sweep would decide for
    this alarm, decided now.

    The sweep ties a humidity alarm to the heat in its room, and puts a later
    cooling condition on a machine already in an incident into that incident.
    Done only there, each of those alarms stood on the panel as a condition of
    its own for up to a minute before folding in (all-chillers scenario,
    2026-11-26: a chiller's HighCHWSupply for 66 s, twelve dew-point alarms
    for 32 s each). Heat first, as before; then humidity; then the incident a
    cooling condition belongs to.
    """
    root = await _correlate_heat(session, alarm=alarm, device_id=device_id,
                                 alarm_type=alarm_type)
    if root is not None:
        return root
    metric_key = alarm.get("metric_key")
    if is_humidity(alarm_type, metric_key):
        return await _correlate_humidity(session, alarm=alarm, device_id=device_id,
                                         alarm_type=alarm_type)
    if _is_cooling_condition(alarm_type, alarm.get("category")):
        await join_open_incident(session, alarm_id=alarm["id"], device_id=device_id)
    return None


async def _correlate_humidity(session: AsyncSession, *, alarm: dict[str, Any],
                              device_id: str, alarm_type: str) -> dict[str, Any] | None:
    """`humidity_root` for one alarm, with its own room's heat read now."""
    graph = await graph_knowing(session, [device_id])
    node = graph.nodes.get(device_id)
    if node is None or node.tier != "zone" or not node.room_id:
        return None
    heat = (await session.execute(text("""
        SELECT a.attributes->'l5'->>'root' AS root, count(*) AS n
          FROM alarm a JOIN device d ON d.id = a.device_id
         WHERE a.state <> 'CLEARED' AND a.attributes ? 'l5'
           AND d.room_id = CAST(:room AS uuid)
           AND (a.alarm_type = ANY(:types) OR a.metric_key = ANY(:metrics))
         GROUP BY 1
    """), {"room": node.room_id, "types": sorted(THERMAL_SYMPTOMS),
          "metrics": sorted(THERMAL_METRICS)})).mappings().all()
    if not heat:
        return None
    room_heat = {node.room_id: {r["root"]: int(r["n"]) for r in heat if r["root"]}}
    roots = {r["id"]: dict(r) for r in (await session.execute(text("""
        SELECT id::text AS id, device_id::text AS device_id, alarm_type, instance,
               category, metric_key, severity::text AS severity, first_seen,
               (state = 'CLEARED') AS cleared
          FROM alarm WHERE id = ANY(CAST(:ids AS uuid[]))
    """), {"ids": sorted(room_heat[node.room_id])})).mappings().all()}
    sym = {"id": alarm["id"], "device_id": device_id, "alarm_type": alarm_type,
           "metric_key": alarm.get("metric_key"), "severity": alarm["severity"],
           "response_class": alarm.get("response_class"),
           "first_seen": alarm.get("first_seen") or datetime.now(UTC)}
    root = humidity_root(graph, sym, room_heat, roots)
    if root is None:
        return None
    await mark(session, alarm_id=alarm["id"], root=root)
    return {**root, "layer": "cooling"}


async def join_open_incident(session: AsyncSession, *, alarm_id: str,
                             device_id: str) -> str | None:
    """Put a cooling condition into the open incident its machine is part of.

    The same machine already has an alarm in an open incident (a chiller's
    HighCHWSupply after its HighPressure), or the machine is plant at a site
    whose plant incident is open (a standby chiller called and tripping).
    The sweep would add it a minute later (analytics/correlator.py,
    `same_event_alarms`); this is that decision, made when the alarm arrives.
    """
    graph = await graph_knowing(session, [device_id])
    node = graph.nodes.get(device_id)
    if node is None or node.tier not in ("plant", "unit"):
        return None
    inc = await session.scalar(text("""
        SELECT a.incident_id::text
          FROM alarm a JOIN anomaly_incident i ON i.id = a.incident_id AND i.state = 'open'
         WHERE a.device_id = CAST(:dev AS uuid) AND a.state <> 'CLEARED'
           AND a.id <> CAST(:id AS uuid)
         LIMIT 1
    """), {"dev": device_id, "id": alarm_id})
    if inc is None and node.tier == "plant" and node.datacenter_id:
        inc = await session.scalar(text("""
            SELECT id::text FROM anomaly_incident
             WHERE state = 'open' AND tier = 'plant'
               AND datacenter_id = CAST(:dc AS uuid)
             ORDER BY opened_at LIMIT 1
        """), {"dc": node.datacenter_id})
    if inc is None:
        return None
    await session.execute(text("""
        UPDATE alarm SET incident_id = CAST(:inc AS uuid), incident_lead = false
         WHERE id = CAST(:id AS uuid) AND incident_id IS NULL
    """), {"inc": inc, "id": alarm_id})
    return inc


async def _correlate_heat(session: AsyncSession, *, alarm: dict[str, Any], device_id: str,
                          alarm_type: str) -> dict[str, Any] | None:
    """On the raise path: is this new alarm the consequence of a cooling root?

    Cheap for everything that is not a cooling or thermal alarm: the type is
    checked against two small sets before anything touches the database.
    Returns the root (with `layer`, `device_name`, `suppress`) or None.
    """
    metric_key = alarm.get("metric_key")
    if not might_take_part(alarm_type, alarm.get("category"), metric_key):
        return None
    graph = await graph_knowing(session, [device_id])
    node = graph.nodes.get(device_id)
    if node is None or node.tier is None:
        return None
    if node.tier in ("server", "zone") and not is_thermal(alarm_type, metric_key):
        return None
    category = alarm.get("category")
    if category is None and node.tier in ("unit", "plant"):
        category = await session.scalar(text(
            "SELECT category FROM alarm WHERE id = CAST(:id AS uuid)"), {"id": alarm["id"]})
    if not symptom_eligible(alarm_type, category, node.tier, metric_key):
        return None
    anc = graph.ancestors(device_id)
    if not anc:
        return None
    rows = (await session.execute(text(_OPEN_VISIBLE + """
       AND a.device_id = ANY(CAST(:devs AS uuid[]))
    """), {"devs": list(anc)})).mappings().all()
    rows = await with_last_tied(
        session, [dict(r) for r in rows] + await recent_roots(session, list(anc)))
    sym = {"id": alarm["id"], "device_id": device_id, "alarm_type": alarm_type,
           "category": category, "metric_key": metric_key, "severity": alarm["severity"],
           "first_seen": alarm.get("first_seen") or datetime.now(UTC)}
    root = pick_root(graph, sym, rows, await fire_rooms(session),
                     await representatives(session),
                     await idle_plant(session, graph, rows))
    if root is None:
        return None
    await mark(session, alarm_id=alarm["id"], root=root)
    return {**root, "layer": "cooling"}


_LET_GO = """
    SELECT s.id::text AS id, s.device_id::text AS device_id, s.severity::text AS severity,
           extract(epoch FROM (now() - r.cleared_at)) AS since_s,
           -- Another cause open on the same machine, standing on its own and
           -- in no incident: the worst of them, then the oldest.
           (SELECT c.id::text FROM alarm c
             WHERE c.device_id = s.device_id AND c.id <> s.id
               AND c.state <> 'CLEARED' AND NOT c.is_symptom
               AND NOT (coalesce(c.attributes, '{}'::jsonb) ? 'l5')
               AND c.shelved_reason IS NULL AND c.alarm_type <> 'cascade_incident'
             ORDER BY CASE c.severity::text WHEN 'CRITICAL' THEN 0 WHEN 'MAJOR' THEN 1
                           WHEN 'MINOR' THEN 2 WHEN 'WARNING' THEN 3 ELSE 4 END,
                      c.first_seen, c.id
             LIMIT 1) AS other
      FROM alarm s
      JOIN alarm r  ON r.id = CAST(s.attributes->'l5'->>'root' AS uuid)
      JOIN device d ON d.id = s.device_id
     WHERE s.state <> 'CLEARED' AND s.attributes ? 'l5'
       -- Its cause has cleared, and has been clear longer than the hold in
       -- which a cleared root still adopts new heat - or this would be let
       -- go and taken straight back.
       AND r.state = 'CLEARED'
       AND r.cleared_at < now() - make_interval(secs => :hold_s)
       -- And the room has cooled: no air-temperature alarm of any incident is
       -- still open in it. While the air is hot, heat is still the cause.
       AND NOT EXISTS (
           SELECT 1 FROM alarm h JOIN device hd ON hd.id = h.device_id
            WHERE hd.room_id = d.room_id AND h.state <> 'CLEARED' AND h.attributes ? 'l5'
              AND (h.alarm_type = ANY(:air_types) OR h.metric_key = ANY(:air_metrics)))
"""


async def let_go(session: AsyncSession) -> dict[str, int]:
    """Release what an incident no longer explains.

    A condition joins an incident when it is raised and, by design, keeps the
    tie until it clears: its cause clearing does not change what caused it.
    That holds while the heat is still there. It stops holding once the cause
    has cleared AND the room's air is back to normal AND the condition is
    still open - then something else is keeping it open, and an incident that
    has finished is being held on the console by somebody else's fault.

    all-chillers, 2026-11-27: SRV17's CPU temperature rose past 85 C on lost
    cooling plus an injected CPU saturation. Cooling came back, the inlet
    returned to 23 C, and the CPU sat at 80.7 C on the saturation alone - above
    the 80 C clear point - holding the DC1 incident open on one alert.

    Two rules, both only after the hold and only in a cooled room:

    * the machine has another cause of its own open (in no incident, not a
      symptom): the condition is folded under THAT, at once. It is explained,
      by something else.
    * otherwise, after STANDS_ALONE_S: it stands on its own.

    ISA-18.2 does not describe incidents, but it does say suppression must end
    when the state that justified it does, and that no alarm needing its own
    response may stay hidden under another: this is that, for a fold.
    """
    from app.repositories import alarms as repo_alarms  # late: repositories import this module

    rows = (await session.execute(text(_LET_GO), {
        "hold_s": RESTORE_HOLD_S, "air_types": sorted(AIR_TYPES),
        "air_metrics": sorted(AIR_METRICS)})).mappings().all()
    moved = alone = 0
    stamp = datetime.now(UTC).isoformat()
    for a in rows:
        if a["other"]:
            await session.execute(text("""
                UPDATE alarm SET is_symptom = true,
                       root_cause_alarm_id = CAST(:root AS uuid), incident_id = NULL,
                       incident_lead = false,
                       -- Where it was, and when and to what it went: the
                       -- incident's history keeps it (migration 0139).
                       released_from_incident = incident_id,
                       attributes = (attributes - 'l5') || jsonb_build_object('l5_was',
                           jsonb_build_object('at', CAST(:at AS text), 'to', CAST(:to AS text)))
                 WHERE id = CAST(:id AS uuid)"""),
                {"id": a["id"], "root": a["other"], "to": a["other"], "at": stamp})
            detail = {"reason": "its incident has recovered and the room has cooled; "
                                "this device has a cause of its own", "root": a["other"]}
            moved += 1
        elif float(a["since_s"]) >= STANDS_ALONE_S:
            await session.execute(text("""
                UPDATE alarm SET is_symptom = false, root_cause_alarm_id = NULL,
                       incident_id = NULL, incident_lead = false,
                       released_from_incident = incident_id,
                       attributes = (attributes - 'l5') || jsonb_build_object('l5_was',
                           jsonb_build_object('at', CAST(:at AS text), 'to', CAST(:to AS text)))
                 WHERE id = CAST(:id AS uuid)"""), {"id": a["id"], "to": None, "at": stamp})
            detail = {"reason": f"its cause cleared {int(float(a['since_s']) // 60)} min ago "
                                "and the room has cooled; it stands on its own"}
            alone += 1
        else:
            continue
        await repo_alarms.record_history(
            session, alarm_id=a["id"], device_id=a["device_id"], action="released",
            severity=a["severity"], actor="correlation", detail=detail)
    if moved or alone:
        log.info("cooling correlation let go", refolded=moved, alone=alone)
    return {"refolded": moved, "alone": alone}


async def sweep(session: AsyncSession) -> dict[str, int]:
    """Late roots, moved roots, and cleared symptoms, once a minute.

    Adoption at raise time misses a root that arrives after its symptom - a
    rack probe trips before the CRAH's own alarm has finished its dwell - so
    every open, visible, eligible alarm is offered a root again here. A
    symptom whose root has cleared is offered the open roots (the next
    chiller the sequencer called), else one of its kind per room comes back
    into view. A symptom keeps its mark until it clears; the mark is removed
    then, so the incident's membership is what is still open.
    """
    graph = await load_graph(session)
    now = datetime.now(UTC)
    visible = [dict(r) for r in (await session.execute(text(_OPEN_VISIBLE))).mappings().all()]
    # Candidates for a root: what is open, and what cleared inside the hold.
    candidates = await with_last_tied(session, visible + await recent_roots(session))
    fires = await fire_rooms(session)
    reps = await representatives(session)
    idle = await idle_plant(session, graph, candidates)
    tied = set(reps.values())
    # Held symptoms whose root has cleared, offered the open roots first: when
    # the lead chiller's alarm clears because the sequencer moved on to the
    # next machine, the heat it explained is now the next machine's, not a
    # fresh root on the console for the minute before re-adoption.
    orphaned = [dict(r) for r in (await session.execute(text("""
        SELECT s.id::text AS id, s.device_id::text AS device_id, s.alarm_type, s.instance,
               s.category, s.metric_key, s.severity::text AS severity, s.first_seen,
               s.attributes->'l5'->>'root' AS old_root
          FROM alarm s JOIN alarm r ON r.id = CAST(s.attributes->'l5'->>'root' AS uuid)
         WHERE s.state <> 'CLEARED' AND s.attributes ? 'l5' AND r.state = 'CLEARED'
    """))).mappings().all()]
    moved = 0
    spoken = 0
    for a in orphaned:
        node = graph.nodes.get(a["device_id"])
        room = node.room_id if node else None
        root = pick_root(graph, a, candidates, fires, reps, idle)
        if root is None or root["id"] == a["old_root"]:
            # Nothing open explains it any more: its cause cleared and nothing
            # replaced it. One of each kind in each room comes back into view,
            # so a plant still down is never a blank console.
            key = rep_key(a["old_root"], room, a["alarm_type"])
            if key not in reps:
                reps[key] = a["id"]
                await session.execute(text("""
                    UPDATE alarm SET is_symptom = false, root_cause_alarm_id = NULL,
                           attributes = jsonb_set(attributes, '{l5,suppressed}', 'false')
                     WHERE id = CAST(:id AS uuid)"""), {"id": a["id"]})
                spoken += 1
            continue
        if root["representative"]:
            reps.setdefault(rep_key(root["id"], room, a["alarm_type"]), a["id"])
        await session.execute(text("""
            UPDATE alarm SET is_symptom = false, root_cause_alarm_id = NULL
             WHERE id = CAST(:id AS uuid)"""), {"id": a["id"]})
        await mark(session, alarm_id=a["id"], root=root, now=now)
        moved += 1
    recent = now.timestamp() - 2 * LAG_S
    adopted = 0
    # Oldest first, so the first of a kind is the one that stays visible.
    for a in sorted(visible, key=lambda r: (_ts(r["first_seen"]), r["id"])):
        if _ts(a["first_seen"]) < recent:
            continue
        node = graph.nodes.get(a["device_id"])
        if node is None or not symptom_eligible(a["alarm_type"], a.get("category"), node.tier,
                                                a.get("metric_key")):
            continue
        root = pick_root(graph, a, candidates, fires, reps, idle)
        if root is None:
            continue
        if root["representative"]:
            reps.setdefault(rep_key(root["id"], node.room_id, a["alarm_type"]), a["id"])
            if a["id"] in tied:
                continue                       # already tied, and still the visible one
        await mark(session, alarm_id=a["id"], root=root, now=now)
        tied.add(a["id"])
        adopted += 1

    # Humidity follows the heat. After the adoption above, so the heat this
    # pass has just tied counts toward its room.
    humid = [a for a in visible
             if not a.get("tied") and is_humidity(a["alarm_type"], a.get("metric_key"))]
    damp = 0
    if humid:
        room_heat: dict[str, dict[str, int]] = {}
        for r in (await session.execute(text("""
            SELECT d.room_id::text AS room, a.attributes->'l5'->>'root' AS root,
                   count(*) AS n
              FROM alarm a JOIN device d ON d.id = a.device_id
             WHERE a.state <> 'CLEARED' AND a.attributes ? 'l5'
               AND d.room_id IS NOT NULL
               AND (a.alarm_type = ANY(:types) OR a.metric_key = ANY(:metrics))
             GROUP BY 1, 2
        """), {"types": sorted(THERMAL_SYMPTOMS),
              "metrics": sorted(THERMAL_METRICS)})).mappings().all():
            room_heat.setdefault(r["room"], {})[r["root"]] = int(r["n"])
        by_id = {c["id"]: c for c in candidates}
        for a in humid:
            root = humidity_root(graph, a, room_heat, by_id)
            if root is None:
                continue
            await mark(session, alarm_id=a["id"], root=root, now=now)
            damp += 1

    # A symptom that has cleared is no longer anyone's consequence. Its mark
    # goes with it, so an incident's members are what is still open and the
    # incident resolves when the last of them clears. Nothing open is ever
    # released here: its cause clearing does not change what caused it.
    released = (await session.execute(text("""
        UPDATE alarm s
           SET is_symptom = CASE WHEN (s.attributes->'l5'->>'suppressed')::boolean
                                 THEN false ELSE s.is_symptom END,
               root_cause_alarm_id = CASE WHEN (s.attributes->'l5'->>'suppressed')::boolean
                                          THEN NULL ELSE s.root_cause_alarm_id END,
               attributes = s.attributes - 'l5'
         WHERE s.attributes ? 'l5' AND s.state = 'CLEARED'
        RETURNING s.id::text AS id
    """))).all()
    # ...except what the incident can no longer explain (`let_go`).
    gone = await let_go(session)
    if adopted or moved or spoken or damp:
        log.info("cooling correlation sweep", adopted=adopted, moved=moved, spoken=spoken,
                 humidity=damp, cleared=len(released))
    return {"adopted": adopted, "moved": moved, "spoken": spoken, "humidity": damp,
            "released": len(released), **gone}
