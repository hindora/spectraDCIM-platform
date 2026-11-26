"""What is under a cause, and what stands on its own (docs/40).

Pure: a hand-built pair of sites, no database. Each test is a case from the
all-chillers run of 2026-11-26, where 58 open conditions read as unrelated to
the two plant incidents and the honest number was 2.
"""

from __future__ import annotations

import asyncio

from app.alarms import cooling_correlation as cc
from app.analytics import correlator

T0 = 1_800_000_000.0

# Two sites, each with three chillers and a hall. DC1's hall has a CRAH, a
# rack probe, a room sensor and a server; a second hall has its own probe.
DEVICES = [
    ("chl1", "chiller", "plant1", "dc1"), ("chl2", "chiller", "plant1", "dc1"),
    ("chl3", "chiller", "plant1", "dc1"), ("tower", "cooling_tower", "plant1", "dc1"),
    ("crah1", "crah", "hall-a", "dc1"), ("crah2", "crah", "hall-a", "dc1"),
    ("probe-a", "sensor", "hall-a", "dc1"), ("srv-a", "server", "hall-a", "dc1"),
    ("probe-b", "sensor", "hall-b", "dc1"),
    ("x-chl1", "chiller", "plant2", "dc2"), ("x-probe", "sensor", "x-hall", "dc2"),
]


def graph() -> cc.CoolingGraph:
    return cc.CoolingGraph.build(
        [{"id": i, "name": i.upper(), "device_type": t, "room_id": r, "datacenter_id": dc}
         for i, t, r, dc in DEVICES], [], [])


def alarm(id_, dev, typ, sev="MAJOR", t=T0, **kw):
    return {"id": id_, "device_id": dev, "alarm_type": typ, "severity": sev,
            "first_seen": t, "category": kw.pop("category", None), "instance": "", **kw}


def _also(tier="plant", rdev="chl1", roots=("chl1",), taken=(), causes=(), opened=T0):
    return [a["id"] for a in correlator.same_event_alarms(
        graph(), rdev=rdev, tier=tier, root_devices=set(roots), taken=set(taken),
        cause_alarms=list(causes), opened_at=opened)]


# --- C1: the rest of the plant ---------------------------------------------------

def test_the_other_chillers_of_the_site_are_the_same_event():
    causes = [alarm("a2", "chl2", "chiller_high_pressure", t=T0 + 20),
              alarm("a3", "chl3", "chiller_high_pressure", t=T0 + 21)]
    assert _also(causes=causes) == ["a2", "a3"]


def test_another_sites_plant_is_another_event():
    causes = [alarm("x1", "x-chl1", "chiller_high_pressure", t=T0 + 5)]
    assert _also(causes=causes) == []


def test_a_machine_in_alarm_since_yesterday_is_not_this_mornings_event():
    causes = [alarm("old", "chl2", "chiller_high_pressure", t=T0 - 86_400),
              alarm("edge", "chl3", "chiller_high_pressure", t=T0 - cc.LEAD_S)]
    assert _also(causes=causes) == ["edge"]


def test_what_is_already_in_the_incident_is_not_added_twice():
    causes = [alarm("a2", "chl2", "chiller_high_pressure", t=T0 + 20)]
    assert _also(causes=causes, taken={"a2"}) == []


def test_a_room_incident_does_not_take_the_plant():
    """A CRAH-rooted incident is about its hall. A chiller alarm at the same
    site with no consequence tied to it is not that hall's event."""
    causes = [alarm("a2", "chl2", "chiller_high_pressure", t=T0 + 20)]
    assert _also(tier="unit", rdev="crah1", roots=("crah1",), causes=causes) == []


def test_a_maintenance_condition_never_joins_by_this_door():
    """The candidates are root-eligible alarms only, and these are not."""
    for typ in ("chiller_low_delta_t", "cooling_filter_dirty", "chiller_short_cycling",
                "makeup_water_low", "cascade_incident"):
        assert not cc.root_eligible(typ, "cooling", "plant")


# --- C2: one machine, one story --------------------------------------------------

def test_a_later_condition_on_the_root_machine_is_in_its_incident():
    causes = [alarm("hi-chw", "crah1", "supply_temp_high", t=T0 + 240)]
    assert _also(tier="unit", rdev="crah1", roots=("crah1",), causes=causes) == ["hi-chw"]


