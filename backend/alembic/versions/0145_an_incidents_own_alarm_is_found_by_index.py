"""An incident's own alarm is found by an index, not by reading every alarm.

The incident page asks twice for the alarm that stands for the incident on
the console - its `cascade_incident` alarm, found by the `incident_id` stamped
in its attributes: once for when it was declared, once for who acknowledged
it. Neither predicate had an index, so each was a scan of the alarm table:
48 ms apiece over 149,000 alarms on the run host (2026-12-02), two thirds of
the time the page's record takes to build, and growing with every alarm ever
raised.

A partial index over just those alarms, on the stamp. There is one per
incident, so it stays a few pages however large the alarm table gets. The
expression must match the queries' exactly: `attributes->>'incident_id'`.

Revision ID: 0145
Revises: 0144
"""

from __future__ import annotations

from alembic import op

revision = "0145"
down_revision = "0144"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE INDEX ix_alarm_cascade_incident ON alarm ((attributes->>'incident_id'))
         WHERE alarm_type = 'cascade_incident'
    """)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_alarm_cascade_incident")
