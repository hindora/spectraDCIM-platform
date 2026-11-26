"""Inlet temperature alarms clear one degree below where they raise, not two.

inlet-temp-high raised above 27 C and cleared below 25 C; inlet-temp-critical
raised above 32 C and cleared below 30 C. A device whose normal inlet sits
between the clear point and the threshold - a network room at 25.2-25.7 C - can
never clear an alarm raised during an excursion: it is too warm to clear and
too cool to raise again. JUMP1-DC2-NR-R1-03 held an inlet_temp_high, and with
it a whole cooling incident, for an hour after its room was back to normal
(2026-11-26).

A one-degree deadband still stops an alarm chattering on a reading that
hovers at the threshold, and it puts the clear point above where a healthy
room runs.

Only rules still at the shipped clear point move: an operator's own value
stays. Per-device overrides are separate rows and are not touched.

Revision ID: 0135
Revises: 0134
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0135"
down_revision = "0134"
branch_labels = None
depends_on = None

_CHANGES = (("inlet-temp-high", 25, 26), ("inlet-temp-critical", 30, 31))


def upgrade() -> None:
    bind = op.get_bind()
    for name, old, new in _CHANGES:
        bind.execute(sa.text(
            "UPDATE alarm_rule SET clear_threshold = :new "
            "WHERE name = :name AND clear_threshold = :old"),
            {"name": name, "old": old, "new": new})


def downgrade() -> None:
    bind = op.get_bind()
    for name, old, new in _CHANGES:
        bind.execute(sa.text(
            "UPDATE alarm_rule SET clear_threshold = :old "
            "WHERE name = :name AND clear_threshold = :new"),
            {"name": name, "old": old, "new": new})