def test_a_condition_on_the_neighbouring_unit_is_left_to_the_room_rule():
    causes = [alarm("other", "crah2", "plant_unit_stopped", t=T0 + 5)]
    assert _also(tier="unit", rdev="crah1", roots=("crah1",), causes=causes) == []


def test_a_condition_that_predates_the_machines_root_is_its_own():
    causes = [alarm("before", "crah1", "supply_temp_high", t=T0 - 3 * cc.LEAD_S)]
    assert _also(tier="unit", rdev="crah1", roots=("crah1",), causes=causes) == []


# --- the lead ---------------------------------------------------------------------

ROOT = {"id": "root", "state": "ACTIVE", "first_seen": T0}
MEMBERS = [{"id": "m2", "first_seen": T0 + 90}, {"id": "m1", "first_seen": T0 + 60}]


def test_the_common_alarm_speaks_for_a_cascade():
    assert correlator.pick_lead("common", ROOT, MEMBERS) == "common"


def test_a_small_incident_is_answered_through_its_root():
    assert correlator.pick_lead(None, ROOT, MEMBERS) == "root"


def test_a_cleared_root_hands_over_to_the_earliest_consequence():
    assert correlator.pick_lead(None, {**ROOT, "state": "CLEARED"}, MEMBERS) == "m1"


def test_a_room_incident_has_a_lead_though_it_has_no_root():
    """Without one it adds nothing to what stands on its own, and an open
    incident cannot be found from the counters."""
    assert correlator.pick_lead(None, None, MEMBERS) == "m1"


def test_nothing_open_nothing_leads():
    assert correlator.pick_lead(None, None, []) is None


# --- C3: humidity follows the heat ------------------------------------------------

CHL = alarm("r-chl", "chl1", "chiller_high_pressure", "CRITICAL", category="cooling")
ROOTS = {"r-chl": CHL}
HOT_A = {"hall-a": {"r-chl": 40}}


def _hum(dev="probe-a", typ="humidity_low", sev="WARNING", t=T0 + 600, heat=HOT_A,
         roots=ROOTS, **kw):
    return cc.humidity_root(graph(), alarm("h", dev, typ, sev, t, **kw), heat, roots)


def test_low_humidity_in_a_room_hot_from_the_plant_follows_the_plant():
    root = _hum()
    assert root is not None and root["id"] == "r-chl"
    assert root["tier"] == "plant" and root["suppress"] is True


def test_the_dew_point_does_too_and_so_does_an_operators_own_rule():
    assert _hum(typ="dew_point_high")["id"] == "r-chl"
    assert _hum(typ="my_rh_rule", metric_key="relative_humidity")["id"] == "r-chl"


def test_low_humidity_in_a_room_that_is_not_hot_is_a_humidifier_fault():
    assert _hum(dev="probe-b") is None
    assert _hum(heat={}) is None


def test_humidity_that_was_low_before_the_plant_failed_is_its_own():
    assert _hum(t=T0 - cc.LEAD_S - 1) is None
    assert _hum(t=T0 - cc.LEAD_S + 1) is not None


def test_a_heat_alarm_is_not_taken_by_the_humidity_rule():
    assert _hum(typ="ambient_temp_high") is None


def test_a_cooling_units_own_humidity_alarm_is_never_a_consequence():
    assert _hum(dev="crah1") is None


def test_a_server_is_not_a_hygrometer():
    assert _hum(dev="srv-a", metric_key="relative_humidity") is None


def test_heat_tied_to_a_root_that_does_not_serve_the_room_explains_nothing():
    """The other site's chiller cannot have dried this hall."""
    far = alarm("r-far", "x-chl1", "chiller_high_pressure", "CRITICAL", category="cooling")
    assert _hum(heat={"hall-a": {"r-far": 9}}, roots={"r-far": far}) is None


def test_a_root_that_has_left_the_candidates_adopts_nothing_new():
    assert _hum(roots={}) is None


def test_the_root_with_the_most_heat_in_the_room_wins():
    crah = alarm("r-crah", "crah1", "plant_unit_stopped", "MAJOR", category="cooling")
    heat = {"hall-a": {"r-chl": 3, "r-crah": 30}}
    assert _hum(heat=heat, roots={**ROOTS, "r-crah": crah})["id"] == "r-crah"


