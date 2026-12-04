"""What else a device had is found by an index, cleared alarms included.

A reading past both its limits raises two alarms, and they count as one
condition (`alert_taxonomy.lower_band_sql`). For each alarm of a kind that has
a worse limit that asks: did this device have the worse one at the time? The
only index by device is over open alarms, so for a cleared one it read the
whole table - 51 s for 790 alarms over a table of 150,000 on the run host
(2026-12-04).

And an incident's own alarm takes its incident's class. It was always an
alarm, so two incidents of warnings alone were rows in the Alarms panel with
nothing in them.

Revision ID: 0146
Revises: 0145
"""

from __future__ import annotations

from alembic import op

revision = "0146"
down_revision = "0145"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE INDEX ix_alarm_device_type_seen "
               "ON alarm (device_id, alarm_type, first_seen)")
    op.execute("""
        UPDATE alarm SET response_class = 'alert'
         WHERE alarm_type = 'cascade_incident' AND response_class = 'alarm'
           AND severity::text NOT IN ('CRITICAL', 'MAJOR')
    """)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_alarm_device_type_seen")
