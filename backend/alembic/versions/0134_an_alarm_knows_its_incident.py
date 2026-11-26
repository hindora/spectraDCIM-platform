"""An alarm knows which open incident it is in, and whether it speaks for it.

docs/40. During a plant failure the home page counted 1,268 open conditions
and could not say how many of them were NOT the failure. The membership was
already known - `anomaly_incident.member_alarm_ids` - but only from the
incident's side, as an array: every counter that wanted to split "under a
cause" from "stands on its own" would have had to unnest it on every read.

Two columns, written by the correlator in the transaction that writes the
incident:

  incident_id    the open incident this alarm belongs to
  incident_lead  this is the one alarm that incident is answered through

No foreign key. Adding one validates every row of `alarm` under a lock for a
column that starts out NULL everywhere, and the correlator releases a stale
id within a minute whatever happened to the incident it named.

The index is built CONCURRENTLY: `alarm` holds the whole history and is
written on every ingest tick.

Revision ID: 0134
Revises: 0133
"""

from __future__ import annotations

from alembic import op

revision = "0134"
down_revision = "0133"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE alarm ADD COLUMN IF NOT EXISTS incident_id uuid")
    op.execute("ALTER TABLE alarm ADD COLUMN IF NOT EXISTS incident_lead boolean "
               "NOT NULL DEFAULT false")
    with op.get_context().autocommit_block():
        op.execute("CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_alarm_incident "
                   "ON alarm (incident_id) WHERE incident_id IS NOT NULL")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS ix_alarm_incident")
    op.execute("ALTER TABLE alarm DROP COLUMN IF EXISTS incident_lead")
    op.execute("ALTER TABLE alarm DROP COLUMN IF EXISTS incident_id")
