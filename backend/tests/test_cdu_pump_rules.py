"""A CDU's pump fault and low flow raise alarms (migration 0136).

In the mixed-device test a CDU lost two thirds of its flow with
Alarm_PumpFault true, and nothing matched it: the pump rules claimed the
point from the generic rule and applied to pumps only.
"""

from __future__ import annotations

from pathlib import Path

MIG = (Path(__file__).resolve().parent.parent / "alembic" / "versions"
       / "0136_a_cdus_pump_fault_is_a_pump_fault.py").read_text(encoding="utf-8")


def test_both_claimed_pump_points_cover_a_cdu():
    assert '"pump-fault-polled"' in MIG and '"pump-low-flow-polled"' in MIG
    assert "array_append(device_types, 'cdu')" in MIG


def test_running_it_twice_adds_cdu_once():
    assert "NOT ('cdu' = ANY(device_types))" in MIG


def test_a_cdu_pump_fault_can_cause_an_incident():
    from app.alarms import cooling_correlation as cc
    assert cc.root_eligible("pump_fault", "cooling", "unit")
    assert cc.root_eligible("pump_low_flow", "cooling", "unit")
