"""The incident's impact on each room's intake air (analytics/incident_impact.py)."""

from __future__ import annotations

import inspect
from datetime import UTC, datetime, timedelta

from app.analytics import incident_impact as imp

T0 = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


def line(*values: float, start: datetime = T0 - timedelta(minutes=5)):
    return [(start + timedelta(minutes=i), v) for i, v in enumerate(values)]


def test_direction_is_the_change_over_ten_minutes_and_small_changes_are_none():
    rising = line(*[24 + 0.3 * i for i in range(20)])
    falling = line(*[34 - 0.3 * i for i in range(20)])
    flat = line(*[25 + (0.1 if i % 2 else 0) for i in range(20)])
    assert imp.direction(rising) == "rising"
    assert imp.direction(falling) == "falling"
    assert imp.direction(flat) == "steady"
    # One reading, or nothing ten minutes back, is not a trend.
    assert imp.direction(line(30.0)) is None
    assert imp.direction(line(30.0, 31.0, 32.0)) is None


def test_the_figures_are_read_off_the_line():
    # Five minutes of lead-in at 24, a climb to 35, back down to 26.
    pts = line(24, 24, 24.2, 24, 24, 25, 28, 31, 35, 33, 30, 27.5, 26.5, 26, 26)
    s = imp.summarise(pts, T0, live=False)
    assert s["before_c"] == 24.2
    assert s["peak_c"] == 35.0 and s["peak_at"] == T0 + timedelta(minutes=3)
    assert s["now_c"] == 26.0
    # Above 27 C from the first bucket over it to the first one back under.
    assert s["above_since"] == T0 + timedelta(minutes=1)
    assert s["back_at"] == T0 + timedelta(minutes=7)
    # A closed incident has an ending, not a direction.
    assert s["direction"] is None


def test_a_room_still_hot_has_no_time_back_and_says_which_way_it_is_going():
    pts = line(*[24.0] * 5, *[25 + i for i in range(14)])
    s = imp.summarise(pts, T0, live=True)
    assert s["direction"] == "rising" and s["back_at"] is None
    assert s["above_since"] is not None and s["peak_c"] == s["now_c"] == 38.0


def test_a_room_that_never_left_the_band_says_so():
    s = imp.summarise(line(*[23.0] * 12), T0, live=True)
    assert s["above_since"] is None and s["back_at"] is None and s["peak_c"] == 23.0
    # Nothing since the incident opened: before is known, the rest is not.
    quiet = imp.summarise(line(23.0, 23.5), T0, live=True)
    assert quiet["before_c"] == 23.5 and quiet["peak_c"] is None


def test_the_read_is_bounded_and_ignores_sensors_that_report_nothing():
    src = inspect.getsource(imp.impact)
    # The table is chosen by a point budget, never the raw hypertable.
    assert "choose_source(start, end)" in src and "telemetry_sample" not in src
    # A probe that reports nothing reads 0.0: it must not be a room's reading.
    assert "t.max_value > 0" in src
    # Intake is air at a rack: a plant room's wall probe is not in it.
    assert "rack_id IS NOT NULL" in src
    # Every room the incident EVER reached, not the ones whose alarms were
    # last open: the membership array is rewritten to the open alarms, and a
    # hall that had cleared was missing from a resolved incident's impact.
    rooms = inspect.getsource(imp._rooms)
    assert "WHERE incident_id = CAST(:id AS uuid)" in rooms
    assert "released_from_incident = CAST(:id AS uuid)" in rooms
    assert "unnest(member_alarm_ids)" in rooms
    # Joined lookups, each on its own index; never one OR across the three.
    sql = rooms.split('text("""')[1]
    assert sql.count("UNION") == 2 and " OR " not in sql
    # A racked room with no reading is named; a plant room is in neither list.
    assert '"unmeasured"' in src and 'room.get("racked")' in src
    assert "FILTER (WHERE d.rack_id IS NOT NULL) AS racked" in rooms
    # Answers kept from before this are not served.
    assert imp.CACHE_PREFIX.endswith(":v2:")
    # Driven from the rooms' devices by the rollup's own key, never a scan of
    # every intake reading in the window.
    assert "t.device_id = ANY(CAST(:devices AS uuid[]))" in src
    assert " OR a.released_from_incident" not in inspect.getsource(imp._rooms)
    assert "read[:MAX_ROOMS]" in src and imp.MAX_ROOMS == 12
    # Released conditions still say which rooms the incident reached.
    assert "released_from_incident" in inspect.getsource(imp._rooms)


def test_a_closed_incidents_impact_is_read_once():
    from app.api.v1 import anomalies as api

    # One cache, whoever asks: the incident page and the assistant both.
    assert "incident_impact.cached(" in inspect.getsource(api.get_incident_impact)
    src = inspect.getsource(imp.cached)
    # Only a closed, settled window is kept; a live one is always re-read.
    assert 'not row["live"]' in src and "SETTLE" in src
    # And a cache that is down, or absent, costs a slower answer, not an error.
    assert "except Exception" in src and "contextlib.suppress(Exception)" in src
    assert "redis is not None" in src
    assert imp.CACHE_PREFIX.endswith(":v2:")
