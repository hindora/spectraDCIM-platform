"""An incident can be closed out in words: what the cause was, what was done.

The incident record held what the correlator worked out and nothing a person
concluded. ISA-18.2 treats the alarm record as the thing a site learns from -
who answered, how fast, and what the cause turned out to be - and the last of
those only an operator can write.

Columns rather than a key in `evidence`: the correlator rewrites `evidence`
on every pass while an incident is open, and a note written by a person must
not be something a sweep can overwrite.

Revision ID: 0138
Revises: 0137
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0138"
down_revision = "0137"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("anomaly_incident", sa.Column("closing_note", sa.Text))
    op.add_column("anomaly_incident", sa.Column("closing_note_by", sa.Text))
    op.add_column("anomaly_incident", sa.Column("closing_note_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("anomaly_incident", "closing_note_at")
    op.drop_column("anomaly_incident", "closing_note_by")
    op.drop_column("anomaly_incident", "closing_note")