def test_a_humidity_alert_folds_under_the_heats_cause_at_any_severity():
    """Informational, and asking for nothing but the cooling back."""
    for sev in ("WARNING", "MAJOR", "CRITICAL"):
        root = _hum(sev=sev, response_class="alert")
        assert root is not None and root["suppress"] is True, sev


def test_a_humidity_alarm_is_in_the_incident_and_stays_on_the_console():
    """ISA-18.2: suppress only what asks for the same response as its cause.
    A dew-point alarm can ask for something else (condensation when the
    chilled water comes back), so it is tied, counted under the cause, and
    still annunciated and notified."""
    for sev in ("WARNING", "CRITICAL"):
        root = _hum(sev=sev, typ="dew_point_critical", response_class="alarm")
        assert root is not None and root["id"] == "r-chl", sev
        assert root["suppress"] is False, sev


def test_a_cleared_cause_folds_nothing_new():
    root = _hum(response_class="alert", roots={"r-chl": {**CHL, "cleared": True}})
    assert root is not None and root["suppress"] is False


def test_humidity_still_explains_no_heat():
    for typ in ("humidity_low", "humidity_high", "humidity_critical"):
        assert typ in cc.NOT_A_CAPACITY_LOSS


# --- the stamp ----------------------------------------------------------------------

class _Session:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []

    async def execute(self, stmt, params=None):
        self.calls.append((" ".join(str(stmt).split()), params or {}))


def test_each_incident_is_written_onto_its_alarms_and_the_rest_are_released():
    s = _Session()
    asyncio.run(correlator._stamp(s, [("inc-1", ["a", "b", "a", None], "a"),
                                      ("inc-2", ["c"], "c")]))
    assert len(s.calls) == 4
    sql, p = s.calls[0]
    assert "SET incident_id = CAST(:inc AS uuid)" in sql and "state <> 'CLEARED'" in sql
    assert p == {"inc": "inc-1", "lead": "a", "ids": ["a", "b"]}
    assert s.calls[1][1] == {"inc": "inc-2", "lead": "c", "ids": ["c"]}
    release, rp = s.calls[2]
    assert "SET incident_id = NULL, incident_lead = false" in release
    assert "state <> 'CLEARED'" in release
    assert rp == {"ids": ["a", "b", "c"]}
    follow, fp = s.calls[3]
    assert "SET incident_id = r.incident_id" in follow and fp == {"ids": ["a", "b", "c"]}


def test_a_fold_beneath_an_incident_member_is_in_that_incident():
    """The trap duplicate of a chiller's polled alarm is folded beneath it;
    it is the plant incident's, not a cause of its own - and the release must
    not undo that on every pass."""
    s = _Session()
    asyncio.run(correlator._stamp(s, [("inc-1", ["root"], "root")]))
    release, follow = s.calls[1][0], s.calls[2][0]
    assert "NOT EXISTS" in release and "alarm.root_cause_alarm_id" in release
    assert "s.root_cause_alarm_id = r.id" in follow and "s.is_symptom" in follow


def test_with_no_incident_open_every_open_alarm_is_released():
    """An empty list must release everything, not nothing: this is the pass
    that runs when the last incident resolves."""
    s = _Session()
    asyncio.run(correlator._stamp(s, []))
    assert len(s.calls) == 2
    assert "incident_id = NULL" in s.calls[0][0] and s.calls[0][1] == {"ids": []}


def test_only_rows_that_change_are_written():
    s = _Session()
    asyncio.run(correlator._stamp(s, [("inc-1", ["a"], "a")]))
    assert "IS DISTINCT FROM" in s.calls[0][0]


def test_a_consequence_takes_its_roots_incident_when_it_is_tied():
    """So a visible consequence does not read as standing alone for the
    minute until the correlator's next pass."""
    s = _Session()
    asyncio.run(cc.mark(s, alarm_id="x", root={"id": "r", "tier": "plant", "suppress": True}))
    assert "SELECT r.incident_id FROM alarm r" in s.calls[0][0]



def test_a_consequence_of_a_just_cleared_root_still_joins_its_open_incident():
    """The root's state does not matter; the incident's does."""
    s = _Session()
    asyncio.run(cc.mark(s, alarm_id="x", root={"id": "r", "tier": "plant", "suppress": True}))
    sql = s.calls[0][0]
    assert "i.state = 'open'" in sql
    assert "r.state <> 'CLEARED'" not in sql



