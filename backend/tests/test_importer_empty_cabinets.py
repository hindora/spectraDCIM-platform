"""An empty cabinet that floor equipment now stands in goes (2026-11-26).

The network rooms' in-row CRAHs took row 2 slots 3 and 4, which the import had
filled weeks earlier with empty cabinets; the floor map drew the empty racks
over the CRAHs.
"""

from __future__ import annotations

import inspect

from app.importer import simulator


def _src(name: str) -> str:
    return inspect.getsource(getattr(simulator.TopologyImporter, name))


def test_both_import_paths_remove_displaced_cabinets():
    assert "_prune_displaced_cabinets()" in _src("run")
    assert "_prune_displaced_cabinets()" in _src("run_geometry")


def test_only_a_seeded_empty_unreserved_unlisted_cabinet_under_floor_gear_goes():
    sql = _src("_prune_displaced_cabinets")
    assert "r.geometry_source = 'import'" in sql          # never a hand-placed rack
    assert "NOT (r.id::text = ANY(:keep))" in sql         # not one this export listed
    assert "WHERE d.rack_id = r.id" in sql                 # empty
    assert "capacity_reservation" in sql                   # unreserved
    assert "f.mount = 'floor'" in sql and "f.rack_id IS NULL" in sql
    assert "abs(f.floor_x - r.floor_x) < 0.3" in sql       # standing on its position
