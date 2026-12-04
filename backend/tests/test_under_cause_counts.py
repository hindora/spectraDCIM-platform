"""Counters and filters split on one definition (docs/40 sections 3 and 5).

A panel must total to the number that opened it, so the counter, the drill
and the filter all read the same predicate.
"""

from __future__ import annotations

from app.core.alert_taxonomy import (
    CATEGORIES,
    INDEPENDENT,
    RELATIONS,
    UNDER_CAUSE,
    under_cause_sql,
)
from app.repositories import estate, sites
from app.services import sites as sites_service


def test_under_a_cause_is_folded_or_in_an_incident_without_leading_it():
    sql = under_cause_sql("a")
    assert "a.is_symptom" in sql
    assert "a.incident_id IS NOT NULL" in sql and "NOT a.incident_lead" in sql


def test_the_overview_and_the_drill_use_the_same_predicate():
    assert under_cause_sql("a") in sites._ALARM_CTE
    assert "count(*) FILTER (WHERE under_cause)" in sites._SEVERITY_COLUMNS
    for c in CATEGORIES:
        assert f"AS under_{c}" in sites._ALL_CATEGORY_COLUMNS
        assert f"AS under_alarms_{c}" in sites._ALL_CATEGORY_COLUMNS
        assert f"COALESCE(agg.under_{c}, 0)" in sites._AGG_COALESCE


def _clause(standings):
    params: dict = {}
    return estate._facet_clauses(None, None, params, standings=standings), params


def test_independent_is_the_complement_of_under_a_cause():
    under, _ = _clause([UNDER_CAUSE])
    alone, _ = _clause([INDEPENDENT])
    assert under == f" AND {under_cause_sql('a')}"
    assert alone == f" AND NOT {under_cause_sql('a')}"


def test_both_halves_pressed_is_no_filter():
    sql, params = _clause(list(RELATIONS))
    assert sql == "" and params == {}


def test_the_split_combines_with_the_fold_as_two_rows():
    sql, params = _clause(["cause", INDEPENDENT])
    assert "= ANY(:standings)" in sql and "AND NOT (a.is_symptom" in sql
    assert params == {"standings": ["cause"]}


def test_the_old_vocabulary_is_untouched():
    sql, params = _clause(["consequence"])
    assert params == {"standings": ["consequence"]} and "incident_id" not in sql


def test_the_halves_add_up_to_the_whole_in_every_domain():
    row = {"alerts_total": 8, "open_total": 1313, "folded_total": 1200,
           "under_total": 1311, "under_alarms_total": 6,
           "alerts_cooling": 41, "alarms_cooling": 8,
           "under_cooling": 39, "under_alarms_cooling": 6,
           "alerts_it_equipment": 420, "under_it_equipment": 420}
    out = sites_service._alarms(row)
    assert out["under_cause"] == 1311 and out["under_cause_alarms"] == 6
    assert out["by_category"]["cooling"] - out["by_category_under_cause"]["cooling"] == 2
    assert (out["by_category_alarms"]["cooling"]
            - out["by_category_alarms_under_cause"]["cooling"]) == 2
    assert out["by_category"]["it_equipment"] == out["by_category_under_cause"]["it_equipment"]
    # What stands on its own across the estate: the two incidents' leads.
    assert out["open_total"] - out["under_cause"] == 2
    assert out["total"] - out["under_cause_alarms"] == 2


def test_a_quiet_estate_reads_as_it_always_did():
    out = sites_service._alarms({"alerts_total": 3, "open_total": 12,
                                 "alerts_cooling": 12, "alarms_cooling": 3})
    assert out["under_cause"] == 0 and out["by_category_under_cause"]["cooling"] == 0
    assert out["by_category"]["cooling"] == 12 and out["by_category_alarms"]["cooling"] == 3


