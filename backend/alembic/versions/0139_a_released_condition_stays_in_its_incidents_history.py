"""A condition an incident let go of stays in that incident's history.

Since 2026-11-27 a recovered incident releases a condition it no longer
explains (cooling_correlation.let_go). Releasing cleared `incident_id`, which
is right for the console - the condition is no longer the incident's - and
wrong for the record: it vanished from the incident's page as if it had never
belonged, after three hours inside it.

`released_from_incident` is where it was. A column and a partial index rather
than a key in `attributes`: the incident page reads "everything this incident
ever held" on every open, and a jsonb probe over the alarm table is a scan.

Revision ID: 0139
Revises: 0138
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0139"
down_revision = "0138"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("alarm", sa.Column("released_from_incident",
                                     sa.dialects.postgresql.UUID(as_uuid=True)))
    op.execute("""
        CREATE INDEX ix_alarm_released_from_incident ON alarm (released_from_incident)
         WHERE released_from_incident IS NOT NULL
    """)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_alarm_released_from_incident")
    op.drop_column("alarm", "released_from_incident")
