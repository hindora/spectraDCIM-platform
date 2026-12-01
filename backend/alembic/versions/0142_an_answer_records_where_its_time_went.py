"""An answer records how long its model took.

The first real answers took ten to twenty seconds and nothing recorded whose
seconds they were: the platform's reading of the incident, or the model's.
Each answer now keeps the requests it made of the model, the time those took,
and the whole question from first to last - beside the tokens it already kept.

Revision ID: 0142
Revises: 0141
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0142"
down_revision = "0141"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("ai_message", sa.Column("requests", sa.Integer))
    op.add_column("ai_message", sa.Column("model_ms", sa.Integer))
    op.add_column("ai_message", sa.Column("total_ms", sa.Integer))


def downgrade() -> None:
    op.drop_column("ai_message", "total_ms")
    op.drop_column("ai_message", "model_ms")
    op.drop_column("ai_message", "requests")