def test_every_query_that_counts_carries_the_column_it_counts():
    """The estate total builds its own `alarm_cat` rather than using the
    shared one. It was missed, and the home page answered 500 with "column
    under_cause does not exist" until it was put right (2026-11-26)."""
    import inspect

    src = inspect.getsource(sites)
    bodies = [part.split("FROM alarm a", 1)[0] for part in src.split("alarm_cat AS (")[1:]]
    assert len(bodies) >= 2
    for body in bodies:
        assert "AS under_cause" in body, body[:200]
        assert "AS is_symptom" in body


# --- phase 3: by cause ------------------------------------------------------------

def test_a_condition_is_under_its_incident_before_the_alarm_it_folds_beneath():
    from app.core.alert_taxonomy import cause_key_sql
    sql = cause_key_sql("a")
    assert sql.index("a.incident_id IS NOT NULL AND NOT a.incident_lead") < sql.index(
        "a.is_symptom THEN a.root_cause_alarm_id")


def test_a_cause_row_opens_to_exactly_what_it_counted():
    """By the row's key, so an incident's lead is in what its row opens to.
    It was not: an incident down to its last alert counted 1 and opened to
    nothing (2026-11-26)."""
    from app.core.alert_taxonomy import board_key_sql
    params: dict = {}
    sql = estate._facet_clauses(None, None, params, causes=["11111111-1111-1111-1111-111111111111"])
    assert sql == f" AND {board_key_sql('a')} = ANY(CAST(:causes AS uuid[]))"
    assert params == {"causes": ["11111111-1111-1111-1111-111111111111"]}


def test_the_room_list_under_a_row_takes_the_halves_and_the_cause():
    """It answered 400 for standing=independent until phase 3: a room opened
    under INDEPENDENT or UNDER A CAUSE said "Could not load this room"."""
    import inspect

    from app.api.v1 import alarms as api
    from app.repositories import alarms as repo
    src = inspect.getsource(repo.list_alarms)
    assert "RELATIONS" in src and "board_key_sql" in src
    assert "(*STANDINGS, *RELATIONS)" in inspect.getsource(api)


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return self._rows


class _CauseSession:
    def __init__(self, rows):
        self.rows, self.sql = rows, ""

    async def execute(self, stmt, params=None):
        self.sql = str(stmt)
        return _Rows(self.rows)


def test_causes_are_named_counted_and_add_up():
    import asyncio

    from app.services import estate as svc
    rows = [
        {"key": "inc-1", "is_incident": True,
         "incident_title": "CHL1-DC1-CP: chiller high pressure",
         "incident_state": "open", "root_type": None, "root_severity": None,
         "root_device_id": None, "root_device": None, "since": None,
         "n": 692, "alarms": 300, "rooms": 4, "devices": 260, "worst_rank": 0},
        {"key": "a-9", "is_incident": False, "incident_title": None, "incident_state": None,
         "root_type": "endpoint_unreachable", "root_severity": "MAJOR",
         "root_device_id": "d-1", "root_device": "OOB2-DC1", "since": None,
         "n": 21, "alarms": 21, "rooms": 1, "devices": 21, "worst_rank": 1},
        {"key": None, "is_incident": False, "incident_title": None, "incident_state": None,
         "root_type": None, "root_severity": None, "root_device_id": None,
         "root_device": None, "since": None,
         "n": 2, "alarms": 0, "rooms": 1, "devices": 2, "worst_rank": 3},
    ]
    s = _CauseSession(rows)
    out = asyncio.run(svc.alarm_causes(s, categories=["cooling"], standings=["under_cause"],
                                       causes=["x"]))
    assert [c["kind"] for c in out["causes"]] == ["incident", "alarm", "unknown"]
    assert [c["worst"] for c in out["causes"]] == ["CRITICAL", "MAJOR", "WARNING"]
    assert out["total"] == 715 and out["alarms"] == 321
    # Located only, under a cause only, and never narrowed by its own halves.
    assert "dev.room_id IS NOT NULL" in s.sql and "incident_lead" in s.sql
    assert ":standings" not in s.sql and ":causes" not in s.sql


