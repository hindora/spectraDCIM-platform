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
