"""Inlet alarms clear one degree below where they raise (migration 0135).

A two-degree gap held JUMP1-DC2-NR-R1-03's inlet_temp_high open for an hour at
a healthy 25.2-25.7 C: too warm to clear below 25, too cool to raise above 27.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

MIG = Path(__file__).resolve().parent.parent / "alembic" / "versions" / \
    "0135_inlet_alarms_clear_one_degree_down.py"


def _load():
    spec = importlib.util.spec_from_file_location("m0135", MIG)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_each_inlet_rule_clears_one_degree_under_its_threshold():
    changes = {name: (old, new) for name, old, new in _load()._CHANGES}
    assert changes == {"inlet-temp-high": (25, 26), "inlet-temp-critical": (30, 31)}
    thresholds = {"inlet-temp-high": 27, "inlet-temp-critical": 32}
    for name, (_, new) in changes.items():
        assert thresholds[name] - new == 1


def test_an_operators_own_clear_point_is_left_alone():
    src = MIG.read_text(encoding="utf-8")
    assert "AND clear_threshold = :old" in src and "AND clear_threshold = :new" in src