# --- phase 4: new while an incident is open --------------------------------------

def test_new_outside_is_an_unanswered_alarm_nothing_explains_since_the_incident():
    sql = sites._NEW_OUTSIDE_CTE
    assert "a.state = 'ACTIVE'" in sql                       # acknowledged: gone
    assert "a.response_class = 'alarm'" in sql               # alerts never flag
    assert "a.incident_id IS NULL" in sql                    # not the incident's lead
    assert f"NOT {under_cause_sql('a')}" in sql              # nothing explains it
    assert "a.first_seen > inc.opened" in sql                # began after the incident
    assert "state = 'open'" in sql                           # only while one is open


def test_new_outside_waits_out_one_sweep_and_lasts_a_quarter_hour():
    """A consequence the sweep has not tied yet is not something else."""
    assert sites.NEW_SETTLE_S > 60
    assert sites.NEW_WINDOW_S == 15 * 60
    sql = sites._NEW_OUTSIDE_CTE
    assert f"secs => {sites.NEW_SETTLE_S}" in sql and f"secs => {sites.NEW_WINDOW_S}" in sql


def test_the_site_row_carries_it_and_a_quiet_site_reads_zero():
    import inspect
    src = inspect.getsource(sites.site_rollups)
    assert "_NEW_OUTSIDE_CTE" in src and "COALESCE(newo.n, 0)" in src
    assert "LEFT JOIN inc" in src and "LEFT JOIN newo" in src


# --- the live board: causes and independent alarms in one list --------------------

class _BoardSession:
    def __init__(self, rows):
        self.rows, self.sql, self.params = rows, "", {}

    async def execute(self, stmt, params=None):
        if "FROM board" not in str(stmt):      # the conditions with no room
            return _First({"n": 7, "alarms": 2})
        self.sql, self.params = str(stmt), params or {}
        return _Rows(self.rows or [dict(_COUNTS, row_kind=None)])


class _First(_Rows):
    def first(self):
        return self._rows


#: What rides on every row, and on the one row of an empty page.
_COUNTS = {"total": 0, "total_n": 0, "total_alarms": 0, "all_rows": 0, "facets": {}}


def _board_row(**kw):
    row = {"row_kind": "alarm", "key": "a1", "n": 1, "alarms": 1, "rooms": 1, "devices": 1,
           "worst_rank": 1, "since": None, "is_incident": False, "title": None,
           "alarm_type": "ups_output_overload", "severity": "MAJOR", "device_id": "d1",
           "device_name": "UPSA-DC1-UR", "room_id": "r1", "room_name": "UPS Room",
           "site_code": "DC1", "state": "ACTIVE", "message": None, "instance": "",
           "response_class": "alarm", "label": "", "last_seen": None, "row_class": "alarm",
           **_COUNTS, "total": 3, "total_n": 502, "total_alarms": 264, "all_rows": 3}
    row.update(kw)
    return row