def test_a_device_the_cached_graph_does_not_know_rebuilds_it_once():
    """An import adds devices; the five-minute cache must not hide them."""
    calls = {"reset": 0, "load": 0}
    known = {"a": object()}

    class G:
        nodes = known

    async def load(session):
        calls["load"] += 1
        return G()

    orig_load, orig_reset = cc.load_graph, cc.reset_graph
    cc.load_graph = load
    cc.reset_graph = lambda: calls.__setitem__("reset", calls["reset"] + 1)
    try:
        asyncio.run(cc.graph_knowing(None, ["a"]))
        assert calls == {"reset": 0, "load": 1}
        asyncio.run(cc.graph_knowing(None, ["a", "new-crah"]))
        assert calls == {"reset": 1, "load": 3}
    finally:
        cc.load_graph, cc.reset_graph = orig_load, orig_reset


# --- the raise path decides what the sweep would ---------------------------------

def _route(alarm_type, category=None, metric_key=None, heat=None):
    calls = []

    async def heat_fn(session, **kw):
        calls.append("heat")
        return heat

    async def hum_fn(session, **kw):
        calls.append("humidity")
        return {"id": "r"}

    async def join_fn(session, **kw):
        calls.append("join")
        return "inc"

    saved = (cc._correlate_heat, cc._correlate_humidity, cc.join_open_incident)
    cc._correlate_heat, cc._correlate_humidity, cc.join_open_incident = heat_fn, hum_fn, join_fn
    try:
        asyncio.run(cc.correlate(None, alarm={"id": "a", "category": category,
                                              "metric_key": metric_key, "severity": "WARNING"},
                                 device_id="d", alarm_type=alarm_type))
    finally:
        cc._correlate_heat, cc._correlate_humidity, cc.join_open_incident = saved
    return calls


def test_a_dew_point_alarm_is_tied_when_it_is_raised_not_a_minute_later():
    """Twelve dew-point alarms stood alone for 32 s each in the scenario."""
    assert _route("dew_point_high") == ["heat", "humidity"]


def test_a_second_condition_on_a_plant_machine_joins_its_incident_at_once():
    """A chiller's HighCHWSupply stood alone for 66 s beside its incident."""
    assert _route("equipment_alarm", category="cooling") == ["heat", "join"]


def test_heat_still_comes_first_and_settles_it():
    assert _route("inlet_temp_high", heat={"id": "r"}) == ["heat"]


def test_a_maintenance_condition_joins_nothing():
    assert _route("crah_filter_dirty", category="cooling") == ["heat"]


class _JoinSession:
    def __init__(self, same_device, site):
        self.answers = [same_device, site]
        self.sql: list[str] = []

    async def scalar(self, stmt, params=None):
        self.sql.append(str(stmt))
        return self.answers.pop(0)

    async def execute(self, stmt, params=None):
        self.sql.append(str(stmt))


def _join(tier, same_device, site):
    class N:
        pass

    node = N()
    node.tier, node.datacenter_id = tier, "dc1"

    class G:
        def __init__(self):
            self.nodes = {"d": node}

    async def gk(session, ids):
        return G()

    saved = cc.graph_knowing
    cc.graph_knowing = gk
    s = _JoinSession(same_device, site)
    try:
        inc = asyncio.run(cc.join_open_incident(s, alarm_id="a", device_id="d"))
    finally:
        cc.graph_knowing = saved
    return inc, s.sql


def test_the_machines_own_incident_is_joined_first():
    inc, sql = _join("plant", "inc-machine", "inc-site")
    assert inc == "inc-machine" and "SET incident_id" in sql[-1]


def test_a_plant_machine_joins_its_sites_plant_incident():
    inc, sql = _join("plant", None, "inc-site")
    assert inc == "inc-site" and "tier = 'plant'" in sql[1]


def test_a_unit_does_not_join_a_site_incident_by_being_on_the_site():
    inc, sql = _join("unit", None, "inc-site")
    assert inc is None and len(sql) == 1


def test_an_incident_page_lists_everything_it_ever_held():
    """A resolved incident listed the last four of its 610 alarms: the
    membership array holds only what is open."""
    import inspect
    src = inspect.getsource(correlator.get_incident)
    assert "a.incident_id = CAST(:inc AS uuid)" in src
    assert "restatement_sql" in src and "alarm_total" in src
    assert "by_room" in src   # reach over the whole life, not the last pass