def test_the_board_lists_causes_and_alarms_worst_first_and_pages_in_the_database():
    import asyncio

    from app.services import estate as svc
    rows = [_board_row(row_kind="cause", key="inc-1", is_incident=True, n=499, alarms=263,
                       rooms=4, devices=256, worst_rank=0, title="CHL1-DC1-CP: chiller"),
            _board_row(row_kind="cause", key=None, n=2, alarms=0, worst_rank=3,
                       row_class="alert"),
            _board_row()]
    s = _BoardSession(rows)
    out = asyncio.run(svc.alarm_board(s, categories=["power"], search="ups",
                                      limit=25, offset=50, standings=["x"], causes=["y"]))
    assert [i["kind"] for i in out["items"]] == ["incident", "unknown", "alarm"]
    assert out["items"][0]["worst"] == "CRITICAL" and out["items"][2]["room_name"] == "UPS Room"
    # A row has a class of its own: an alarm if anything beneath it needs a
    # response, an alert when all of it is informational.
    assert [i["class"] for i in out["items"]][:2] == ["alarm", "alert"]
    assert out["items"][0]["machines"] == []
    # An incident reads its own peak, not this panel's slice of it, and its
    # class likewise; recovery is carried as a state beside them.
    assert "i.evidence->>'peak'" in s.sql and "i.evidence->>'peak_class'" in s.sql
    row = _board_row(row_kind="cause", key="inc-2", is_incident=True, n=4, alarms=0,
                     worst_rank=0, recovering_since="2026-11-27T10:20:00+00:00",
                     peak_n=729, open_n=4)
    got = asyncio.run(svc.alarm_board(_BoardSession([row]),
                                      categories=["it_equipment"]))["items"][0]
    assert got["class"] == "alarm" and got["worst"] == "CRITICAL"      # not alert / warning
    assert (got["peak_n"], got["open_n"]) == (729, 4) and got["recovering_since"]
    assert out["total"] == 3 and out["offset"] == 50
    assert s.params["limit"] == 25 and s.params["offset"] == 50 and s.params["q"] == "%ups%"
    assert "ORDER BY worst_rank, (row_kind <> 'cause')" in s.sql
    assert "LIMIT :limit OFFSET :offset" in s.sql
    assert ":standings" not in s.sql and ":causes" not in s.sql
    # What the heading says: the rows, and the conditions in them.
    assert (out["alarms"], out["alerts"], out["all_rows"]) == (264, 238, 3)


def test_a_filter_picks_rows_and_a_menu_leaves_its_own_out():
    """MAJOR listed a CRITICAL incident for the major alarms inside it, and a
    menu offered 216 criticals over a table of one row."""
    import asyncio
    import re

    from app.services import estate as svc
    s = _BoardSession([])
    out = asyncio.run(svc.alarm_board(
        s, categories=["cooling"], severities=["major"], response_classes=["alarm"],
        states=["active"], device_types=["switch"], alarm_types=["link_down"],
        detections=["state"], search="hall a"))
    assert s.params["severities"] == ["MAJOR"] and s.params["states"] == ["ACTIVE"]
    base = s.sql[s.sql.index("base AS ("):s.sql.index("grp AS (")]
    assert not re.search(r":(severities|response_classes|states|alarm_types|q)", base)
    assert ":detections" not in s.sql                       # history's axis
    # A device kind and a condition together mean one condition: a down link
    # ON a switch, not an incident with a switch in it and a link down elsewhere.
    assert re.search(r"k\.key = b\.key AND k\.device_type = ANY\(.*?\) "
                     r"AND k\.alarm_type = ANY", s.sql)
    assert "x.alarm_type <> 'cascade_incident'" in s.sql    # a name, not a fault
    # Nor one of the alarms in the row: each incident read one more than its page.
    assert "count(*) FILTER (WHERE alarm_type <> 'cascade_incident') AS n" in s.sql
    menus = s.sql[s.sql.index("'severity', COALESCE"):]
    severity = menus[:menus.index("'response_class'")]
    assert "f.ok_severity" not in severity and "f.ok_state" in severity
    # Nothing on the page is still an answer: the menus, and no rows.
    assert out["items"] == [] and out["total"] == 0 and out["facets"] == {}


def test_history_is_the_same_rows_once_they_are_over():
    """One chiller failure was one row on Live and hundreds of alarms over
    four rooms on History."""
    import asyncio
    from datetime import UTC, date, datetime

    import pytest

    from app.services import estate as svc
    t0, t1 = datetime(2026, 12, 1, 9, tzinfo=UTC), datetime(2026, 12, 1, 10, tzinfo=UTC)
    s = _BoardSession([
        _board_row(row_kind="cause", key="inc-1", opens="inc-1", is_incident=True, n=494,
                   alarms=262, title="CHL1-DC1-CP: chiller", since=t0, ended=t1, is_open=False,
                   times=1, first_at=t0),
        _board_row(key="d1:ups_output_overload", opens="a9", since=t1, ended=None, is_open=True,
                   times=6, n=6, first_at=t0)])
    week = {"since": date(2026, 12, 1), "until": date(2026, 12, 7)}
    out = asyncio.run(svc.alarm_board(s, categories=["cooling"], detections=["state"],
                                      states=["cleared"], **week))
    inc, flap = out["items"]
    assert (inc["kind"], inc["key"], inc["open"], inc["ended"]) == ("incident", "inc-1", False, t1)
    # A row that came back six times opens its latest.
    assert (flap["kind"], flap["key"], flap["open"], flap["times"]) == ("alarm", "a9", True, 6)
    assert s.params["until"] == datetime(2026, 12, 8, tzinfo=UTC)     # the last day whole
    base = s.sql[s.sql.index("base AS ("):s.sql.index("kinds AS (")]
    # Everything the incident ever held, the incident page's rule.
    for held in ("incident_id", "released_from_incident", "held ha"):
        assert held in base
    assert "ORDER BY since DESC, key" in s.sql and "k.detection = ANY" in s.sql
    with pytest.raises(ValueError):
        asyncio.run(svc.alarm_board(s, categories=["cooling"], since=week["since"]))


def test_a_thermal_or_power_cell_is_the_length_of_the_list_it_opens():
    import asyncio

    from app.repositories import estate as repo

    def row(tier, n, racked=0, own=0, **ids):
        return {"device_id": None, "rack_id": None, "room_id": None, "datacenter_id": None,
                "n": n, "in_racks": racked, "own": own, "tier": tier, **ids}
    s = _CauseSession([row(0b1111, 1, 1), row(0b1101, 1, 1, datacenter_id="dc"),
                       row(0b1011, 1, 1, room_id="hall"), row(0b0111, 1, 1, rack_id="r1"),
                       row(0b0111, 1),                         # outside any rack: no rack's
                       row(0b1110, 1, 0, 3, device_id="chl1"),
                       row(0b1110, 1, 1, 0, device_id="s1")])
    got = asyncio.run(repo.thermal_alarms(s, categories=["cooling"]))
    assert (got["total"], got["sites"], got["rooms"], got["racks"]) == (
        1, {"dc": 1}, {"hall": 1}, {"r1": 1})
    assert got["in_racks"] == {"rooms": {"hall": 1}, "sites": {"dc": 1}, "total": 1}
    assert got["devices"] == {"chl1": 3}                       # its own, not what it suffers
    from app.core.alert_taxonomy import board_key_sql
    assert board_key_sql("a") in s.sql


def test_an_alarms_panel_leaves_alerts_out_before_the_rows_are_made():
    """Its counter counts rows over the alarm class, so the panel must too; a
    filter on the row's class would keep an incident whose alarms are over."""
    import asyncio

    from app.services import estate as svc
    s = _BoardSession([])
    out = asyncio.run(svc.alarm_board(s, categories=["cooling"], alarms_only=True))
    base = s.sql[s.sql.index("base AS ("):s.sql.index("kinds AS (")]
    assert "a.response_class = 'alarm'" in base
    assert out["unlocated"] == 2
    # A condition with no room is in no site's panel.
    assert asyncio.run(svc.alarm_board(s, categories=["cooling"],
                                       datacenter_id="dc"))["unlocated"] == 0


def test_a_cause_is_said_once():
    """An incident's lead and an alarm with folds beneath it are left out as
    rows of their own - but only when their cause row is in this list."""
    import asyncio

    from app.services import estate as svc
    s = _BoardSession([])
    out = asyncio.run(svc.alarm_board(s, categories=["cooling"]))
    assert out == {"items": [], "total": 0, "alarms": 0, "alerts": 0, "all_rows": 0,
                   "facets": {}, "unlocated": 7, "limit": 25, "offset": 0}
    # Grouped by the row that says each condition - the counters' key.
    from app.core.alert_taxonomy import board_key_sql
    assert f"{board_key_sql('a')} AS bkey" in s.sql
    assert "bool_or(bkey <> id) AS is_cause" in s.sql
    assert "WHERE g.is_cause" in s.sql and "WHERE NOT g.is_cause" in s.sql
    assert "dev.room_id IS NOT NULL" in s.sql


# --- counters count the rows their panel lists ------------------------------------

def test_a_condition_is_said_by_its_cause_its_incident_or_itself():
    from app.core.alert_taxonomy import NO_CAUSE_KEY, board_key_sql
    sql = board_key_sql("a")
    # Under a cause first, then an incident's lead, then the alarm itself.
    assert sql.index(under_cause_sql("a")) < sql.index("a.incident_lead") < sql.index(
        "ELSE a.id")
    assert NO_CAUSE_KEY in sql   # a cause whose root has gone is still one row


def test_every_counter_counts_distinct_rows_over_located_conditions():
    from app.core.alert_taxonomy import STRIP_GROUPS
    cols = sites._ROW_COLUMNS
    for c in CATEGORIES:
        assert f"AS rows_{c}" in cols and f"AS rows_alarms_{c}" in cols
    for key, _, cats in STRIP_GROUPS:
        # A group is counted in one DISTINCT, never summed from its parts: a
        # cause reaching cooling and environmental is one Cooling row.
        assert f"AS rows_g_{key}" in cols
        assert all(repr(c) in cols for c in cats)
    assert "count(DISTINCT board_key)" in cols and "AND located" in cols
    assert "rows_alarms_total" in sites._SEVERITY_COLUMNS


def test_the_counter_reads_what_the_overview_returns():
    out = sites_service._alarms({"rows_g_it_network": 2, "rows_alarms_g_it_network": 2,
                                 "rows_it_equipment": 2, "rows_alarms_total": 3})
    assert out["rows_by_group"]["it_network"] == 2
    assert out["rows_alarms_by_group"]["it_network"] == 2
    assert out["rows_by_category"]["it_equipment"] == 2 and out["rows_alarms"] == 3



def test_an_incident_is_shown_as_one_only_once_it_is_a_cascade():
    """Operator's call: when a chiller's alarms arrive it is the chiller,
    and it becomes the incident when it becomes a cascade."""
    import asyncio

    from app.services import estate as svc
    s = _BoardSession([])
    asyncio.run(svc.alarm_board(s, categories=["cooling"]))
    assert "x.alarm_type = 'cascade_incident'" in s.sql
    # Once a cascade, always named one: the common alarm may have cleared.
    lateral = s.sql[s.sql.index("LEFT JOIN LATERAL"):s.sql.index(") e ON")]
    assert "x.state" not in lateral[lateral.index("WHERE"):lateral.index("ORDER BY")]
    assert "x.attributes->>'incident_id' = i.id::text" in lateral
    assert "COALESCE(e.on, false) AS is_incident" in s.sql
    assert "CASE WHEN e.on THEN i.title END AS title" in s.sql
    # Before then the row is named by the incident's root alarm.
    assert "ELSE i.root_alarm_id END" in s.sql
    out = asyncio.run(svc.alarm_board(_BoardSession([_board_row(
        row_kind="cause", key="inc-1", is_incident=False, title=None,
        alarm_type="chiller_high_pressure", device_name="CHL1-DC1-CP", n=4)]),
        categories=["cooling"]))
    assert out["items"][0]["kind"] == "fold"
    assert out["items"][0]["device_name"] == "CHL1-DC1-CP"



def test_a_cleared_root_does_not_set_how_bad_its_row_reads():
    import asyncio

    from app.services import estate as svc
    s = _BoardSession([])
    asyncio.run(svc.alarm_board(s, categories=["it_equipment"]))
    assert "CASE WHEN r.state <> 'CLEARED'" in s.sql


# --- one condition noticed twice is one condition ----------------------------------

def test_a_restatement_is_folded_under_the_same_type_on_the_same_device():
    from app.core.alert_taxonomy import restatement_sql
    sql = restatement_sql("a")
    assert "a.is_symptom" in sql
    assert "rs.device_id = a.device_id" in sql and "rs.alarm_type = a.alarm_type" in sql
    # A copy that was released (its named alarm cleared first) and has since
    # cleared is still a copy: the mark set when it was folded says so.
    assert "a.state = 'CLEARED' AND coalesce(a.attributes, '{}'::jsonb) ? 'restates'" in sql
    import inspect as _inspect

    from app.alarms import correlation
    assert "jsonb_build_object('restates'" in _inspect.getsource(correlation._restate)


def test_counters_panels_and_lists_leave_restatements_out():
    """Every tripped chiller read as two: its polled point and its trap."""
    import inspect

    from app.repositories import alarms as arepo
    marker = "rs.alarm_type = a.alarm_type"
    assert marker in sites._ALARM_CTE
    for fn in ("alarms_by_room", "alarm_board", "alarm_causes",
               "unlocated_alarms_by_category", "alarm_trend"):
        src = inspect.getsource(getattr(estate, fn))
        assert marker in src or "restatement_sql" in src, fn
    assert "restatement_sql" in inspect.getsource(arepo.list_alarms)


def test_one_reading_past_two_limits_is_counted_once_everywhere():
    """180 hot servers read as 180 alarms and 180 alerts: inlet critical and
    inlet high, both tied to the chiller."""
    import inspect

    from app.analytics import correlator
    from app.core.alert_taxonomy import lower_band_sql
    sql = lower_band_sql("a")
    # The same reading: one device, one metric, one direction, further along.
    for same in ("hb.device_id = a.device_id", "hi.metric_key = lo.metric_key",
                 "hi.threshold > lo.threshold", "hi.threshold < lo.threshold"):
        assert same in sql
    # A milder one that outlives the worse one is what is left, and counts.
    assert "(a.state = 'CLEARED' OR hb.state <> 'CLEARED')" in sql
    assert "first_seen" not in lower_band_sql("a", open_only=True)
    assert "FROM alarm hb" in sites._ALARM_CTE
    for fn in ("alarm_board", "alarm_history_board", "alarm_trend", "thermal_alarms"):
        assert "lower_band_sql" in inspect.getsource(getattr(estate, fn)), fn
    # The page lists it and totals it by one rule, and never loses the cause.
    page = inspect.getsource(correlator.get_incident)
    assert page.count("a.id = CAST(:root AS uuid) OR NOT {lower_band_sql('a')}") == 2


def test_an_incident_is_an_alarm_only_when_it_holds_one():
    """The platform's own alarm over warnings alone was an alarm, and its
    incident's row an alert."""
    import asyncio
    import inspect

    from app.analytics import correlator
    from app.services import estate as svc
    assert '"cooling"), response_class=response_class' in inspect.getsource(
        correlator._raise_common)
    src = inspect.getsource(correlator.refresh_incidents)
    assert 'response_class=evidence["peak_class"]' in src
    assert 'a["response_class"] == ALARM' in src
    # Nor does its name set how bad a row with other things in it reads.
    s = _BoardSession([])
    asyncio.run(svc.alarm_board(s, categories=["cooling"]))
    assert "FILTER (WHERE alarm_type <> 'cascade_incident'), min(" in s.sql


def test_a_broken_link_is_one_flat_row_naming_both_ends():
    """One link, two link-down alarms: not a cause with a consequence."""
    import inspect

    from app.repositories import estate as repo_estate
    from app.services import estate as svc
    sql = inspect.getsource(repo_estate.alarm_board)
    assert "bool_and(alarm_type = 'link_down')" in sql
    assert "count(DISTINCT device_id) = 2" in sql
    assert "pd.name AS peer_device_name" in sql
    src = inspect.getsource(svc.alarm_board)
    assert '"link" if r.get("peer_device_id")' in src
    assert '"peer_instance": r.get("peer_instance")' in src
